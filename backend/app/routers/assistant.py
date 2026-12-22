"""Виртуальный помощник (этап 1 концепта docs/AI_ASSISTANT.md).

Детерминированное ядро без LLM: ролевые сценарии («сменщик», «цеховой»,
«эксперт очереди», «наблюдатель», «системный») строят персональный брифинг
из данных, доступных роли пользователя. Читает только через ORM-запросы
в правах пользователя; обратная связь по подсказкам пишется в
assistant_events и audit_log.
"""
from __future__ import annotations

from datetime import date as _date
from datetime import datetime, timedelta
from hashlib import sha256
import json
from zoneinfo import ZoneInfo
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import assistant_drafts as drafts
from .. import assistant_reminders as reminders_mod
from .. import assistant_llm as llm
from ..audit import write_audit
from ..config import settings
from ..database import get_db
from ..models import (
    AssistantChat, AssistantEvent, AssistantReminder,
    ReportDelivery, ShiftReport, ShopRecord, User,
)
from ..security import current_user
from ..services.shop_role import is_shop_foreman
from .reports import (_deadline_dt, ensure_report_access, report_dict,
                    report_deadline)

DbDep = Annotated[Session, Depends(get_db)]
router = APIRouter(prefix="/assistant", tags=["assistant"])

SCENARIO_TITLES = {
    "foreman": "Сменщик",
    "shop": "Цеховой",
    "engineer": "Эксперт очереди",
    "manager": "Наблюдатель",
    "admin": "Системный",
}
MAX_ITEMS = 8


def scenario_for(user: User) -> str:
    if user.effective_role == "foreman":
        return "shop" if is_shop_foreman(user) else "foreman"
    return {"engineer": "engineer", "manager": "manager", "admin": "admin"}.get(user.effective_role, "foreman")


# --------------------------------------------------------------------------- #
# правило-ядро: смысловые сверки отчёта (прораб перед подписью / экспертиза)
# --------------------------------------------------------------------------- #
def report_remarks(db: Session, r: ShiftReport) -> list[dict]:
    d = report_dict(db, r)
    t = d.get("totals") or {}
    out: list[dict] = []
    if (t.get("brigade_present") or 0) > 0 and not (t.get("timesheet_hours") or 0):
        out.append({
            "key": "check.timesheet", "kind": "check", "severity": "warn",
            "title": "Табель: часы не проставлены",
            "detail": f"По перекличке явка {t.get('brigade_present')} чел., но часы табеля = 0.",
            "action": {"type": "goto_tab", "to": "/daily-report", "tab": "timesheet"},
        })
    works = d.get("work_items") or []
    no_hours = [w for w in works if not (w.get("hours") or 0) and not (w.get("hours_total") or 0)]
    if no_hours:
        out.append({
            "key": "check.works_hours", "kind": "check", "severity": "warn",
            "title": "Работы без часов исполнителей",
            "detail": f"Позиций без часов: {len(no_hours)} — часы бригады сверяются с явкой.",
            "action": {"type": "goto_tab", "to": "/daily-report", "tab": "works"},
        })
    idle = [m for m in (d.get("machinery_items") or [])
            if (m.get("hours_idle") or 0) > 0 and not (m.get("idle_reason") or "").strip()]
    if idle:
        out.append({
            "key": "check.idle_reason", "kind": "check", "severity": "warn",
            "title": "Простой техники без причины",
            "detail": f"Машин с простоем без причины: {len(idle)} — укажите причину по каждой.",
            "action": {"type": "goto_tab", "to": "/daily-report", "tab": "machinery"},
        })
    return out


def _item(key: str, kind: str, severity: str, title: str, detail: str, action=None, *, situation=None) -> dict:
    return {"key": key, "kind": kind, "severity": severity,
            "title": title, "detail": detail, "action": action, "_situation": situation}


