"""Центр отчётов (модуль 3.13): 15 обязательных отчётов + конструктор.

Конструктор поддерживает:
  * группировки (groupings) — агрегация строк по выбранным колонкам
    (числовые колонки суммируются, остальные берут первое значение);
  * фильтры (период, прораб, проект, секция, альбом, вид работ, статус, поиск);
  * выбор колонок (columns);
  * экспорт XLSX / CSV / PDF (кириллица);
  * шаблоны (личные/общие) и рассылку по расписанию (services/scheduler.py).
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any, Callable

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import (
    Contract,
    DrawingAlbum,
    FactMachinery,
    FactRebarItem,
    Organization,
    Photo,
    Project,
    Section,
    ShiftMachineryItem,
    ShiftReport,
    ShiftRollcall,
    ShiftWorkItem,
    ShopRecord,
    User,
    Worker,
    WorkFact,
    WorkType,
    Zone,
)
from .album_accounting import rd_work_rows
from .excel_history import dated_work
from .material_accounting import material_usage
from . import pdf as pdf_svc
from .xlsx import fmt_date
from .work_location import place_path, scoped, scoped_shop, section_for

SHIFT_TITLE = {"day": "ДЕНЬ", "night": "НОЧЬ"}
RD_WORK_WEIGHT = "Объём работ по РД (кг)"
LEGACY_RD_WEIGHT = "План, кг"
REPORT_STATUS = {
    "draft": "черновик",
    "submitted": "отправлен",
    "verified": "проверен",
    "returned": "возвращён",
}
FACT_STATUS = {
    "in_progress": "в работе",
    "done": "выполнено",
    "accepted": "принята",
    "rejected": "отклонена",
}

DAY_SHIFT_DEADLINE = (8, 30)    # отчёт за ночную смену — до 08:30
NIGHT_SHIFT_DEADLINE = (20, 0)  # отчёт за дневную смену — до 20:00


# --------------------------------------------------------------------------- #
# фильтры
# --------------------------------------------------------------------------- #
def _parse_date(v: Any) -> date | None:
    if v in (None, ""):
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%Y-%m-%dT%H:%M:%S", "%Y/%m/%d"):
        try:
            return datetime.strptime(str(v)[:len(fmt) + 4], fmt).date()
        except ValueError:
            continue
    return None


def period(filters: dict) -> tuple[date, date]:
    d_from = _parse_date(filters.get("date_from")) or date.today() - timedelta(days=30)
    d_to = _parse_date(filters.get("date_to")) or date.today()
    return d_from, d_to


def _n(v, digits=1):
    try:
        return round(float(v or 0), digits)
    except (TypeError, ValueError):
        return 0


# --------------------------------------------------------------------------- #
# источники данных 15 обязательных отчётов
# --------------------------------------------------------------------------- #
def _branch(f):
    return {key: f.get(key) for key in ("section_id", "album_id", "zone_id")}


def r_report_registry(db: Session, f: dict) -> list[dict]:
    """1. Реестр отчётов прорабов."""
    d1, d2 = period(f)
    q = (
        select(ShiftReport)
        .where(ShiftReport.report_date.between(d1, d2))
        .order_by(ShiftReport.report_date.desc(), ShiftReport.id.desc())
    )
    q = scoped(q, db, ShiftReport, **_branch(f))
    if f.get("foreman_id"):
        q = q.where(ShiftReport.foreman_id == int(f["foreman_id"]))
    if f.get("status"):
        q = q.where(ShiftReport.status == f["status"])
    out = []
    for r in db.scalars(q).all():
        works = len(r.work_items or [])
        hours = sum(x.effective_hours for x in (r.rollcall or []) if x.present)
        out.append({
            "Дата": fmt_date(r.report_date),
            "Смена": SHIFT_TITLE.get(r.shift, r.shift),
            "Прораб": r.foreman.full_name if r.foreman else "",
            "Шифр": (r.foreman.code if r.foreman else "") or "",
            "Проект": r.project.name if r.project else "",
            "Место работ": place_path(r.section, r.album, r.zone),
            "Работ": works,
            "Человек в бригаде": sum(1 for x in (r.rollcall or []) if x.present),
            "Часов": _n(hours),
            "Статус": REPORT_STATUS.get(r.status, r.status),
            "Перекличка": r.rollcall_at.strftime("%d.%m.%Y %H:%M") if r.rollcall_at else "не подана",
            "Отправлен": r.submitted_at.strftime("%d.%m.%Y %H:%M") if r.submitted_at else "—",
            "Проверил": r.verified_by.full_name if r.verified_by else "",
            "Возвратов": r.return_count,
            "ID": r.id,
        })
    return out


def r_work_journal(db: Session, f: dict) -> list[dict]:
    """2. Журнал работ (факты)."""
    d1, d2 = period(f)
    q = (
        select(WorkFact)
        .where(WorkFact.fact_date.between(d1, d2))
        .order_by(WorkFact.fact_date.desc(), WorkFact.id.desc())
    )
    if f.get("foreman_id"):
        q = q.where(WorkFact.foreman_id == int(f["foreman_id"]))
    if f.get("work_type_id"):
        q = q.where(WorkFact.work_type_id == int(f["work_type_id"]))
    q = scoped(q, db, WorkFact, **_branch(f))
    out = []
    for x in db.scalars(q).all():
        out.append({
            "Дата": fmt_date(x.fact_date),
            "Смена": SHIFT_TITLE.get(x.shift, x.shift),
            "Прораб": x.foreman.full_name if x.foreman else "",
            "Вид работ": x.work_type.name if x.work_type else "",
            "Секция": x.section.name if x.section else "",
            "Альбом РД": x.album.code if x.album else "",
            "Зона": x.zone.name if x.zone else "",
            "Место работ": place_path(x.section, x.album, x.zone),
            "Объём": _n(x.volume, 2),
            "Ед.": (x.work_type.unit.name if x.work_type and x.work_type.unit else ""),
            "Статус": FACT_STATUS.get(x.status, x.status),
            "Скрытые работы": "да" if x.is_hidden else "нет",
            "Источник": "авто (цех)" if x.is_auto else ("офлайн" if x.source == "offline" else "вручную"),
            "ID": x.id,
        })
    if not f.get("foreman_id") and not f.get("status"):
        for row in dated_work(db, d1, d2, **_branch(f)):
            if f.get("work_type_id") and row["work_type_id"] != int(f["work_type_id"]):
                continue
            out.append({"Дата": fmt_date(date.fromisoformat(row["fact_date"])), "Смена": row["shift"],
                        "Прораб": row["foreman"], "Вид работ": row["work_type"], "Секция": row["section"],
                        "Альбом РД": row["album"], "Зона": "", "Место работ": row["work_place_path"],
                        "Объём": _n(row["volume"], 3), "Ед.": row["unit"],
                        "Статус": "история", "Скрытые работы": "", "Источник": "Excel", "ID": row["id"]})
    return out


RD_COLUMNS = ["Альбом РД", "Секция", "Конструкция", "Вид работ", "Ед.",
              "Объём работ по РД", "Выполнено всего", "Остаток по РД"]


def r_rd_work(db: Session, f: dict) -> list[dict]:
    return [{
        "Альбом РД": r["album"], "Секция": r["section"], "Конструкция": r["construction"],
        "Вид работ": r["work_type"], "Ед.": r["unit"],
        "Объём работ по РД": r["rd_volume"], "Выполнено всего": r["actual"],
        "Остаток по РД": r["remaining"],
    } for r in rd_work_rows(db, **_branch(f))]


def r_machinery(db: Session, f: dict) -> list[dict]:
    """4. Техника: машино-часы и простой."""
    d1, d2 = period(f)
    rows = db.execute(
        select(ShiftMachineryItem, ShiftReport)
        .join(ShiftReport, ShiftReport.id == ShiftMachineryItem.report_id)
        .where(ShiftReport.report_date.between(d1, d2))
        .order_by(ShiftReport.report_date.desc())
    ).all()
    out = []
    for m, rep in rows:
        mach = m.machinery
        out.append({
            "Дата": fmt_date(rep.report_date),
            "Смена": SHIFT_TITLE.get(rep.shift, rep.shift),
            "Тип техники": mach.machinery_type.name if mach and mach.machinery_type else "",
            "Гос. номер": mach.plate_number if mach else "",
            "Модель": (mach.model if mach else "") or "",
            "Организация": mach.organization.name if mach and mach.organization else "",
            "Прораб": rep.foreman.full_name if rep.foreman else "",
            "Машино-часы": _n(m.hours_work, 1),
            "Простой, ч": _n(m.hours_idle, 1),
            "Причина простоя": m.idle_reason or "",
            "Машинист": m.driver.full_name if m.driver else "",
        })
    # техника, учтённая только в фактах
    seen = {(r["Дата"], r["Гос. номер"]) for r in out}
    frows = db.execute(
        select(FactMachinery, WorkFact).join(WorkFact, WorkFact.id == FactMachinery.fact_id)
        .where(WorkFact.fact_date.between(d1, d2))
    ).all()
    for fm, fact in frows:
        mach = fm.machinery
        key = (fmt_date(fact.fact_date), mach.plate_number if mach else "")
        if key in seen:
            continue
        out.append({
            "Дата": fmt_date(fact.fact_date),
            "Смена": SHIFT_TITLE.get(fact.shift, fact.shift),
            "Тип техники": mach.machinery_type.name if mach and mach.machinery_type else "",
            "Гос. номер": mach.plate_number if mach else "",
            "Модель": (mach.model if mach else "") or "",
            "Организация": mach.organization.name if mach and mach.organization else "",
            "Прораб": fact.foreman.full_name if fact.foreman else "",
            "Машино-часы": _n(fm.hours_work, 1),
            "Простой, ч": _n(fm.hours_idle, 1),
            "Причина простоя": fm.idle_reason or "",
            "Машинист": fm.driver.full_name if fm.driver else "",
        })
    return out


def r_timesheet(db: Session, f: dict) -> list[dict]:
    """5. Табель: явка и часы по людям."""
    d1, d2 = period(f)
    q = (select(ShiftRollcall, ShiftReport)
         .join(ShiftReport, ShiftReport.id == ShiftRollcall.report_id)
         .where(ShiftReport.report_date.between(d1, d2))
         .order_by(ShiftReport.report_date.desc()))
    rows = db.execute(scoped(q, db, ShiftRollcall, **_branch(f))).all()
    out = []
    for rc, rep in rows:
        w = rc.worker
        out.append({
            "Дата": fmt_date(rep.report_date),
            "Смена": SHIFT_TITLE.get(rep.shift, rep.shift),
            "ФИО": w.full_name if w else f"#{rc.worker_id}",
            "Табельный №": (w.personnel_number if w else "") or "",
            "Специальность": (w.speciality.name if w and w.speciality else ""),
            "Должность": (w.position.name if w and w.position else ""),
            "Организация": (w.organization.name if w and w.organization else ""),
            "Прораб": rep.foreman.full_name if rep.foreman else "",
            "Явка": "вышел" if rc.present else (rc.absence_reason or "не вышел"),
            "Место работ": place_path(rc.section, rc.album, rc.zone),
            "Часы": _n(rc.effective_hours, 1) if rc.present else 0,
        })
    return out


def r_materials(db: Session, f: dict) -> list[dict]:
    """6. Материалы (в т.ч. арматурные позиции в кг)."""
    d1, d2 = period(f)
    return [{"Дата": fmt_date(r["day"]), "Прораб": r["foreman"], "Вид работ": r["work"],
             "Тип материала": r["kind"], "Материал": r["name"], "Количество": _n(r["quantity"], 3),
             "Ед.": r["unit"], "Источник": r["source"]} for r in material_usage(db, d1, d2)]


def r_photos(db: Session, f: dict) -> list[dict]:
    """7. Фото (архив фотофиксации — UI отключён решением заказчика)."""
    d1, d2 = period(f)
    rows = db.execute(
        select(Photo, WorkFact).join(WorkFact, WorkFact.id == Photo.fact_id, isouter=True)
        .where(Photo.created_at.between(datetime(d1.year, d1.month, d1.day),
                                   datetime(d2.year, d2.month, d2.day) + timedelta(days=1)))
    ).all()
    out = []
    for p, fact in rows:
        out.append({
            "Дата": fmt_date(fact.fact_date) if fact else fmt_date(p.created_at),
            "Файл": p.filename,
            "Размер, КБ": _n((p.size_bytes or 0) / 1024, 1),
            "Скрытые работы": "да" if p.is_hidden_work else "нет",
            "Подпись": p.caption or "",
            "Статус": "архив" if p.archived else "активно",
            "Автор": (p.created_by.full_name if p.created_by else ""),
        })
    if not out:
        out.append({"Дата": "", "Файл": "Фотофиксация исключена из веб-приложения решением заказчика; "
                                          "таблица photos_archive сохранена как архив",
                    "Размер, КБ": 0, "Скрытые работы": "", "Подпись": "", "Статус": "", "Автор": ""})
    return out


def r_deviations(db: Session, f: dict) -> list[dict]:
    """8. Примечания к объёмам и возвраты отчётов."""
    d1, d2 = period(f)
    out = []
    for x in db.scalars(select(WorkFact).where(WorkFact.fact_date.between(d1, d2),
                                               WorkFact.deviation_reason.is_not(None))).all():
        out.append({
            "Дата": fmt_date(x.fact_date),
            "Прораб": x.foreman.full_name if x.foreman else "",
            "Вид работ": x.work_type.name if x.work_type else "",
            "Факт": _n(x.volume, 2),
            "Примечание": x.deviation_reason,
            "Статус": FACT_STATUS.get(x.status, x.status),
        })
    for r in db.scalars(select(ShiftReport).where(ShiftReport.report_date.between(d1, d2),
                                                  ShiftReport.status == "returned")).all():
        out.append({
            "Дата": fmt_date(r.report_date),
            "Прораб": r.foreman.full_name if r.foreman else "",
            "Вид работ": "Отчёт возвращён офисом",
            "Факт": None,
            "Примечание": r.return_reason or "",
            "Статус": REPORT_STATUS.get(r.status, r.status),
        })
    return out


def r_hidden(db: Session, f: dict) -> list[dict]:
    """9. Скрытые работы."""
    d1, d2 = period(f)
    out = []
    for x in db.scalars(select(WorkFact).where(WorkFact.fact_date.between(d1, d2),
                                               WorkFact.is_hidden.is_(True))).all():
        photos = len(x.photos or [])
        out.append({
            "Дата": fmt_date(x.fact_date),
            "Прораб": x.foreman.full_name if x.foreman else "",
            "Вид работ": x.work_type.name if x.work_type else "",
            "Секция": x.section.name if x.section else "",
            "Альбом РД": x.album.code if x.album else "",
            "Объём": _n(x.volume, 2),
            "Фото в архиве": photos,
            "Статус": FACT_STATUS.get(x.status, x.status),
        })
    return out


def r_statuses(db: Session, f: dict) -> list[dict]:
    """10. Статусы работ (свод)."""
    d1, d2 = period(f)
    rows = db.execute(
        select(WorkType.name, WorkFact.status, func.count(WorkFact.id), func.coalesce(func.sum(WorkFact.volume), 0.0))
        .join(WorkFact, WorkFact.work_type_id == WorkType.id)
        .where(WorkFact.fact_date.between(d1, d2))
        .group_by(WorkType.name, WorkFact.status)
        .order_by(WorkType.name)
    ).all()
    history = {}
    for r in dated_work(db, d1, d2):
        bucket = history.setdefault(r["work_type"], [0, 0])
        bucket[0] += 1
        bucket[1] += r["volume"]
    rows = [*rows, *((name, "история", c, v) for name, (c, v) in history.items())]
    return [{"Вид работ": wt, "Статус": FACT_STATUS.get(st, st), "Фактов": int(c), "Объём": _n(v, 2)}
            for wt, st, c, v in rows]


def r_zones(db: Session, f: dict) -> list[dict]:
    """11. Зоны."""
    d1, d2 = period(f)
    zones = {z.id: z for z in db.scalars(select(Zone)).all()}
    section_zone = select(Section.zone_id).where(
        Section.id == WorkFact.section_id).correlate(WorkFact).scalar_subquery()
    album_zone = select(Section.zone_id).join(DrawingAlbum, DrawingAlbum.section_id == Section.id).where(
        DrawingAlbum.id == WorkFact.album_id).correlate(WorkFact).scalar_subquery()
    effective_zone = func.coalesce(WorkFact.zone_id, section_zone, album_zone)
    q = (select(effective_zone, func.count(WorkFact.id), func.coalesce(func.sum(WorkFact.volume), 0.0))
         .where(WorkFact.fact_date.between(d1, d2))
         .group_by(effective_zone))
    rows = db.execute(scoped(q, db, WorkFact, **_branch(f))).all()
    totals = {zid: [c, v] for zid, c, v in rows}
    for r in dated_work(db, d1, d2, **_branch(f)):
        bucket = totals.setdefault(r["zone_id"], [0, 0])
        bucket[0] += 1
        bucket[1] += r["volume"]
    out = [
        {"Зона": place_path(None, None, zones.get(zid)) or "без зоны",
         "Фактов": int(c), "Объём": _n(v, 2)}
        for zid, (c, v) in totals.items()
    ]
    return sorted(out, key=lambda r: r["Зона"])


def r_contractors(db: Session, f: dict) -> list[dict]:
    """12. Подрядчики."""
    d1, d2 = period(f)
    out = []
    for org in db.scalars(select(Organization).order_by(Organization.name)).all():
        people = db.scalar(select(func.count(Worker.id)).where(Worker.organization_id == org.id)) or 0
        facts = db.execute(
            select(func.count(WorkFact.id), func.coalesce(func.sum(WorkFact.volume), 0.0))
            .join(User, User.id == WorkFact.foreman_id)
            .where(WorkFact.fact_date.between(d1, d2), User.organization_id == org.id)
        ).one()
        hours = db.execute(
            select(func.coalesce(func.sum(ShiftRollcall.effective_hours), 0.0))
            .join(ShiftReport, ShiftReport.id == ShiftRollcall.report_id)
            .join(User, User.id == ShiftReport.foreman_id)
            .where(ShiftReport.report_date.between(d1, d2), User.organization_id == org.id,
                   ShiftRollcall.present.is_(True))
        ).scalar() or 0
        contracts = db.scalar(select(func.count(Contract.id)).where(Contract.organization_id == org.id)) or 0
        out.append({
            "Организация": org.name,
            "Роль": "генподряд" if org.kind == "general" else "субподряд",
            "Договоров": int(contracts),
            "Сотрудников": int(people or 0),
            "Фактов за период": int(facts[0] or 0),
            "Объём": _n(facts[1], 2),
            "Часов": _n(hours, 1),
        })
    return out


def r_deadlines(db: Session, f: dict) -> list[dict]:
    """13. Сроки сдачи сменных отчётов."""
    d1, d2 = period(f)
    out = []
    for r in db.scalars(select(ShiftReport).where(ShiftReport.report_date.between(d1, d2))).all():
        hh, mm = NIGHT_SHIFT_DEADLINE if r.shift == "day" else DAY_SHIFT_DEADLINE
        deadline = datetime.combine(r.report_date, datetime.min.time()).replace(hour=hh, minute=mm)
        ts = r.submitted_at
        late = (ts - deadline).total_seconds() / 3600 if ts and ts > deadline else None
        if ts is None and datetime.now() > deadline and r.status == "draft":
            out.append({
                "Тип": "отчёт прораба", "Дата": fmt_date(r.report_date),
                "Ответственный": r.foreman.full_name if r.foreman else "",
                "Содержание": f"смена {SHIFT_TITLE.get(r.shift, r.shift)}",
                "Просрочка, дней": (datetime.now() - deadline).days,
                "Дедлайн": deadline.strftime("%d.%m.%Y %H:%M"),
                "Статус": "не отправлен",
            })
        elif late:
            out.append({
                "Тип": "отчёт прораба", "Дата": fmt_date(r.report_date),
                "Ответственный": r.foreman.full_name if r.foreman else "",
                "Содержание": f"смена {SHIFT_TITLE.get(r.shift, r.shift)}",
                "Просрочка, дней": round(late / 24, 2),
                "Дедлайн": deadline.strftime("%d.%m.%Y %H:%M"),
                "Статус": f"отправлен с опозданием на {round(late, 1)} ч",
            })
    return out


def r_site_summary(db: Session, f: dict) -> list[dict]:
    """14. Сводка по объекту."""
    d1, d2 = period(f)
    days = max((d2 - d1).days + 1, 1)
    reports = db.scalars(select(ShiftReport).where(ShiftReport.report_date.between(d1, d2))).all()
    facts = db.scalars(select(WorkFact).where(WorkFact.fact_date.between(d1, d2))).all()
    man = db.scalar(select(func.coalesce(func.sum(ShopRecord.weight), 0.0))
                    .where(ShopRecord.record_date.between(d1, d2))) or 0
    from .rebar import native_install_events
    history = list(dated_work(db, d1, d2))
    man += sum(r["volume"] for r in history if r["stream"] == "rebar_shop")
    inst = sum(w for _, day, _, _, _, _, _, w, _ in native_install_events(db) if d1 <= day <= d2)
    inst += sum(r["volume"] for r in history if r["stream"] == "rebar_install")
    hours = sum(x.effective_hours for r in reports for x in (r.rollcall or []) if x.present)
    mh = sum(float(m.hours_work or 0) for r in reports for m in (r.machinery_items or []))
    return [
        {"Показатель": "Период", "Значение": f"{fmt_date(d1)} — {fmt_date(d2)}", "Ед.": ""},
        {"Показатель": "Дней в периоде", "Значение": days, "Ед.": "дн."},
        {"Показатель": "Отчётов прорабов", "Значение": len(reports), "Ед.": "шт"},
        {"Показатель": "— проверено", "Значение": sum(1 for r in reports if r.status == "verified"), "Ед.": "шт"},
        {"Показатель": "— возвращено", "Значение": sum(1 for r in reports if r.status == "returned"), "Ед.": "шт"},
        {"Показатель": "— черновики", "Значение": sum(1 for r in reports if r.status == "draft"), "Ед.": "шт"},
        {"Показатель": "Фактов работ", "Значение": len(facts) + len(history), "Ед.": "шт"},
        {"Показатель": "Отработано часов (табель)", "Значение": _n(hours, 1), "Ед.": "ч"},
        {"Показатель": "Машино-часы", "Значение": _n(mh, 1), "Ед.": "маш-ч"},
        {"Показатель": "Арматура изготовлена цехом", "Значение": _n(man, 1), "Ед.": "кг"},
        {"Показатель": "Арматура смонтирована", "Значение": _n(inst, 1), "Ед.": "кг"},
    ]


def r_discipline(db: Session, f: dict) -> list[dict]:
    """15. Дисциплина отчётности по прорабам."""
    d1, d2 = period(f)
    foremen = db.scalars(select(User).where(User.effective_role == "foreman", User.is_active.is_(True))).all()
    days = max((d2 - d1).days + 1, 1)
    out = []
    for u in foremen:
        reps = [r for r in db.scalars(select(ShiftReport).where(
            ShiftReport.foreman_id == u.id, ShiftReport.report_date.between(d1, d2))).all()]
        submitted = [r for r in reps if r.submitted_at]
        on_time = 0
        for r in submitted:
            hh, mm = NIGHT_SHIFT_DEADLINE if r.shift == "day" else DAY_SHIFT_DEADLINE
            dl = datetime.combine(r.report_date, datetime.min.time()).replace(hour=hh, minute=mm)
            if r.submitted_at and r.submitted_at <= dl:
                on_time += 1
        late = len(submitted) - on_time
        out.append({
            "Прораб": u.full_name,
            "Шифр": u.code or "",
            "Ожидалось отчётов": days * 2,
            "Создано": len(reps),
            "Отправлено": len(submitted),
            "Вовремя": on_time,
            "С опозданием": late,
            "Не отправлено": max(days * 2 - len(submitted), 0),
            "Проверено офисом": sum(1 for r in reps if r.status == "verified"),
            "Возвращено": sum(1 for r in reps if r.status == "returned"),
            "% своевременности": _n(on_time / len(submitted) * 100 if submitted else 0, 1),
            "% охвата": _n(len(reps) / (days * 2) * 100, 1),
        })
    return sorted(out, key=lambda r: -float(r["% своевременности"]))


# --------------------------------------------------------------------------- #
# реестр отчётов
# --------------------------------------------------------------------------- #
REPORTS: dict[str, dict] = {
    "report_registry": {"title": "Реестр отчётов прорабов", "fn": r_report_registry,
                        "module": "3.13", "desc": "Все отчёты прорабов за период со статусами и сроками"},
    "work_journal":    {"title": "Журнал работ", "fn": r_work_journal, "module": "3.13",
                        "desc": "Факты выполнения работ с местами выполнения (секция/альбом РД)"},
    "plan_fact":       {"title": "Выполнение работ по РД", "fn": r_rd_work, "module": "3.13",
                        "desc": "Объёмы по ведомостям альбомов РД и накопленный факт за всё время",
                        "static_columns": RD_COLUMNS, "numeric_columns": RD_COLUMNS[-3:],
                        "mixed_units": True},
    "machinery":       {"title": "Техника", "fn": r_machinery, "module": "3.13",
                        "desc": "Машино-часы и простой техники"},
    "timesheet":       {"title": "Табель", "fn": r_timesheet, "module": "3.13",
                        "desc": "Явка и отработанные часы по людям"},
    "materials":       {"title": "Материалы", "fn": r_materials, "module": "3.13",
                        "desc": "Расход материалов, включая арматурные позиции в кг"},
    "photos":          {"title": "Фото (архив)", "fn": r_photos, "module": "3.13",
                        "desc": "Архив фотофиксации (UI отключён решением заказчика)"},
    "deviations":      {"title": "Примечания к работам и возвраты", "fn": r_deviations, "module": "3.13",
                        "desc": "Примечания к фактическим объёмам и причины возврата отчётов"},
    "hidden":          {"title": "Скрытые работы", "fn": r_hidden, "module": "3.13",
                        "desc": "Реестр скрытых работ"},
    "statuses":        {"title": "Статусы работ", "fn": r_statuses, "module": "3.13",
                        "desc": "Распределение работ по статусам"},
    "zones":           {"title": "Зоны", "fn": r_zones, "module": "3.13",
                        "desc": "Выполнение в разрезе дерева зон"},
    "contractors":     {"title": "Подрядчики", "fn": r_contractors, "module": "3.13",
                        "desc": "Выработка в разрезе организаций"},
    "deadlines":       {"title": "Сроки", "fn": r_deadlines, "module": "3.13",
                        "desc": "Просрочки сдачи отчётов (08:30 / 20:00)"},
    "site_summary":    {"title": "Сводка по объекту", "fn": r_site_summary, "module": "3.13",
                        "desc": "Ключевые показатели объекта за период"},
    "discipline":      {"title": "Дисциплина отчётности", "fn": r_discipline, "module": "3.13",
                        "desc": "Своевременность и охват отчётности по прорабам"},
    "rebar_registry":  {"title": "Свод армирования", "fn": None, "module": "12/арматура",
                        "desc": "Реестр арматурных позиций (бонус-отчёт)"},
    "shop_journal":    {"title": "Журнал цеха", "fn": None, "module": "цех",
                         "static_columns": ["Дата", "Альбом РД", "Место работ", "Конструктив",
                                            "Элемент", "Поз.", "Ø", "Класс", "Кол-во, шт",
                                            "Вес, кг", "Источник", "Привязка к своду", "Автор"],
                         "numeric_columns": ["Ø", "Кол-во, шт", "Вес, кг"],
                        "desc": "Изготовление арматурных изделий (бонус-отчёт)"},
}

REQUIRED_REPORTS = [k for k in list(REPORTS)[:15]]


# --------------------------------------------------------------------------- #
# конструктор: фильтры → строки → группировки → колонки
# --------------------------------------------------------------------------- #
BRANCH_REPORTS = {"report_registry", "work_journal", "plan_fact", "timesheet",
                  "zones", "rebar_registry", "shop_journal"}


def report_filters(code):
    filters = ["search"]
    if code not in {"rebar_registry", "plan_fact"}:
        filters.extend(("date_from", "date_to"))
    if code in BRANCH_REPORTS:
        filters.extend(("zone_id", "section_id", "album_id"))
    if code in {"report_registry", "work_journal"}:
        filters.append("foreman_id")
    if code == "report_registry":
        filters.append("status")
    if code == "work_journal":
        filters.append("work_type_id")
    return filters


def column_labels(code, labels):
    if code == "rebar_registry" and isinstance(labels, list):
        return [RD_WORK_WEIGHT if label == LEGACY_RD_WEIGHT else label for label in labels]
    if not isinstance(labels, list):
        return labels
    if code == "plan_fact":
        if any(label not in {*RD_COLUMNS, "Строк в группе"} for label in labels):
            # Old templates describe a different comparison; use the current default columns.
            return []
    if code in {"work_journal", "deviations"}:
        labels = ["Примечание" if code == "deviations" and label == "Причина отклонения" else label
                  for label in labels if label not in {"План", "%", "Отклонение"}]
    return labels


def report_config(code, config):
    return {key: column_labels(code, value) if key in ("columns", "groupings") else value
            for key, value in (config or {}).items()}


def query_labels(code, value):
    value = value or ""
    if code == "rebar_registry":
        # The former label itself contains the query list separator.
        value = value.replace(LEGACY_RD_WEIGHT, RD_WORK_WEIGHT)
    return column_labels(code, [label for label in value.split(",") if label])


def columns_of(code: str, db: Session, filters: dict) -> list[str]:
    spec = REPORTS.get(code) or {}
    if spec.get("static_columns"):
        return spec["static_columns"]
    rows = run_report(db, code, filters, groupings=None, columns=None, limit=1)
    return list(rows[0].keys()) if rows else []


def run_report(db: Session, code: str, filters: dict | None = None,
               groupings: list[str] | None = None, columns: list[str] | None = None,
               limit: int | None = None, search: str | None = None) -> list[dict]:
    filters = dict(filters or {})
    search = search or filters.get("search")
    spec = REPORTS.get(code)
    if not spec:
        raise KeyError(code)
    if spec["fn"] is None:
        rows = _special_report(db, code, filters)
    else:
        rows = spec["fn"](db, filters)
    if search:
        s = str(search).lower()
        rows = [r for r in rows if any(s in str(v).lower() for v in r.values())]
    groupings = column_labels(code, groupings)
    columns = column_labels(code, columns)
    if groupings and code == "plan_fact":
        # Keep units and unmatched actuals separate when adding volumes.
        groupings = list(dict.fromkeys([*groupings, "Ед."]))
        with_rd = [r for r in rows if r["Объём работ по РД"] is not None]
        without_rd = [r for r in rows if r["Объём работ по РД"] is None]
        rows = group_rows(with_rd, groupings) + group_rows(without_rd, groupings)
    elif groupings:
        rows = group_rows(rows, groupings)
    if columns:
        rows = [{c: r.get(c, "") for c in columns} for r in rows]
    if limit:
        rows = rows[:limit]
    return rows


def _special_report(db: Session, code: str, filters: dict) -> list[dict]:
    from ..models import RebarPosition

    d1, d2 = period(filters)
    if code == "rebar_registry":
        from .rebar import rebar_view
        from .work_location import zone_branch

        out = []
        branch = _branch(filters)
        album_id = int(branch["album_id"]) if branch.get("album_id") else None
        section_id = int(branch["section_id"]) if branch.get("section_id") else None
        zones = set(zone_branch(db, int(branch["zone_id"]))) if branch.get("zone_id") else None
        for p in rebar_view(db):
            section = section_for(p)
            if ((album_id and p.album_id != album_id)
                    or (section_id and (not section or section.id != section_id))
                    or (zones is not None and (not section or section.zone_id not in zones))):
                continue
            out.append({
                "Альбом РД": p.album.code if p.album else p.album_code or "",
                "Секция": section_for(p).name if section_for(p) else "",
                "Место работ": place_path(section_for(p), p.album),
                "Конструктив": p.construct or "", "Элемент": p.element or "", "Поз.": p.position_no or "",
                "Ø": int(p.diameter or 0), "Класс": p.grade or "", "Длина, м": _n(p.length, 2),
                "Кол-во, шт": _n(p.total_count, 0), "Вес 1 м, кг": _n(p.weight_per_meter, 3),
                RD_WORK_WEIGHT: _n(p.planned_weight, 1), "Изготовлено, кг": _n(p.manufactured_weight, 1),
                "Смонтировано, кг": _n(p.installed_weight, 1), "Осталось смонтировать, кг": _n(p.remaining_weight, 1),
            })
        return out
    if code == "shop_journal":
        q = scoped_shop(select(ShopRecord).where(ShopRecord.record_date.between(d1, d2)),
                        db, **_branch(filters))
        if filters.get("album_code"):
            q = q.where(ShopRecord.album_code == filters["album_code"])
        out = []
        from .rebar import workbook_shop
        history = (r for r in workbook_shop(db, d1, d2, **_branch(filters))
                   if not filters.get("album_code") or r.album_code == filters["album_code"])
        for s in [*db.scalars(q.order_by(ShopRecord.record_date)), *history]:
            position = s.position
            album = position.album if position else None
            out.append({
                "Дата": fmt_date(s.record_date), "Альбом РД": album.code if album else s.album_code or "",
                "Место работ": place_path(section_for(position), album) if position else "",
                "Конструктив": s.construct or "", "Элемент": s.element or "", "Поз.": s.position_no or "",
                "Ø": int(s.diameter or 0), "Класс": s.grade or "", "Кол-во, шт": _n(s.count, 0),
                "Вес, кг": _n(s.weight, 1), "Источник": "импорт" if s.source in ("import", "Excel") else "вручную",
                "Привязка к своду": "да" if s.linked else "нет",
                "Автор": (s.created_by.full_name if s.created_by else ""),
            })
        return out
    return []


def group_rows(rows: list[dict], groupings: list[str]) -> list[dict]:
    """Группировка: числовые поля суммируются, прочие берут первое значение."""
    if not groupings:
        return rows
    buckets: dict[tuple, dict] = {}
    order: list[tuple] = []
    for r in rows:
        key = tuple(str(r.get(g, "")) for g in groupings)
        if key not in buckets:
            agg = {g: r.get(g, "") for g in groupings}
            for k, v in r.items():
                if k in groupings:
                    continue
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    agg[k] = 0.0
                else:
                    agg.setdefault(k, "")
            agg["Строк в группе"] = 0
            buckets[key] = agg
            order.append(key)
        agg = buckets[key]
        agg["Строк в группе"] += 1
        for k, v in r.items():
            if k in groupings or k == "Строк в группе":
                continue
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                agg[k] = _n(float(agg.get(k) or 0) + float(v), 3)
            elif not agg.get(k):
                agg[k] = v
    out = []
    for key in order:
        agg = buckets[key]
        for k, v in list(agg.items()):
            if isinstance(v, float):
                agg[k] = _n(v, 2)
        out.append(agg)
    return out


# --------------------------------------------------------------------------- #
# экспорт
# --------------------------------------------------------------------------- #
def to_xlsx(title: str, rows: list[dict], columns: list[str] | None = None) -> bytes:
    from .exports import generic_table

    columns = columns or (list(rows[0].keys()) if rows else [])
    return generic_table(title, columns, [[r.get(c, "") for c in columns] for r in rows],
                         subtitle=f"Строк: {len(rows)}")


def to_csv(rows: list[dict], columns: list[str] | None = None) -> bytes:
    from .exports import csv_export

    columns = columns or (list(rows[0].keys()) if rows else [])
    return csv_export(columns, [[r.get(c, "") for c in columns] for r in rows])


def to_pdf(title: str, rows: list[dict], columns: list[str] | None = None) -> bytes:
    from reportlab.lib.units import mm

    columns = columns or (list(rows[0].keys()) if rows else [])
    total_w = 277 * mm
    widths = []
    for c in columns:
        base = max(len(str(c)) * 1.6, 14)
        widths.append(base)
    scale = total_w / sum(widths) if widths else 1
    widths = [w * scale for w in widths]
    data = [[r.get(c, "") for c in columns] for r in rows]
    return pdf_svc.build_pdf(title, [("table", columns, data, widths)], landscape_=True)
