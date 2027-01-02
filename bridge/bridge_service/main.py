"""HTTP-сервис моста между Veles и OpenClaw (только loopback + X-Bridge-Token)."""
import asyncio
import hmac
import json
import re
import uuid

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from .config import BridgeConfig
from .openclaw_runner import BridgeAgentError, BridgeTimeoutError, OpenClawRunner
from .parse_pipeline import InvalidPdfError, PdfTooLargeError, audit_pdf_bytes, parse_pdf_bytes
from .tree_pipeline import process_tree_import

MAX_PDF_BYTES = 100 * 1024 * 1024
MAX_TREE_BYTES = 8 * 1024 * 1024
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def create_app(config: BridgeConfig | None = None, *, runner: OpenClawRunner | None = None) -> FastAPI:
    cfg = config or BridgeConfig()
    r = runner or OpenClawRunner(cfg)
    r.cleanup_old_jobs()

    app = FastAPI(title="veles-bridge-service", version="1.0.0")
    app.state.config = cfg
    app.state.runner = r

    @app.middleware("http")
    async def check_token(request: Request, call_next):
        token = request.headers.get("X-Bridge-Token") or ""
        if not token or not hmac.compare_digest(token, cfg.token):
            return JSONResponse(status_code=401, content={"detail": "Invalid bridge token"})
        return await call_next(request)

    @app.get("/health")
    async def health():
        return {"status": "ready", "service": "veles-openclaw-bridge",
                "active_jobs": r.get_active_jobs_count(), "openclaw_available": r.openclaw_available()}

    @app.post("/v1/parse")
    async def parse_endpoint(request: Request):
        cl = request.headers.get("content-length")
        if cl and cl.isdigit() and int(cl) > MAX_PDF_BYTES + 1024 * 1024:
            raise HTTPException(413, "Файл больше допустимых 100 МБ")
        form = await request.form()
        upload = form.get("file")
        filename = form.get("filename") or (getattr(upload, "filename", None) or "document.pdf")
        digest = str(form.get("file_sha256") or "").strip().lower()
        content = await upload.read() if upload is not None and hasattr(upload, "read") else b""
        if len(content) > MAX_PDF_BYTES:
            raise HTTPException(413, "Файл больше допустимых 100 МБ")
        if not content or not SHA256_RE.match(digest):
            raise HTTPException(422, "Нужны непустой файл и корректный sha256 (64 hex)")
        if not r.try_acquire_slot():
            raise HTTPException(429, "Мост занят другими задачами", headers={"Retry-After": "60"})
        is_audit = str(form.get("audit") or "0") == "1"
        try:
            if is_audit:
                result, llm_analysis = await asyncio.to_thread(
                    audit_pdf_bytes, content, str(filename), digest, uuid.uuid4().hex[:16],
                    config=cfg, runner=r,
                )
            else:
                result = await asyncio.to_thread(
                    parse_pdf_bytes, content, str(filename), digest, uuid.uuid4().hex[:16],
                    config=cfg, runner=r,
                )
                agent_responded = bool(getattr(result, "_agent_responded", False))
        except PdfTooLargeError as exc:
            raise HTTPException(413, str(exc)) from exc
        except InvalidPdfError as exc:
            raise HTTPException(422, str(exc)) from exc
        except BridgeTimeoutError as exc:
            raise HTTPException(504, "Агент превысил лимит времени") from exc
        except (BridgeAgentError, ValueError) as exc:
            raise HTTPException(502, f"Не удалось получить разбор от агента: {exc}") from exc
        finally:
            r.release_slot()
        if is_audit:
            return JSONResponse(content={"result": result.model_dump(mode="json"), "analysis": llm_analysis})
        from app.rd.schemas import Source
        llm_used = any(
            st.stamp.prov.source == Source.llm or any(r.prov.source == Source.llm for t in st.tables for r in t.rows)
            for st in result.sheets
        )
        return JSONResponse(content=result.model_dump(mode="json"),
                            headers={"X-Bridge-LLM-Applied": "1" if llm_used else "0",
                                     "X-Bridge-Agent-Responded": "1" if agent_responded else "0"})

    @app.post("/v1/tree-import")
    async def tree_endpoint(request: Request):
        body = await request.body()
        if len(body) > MAX_TREE_BYTES:
            raise HTTPException(413, "Тело запроса больше 8 МБ")
        try:
            data = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise HTTPException(422, "Невалидный JSON") from exc
        if not isinstance(data, dict):
            raise HTTPException(422, "Ожидался JSON-объект")
        for field in ("album", "revision_id", "sources", "works", "current_options", "locations"):
            if field not in data:
                raise HTTPException(422, f"Отсутствует поле {field}")
        if not r.try_acquire_slot():
            raise HTTPException(429, "Мост занят другими задачами", headers={"Retry-After": "60"})
        try:
            result = await asyncio.to_thread(
                process_tree_import, data, uuid.uuid4().hex[:16], config=cfg, runner=r,
            )
        except BridgeTimeoutError as exc:
            raise HTTPException(504, "Агент превысил лимит времени") from exc
        except (BridgeAgentError, ValueError) as exc:
            raise HTTPException(502, f"Не удалось получить предложение: {exc}") from exc
        finally:
            r.release_slot()
        return JSONResponse(content=result)

    return app

