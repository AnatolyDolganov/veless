"""Загрузка арматурного свода (лист «Свод») и журнала цеха (лист «Цех»).

`python -m app.load_rebar`  — свод армирования (2018 позиций, 18 альбомов РД)
`python -m app.load_shop`   — журнал изготовления (503 записи, 339 542,6 кг)

Обе загрузки идемпотентны:
  * позиции свода обновляются по ключу шифр+конструктив+элемент+позиция+Ø+марка,
    шифры нормализуются («КЖ 15.1» → «КЖ-15.1») и привязываются к альбомам базы
    мест выполнения работ по текущему ИЛИ прежнему шифру;
  * записи журнала с source='import' заменяются при перезагрузке,
    введённые в системе (source='manual') сохраняются;
  * при ошибочном элементе в файле выполняется повторная попытка привязки
    без элемента (единственный кандидат).
"""
from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

from openpyxl import load_workbook
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .config import settings
from .datafiles import IMPORTS_DIR, build_all
from .models import (
    DrawingAlbum,
    MaterialType,
    RebarPosition,
    Section,
    ShopRecord,
    WorkType,
)
from .services.rebar import (
    ensure_rebar_material,
    match_position,
    normalize_album_code,
    recalc_position_totals,
    resolve_album,
)

SHOP_WORK_TYPE = "Изготовление арматурных деталей"
SHOP_EXECUTOR = "Арматурный цех"


# --------------------------------------------------------------------------- #
# служебное чтение XLSX
# --------------------------------------------------------------------------- #
def _read_sheet(path: Path, sheet: str) -> tuple[list[str], list[tuple]]:
    wb = load_workbook(path, read_only=True, data_only=True)
    name = None
    for s in wb.sheetnames:
        if s.strip().lower() == sheet.strip().lower():
            name = s
            break
    if name is None:
        wb.close()
        raise ValueError(f"В файле {path.name} нет листа «{sheet}» (есть: {wb.sheetnames})")
    ws = wb[name]
    rows = list(ws.iter_rows(values_only=True))
    wb.close()
    header = [str(c or "").strip() for c in (rows[0] if rows else [])]
    return header, rows[1:]


def _idx(header: list[str], *names: str, exclude: tuple[str, ...] = ()) -> int | None:
    """Поиск колонки: точное совпадение → начало заголовка → подстрока.

    `exclude` отсекает ложные срабатывания («Вес» не должен находить «Вес 1 м»).
    """
    def ok(h: str) -> bool:
        hl = h.lower()
        return not any(x.lower() in hl for x in exclude)

    for n in names:
        for i, h in enumerate(header):
            if h.strip().lower() == n.lower() and ok(h):
                return i
    for n in names:
        for i, h in enumerate(header):
            if h.lower().startswith(n.lower()) and ok(h):
                return i
    for n in names:
        for i, h in enumerate(header):
            if n.lower() in h.lower() and ok(h):
                return i
    return None


def _f(v) -> float | None:
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).replace(" ", "").replace(",", ".").replace(" ", "")
    m = re.search(r"-?\d+(?:\.\d+)?", s)
    return float(m.group()) if m else None


def _s(v) -> str | None:
    if v is None:
        return None
    s = str(v).strip()
    return s or None


def _d(v):
    if v is None or v == "":
        return None
    if isinstance(v, datetime):
        return v.date()
    s = str(v).strip()
    for fmt in ("%d.%m.%Y", "%Y-%m-%d", "%d/%m/%Y", "%d.%m.%y"):
        try:
            return datetime.strptime(s[:10], fmt).date()
        except ValueError:
            continue
    return None


def parse_former_codes(raw: str | None) -> list[str]:
    """«КЖ-29, КЖ 30» → ["КЖ-29", "КЖ-30"] (нормализованные прежние шифры)."""
    if not raw:
        return []
    out: list[str] = []
    for part in re.split(r"[,;\/]|\s{2,}", str(raw)):
        code = normalize_album_code(part)
        if code and code not in out:
            out.append(code)
    return out


