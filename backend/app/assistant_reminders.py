"""Виртуальный помощник, этап 3 концепта docs/AI_ASSISTANT.md: проактивность.

Триггерный движок напоминаний (детерминированный): поводы по данным роли —
дедлайн переклички и просрочка, незакрытый вчера черновик, возврат офиса,
несоответствия цеха, залежавшаяся очередь проверки, утренний дайджест
руководителя, сбои рассылок у админа. Каналы: web (центр уведомлений) и
telegram (личный чат через бота, если связан и настроен). Дедупликация —
не более одного напоминания на (повод, канал), суточный лимит на
пользователя; opt-out — users.assistant_reminders (тумблер в профиле).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .config import settings
from .models import (
    AssistantReminder, ReportDelivery, ShiftReport, ShopRecord, TelegramLink,
    User,
)
from .notifications import notify
from .routers.reports import _rollcall_deadline_utc


@dataclass
class Occasion:
    user_id: int
    kind: str
    key: str
    title: str
    body: str
    link: str | None = None


# --------------------------------------------------------------------------- #
# сбор поводов
# --------------------------------------------------------------------------- #
def collect(db: Session, now: datetime) -> list[Occasion]:
    out: list[Occasion] = []
    today = now.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(settings.rollcall_timezone)).date()
    yesterday = today - timedelta(days=1)

    for r in db.scalars(select(ShiftReport).where(
            ShiftReport.status.in_(("draft", "returned")))).all():
        u = r.foreman
        if u is None or not u.is_active:
            continue
        if r.status == "returned":
            out.append(Occasion(
                u.id, "returned", f"ret:{r.id}",
                f"Отчёт #{r.id} возвращён офисом",
                f"Причина: {r.return_reason or 'не указана'}. Исправьте и "
                "отправьте повторно — отчёт вне сводок, пока в возврате.",
                f"/reports/{r.id}"))
            continue
        dl = _rollcall_deadline_utc(r)
        local_deadline = settings.rollcall_night_deadline if r.shift == "night" else settings.rollcall_day_deadline
        if r.report_date == today and not r.rollcall_at:
            if now > dl:
                out.append(Occasion(
                    u.id, "rollcall_late", f"rcl:{r.id}",
                    "Дедлайн переклички прошёл",
                    f"Перекличка за {r.report_date:%d.%m} не выполнена: "
                    f"срок {local_deadline} прошёл. Отметьте явку — табель и "
                    "работы без неё не сходятся.",
                    "/daily-report"))
            elif now >= dl - timedelta(hours=2):
                out.append(Occasion(
                    u.id, "rollcall_deadline", f"rcd:{r.id}",
                    "До дедлайна переклички меньше 2 часов",
                    f"Срок переклички {local_deadline} — отметьте явку "
                    "бригады, чтобы отчёт не ушёл с опозданием.",
                    "/daily-report"))
        if r.report_date == yesterday:
            out.append(Occasion(
                u.id, "yesterday_draft", f"yd:{r.id}",
                f"Вчерашний отчёт ({r.report_date:%d.%m}) не закрыт",
                "Черновик за вчера не отправлен: сводки теряют день, офис "
                "увидит просрочку. Закройте перекличку, работы и табель.",
                f"/daily-report?day={r.report_date.isoformat()}"))

    # цеховой сценарий: несоответствия журнала и позиций РД
    from .services.shop_role import shop_foreman_filter
    since = today - timedelta(days=30)
    unlinked = db.scalar(select(func.count(ShopRecord.id)).where(
        ShopRecord.linked.is_(False), ShopRecord.record_date >= since)) or 0
    if unlinked:
        for u in db.scalars(select(User).where(
                User.effective_role == "foreman", User.is_active.is_(True),
                shop_foreman_filter())).all():
            out.append(Occasion(
                u.id, "shop_mismatch", f"shop:{today.isoformat()}",
                f"Цех: записей без привязки к РД — {unlinked}",
                "Журнал изготовления расходится с базой РД: укажите причину "
                "несоответствия или привяжите записи к позициям.",
                "/shop/my-day"))

    # инженер: залежавшаяся очередь проверки
    stale = db.scalars(select(ShiftReport).where(
        ShiftReport.status == "submitted",
        ShiftReport.submitted_at < now - timedelta(days=1))).all()
    if stale:
        for u in db.scalars(select(User).where(
                User.effective_role == "engineer", User.is_active.is_(True))).all():
            out.append(Occasion(
                u.id, "queue_stale", f"queue:{today.isoformat()}",
                f"В очереди проверки отчёты старше суток: {len(stale)}",
                "Старейшие ждут больше дня — приоритизируйте проверку: "
                "брифинг помощника ранжирует очередь по замечаниям.",
                "/reports"))

    # руководитель: утренний дайджест (будни, 08:00–11:00)
    if now.weekday() < 5 and 8 <= now.hour < 11:
        week_sent = db.scalar(select(func.count(ShiftReport.id)).where(
            ShiftReport.report_date >= today - timedelta(days=today.weekday()),
            ShiftReport.status.in_(("submitted", "verified")))) or 0
        week_ret = db.scalar(select(func.count(ShiftReport.id)).where(
            ShiftReport.report_date >= today - timedelta(days=today.weekday()),
            ShiftReport.status == "returned")) or 0
        for u in db.scalars(select(User).where(
                User.effective_role == "manager", User.is_active.is_(True))).all():
            out.append(Occasion(
                u.id, "week_digest", f"dig:{today.isoformat()}",
                "Утренний дайджест недели",
                f"За неделю: отправлено/проверено {week_sent}, возвратов "
                f"{week_ret}. Дашборд и брифинг помощника — без ручных отчётов.",
                "/dashboard"))

    # админ: сбои доставок за сутки
    day_ago = now - timedelta(hours=24)
    failed = db.scalar(select(func.count(ReportDelivery.id)).where(
        ReportDelivery.ran_at >= day_ago, ReportDelivery.status == "error")) or 0
    if failed:
        for u in db.scalars(select(User).where(
                User.effective_role == "admin", User.is_active.is_(True))).all():
            out.append(Occasion(
                u.id, "delivery_failure", f"del:{today.isoformat()}",
                f"Недоставленных рассылок за сутки: {failed}",
                "Проверьте журнал доставок центра отчётов и повторите "
                "неудачные рассылки.",
                "/reports-center"))
    return out


# --------------------------------------------------------------------------- #
# каналы
# --------------------------------------------------------------------------- #
def _tg_send(db: Session, oc: Occasion) -> str:
    """Личный чат пользователя через бота; без токена/связки — skipped."""
    if not settings.telegram_bot_token:
        return "skipped"
    chat = db.scalar(select(TelegramLink.telegram_id).where(
        TelegramLink.user_id == oc.user_id))
    if not chat:
        return "skipped"
    try:
        import httpx
        r = httpx.post(
            f"https://api.telegram.org/bot{settings.telegram_bot_token}/sendMessage",
            json={"chat_id": chat, "text": f"🔔 ВелесстройМонтаж: {oc.title}\n{oc.body}"},
            timeout=10)
        return "ok" if r.status_code == 200 else "error"
    except Exception:  # noqa: BLE001 - канал не должен ломать движок
        return "error"


def dispatch(db: Session, now: datetime,
             channels: tuple[str, ...] = ("web", "telegram")) -> dict:
    """Прогон поводов по каналам с дедупликацией и суточным лимитом."""
    if not settings.assistant_reminders_on:
        return {"sent": 0, "duplicates": 0, "capped": 0, "optout": 0,
                "by_kind": {}, "reason": "globally disabled"}
    sent = dup = capped = optout = 0
    by_kind: dict[str, int] = {}
    day_start = datetime.combine(now.date(), datetime.min.time())
    for oc in collect(db, now):
        user = db.get(User, oc.user_id)
        if user is None or not user.is_active or not user.assistant_reminders:
            optout += 1
            continue
        for ch in channels:
            exists = db.scalar(select(AssistantReminder.id).where(
                AssistantReminder.user_id == oc.user_id,
                AssistantReminder.kind == oc.kind,
                AssistantReminder.occasion_key == oc.key,
                AssistantReminder.channel == ch))
            if exists:
                dup += 1
                continue
            day_count = db.scalar(select(func.count(AssistantReminder.id)).where(
                AssistantReminder.user_id == oc.user_id,
                AssistantReminder.sent_at >= day_start)) or 0
            if day_count >= settings.assistant_reminder_daily_cap:
                capped += 1
                continue
            if ch == "web":
                notify(db, [oc.user_id], kind="assistant_reminder",
                       title=oc.title, body=oc.body, link=oc.link)
                status = "ok"
            else:
                status = _tg_send(db, oc)
            db.add(AssistantReminder(
                user_id=oc.user_id, kind=oc.kind, occasion_key=oc.key,
                channel=ch, status=status, title=oc.title[:255]))
            db.flush()
            if status == "ok":
                sent += 1
                by_kind[oc.kind] = by_kind.get(oc.kind, 0) + 1
    db.commit()
    return {"sent": sent, "duplicates": dup, "capped": capped,
            "optout": optout, "by_kind": by_kind}


def stats(db: Session, days: int = 7) -> dict:
    """Метрики этапа 3: отправки по видам/каналам и текущая просрочка."""
    since = datetime.now() - timedelta(days=days)
    rows = db.execute(
        select(AssistantReminder.kind, AssistantReminder.channel,
               AssistantReminder.status, func.count(AssistantReminder.id))
        .where(AssistantReminder.sent_at >= since)
        .group_by(AssistantReminder.kind, AssistantReminder.channel,
                  AssistantReminder.status)).all()
    acked = db.scalar(select(func.count(AssistantReminder.id)).where(
        AssistantReminder.sent_at >= since,
        AssistantReminder.ack_at.is_not(None))) or 0
    overdue = db.scalar(select(func.count(ShiftReport.id)).where(
        ShiftReport.status == "draft")) or 0
    return {
        "days": days,
        "sent_total": sum(n for _k, _ch, st, n in rows if st == "ok"),
        "by": [{"kind": k, "channel": ch, "status": st, "n": n}
               for k, ch, st, n in rows],
        "acked": acked,
        "drafts_open_now": overdue,
    }
