"""ВелесстройМонтаж · Система учёта строительных работ — точка входа API.

Объект: Аэровокзальный комплекс «Аэропорт Горно-Алтайск».
Этап 1 (приоритет №1): ежедневный отчёт прораба — работы, объёмы, техника,
табель бригады, погода → печать и Excel. PWA, офлайн.

Запуск:
    uvicorn app.main:app --port 8000        # API + демо-сид + раздача SPA
"""
from __future__ import annotations

import threading
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func, select

from .config import settings
from .database import SessionLocal, init_db
from .logging_conf import configure_logging, request_id_var
from .rd import router as rd_router

# LOG_JSON=1 — структурированные JSON-логи со сквозным request_id (этап B)
configure_logging(settings.log_json)
from .security import current_user

FRONTEND_DIST = Path(settings.frontend_dist)


def _bootstrap() -> dict:
    """Первый старт: создание схемы и наполнение базы (в т.ч. демо-сид)."""
    init_db()
    from .models import AccessRole, ShopRecord, User, Worker
    from .page_access import staff_grants
    from .security import ROLE_TITLES
    from .seed import seed_all

    with SessionLocal() as db:
        users = db.scalar(select(func.count(User.id))) or 0
        workers = db.scalar(select(func.count(Worker.id))) or 0
        shop = db.scalar(select(func.count(ShopRecord.id))) or 0
        from .services.rd_album_import import backfill_published_shop_positions
        from .services.shop_autofact import reconcile_legacy_shop_facts
        from .services.workbook_catalog import bind_rows
        from .services.site_catalog import lock_catalog
        db.commit()
        lock_catalog(db)
        bind_rows(db)
        backfill_published_shop_positions(db)
        reconcile_legacy_shop_facts(db)
        for code, title in ROLE_TITLES.items():
            if db.get(AccessRole, code) is None:
                db.add(AccessRole(code=code, title=title, permissions=staff_grants(code), page_modes={}))
        db.commit()
        if users == 0 or workers == 0 or shop == 0:
            return seed_all(db)
        from .services.project_model_seed import ensure_project_model
        ensure_project_model(db)
        db.commit()
        return {"skipped": "база уже наполнена",
                "users": users, "workers": workers, "shop_records": shop}


@asynccontextmanager
async def lifespan(app: FastAPI):
    t0 = time.time()
    app.state.started_at = t0
    app.state.bootstrap = _bootstrap()
    app.state.bootstrap_seconds = round(time.time() - t0, 2)
    from .services.scheduler import start_scheduler, stop_scheduler
    # RUN_SCHEDULER=0 — планировщик рассылок вынесен в отдельный юнит
    # (deploy/veles-scheduler.service); API-процесс его не запускает.
    if settings.run_scheduler:
        app.state.scheduler = start_scheduler()
    # ASSISTANT_LLM_AUTOSTART=1 — поднимаем Ollama-сайдкар (on-prem LLM).
    # В фоне, чтобы не задерживать readiness API; статус — app.state.ollama_autostart
    # и /healthz (поле ollama). Внешняя Ollama (systemd/docker) не трогается.
    if settings.assistant_llm_autostart:
        from .ollama_autostart import ensure_ollama
        app.state.ollama_autostart = {"status": "starting"}

        def _ollama_boot():
            app.state.ollama_autostart = ensure_ollama()

        threading.Thread(target=_ollama_boot, daemon=True,
                         name="ollama-autostart").start()
    yield
    if settings.assistant_llm_autostart:
        from .ollama_autostart import stop_ollama
        stop_ollama()
    stop_scheduler()


app_state_started_at = time.time()