def _ensure_album(db: Session, code: str, raw: str | None, section_name: str | None,
                  name: str | None = None, former: list[str] | None = None) -> DrawingAlbum | None:
    # UPPER() в SQLite не работает с кириллицей — сравнение на стороне Python
    for a in db.scalars(select(DrawingAlbum)).all():
        if (a.code or "").strip().upper() == code.upper():
            # уточняем название, если раньше было служебным («Альбом РД КЖ-15.1 (бетон)»)
            if name and (a.name or "").startswith("Альбом РД ") and a.name != name:
                a.name = name
            if former:
                merged = list(a.former_codes or [])
                for f in former:
                    if f not in merged and f != a.code:
                        merged.append(f)
                if merged != (a.former_codes or []):
                    a.former_codes = merged
                    db.flush()
            return a
        if code in [normalize_album_code(c) for c in (a.former_codes or [])]:
            return a
    section = None
    if section_name:
        section = db.scalar(select(Section).where(Section.name == section_name))
    kind = code.split("-")[0]
    album = DrawingAlbum(code=code, name=name or f"Альбом РД {code}", kind=kind,
                         former_codes=[f for f in (former or []) if f != code] or None,
                         section_id=section.id if section else None,
                         site_id=section.site_id if section else None)
    db.add(album)
    db.flush()
    return album


def _ensure_section(db: Session, name: str) -> Section | None:
    if not name:
        return None
    sec = db.scalar(select(Section).where(Section.name == name))
    return sec


