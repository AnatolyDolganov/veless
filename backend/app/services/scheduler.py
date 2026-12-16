"""Фоновый планировщик рассылки отчётов центра отчётов (APScheduler).

Каждую минуту проверяются активные расписания; при наступлении срока отчёт
формируется, сохраняется как вложение-файл и отправляется адресатам:
  * при настроенном SMTP — письмом;
  * иначе — уведомлением в системе (центр уведомлений) + запись в журнале
    доставок (ReportDelivery). Это позволяет работать без почтового сервера.
"""
from __future__ import annotations

import io
import logging
import smtplib
from datetime import datetime, timedelta
from email.message import EmailMessage

from apscheduler.schedulers.background import BackgroundScheduler
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import settings
from ..database import SessionLocal
from ..models import Notification, ReportDelivery, ReportSchedule, User
from . import report_center as rc

_scheduler: BackgroundScheduler | None = None
_last_delivery_alert_id: int | None = None


def _telegram_alert(text: str) -> None:
    """Неблокирующая отправка алерта в Telegram (если настроен бот)."""
    if not (settings.telegram_bot_token and settings.telegram_chat_id):
        return
    try:
        import httpx
        httpx.post(
            f"https://api.telegram.org/bot{settings.telegram_bot_token}/sendMessage",
            json={"chat_id": settings.telegram_chat_id,
                  "text": f"⚠️ ВелесстройМонтаж: {text}"},
            timeout=10)
    except Exception:  # noqa: BLE001 - алертинг не должен ломать планировщик
        pass


def check_delivery_failures(db: Session) -> int:
    """Алерт админу/менеджеру о НОВЫХ ошибках доставки рассылок (журнал доставок).

    Первый вызов фиксирует базовый уровень (старые ошибки не алертятся).
    Возвращает число новых ошибочных доставок, о которых сообщили.
    """
    global _last_delivery_alert_id
    rows = list(db.scalars(select(ReportDelivery)
                           .where(ReportDelivery.status == "error")
                           .order_by(ReportDelivery.id)).all())
    max_id = rows[-1].id if rows else 0
    if _last_delivery_alert_id is None:
        _last_delivery_alert_id = max_id
        return 0
    new = [r for r in rows if r.id > _last_delivery_alert_id]
    _last_delivery_alert_id = max_id
    if not new:
        return 0
    from ..notifications import notify_roles
    notify_roles(
        db, ("admin", "manager"), kind="delivery_failed",
        title=f"Сбой рассылок: {len(new)} недоставлено",
        body="; ".join(
            f"{r.report_code or 'отчёт'} @ {r.ran_at:%d.%m %H:%M}: "
            f"{(r.message or 'ошибка')[:80]}" for r in new[:5]),
        link="/reports-center")
    _telegram_alert(f"Сбой рассылок: {len(new)} недоставлено — см. журнал доставок")
    return len(new)


def _alert_tick() -> None:
    try:
        db = SessionLocal()
        try:
            check_delivery_failures(db)
        finally:
            db.close()
    except Exception:  # noqa: BLE001 - планировщик не должен падать
        pass


# --------------------------------------------------------------------------- #
# Этап B: push-напоминания о просроченных ежедневных отчётах (после дедлайнов
# 08:30 / 20:00). Прорабу — личное уведомление, офису — сводка. Каждый отчёт
# пушится один раз за жизненный цикл процесса (множество _overdue_notified).
# --------------------------------------------------------------------------- #
_overdue_notified: set[int] = set()


def _deadline_for(shift: str) -> tuple[int, int]:
    """(час, минута) дедлайна для смены: night-смена отчитывается к утру."""
    raw = settings.day_shift_deadline if shift == "night" else settings.night_shift_deadline
    try:
        hh, mm = (int(x) for x in str(raw).split(":")[:2])
        return hh % 24, mm % 60
    except (ValueError, TypeError):
        return (8, 30) if shift == "night" else (20, 0)