# Swagger/ReDoc/OpenAPI: в production закрыты (контракт приватного API не должен
# быть публичной разведкой). Включить на дев-стенде: DEV_DOCS=1.
_docs_on = settings.dev_docs or settings.environment != "production"
app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description="Этап 1 — ежедневный отчёт прораба (работы, объёмы, техника, табель, погода) "
                "→ печать и Excel. PWA с офлайн-очередью. Этап 2 — справочники, импорт, "
                "центр отчётов, место выполнения работ, арматура, цех, склад.",
    lifespan=lifespan,
    docs_url="/api/docs" if _docs_on else None,
    redoc_url="/api/redoc" if _docs_on else None,
    openapi_url="/api/openapi.json" if _docs_on else None,
)

_cors_origins = settings.cors_list
if "*" in _cors_origins and settings.environment == "production":
    # allow_credentials + "*" запрещён спецификацией CORS и означает «любой
    # сайт может ходить с учётом пользователя» — не допускаем молча.
    raise RuntimeError(
        'CORS_ORIGINS="*" недопустим в production. Укажите явный список, '
        "например: CORS_ORIGINS=https://app.anatolydolganov.ru"
    )
if _cors_origins:  # пусто — same-origin, CORS-заголовки не выдаются вовсе
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-Request-ID",
                       "X-Veles-Offline"],
        expose_headers=["Content-Disposition", "X-Request-ID"],
    )


# --------------------------------------------------------------------------- #
# наблюдаемость и безопасность (этап B): request_id + защитные HTTP-заголовки
# --------------------------------------------------------------------------- #
import ipaddress  # noqa: E402  (лёгкий модуль stdlib, для гейта /metrics)


def _client_ip(request: Request) -> str:
    """IP клиента с учётом reverse-proxy (uvicorn --proxy-headers, nginx)."""
    fwd = request.headers.get("x-forwarded-for", "")
    if fwd:
        return fwd.split(",")[0].strip()
    return request.client.host if request.client else ""


def _ip_allowed(ip: str, cidrs: list[str]) -> bool:
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return any(addr in ipaddress.ip_network(c.strip(), strict=False)
               for c in cidrs if c.strip())


@app.middleware("http")
async def observability_gate_middleware(request: Request, call_next):
    """Служебные эндпоинты наружу закрыты (аудит кибербезопасности):
    * /metrics — только loopback / METRICS_ALLOW_CIDRS (Prometheus внутри сети);
      иначе раскрываются версии ПО и все пути API;
    * /healthz — только локальные проверки (nginx uptime-монитор на том же хосте).
    Публичный GET /api/health остаётся живым, но см. сокращённый payload ниже.
    """
    path = request.url.path.rstrip("/") or "/"
    ip = _client_ip(request)
    if path == "/metrics" and not settings.metrics_public:
        cidrs = ([c for c in settings.metrics_allow_cidrs.split(",")]
                 if settings.metrics_allow_cidrs else ["127.0.0.0/8", "::1/128"])
        if not _ip_allowed(ip, cidrs):
            return JSONResponse({"detail": "Not found"}, status_code=404)
    if path == "/healthz" and not _ip_allowed(ip, ["127.0.0.0/8", "::1/128"]):
        return JSONResponse({"detail": "Not found"}, status_code=404)
    return await call_next(request)


@app.middleware("http")
async def request_id_middleware(request: Request, call_next):
    """Сквозной X-Request-ID: принимаем клиентский или генерируем свой;
    кладём в контекст логов и возвращаем в ответе."""
    rid = request.headers.get("x-request-id") or uuid.uuid4().hex
    token = request_id_var.set(rid[:128])
    try:
        response = await call_next(request)
    finally:
        request_id_var.reset(token)
    response.headers["X-Request-ID"] = rid[:128]
    return response


@app.middleware("http")
async def security_headers_middleware(request: Request, call_next):
    """Минимальный набор защитных заголовков (nginx может дополнять)
    + фиксация версии API-контура (этап C)."""
    response = await call_next(request)
    path = request.url.path
    if path.startswith("/api/v1/"):
        response.headers.setdefault("X-API-Version", "v1")
    elif path.startswith("/api/"):
        response.headers.setdefault("X-API-Version", "v0")
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Strict-Transport-Security",
                                "max-age=31536000; includeSubDomains")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    if not path.startswith("/api/") and response.headers.get("content-type", "").startswith("text/html"):
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: blob:; connect-src 'self'; worker-src 'self'; "
            "object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'",
        )
    response.headers.setdefault(
        "Permissions-Policy", "geolocation=(), microphone=(), camera=()")
    return response