# --------------------------------------------------------------------------- #
# свод армирования
# --------------------------------------------------------------------------- #
def load_rebar(db: Session, path: str | Path | None = None, *, sheet: str = "Свод",
               create_missing: bool = True) -> dict:
    path = Path(path or Path(settings.imports_dir) / "rebar_svod.xlsx")
    if not path.exists():
        if create_missing:
            build_all()
        else:
            raise FileNotFoundError(path)
    header, rows = _read_sheet(path, sheet)
    c = {
        "album": _idx(header, "Шифр альбома", "Альбом", "Шифр"),
        "section": _idx(header, "Секция", "Место"),
        "construct": _idx(header, "Конструктив", "Конструкция"),
        "element": _idx(header, "Элемент"),
        "position": _idx(header, "Позиция", "Поз"),
        "diameter": _idx(header, "Диаметр", "Ø", "D"),
        "grade": _idx(header, "Класс", "Марка"),
        "length": _idx(header, "Длина"),
        "count": _idx(header, "Кол-во", "Количество", "Шт"),
        "wpm": _idx(header, "Вес 1 м", "Вес метра", "Вес 1м"),
        "weight": _idx(header, "Вес", "Масса", exclude=("1 м", "1м")),
        "former": _idx(header, "Прежний шифр", "Прежний", exclude=("альбома",)),
        "album_name": _idx(header, "Наименование РД", "Наименование альбома"),
    }
    if c["album"] is None:
        raise ValueError("В листе «Свод» нет колонки «Шифр альбома»")

    albums: dict[str, DrawingAlbum | None] = {}
    positions: dict[tuple, RebarPosition] = {}
    existing = db.scalars(select(RebarPosition)).all()
    for p in existing:
        positions[(normalize_album_code(p.album_code), (p.construct or "").strip().lower(),
                   (p.element or "").strip().lower(), (p.position_no or "").strip().lower(),
                   p.diameter, (p.grade or "").strip().upper())] = p
    materials: dict[str, MaterialType] = {}
    created = updated = 0
    total_planned = 0.0
    album_set: set[str] = set()

    for r in rows:
        if not r:
            continue
        raw = _s(r[c["album"]]) if c["album"] is not None and c["album"] < len(r) else None
        code = normalize_album_code(raw)
        if not code:
            continue
        album_set.add(code)
        construct = _s(r[c["construct"]]) if c["construct"] is not None and c["construct"] < len(r) else None
        element = _s(r[c["element"]]) if c["element"] is not None and c["element"] < len(r) else None
        pno = _s(r[c["position"]]) if c["position"] is not None and c["position"] < len(r) else None
        diameter = _f(r[c["diameter"]]) if c["diameter"] is not None and c["diameter"] < len(r) else None
        grade = _s(r[c["grade"]]) if c["grade"] is not None and c["grade"] < len(r) else None
        grade = grade.upper() if grade else None
        length = _f(r[c["length"]]) if c["length"] is not None and c["length"] < len(r) else None
        count = _f(r[c["count"]]) if c["count"] is not None and c["count"] < len(r) else None
        wpm = _f(r[c["wpm"]]) if c["wpm"] is not None and c["wpm"] < len(r) else None
        weight = _f(r[c["weight"]]) if c["weight"] is not None and c["weight"] < len(r) else None
        if diameter is None and not grade:
            continue
        section_name = _s(r[c["section"]]) if c["section"] is not None and c["section"] < len(r) else None

        if code not in albums:
            former_raw = _s(r[c["former"]]) if c.get("former") is not None \
                and c["former"] < len(r) else None
            album_name = _s(r[c["album_name"]]) if c.get("album_name") is not None \
                and c["album_name"] < len(r) else None
            albums[code] = _ensure_album(db, code, raw, section_name, name=album_name,
                                         former=parse_former_codes(former_raw))
        album = albums[code]
        section = _ensure_section(db, section_name) if section_name else None

        key = (code, (construct or "").strip().lower(), (element or "").strip().lower(),
               (pno or "").strip().lower(), diameter, (grade or "").upper())
        pos = positions.get(key)
        planned = weight if weight is not None else round(
            (count or 0) * (length or 0) * (wpm or 0), 1)
        total_planned += planned or 0
        if pos:
            pos.length = length if length is not None else pos.length
            pos.count_per_unit = count if count is not None else pos.count_per_unit
            pos.total_count = count if count is not None else pos.total_count
            pos.weight_per_meter = wpm if wpm is not None else pos.weight_per_meter
            pos.planned_weight = planned or pos.planned_weight
            pos.album_id = album.id if album else pos.album_id
            pos.album_code = code
            pos.section_id = section.id if section else pos.section_id
            pos.is_active = True
            updated += 1
        else:
            pos = RebarPosition(
                album_id=album.id if album else None, album_code=code,
                section_id=section.id if section else None,
                construct=construct, element=element, position_no=pno,
                diameter=diameter, grade=grade, length=length, total_count=count,
                count_per_unit=count, weight_per_meter=wpm,
                planned_weight=planned or 0.0, source="import",
            )
            db.add(pos)
            db.flush()
            positions[key] = pos
            created += 1

        mt_key = f"{grade or ''}-{int(diameter or 0)}"
        if mt_key not in materials:
            mt = ensure_rebar_material(db, diameter, grade, wpm)
            if mt:
                materials[mt_key] = mt
        if mt_key in materials:
            pos.material_type_id = materials[mt_key].id

    db.commit()
    recalc_position_totals(db)
    return {
        "positions": db.scalar(select(func.count(RebarPosition.id))) or 0,
        "created": created,
        "updated": updated,
        "albums": len(album_set),
        "planned_weight": round(total_planned, 1),
        "materials": len(materials),
    }


# --------------------------------------------------------------------------- #
# журнал цеха
# --------------------------------------------------------------------------- #
def ensure_shop_work_type(db: Session) -> WorkType:
    """Вид работы «Изготовление арматурных деталей» (кг, is_shop) создаётся автоматически."""
    from .models import Unit
    from .services.work_categories import ensure_work_type_category

    wt = db.scalar(select(WorkType).where(WorkType.name == SHOP_WORK_TYPE))
    if wt:
        wt.is_shop = True
        wt.is_active = True
        if not wt.unit_id:
            unit = db.scalar(select(Unit).where(Unit.name == "кг"))
            if unit:
                wt.unit_id = unit.id
        db.commit()
        return wt
    unit = db.scalar(select(Unit).where(Unit.name == "кг"))
    if not unit:
        unit = Unit(name="кг", code="кг")
        db.add(unit)
        db.flush()
    wt = WorkType(name=SHOP_WORK_TYPE, code="SHOP-REBAR", unit_id=unit.id,
                  category_ref=ensure_work_type_category(db, "Арматурный цех"),
                  is_shop=True, is_active=True)
    db.add(wt)
    db.flush()
    return wt