def push_overdue_reports(db: Session) -> dict:
    """Черновик отчёта старше дедлайна → напоминание прорабу + сводка офису."""
    from ..models import ShiftReport
    from ..notifications import notify, notify_roles

    now = datetime.now()
    due = []
    for r in db.scalars(select(ShiftReport).where(
            ShiftReport.status == "draft")).all():
        hh, mm = _deadline_for(r.shift)
        dl = datetime.combine(r.report_date, datetime.min.time()).replace(
            hour=hh, minute=mm)
        if now > dl and r.id not in _overdue_notified:
            due.append((r, dl))
    for r, dl in due:
        _overdue_notified.add(r.id)
        shift_title = "ночную" if r.shift == "night" else "дневную"
        notify(db, [r.foreman_id], kind="report_overdue",
               title=f"Отчёт за {shift_title} смену {r.report_date:%d.%m} не отправлен",
               body=f"Дедлайн {dl:%d.%m %H:%M} прошёл. Отправьте отчёт — "
                    f"иначе смена попадёт в сводку просрочек.",
               link=f"/daily-report?day={r.report_date.isoformat()}")
    if due:
        notify_roles(db, ("manager", "engineer"), kind="report_overdue",
                     title=f"Просроченные отчёты: {len(due)}",
                     body="; ".join(
                         f"{r.report_date:%d.%m} ({r.shift})" for r, _ in due[:8]),
                     link="/dashboard")
    return {"pushed": len(due), "total_notified": len(_overdue_notified)}


def _overdue_tick() -> None:
    try:
        db = SessionLocal()
        try:
            res = push_overdue_reports(db)
            if res.get("pushed"):
                print(f"[scheduler] overdue push: {res['pushed']} напоминаний")
        finally:
            db.close()
    except Exception:  # noqa: BLE001 - планировщик не должен падать
        pass


def _assistant_tick() -> None:
    """Этап 3: прогон проактивных напоминаний помощника (web + telegram)."""
    try:
        from ..assistant_reminders import dispatch
        db = SessionLocal()
        try:
            res = dispatch(db, datetime.now())
            if res.get("sent"):
                print(f"[scheduler] assistant reminders: {res['sent']} отправлено")
        finally:
            db.close()
    except Exception:  # noqa: BLE001 - планировщик не должен падать
        pass


def _recipients(db: Session, sched: ReportSchedule) -> list[dict]:
    out: list[dict] = []
    for e in (sched.recipients or []):
        out.append({"email": e, "name": e})
    if sched.roles:
        users = db.scalars(select(User).where(User.role.in_(sched.roles),
                                              User.is_active.is_(True))).all()
        for u in users:
            if u.email and not any(x["email"] == u.email for x in out):
                out.append({"email": u.email, "name": u.full_name})
    return out