# --------------------------------------------------------------------------- #
# маршруты API
# --------------------------------------------------------------------------- #
# Маршруты собираются без префикса и монтируются дважды (этап C):
#   /api     — исторический префикс (обратная совместимость, открыт в OpenAPI);
#   /api/v1  — версионированный алиас (тот же контракт, скрыт из схемы docs).
# Версия контура отдаётся заголовком X-API-Version (см. middleware ниже).
api = APIRouter()

from .routers import health as health_router  # noqa: E402
from .routers import tasks as tasks_router  # noqa: E402
from .routers import telemetry as telemetry_router  # noqa: E402
from .routers import (  # noqa: E402
    auth,
    branding,
    concrete,
    current_weather,
    dashboard,
    excel_history,
    facts,
    headcount,
    imports_excel,
    photos,
    project_model,
    rebar,
    refs,
    page_builder,
    report_center_router,
    reports,
    shop,
    stock,
    structure,
    users as users_router,
    work_places,
)

api.include_router(auth.router, prefix="/auth")
api.include_router(branding.router)
api.include_router(users_router.router)
api.include_router(page_builder.router)
api.include_router(dashboard.router)
api.include_router(structure.router)
api.include_router(work_places.router)
api.include_router(concrete.router)
api.include_router(refs.router)
api.include_router(project_model.router)
api.include_router(facts.router)
api.include_router(reports.router)
api.include_router(current_weather.router)
api.include_router(headcount.router)
api.include_router(rebar.router)
api.include_router(shop.router)
api.include_router(stock.router)
api.include_router(report_center_router.router)
api.include_router(imports_excel.router)
api.include_router(rd_router.router)
api.include_router(excel_history.router)
from .routers import assistant as assistant_router
api.include_router(assistant_router.router)
api.include_router(telemetry_router.router)
api.include_router(photos.router)


@api.get("/health")
def health():
    """Публичная readiness-проверка (Dockerfile HEALTHCHECK, мониторинг).

    В production — только статус и uptime: version/environment/состав БД не
    должны читаться снаружи (аудит кибербезопасности). Подробно — /healthz
    (доступен только с localhost, см. observability_gate_middleware).
    """
    payload = {
        "status": "ok",
        "uptime_seconds": round(time.time() - getattr(app.state, "started_at", app_state_started_at), 1),
    }
    if settings.environment != "production":
        payload.update({
            "app": settings.app_name,
            "version": settings.app_version,
            "environment": settings.environment,
            "database": "postgresql" if settings.database_url.startswith("postgres") else "sqlite",
            "storage": settings.storage_backend,
            "demo_data": settings.demo_data,
        })
    return payload