def load_shop(db: Session, path: str | Path | None = None, *, sheet: str = "Цех",
              create_missing: bool = True, verify: bool = True) -> dict:
    path = Path(path or Path(settings.imports_dir) / "rebar_svod.xlsx")
    if not path.exists():
        if create_missing:
            build_all()
        else:
            raise FileNotFoundError(path)
    ensure_shop_work_type(db)
    header, rows = _read_sheet(path, sheet)
    c = {
        "date": _idx(header, "Дата"),
        "album": _idx(header, "Шифр альбома", "Альбом", "Шифр"),
        "construct": _idx(header, "Конструктив"),
        "element": _idx(header, "Элемент"),
        "position": _idx(header, "Позиция", "Поз"),
        "diameter": _idx(header, "Диаметр", "Ø"),
        "grade": _idx(header, "Класс", "Марка"),
        "count": _idx(header, "Кол-во", "Количество"),
        "length": _idx(header, "Длина"),
        "wpm": _idx(header, "Вес 1 м", "Вес метра", "Вес 1м"),
        "weight": _idx(header, "Вес", "Масса", exclude=("1 м", "1м")),
        "brigade": _idx(header, "Бригада"),
        "shift": _idx(header, "Смена"),
    }

    # импортные записи заменяются, ручные сохраняются
    deleted = len(db.scalars(select(ShopRecord).where(ShopRecord.source == "import")).all())
    for rec in db.scalars(select(ShopRecord).where(ShopRecord.source == "import")).all():
        db.delete(rec)
    db.flush()

    created = linked = fallback = unlinked = 0
    total_weight = 0.0
    touched: set[int] = set()
    progress: dict[str, float] = {}
    for r in rows:
        if not r:
            continue
        d = _d(r[c["date"]]) if c["date"] is not None and c["date"] < len(r) else None
        if d is None:
            continue
        album_raw = _s(r[c["album"]]) if c["album"] is not None and c["album"] < len(r) else None
        construct = _s(r[c["construct"]]) if c["construct"] is not None and c["construct"] < len(r) else None
        element = _s(r[c["element"]]) if c["element"] is not None and c["element"] < len(r) else None
        pno = _s(r[c["position"]]) if c["position"] is not None and c["position"] < len(r) else None
        diameter = _f(r[c["diameter"]]) if c["diameter"] is not None and c["diameter"] < len(r) else None
        grade = _s(r[c["grade"]]) if c["grade"] is not None and c["grade"] < len(r) else None
        count = _f(r[c["count"]]) if c["count"] is not None and c["count"] < len(r) else None
        length = _f(r[c["length"]]) if c["length"] is not None and c["length"] < len(r) else None
        wpm = _f(r[c["wpm"]]) if c["wpm"] is not None and c["wpm"] < len(r) else None
        weight = _f(r[c["weight"]]) if c["weight"] is not None and c["weight"] < len(r) else None
        brigade = _s(r[c["brigade"]]) if c["brigade"] is not None and c["brigade"] < len(r) else None
        shift = _s(r[c["shift"]]) if c["shift"] is not None and c["shift"] < len(r) else None
        code = normalize_album_code(album_raw)
        if not code or count is None:
            continue
        # в выгрузке цеха встречается ПРЕЖНИЙ шифр альбома (КЖ-29 вместо КЖ-15.1):
        # приводим к текущему шифру альбома базы, иначе запись «не привяжется»
        album = resolve_album(db, album_raw)
        if album and album.code:
            code = album.code
        m = match_position(db, album_code=code, construct=construct, element=element,
                           position_no=pno, diameter=diameter, grade=grade)
        pos = m.position
        if pos:
            touched.add(pos.id)
            if weight is None:      # вес в файле не указан — считает сервер
                ln = length if length is not None else pos.length
                wm = wpm if wpm is not None else pos.weight_per_meter
                if ln and wm:
                    weight = round(count * ln * wm, 1)
            linked += 1
            if m.fallback_no_element:
                fallback += 1
        else:
            unlinked += 1
        total_weight += float(weight or 0)
        db.add(ShopRecord(
            record_date=d, position_id=pos.id if pos else None, album_code=code,
            construct=construct, element=element, position_no=pno, diameter=diameter,
            grade=(grade or "").upper() or None, count=count, length=length,
            weight_per_meter=wpm, weight=round(float(weight or 0), 1), brigade=brigade,
            shift=(shift or "").upper() or None, source="import", linked=bool(pos),
            material_type_id=pos.material_type_id if pos else None,
        ))
        created += 1
        progress[d.strftime("%d.%m.%Y")] = round(progress.get(d.strftime("%d.%m.%Y"), 0.0)
                                                 + float(weight or 0), 1)
    db.commit()
    recalc_position_totals(db, touched or None)

    result = {
        "records": db.scalar(select(func.count(ShopRecord.id))) or 0,
        "imported": created,
        "replaced": deleted,
        "linked": linked,
        "linked_fallback_no_element": fallback,
        "unlinked": unlinked,
        "weight": round(total_weight, 1),
        "days": len(progress),
    }
    if verify:
        result["verification"] = verify_against_progress(db, path)
    return result