def run_schedule_once(db: Session, sched: ReportSchedule, *, trigger: str = "scheduler",
                      user=None) -> dict:
    config = rc.report_config(sched.report_code, sched.config)
    # The constructor saves filters in a nested object; older schedules use flat keys.
    nested_filters = config.get("filters")
    filters = {**config, **nested_filters} if isinstance(nested_filters, dict) else dict(config)
    filters.setdefault("date_to", datetime.now().date().isoformat())
    filters.setdefault("date_from",
                       (datetime.now().date() - timedelta(days=6)).isoformat())
    try:
        rows = rc.run_report(db, sched.report_code, filters,
                             (config.get("groupings") or None),
                             (config.get("columns") or None))
        columns = (filters.get("columns") or (list(rows[0].keys()) if rows else []))
        title = rc.REPORTS[sched.report_code]["title"]
        files = {}
        for fmt in (sched.formats or ["xlsx"]):
            if fmt == "csv":
                files[f"{title}.csv"] = rc.to_csv(rows, columns)
            elif fmt == "pdf":
                files[f"{title}.pdf"] = rc.to_pdf(title, rows, columns)
            else:
                files[f"{title}.xlsx"] = rc.to_xlsx(title, rows, columns)
        recipients = _recipients(db, sched)
        message = _deliver(db, sched, title, files, recipients, rows_count=len(rows))
        delivery = ReportDelivery(
            schedule_id=sched.id, report_code=sched.report_code, status="ok",
            recipients=[r["email"] for r in recipients], formats=sched.formats or ["xlsx"],
            message=message,
        )
        db.add(delivery)
        sched.last_run_at = datetime.now()
        _set_next(sched)
        db.commit()
        return {"ok": True, "trigger": trigger, "rows": len(rows),
                "recipients": [r["email"] for r in recipients],
                "formats": sched.formats or ["xlsx"], "message": message,
                "next_run_at": sched.next_run_at.isoformat() if sched.next_run_at else None}
    except Exception as e:  # noqa: BLE001
        db.rollback()
        delivery = ReportDelivery(schedule_id=sched.id, report_code=sched.report_code,
                                  status="error", formats=sched.formats or ["xlsx"],
                                  message=f"{type(e).__name__}: {e}")
        db.add(delivery)
        sched.last_run_at = datetime.now()
        _set_next(sched)
        db.commit()
        return {"ok": False, "trigger": trigger, "error": f"{type(e).__name__}: {e}"}


def _deliver(db: Session, sched: ReportSchedule, title: str, files: dict[str, bytes],
             recipients: list[dict], rows_count: int) -> str:
    """SMTP (если настроен) + уведомления в системе."""
    sent_by_smtp = 0
    if settings.smtp_host and recipients:
        try:
            msg = EmailMessage()
            msg["Subject"] = f"[ВелесстройМонтаж] {title} — рассылка по расписанию"
            msg["From"] = settings.report_mail_from
            msg["To"] = ", ".join(r["email"] for r in recipients)
            msg.set_content(
                f"Отчёт «{title}» сформирован {datetime.now():%d.%m.%Y %H:%M}.\n"
                f"Строк: {rows_count}.\n"
                f"Расписание: {sched.name} ({sched.frequency}, {sched.time}).\n"
                "Файлы во вложении."
            )
            for name, blob in files.items():
                maintype, subtype = ("application", "pdf") if name.endswith(".pdf") else (
                    "text", "csv") if name.endswith(".csv") else (
                    "application",
                    "vnd.openxmlformats-officedocument.spreadsheetml.sheet")
                msg.add_attachment(blob, maintype=maintype, subtype=subtype, filename=name)
            with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=20) as s:
                if settings.smtp_user:
                    s.starttls()
                    s.login(settings.smtp_user, settings.smtp_password)
                s.send_message(msg)
            sent_by_smtp = len(recipients)
        except Exception:
            sent_by_smtp = 0

    user_ids = [u.id for u in db.scalars(select(User).where(
        (User.role.in_(sched.roles) if sched.roles else User.effective_role.in_(("manager", "engineer", "admin"))),
        User.is_active.is_(True))).all()]
    for uid in user_ids:
        db.add(Notification(
            user_id=uid, kind="report_delivery",
            title=f"Рассылка: {title}",
            body=f"Расписание «{sched.name}»: строк — {rows_count}, "
                 f"форматы — {', '.join(sched.formats or ['xlsx'])}. "
                 + (f"Отправлено письмом: {sent_by_smtp}." if sent_by_smtp
                    else "SMTP не настроен — файл доступен в центре отчётов."),
            link="/reports-center",
        ))
    db.flush()
    if sent_by_smtp:
        return f"отправлено письмом {sent_by_smtp} адресатам; уведомлений: {len(user_ids)}"
    return f"SMTP не настроен — созданы уведомления ({len(user_ids)}); строк в отчёте: {rows_count}"


def _set_next(sched: ReportSchedule) -> None:
    from ..routers.report_center_router import _set_next_run

    _set_next_run(sched)