# --------------------------------------------------------------------------- #
# сценарии по ролям
# --------------------------------------------------------------------------- #
def _brief_foreman(db: Session, user: User) -> list[dict]:
    today = datetime.now(ZoneInfo(settings.rollcall_timezone)).date()
    items: list[dict] = []
    r = db.scalar(select(ShiftReport).where(
        ShiftReport.foreman_id == user.id, ShiftReport.report_date == today))
    if r is not None and r.status == "draft":
        if not r.rollcall_at:
            from .reports import _rollcall_deadline_utc
            dl = _rollcall_deadline_utc(r)
            local_deadline = settings.rollcall_night_deadline if r.shift == "night" else settings.rollcall_day_deadline
            now = datetime.utcnow()
            if now >= dl:
                items.append(_item("rem.rollcall_late", "reminder", "err",
                                   "Перекличка не подана, дедлайн прошёл",
                                   f"Срок подачи переклички — {local_deadline}.",
                                   {"type": "goto_tab", "to": "/daily-report", "tab": "rollcall"}, situation=(r.id, dl)))
            elif dl - now <= timedelta(hours=2):
                left = int((dl - now).total_seconds() // 60)
                items.append(_item("rem.rollcall_deadline", "reminder", "warn",
                                   "Ближайший шаг — перекличка",
                                   f"До срока подачи ({local_deadline}) меньше 2 часов ({left} мин).",
                                   {"type": "goto_tab", "to": "/daily-report", "tab": "rollcall"}, situation=(r.id, dl)))
        items.extend(dict(remark, _situation=r.id) for remark in report_remarks(db, r))
    yest = db.scalar(select(ShiftReport).where(
        ShiftReport.foreman_id == user.id, ShiftReport.report_date == today - timedelta(days=1),
        ShiftReport.status == "draft"))
    if yest is not None:
        items.append(_item("rem.yesterday_draft", "reminder", "err",
                           "Вчерашний отчёт не закрыт",
                           f"Черновик за {yest.report_date.isoformat()} не отправлен — офис не видит данные дня.",
                           {"type": "goto", "to": f"/reports/{yest.id}"}))
    ret = db.scalars(select(ShiftReport).where(
        ShiftReport.foreman_id == user.id, ShiftReport.status == "returned",
        ShiftReport.report_date >= today - timedelta(days=14))
        .order_by(ShiftReport.report_date.desc())).all()
    for x in ret[:2]:
        items.append(_item(f"ret.{x.id}", "reminder", "err",
                           f"Отчёт за {x.report_date.isoformat()} возвращён офисом",
                           x.return_reason or "Причина не указана — уточните у инженера.",
                           {"type": "goto", "to": f"/reports/{x.id}"}, situation=x.returned_at))
    return items


def _brief_shop(db: Session, user: User) -> list[dict]:
    since = _date.today() - timedelta(days=30)
    items: list[dict] = []
    unlinked = db.scalars(select(ShopRecord).where(
        ShopRecord.linked.is_(False), ShopRecord.record_date >= since)
        .order_by(ShopRecord.record_date.desc())).all()
    for rec in unlinked[:3]:
        items.append(_item(f"shop.unlinked.{rec.id}", "check", "warn",
                           f"Запись цеха за {rec.record_date.isoformat()} не привязана к позиции РД",
                           f"{rec.position_no or 'без позиции'}, {rec.weight or 0:.1f} кг — "
                           "позиция по базе не соответствует изготовленной: укажите причину "
                           "в примечании или привяжите запись к позиции.",
                           {"type": "note_record", "record_id": rec.id, "to": "/shop/my-day"}))
    from ..services.excel_history import workbook_entries
    from ..services.rebar import rebar_view
    recent = set(db.scalars(select(ShopRecord.position_id).where(ShopRecord.record_date >= since,
                     ShopRecord.position_id.is_not(None)).distinct()))
    recent.update(r.catalog.position_id for _, r in workbook_entries(db, ("rebar_shop",), start=since)
                  if r.catalog and r.catalog.position_id)
    # Audit the legacy native cache against the entire native journal (same period and source).
    from ..models import RebarPosition
    sums = select(ShopRecord.position_id.label("pid"), func.sum(ShopRecord.weight).label("weight")).where(
        ShopRecord.position_id.in_(recent)).group_by(ShopRecord.position_id).subquery()
    for pid, journal, cached in db.execute(select(RebarPosition.id, sums.c.weight, RebarPosition.manufactured_weight)
            .join(sums, sums.c.pid == RebarPosition.id)
            .where(func.abs(sums.c.weight - RebarPosition.manufactured_weight) > 0.5).limit(3)):
        items.append(_item(f"shop.sum.{pid}", "check", "err", "Требуется пересчёт позиции",
                           f"В журнале цеха {journal:.1f} кг, сохранено после пересчёта {cached:.1f} кг.",
                           {"type": "goto", "to": "/rebar"}))
    over_plan = 0
    for pos in rebar_view(db) if recent else ():
        pos_id = pos.id
        if pos_id not in recent:
            continue
        if pos.planned_weight is not None and pos.manufactured_weight > pos.planned_weight + 0.5:
            over_plan += 1
            if over_plan <= 3:
                items.append(_item(f"shop.overplan.{pos_id}", "check", "warn",
                                   f"Позиция {pos.album_code or ''} {pos.position_no or ''}: изготовлено больше РД",
                                   f"Изготовлено {pos.manufactured_weight or 0:.1f} кг при объёме работ по РД "
                                   f"{pos.planned_weight or 0:.1f} кг — укажите причину (обрезь, замена Ø, ошибка РД) "
                                   "или скорректируйте записи цеха.",
                                   {"type": "goto", "to": "/rebar"}))
    return items


def _brief_engineer(db: Session, user: User) -> list[dict]:
    q = db.scalars(select(ShiftReport).where(ShiftReport.status == "submitted")
                   .order_by(ShiftReport.submitted_at.asc())).all()
    items: list[dict] = []
    for r in q[:MAX_ITEMS]:
        remarks = report_remarks(db, r)
        who = r.foreman.full_name if r.foreman else f"#{r.foreman_id}"
        detail = ("Замечаний автоэкспертизы нет — перекличка, табель и работы сходятся."
                  if not remarks else
                  "Замечания: " + "; ".join(x["title"] for x in remarks[:3]))
        items.append(_item(f"queue.{r.id}", "check", "warn" if remarks else "ok",
                           f"Отчёт #{r.id} · {r.report_date.isoformat()} · {who}",
                           detail, {"type": "goto", "to": f"/reports/{r.id}"},
                           situation=(r.submitted_at, remarks)))
    return items


def _brief_manager(db: Session, user: User) -> list[dict]:
    today = _date.today()
    week_start = today - timedelta(days=today.weekday())
    reps = db.scalars(select(ShiftReport).where(ShiftReport.report_date >= week_start)).all()
    sent = sum(1 for x in reps if x.status in ("submitted", "verified"))
    ver = sum(1 for x in reps if x.status == "verified")
    ret = [x for x in reps if x.status == "returned"]
    items = [_item("digest.week", "digest", "info",
                   f"Неделя: отчётов {len(reps)}, отправлено {sent}, проверено {ver}, возвращено {len(ret)}",
                   "Сводка по отчётам с начала недели — развёртка по клику.",
                   {"type": "goto", "to": "/dashboard"},
                   situation=(week_start, sorted((r.id, r.status) for r in reps)))]
    if ret:
        names = sorted({(x.foreman.full_name if x.foreman else f"#{x.foreman_id}") for x in ret})
        items.append(_item("digest.returned", "digest", "warn",
                           f"Возвраты за неделю: {len(ret)}",
                           "Прорабы с возвратами: " + ", ".join(names[:5]) + ".",
                           {"type": "goto", "to": "/reports"},
                           situation=(week_start, sorted(r.id for r in ret))))
    from ..services.rebar import rebar_kpi
    steel = rebar_kpi(db)
    plan, made = steel["planned"], steel["manufactured"]
    if plan > 0:
        items.append(_item("digest.rebar", "digest", "info",
                           f"Арматура: изготовлено {made / plan * 100:.0f}% объёма работ по РД",
                           f"{made:,.0f} кг из {plan:,.0f} кг по активным позициям.".replace(",", " "),
                           {"type": "goto", "to": "/rebar"}, situation=(plan, made)))
    return items


def _brief_admin(db: Session, user: User) -> list[dict]:
    items: list[dict] = []
    day_ago = datetime.utcnow() - timedelta(hours=24)
    failed = db.scalar(select(func.count(ReportDelivery.id)).where(
        ReportDelivery.ran_at >= day_ago, ReportDelivery.status == "error")) or 0
    if failed:
        items.append(_item("sys.deliveries", "system", "warn",
                           f"Недоставленных рассылок за сутки: {failed}",
                           "Проверьте журнал доставок центра отчётов.",
                           {"type": "goto", "to": "/reports-center"}))
    pwd = db.scalar(select(func.count(User.id)).where(User.must_change_password.is_(True))) or 0
    if pwd:
        items.append(_item("sys.passwords", "system", "info",
                           f"Пользователей без смены первичного пароля: {pwd}",
                           "Напомните сменить пароль или отключите учётки.",
                           {"type": "goto", "to": "/users"}))
    stale = db.scalar(select(func.count(ShiftReport.id)).where(
        ShiftReport.status == "draft",
        ShiftReport.report_date < _date.today() - timedelta(days=3))) or 0
    if stale:
        items.append(_item("sys.stale_drafts", "system", "warn",
                           f"Висящих черновиков старше 3 дней: {stale}",
                           "Черновики без отправки искажают своды — уточните у прорабов.",
                           {"type": "goto", "to": "/reports"}))
    return items


BUILDERS = {
    "foreman": _brief_foreman,
    "shop": _brief_shop,
    "engineer": _brief_engineer,
    "manager": _brief_manager,
    "admin": _brief_admin,
}


def _hint_version(item: dict) -> str:
    state = dict(item)
    if item["key"] == "rem.rollcall_deadline":
        # The countdown is presentation; the report and deadline identify the situation.
        state.pop("detail")
    return sha256(json.dumps(state, sort_keys=True, default=str).encode()).hexdigest()


@router.get("/briefing")
def briefing(db: DbDep, user=Depends(current_user)):
    """Персональный брифинг помощника: сценарий роли + подсказки по данным."""
    sc = scenario_for(user)
    candidates = BUILDERS[sc](db, user)
    latest = select(func.max(AssistantEvent.id)).where(
        AssistantEvent.user_id == user.id,
        AssistantEvent.scenario == sc,
        AssistantEvent.kind == "hint_dismissed",
        AssistantEvent.item_key.in_([item["key"] for item in candidates]),
    ).group_by(AssistantEvent.item_key)
    dismissed = dict(db.execute(select(AssistantEvent.item_key, AssistantEvent.target)
                                .where(AssistantEvent.id.in_(latest))).all()) if candidates else {}
    items = []
    for candidate in candidates:
        version = _hint_version(candidate)
        if dismissed.get(candidate["key"]) != version:
            items.append({k: v for k, v in candidate.items() if k != "_situation"}
                         | {"version": version})
        if len(items) >= MAX_ITEMS:
            break
    return {
        "scenario": sc,
        "title": SCENARIO_TITLES[sc],
        "items": items,
        "ask_available": settings.assistant_llm != "off"
        and user.effective_role in llm.ASK_ROLES,
        "generated_at": datetime.utcnow().isoformat() + "Z",
    }


class FeedbackIn(BaseModel):
    item_key: str
    target: str | None = None
    accepted: bool
    version: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


@router.post("/feedback")
def feedback(payload: FeedbackIn, request: Request, db: DbDep, user=Depends(current_user)):
    """Обратная связь по подсказке (принята/отклонена) — метрики и аудит."""
    ev = AssistantEvent(
        user_id=user.id, role=user.role, scenario=scenario_for(user),
        kind="feedback", item_key=payload.item_key[:128],
        target=(payload.target or None)[:64] if payload.target else None,
        accepted=payload.accepted,
    )
    db.add(ev)
    if payload.version is not None:
        # Keep the feedback target intact for older clients and audit consumers.
        db.add(AssistantEvent(user_id=user.id, role=user.role, scenario=ev.scenario,
                              kind="hint_dismissed", item_key=ev.item_key,
                              target=payload.version))
    db.commit()
    db.refresh(ev)
    write_audit(db, action="assistant_feedback", user=user, request=request,
                entity="assistant_event", entity_id=ev.id,
                detail={"item_key": payload.item_key, "accepted": payload.accepted})
    return {"id": ev.id}


# --------------------------------------------------------------------------- #
# этап 1-LLM: «вопросы к данным» (инженер/руководитель), on-prem only
# --------------------------------------------------------------------------- #
class AskIn(BaseModel):
    question: str = Field(min_length=3, max_length=500)


@router.post("/ask")
def ask(payload: AskIn, request: Request, db: DbDep, user=Depends(current_user)):
    """Вопрос к данным: обезличенный контекст из агрегатов + локальная модель.

    Режимы ASSISTANT_LLM: off → 503 llm_off; stub → шаблонный ответ из
    детерминированных фактов; on → локальный Ollama-совместимый API
    (недоступен → 503 llm_unavailable, неудачная попытка тоже пишется
    в историю и аудит). Помощник не считает и не действует за пользователя.
    """
    if user.effective_role not in llm.ASK_ROLES:
        raise HTTPException(status.HTTP_403_FORBIDDEN,
                            "Вопросы к данным доступны ролям engineer и manager")
    mode = settings.assistant_llm
    if mode == "off":
        raise HTTPException(503, "llm_off")
    lines, keys, facts = llm.build_context(db, user)
    ok = True
    if mode == "stub":
        provider, model = "stub", "stub"
        answer = llm.stub_answer(payload.question, facts)
    else:
        provider, model = "ollama", settings.assistant_llm_model
        try:
            answer = llm.ollama_chat(payload.question, lines)
        except llm.LLMUnavailable:
            ok, answer = False, ""
    chat = AssistantChat(
        user_id=user.id, role=user.role, question=payload.question[:2000],
        answer=answer[:4000], context_digest=",".join(keys)[:255],
        model=model, ok=ok)
    db.add(chat)
    db.add(AssistantEvent(
        user_id=user.id, role=user.role, scenario=scenario_for(user),
        kind="ask", item_key="ask", provider=provider, accepted=None))
    db.flush()
    write_audit(db, action="assistant_ask", user=user, request=request,
                entity="assistant_chat", entity_id=chat.id,
                detail={"mode": mode, "ok": ok, "q": payload.question[:200]})
    db.commit()
    if not ok:
        raise HTTPException(503, "llm_unavailable")
    return {"id": chat.id, "answer": answer, "model": model,
            "context_keys": keys,
            "generated_at": datetime.utcnow().isoformat() + "Z"}


@router.get("/chat")
def chat_history(db: DbDep, user=Depends(current_user), limit: int = 10):
    """История вопросов пользователя к данным (свежие первыми)."""
    if user.effective_role not in llm.ASK_ROLES:
        raise HTTPException(status.HTTP_403_FORBIDDEN,
                            "Вопросы к данным доступны ролям engineer и manager")
    rows = db.scalars(select(AssistantChat).where(AssistantChat.user_id == user.id)
                      .order_by(AssistantChat.id.desc())
                      .limit(min(max(limit, 1), 50))).all()
    return {"items": [{
        "id": r.id, "question": r.question, "answer": r.answer,
        "model": r.model, "ok": r.ok,
        "created_at": (r.created_at.isoformat() + "Z") if r.created_at else None,
    } for r in rows]}


# --------------------------------------------------------------------------- #
# этап 2: черновики текстов (правила + полировка локальной моделью)
# --------------------------------------------------------------------------- #
DRAFT_ROLES = {
    "return_reason": ("engineer", "manager", "admin"),
    "reply_return": ("foreman", "admin"),
}


class DraftIn(BaseModel):
    kind: str
    report_id: int | None = None


@router.post("/draft")
def draft(payload: DraftIn, request: Request, db: DbDep, user=Depends(current_user)):
    """Черновик текста: причина возврата или ответ на возврат.

    Факты берёт детерминированный слой; при ASSISTANT_LLM=on локальная модель
    лишь переформулирует текст (числа и смысл не меняются). Черновик всегда
    правит и принимает человек в SPA.
    """
    roles = DRAFT_ROLES.get(payload.kind)
    if roles is None:
        raise HTTPException(422, "Неизвестный вид черновика")
    if user.effective_role not in roles:
        raise HTTPException(status.HTTP_403_FORBIDDEN,
                            f"Черновик «{payload.kind}» недоступен вашей роли")
    if not payload.report_id:
        raise HTTPException(422, "Нужен report_id")
    r = db.get(ShiftReport, payload.report_id)
    if not r:
        raise HTTPException(404, "Отчёт не найден")
    ensure_report_access(db, user, r, write=False)
    if payload.kind == "return_reason":
        if r.status != "submitted":
            raise HTTPException(status.HTTP_409_CONFLICT,
                                "Черновик возврата доступен только для "
                                "отправленного отчёта")
        text, facts = drafts.draft_return_reason(db, r)
    else:
        if r.status != "returned":
            raise HTTPException(status.HTTP_409_CONFLICT,
                                "Черновик ответа доступен только для "
                                "возвращённого отчёта")
        ensure_report_access(db, user, r, write=True)
        text, facts = drafts.draft_reply_return(db, r)
    provider = "rules"
    if settings.assistant_llm == "on":
        try:
            text = llm.polish(text, payload.kind)
            provider = "ollama"
        except llm.LLMUnavailable:
            pass  # правила — всегда есть: деградация без модели
    ev = AssistantEvent(user_id=user.id, role=user.role,
                        scenario=scenario_for(user), kind="draft",
                        item_key=f"draft.{payload.kind}",
                        provider=provider, accepted=None)
    db.add(ev)
    db.flush()
    write_audit(db, action="assistant_draft", user=user, request=request,
                entity="assistant_event", entity_id=ev.id,
                detail={"kind": payload.kind, "report_id": payload.report_id,
                        "draft": text[:200]})
    db.commit()
    return {"draft": text, "facts": facts, "provider": provider}


# --------------------------------------------------------------------------- #
# этап 3: проактивные напоминания (журнал, ack, opt-out, админ-прогон)
# --------------------------------------------------------------------------- #
@router.get("/reminders")
def reminders_list(db: DbDep, user=Depends(current_user), limit: int = 20):
    """История напоминаний помощника пользователя (свежие первыми)."""
    rows = db.scalars(select(AssistantReminder).where(
        AssistantReminder.user_id == user.id)
        .order_by(AssistantReminder.id.desc())
        .limit(min(max(limit, 1), 100))).all()
    return {"items": [{
        "id": r.id, "kind": r.kind, "channel": r.channel, "status": r.status,
        "title": r.title, "ack": r.ack_at is not None,
        "sent_at": r.sent_at.isoformat() + "Z" if r.sent_at else None,
    } for r in rows]}


@router.post("/reminders/{rid}/ack")
def reminders_ack(rid: int, db: DbDep, user=Depends(current_user)):
    """Пометить напоминание просмотренным (метрика принятия)."""
    r = db.get(AssistantReminder, rid)
    if r is None or r.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Напоминание не найдено")
    if r.ack_at is None:
        r.ack_at = datetime.utcnow()
        db.commit()
    return {"id": rid, "ack": True}


class PrefsIn(BaseModel):
    """Вход opt-out: симметрично GET принимаем assistant_reminders,
    исторический вариант enabled поддерживается без разрыва."""
    assistant_reminders: bool | None = None
    enabled: bool | None = None


@router.get("/prefs")
def prefs_get(db: DbDep, user=Depends(current_user)):
    """Настройка проактивных напоминаний пользователя."""
    return {"assistant_reminders": bool(user.assistant_reminders)}


@router.post("/prefs")
def prefs_set(payload: PrefsIn, request: Request, db: DbDep, user=Depends(current_user)):
    """Включить/выключить проактивные напоминания (opt-out по концепту)."""
    new_val = payload.assistant_reminders
    if new_val is None:
        new_val = payload.enabled
    if new_val is None:
        raise HTTPException(status_code=422, detail={
            "msg": "укажите assistant_reminders (или enabled): bool"})
    user.assistant_reminders = new_val
    db.commit()
    write_audit(db, action="assistant_prefs", user=user, request=request,
                entity="user", entity_id=user.id,
                detail={"assistant_reminders": new_val})
    return {"assistant_reminders": new_val}


@router.post("/reminders/run")
def reminders_run(request: Request, db: DbDep, user=Depends(current_user)):
    """Ручной прогон движка напоминаний (админ): то же, что тик планировщика."""
    from ..security import ensure_roles
    ensure_roles(user, ("admin",))
    res = reminders_mod.dispatch(db, datetime.now())
    write_audit(db, action="assistant_reminders_run", user=user, request=request,
                entity="assistant_reminders", entity_id=None, detail=res)
    return res


@router.get("/reminders/stats")
def reminders_stats(db: DbDep, user=Depends(current_user), days: int = 7):
    """Метрики проактивности (админ): отправки по видам/каналам, просрочка."""
    from ..security import ensure_roles
    ensure_roles(user, ("admin",))
    return reminders_mod.stats(db, days=min(max(days, 1), 90))