def verify_against_progress(db: Session, path: Path | None = None,
                            sheet: str = "Прогресс цех") -> dict:
    """Сверка журнала с листом «Прогресс цех» (октябрьская часть должна сходиться дословно)."""
    path = Path(path or Path(settings.imports_dir) / "rebar_svod.xlsx")
    out = {"sheet_found": False}
    try:
        header, rows = _read_sheet(path, sheet)
    except ValueError as e:
        out["error"] = str(e)
        return out
    out["sheet_found"] = True
    c_date = _idx(header, "Дата")
    c_sum = _idx(header, "Изготовлено", "Вес", exclude=("1 м", "1м"))
    file_days: dict[str, float] = {}
    totals = {}
    for r in rows:
        if not r or c_date is None or c_date >= len(r):
            continue
        label = _s(r[c_date])
        if not label:
            continue
        if label.upper().startswith("ИТОГО"):
            totals[label.lower()] = _f(r[c_sum]) if c_sum is not None and c_sum < len(r) else None
            continue
        d = _d(label)
        if d is None:
            continue
        file_days[d.strftime("%Y-%m-%d")] = _f(r[c_sum]) if c_sum is not None and c_sum < len(r) else 0.0

    db_days = {
        record_date.strftime("%Y-%m-%d"): round(float(w or 0), 1)
        for record_date, w in db.execute(
            select(ShopRecord.record_date, func.coalesce(func.sum(ShopRecord.weight), 0.0))
            .where(ShopRecord.source == "import")
            .group_by(ShopRecord.record_date)
        ).all()
    }
    diffs = {k: round(file_days[k] - db_days.get(k, 0.0), 1)
             for k in file_days if abs(file_days[k] - db_days.get(k, 0.0)) > 0.05}
    oct_file = round(sum(v for k, v in file_days.items() if k >= "2026-10-01"), 1)
    oct_db = round(sum(v for k, v in db_days.items() if k >= "2026-10-01"), 1)
    out.update({
        "days_in_file": len(file_days),
        "days_in_db": len(db_days),
        "mismatched_days": diffs,
        "october_file": oct_file,
        "october_db": oct_db,
        "october_matches": abs(oct_file - oct_db) < 0.05,
        "total_file": totals.get("итого за период"),
        "total_db": round(sum(db_days.values()), 1),
    })
    return out


def main_rebar() -> None:
    from .database import SessionLocal, init_db

    init_db()
    with SessionLocal() as db:
        print("Свод армирования:", load_rebar(db))


def main_shop() -> None:
    from .database import SessionLocal, init_db

    init_db()
    with SessionLocal() as db:
        print("Журнал цеха:", load_shop(db))


if __name__ == "__main__":
    main_rebar()