def dispatch_schedule(schedule_id: int, trigger: str = "scheduler") -> dict:
    """Рассылка через Celery-задачу; при недоступном брокере и не-eager режиме —
    прежний синхронный вызов (поведение не деградирует)."""
    from ..tasks.mailing import run_schedule_task

    try:
        res = run_schedule_task.delay(schedule_id, trigger)
        if settings.celery_task_always_eager:
            return res.get()
        return {"ok": True, "trigger": trigger, "queued": True, "task_id": res.id}
    except Exception:  # noqa: BLE001 — брокер недоступен: выполняем синхронно
        with SessionLocal() as db:
            sched = db.get(ReportSchedule, schedule_id)
            if sched is None:
                return {"ok": False, "trigger": trigger, "error": "расписание не найдено"}
            return run_schedule_once(db, sched, trigger=trigger)


def _tick() -> None:
    now = datetime.now()
    with SessionLocal() as db:
        due = [s.id for s in db.scalars(select(ReportSchedule).where(
            ReportSchedule.is_active.is_(True))).all()
            if s.next_run_at and s.next_run_at <= now]
    for sid in due:
        dispatch_schedule(sid, trigger="scheduler")


def _catalog_translation_tick() -> None:
    from ..catalog_translations import LOCALES
    from ..translation_drafts import generate

    with SessionLocal() as db:
        for language in LOCALES:
            _, success = generate(db, language, model=settings.catalog_translation_drafts == "ollama")
            db.commit()
            if not success:
                logging.getLogger(__name__).warning("Catalog draft translation model unavailable")
                return


def start_scheduler() -> BackgroundScheduler | None:
    """Запуск фонового планировщика (один раз при старте приложения)."""
    global _scheduler
    if _scheduler is not None:
        return _scheduler
    try:
        _scheduler = BackgroundScheduler(daemon=True, timezone="UTC")
        _scheduler.add_job(_tick, "interval", minutes=1, id="report_center_tick",
                           max_instances=1, coalesce=True)
        _scheduler.add_job(_alert_tick, "interval", minutes=30, id="delivery_alerts",
                           max_instances=1, coalesce=True)
        # этап B: push просроченных отчётов — через 5 минут после дедлайнов смен
        for job_id, shift in (("overdue_push_morning", "night"),
                              ("overdue_push_evening", "day")):
            hh, mm = _deadline_for(shift)
            mm += 5
            if mm >= 60:
                hh, mm = (hh + 1) % 24, mm - 60
            _scheduler.add_job(_overdue_tick, "cron", hour=hh, minute=mm, id=job_id,
                               max_instances=1, coalesce=True)
        _scheduler.add_job(_assistant_tick, "interval", minutes=30,
                           id="assistant_reminders", max_instances=1,
                           coalesce=True)
        if settings.catalog_translation_drafts != "off":
            _scheduler.add_job(_catalog_translation_tick, "interval", hours=1,
                               id="catalog_translation_drafts", max_instances=1, coalesce=True)
        _scheduler.start()
        return _scheduler
    except Exception:
        _scheduler = None
        return None


def stop_scheduler() -> None:
    global _scheduler
    if _scheduler is not None:
        try:
            _scheduler.shutdown(wait=False)
        finally:
            _scheduler = None


def run_forever() -> None:
    """Отдельный процесс планировщика: python -m app.services.scheduler.

    Используется systemd-юнитом deploy/veles-scheduler.service, когда API
    работает в несколько воркеров (в .env выставить RUN_SCHEDULER=0, чтобы
    планировщик не дублировался в API-процессе).
    """
    import time

    sched = start_scheduler()
    if sched is None:
        raise SystemExit("Планировщик не удалось запустить")
    print("Планировщик рассылок запущен (отдельный процесс). Ctrl-C для остановки.")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        stop_scheduler()


if __name__ == "__main__":
    run_forever()