@api.get("/meta")
def meta(user=Depends(current_user)):
    """Метаданные интерфейса: роли, языки, дедлайны, состав этапов."""
    from .models import (
        AccessRole,
        ConcreteStructure,
        DrawingAlbum,
        Machinery,
        Organization,
        RebarPosition,
        Section,
        ShopRecord,
        Worker,
        WorkType,
    )
    from .services.report_center import REPORTS, REQUIRED_REPORTS

    with SessionLocal() as db:
        role_options = [{"id": role.code, "title": role.title} for role in db.scalars(
            select(AccessRole).where(AccessRole.is_deleted.is_not(True)).order_by(AccessRole.title))]
        counts = {
            "workers": db.scalar(select(func.count(Worker.id))) or 0,
            "organizations": db.scalar(select(func.count(Organization.id))) or 0,
            "work_types": db.scalar(select(func.count(WorkType.id))) or 0,
            "machinery": db.scalar(select(func.count(Machinery.id))) or 0,
            "sections": db.scalar(select(func.count(Section.id))) or 0,
            "albums": db.scalar(select(func.count(DrawingAlbum.id))) or 0,
            "rebar_positions": db.scalar(select(func.count(RebarPosition.id))) or 0,
            "shop_records": db.scalar(select(func.count(ShopRecord.id))) or 0,
            "concrete_structures": db.scalar(select(func.count(ConcreteStructure.id))) or 0,
        }
    return {
        "app": settings.app_name,
        "version": settings.app_version,
        "object": "Аэровокзальный комплекс «Аэропорт Горно-Алтайск»",
        "roles": role_options,
        "languages": [{"code": c, "title": t} for c, t in [
            ("ru", "Русский"), ("sr", "Српски"), ("kk", "Қазақша"),
            ("uz", "Oʻzbekcha"), ("tg", "Тоҷикӣ"), ("ky", "Кыргызча")]],
        "deadlines": {"day_shift": settings.day_shift_deadline,
                      "night_shift": settings.night_shift_deadline},
        "photos_enabled": False,
        "reports_center": {"required": len(REQUIRED_REPORTS), "total": len(REPORTS)},
        "counts": counts,
        "role": user.role,
        "foreman_no_dashboard": user.effective_role == "foreman",
    }


app.include_router(api, prefix="/api")
app.include_router(api, prefix="/api/v1", include_in_schema=False)
app.include_router(tasks_router.router)
app.include_router(health_router.router)

# --- мониторинг: метрики Prometheus (/metrics) и Sentry (только при SENTRY_DSN) ---
try:
    from prometheus_fastapi_instrumentator import Instrumentator

    Instrumentator(excluded_handlers=["/metrics", "/health", "/api/health"])         .instrument(app).expose(app, endpoint="/metrics", include_in_schema=False)
except Exception:  # noqa: BLE001 — метрики опциональны
    pass

if settings.sentry_dsn:
    import sentry_sdk

    from .security import scrub_sentry_event

    sentry_sdk.init(dsn=settings.sentry_dsn, environment=settings.environment,
                    release=f"veles@{settings.app_version}", traces_sample_rate=0.1,
                    send_default_pii=False, before_send=scrub_sentry_event)


# --------------------------------------------------------------------------- #
# раздача собранного SPA (вариант B — локально без Docker)
# --------------------------------------------------------------------------- #
@app.exception_handler(404)
async def not_found(request: Request, exc):
    if request.url.path.startswith("/api/"):
        return JSONResponse({"detail": "Ресурс не найден"}, status_code=404)
    index = FRONTEND_DIST / "index.html"
    if index.exists():
        return FileResponse(index)
    return JSONResponse({"detail": "Not found", "hint": "соберите фронтенд: cd frontend && npm run build"},
                        status_code=404)


if FRONTEND_DIST.exists():
    assets = FRONTEND_DIST / "assets"
    if assets.exists():
        app.mount("/assets", StaticFiles(directory=str(assets)), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa(full_path: str):
        if full_path.startswith("api/"):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Ресурс не найден")
        candidate = FRONTEND_DIST / full_path
        if full_path and candidate.is_file():
            return FileResponse(candidate)
        index = FRONTEND_DIST / "index.html"
        if index.exists():
            return FileResponse(index)
        return HTMLResponse(
            "<h1>ВелесстройМонтаж</h1><p>Фронтенд не собран. Выполните: "
            "<code>cd frontend &amp;&amp; npm ci &amp;&amp; npm run build</code></p>"
            "<p>API доступно: <a href='/api/docs'>/api/docs</a></p>", status_code=200)
else:

    @app.get("/", include_in_schema=False)
    def root():
        return HTMLResponse(
            "<h1>ВелесстройМонтаж · API</h1>"
            "<p>Фронтенд не собран — выполните <code>cd frontend &amp;&amp; npm ci &amp;&amp; npm run build</code>.</p>"
            "<ul><li><a href='/api/docs'>Swagger UI</a></li>"
            "<li><a href='/api/health'>/api/health</a></li></ul>")
