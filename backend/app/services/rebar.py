"""Сервис арматуры: нормализация шифров, серверный пересчёт веса, привязка
записей журнала цеха к позициям свода, расчёт готовности монтажа.

Правила (README, docs/ARCHITECTURE.md):
  * шифры альбома нормализуются: «КЖ 15.1» → «КЖ-15.1»;
  * привязка записи цеха к позиции — по ключу шифр+конструктив+элемент+позиция+Ø+марка;
    при ошибочном элементе в файле выполняется повторная попытка БЕЗ элемента,
    если кандидат единственный;
  * вес всегда считает сервер: штуки × длина × вес 1 м;
  * остаток монтажа = проект − смонтировано по позициям с планом.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .catalog_identity import steel_class

from ..models import (
    DrawingAlbum,
    FactRebarItem,
    MaterialType,
    RebarPosition,
    ShopRecord,
    WorkFact,
)

# --------------------------------------------------------------------------- #
# шифры альбомов
# --------------------------------------------------------------------------- #
_CODE_RE = re.compile(r"^\s*([А-ЯA-ZЁ]{1,4})\s*[-–—. ]?\s*(\d+(?:[.,]\d+)?)\s*(.*)$",
                    re.IGNORECASE | re.UNICODE)


def normalize_album_code(raw: str | None) -> str | None:
    """«КЖ 15.1» / «КЖ-15,1» / «кж15.1» → «КЖ-15.1»."""
    if not raw:
        return None
    s = str(raw).strip()
    if not s:
        return None
    m = _CODE_RE.match(s)
    if not m:
        return re.sub(r"\s+", " ", s).upper()
    prefix, number, tail = m.group(1).upper(), m.group(2).replace(",", "."), (m.group(3) or "").strip()
    tail = re.sub(r"^[-–—. ]+", "", tail)
    out = f"{prefix}-{number}"
    if tail:
        out = f"{out} {tail}"
    return out


def album_codes(db: Session) -> dict[str, DrawingAlbum]:
    """Карта «любой известный шифр (текущий или прежний)» → альбом базы."""
    out: dict[str, DrawingAlbum] = {}
    for a in db.scalars(select(DrawingAlbum)).all():
        for code in [a.code, *(a.former_codes or [])]:
            n = normalize_album_code(code)
            if n:
                out[n] = a
                out.setdefault(n.upper(), a)
    return out


def resolve_album(db: Session, raw_code: str | None) -> DrawingAlbum | None:
    """Привязка шифра из файла к альбому базы по текущему или прежнему шифру."""
    code = normalize_album_code(raw_code)
    if not code:
        return None
    q = select(DrawingAlbum).where(DrawingAlbum.code == code)
    album = db.scalar(q)
    if album:
        return album
    for a in db.scalars(select(DrawingAlbum)).all():
        if code in [normalize_album_code(c) for c in (a.former_codes or [])]:
            return a
    return None


# --------------------------------------------------------------------------- #
# вес
# --------------------------------------------------------------------------- #
# ГОСТ 34028-2016, таблица 1: номинальная масса одного метра проката, кг.
GOST_REBAR_KG_PER_M = {
    6: 0.222, 8: 0.395, 10: 0.617, 12: 0.888, 14: 1.208,
    16: 1.578, 18: 1.998, 20: 2.466, 22: 2.984, 25: 3.853,
    28: 4.834, 32: 6.313, 36: 7.990, 40: 9.865,
}


def position_weight_per_meter(pos: RebarPosition, override: float | None = None) -> float | None:
    if override is not None:
        return override
    if pos.weight_per_meter and pos.weight_per_meter > 0:
        return pos.weight_per_meter
    return GOST_REBAR_KG_PER_M.get(pos.diameter)


def calc_weight(count: float, length: float | None, weight_per_meter: float | None) -> float:
    """Серверный пересчёт веса: штуки × длина × вес 1 м (кг)."""
    if not count:
        return 0.0
    if length is None or weight_per_meter is None:
        return 0.0
    return round(float(count) * float(length) * float(weight_per_meter), 3)


def position_weight(pos: RebarPosition, count: float,
                    length: float | None = None,
                    weight_per_meter: float | None = None) -> float:
    return calc_weight(
        count,
        pos.length if length is None else length,
        position_weight_per_meter(pos, weight_per_meter),
    )


def rebar_material_type(db: Session, diameter: float | None, grade: str | None) -> MaterialType | None:
    """Материал «Арматура А500 Ø16» по Ø и классу."""
    if diameter is None and not grade:
        return None
    q = select(MaterialType).where(MaterialType.is_rebar.is_(True))
    if diameter is not None:
        q = q.where(MaterialType.diameter == float(diameter))
    wanted = steel_class(grade)
    for mt in db.scalars(q).all():
        if steel_class(mt.grade) == wanted:
            return mt
    return None


def ensure_rebar_material(db: Session, diameter: float | None, grade: str | None,
                          weight_per_meter: float | None = None) -> MaterialType | None:
    mt = rebar_material_type(db, diameter, grade)
    if mt:
        return mt
    if diameter is None and not grade:
        return None
    name = f"Арматура {str(grade or '').upper() or '—'} Ø{format(diameter, 'g') if diameter else '?'}"
    mt = MaterialType(
        name=name,
        is_rebar=True,
        diameter=float(diameter) if diameter is not None else None,
        grade=str(grade).upper() if grade else None,
        weight_per_meter=weight_per_meter,
    )
    db.add(mt)
    db.flush()
    return mt


# --------------------------------------------------------------------------- #
# привязка журнала цеха к позициям свода
# --------------------------------------------------------------------------- #
@dataclass
class MatchResult:
    position: RebarPosition | None
    linked: bool
    fallback_no_element: bool = False


def _norm(v) -> str:
    return re.sub(r"\s+", " ", str(v or "")).strip().lower()


def _num(v) -> float | None:
    try:
        return round(float(v), 3) if v is not None else None
    except (TypeError, ValueError):
        return None


def match_position(
    db: Session,
    *,
    album_code: str | None,
    construct: str | None,
    element: str | None,
    position_no: str | None,
    diameter: float | None,
    grade: str | None,
) -> MatchResult:
    """Ключ: шифр + конструктив + элемент + позиция + Ø + марка.

    Сравнение строк выполняется на стороне Python: встроенные LOWER()/UPPER()
    SQLite работают только с ASCII, а данные — кириллические (в PostgreSQL
    поведение иное), поэтому матчинг сделан переносимым между СУБД.

    При ошибочном элементе в файле — повторная попытка без элемента
    (принимаем, только если кандидат единственный).
    """
    code = normalize_album_code(album_code)
    q = select(RebarPosition).where(RebarPosition.is_active.is_(True))
    if code:
        q = q.where(RebarPosition.album_code == code)
    else:
        q = q.where(RebarPosition.album_code.is_(None))
    if diameter is not None:
        q = q.where(RebarPosition.diameter == round(float(diameter), 3))
    if grade:
        q = q.where(RebarPosition.grade == str(grade).strip().upper())

    c = _norm(construct)
    e = _norm(element)
    p = _norm(position_no)
    candidates = list(db.scalars(q).all())

    exact = [x for x in candidates
             if _norm(x.construct) == c and _norm(x.element) == e and _norm(x.position_no) == p]
    if exact:
        return MatchResult(exact[0], True, False)

    if element:
        # повторная попытка без элемента — принимаем единственного кандидата
        relaxed = [x for x in candidates if _norm(x.construct) == c and _norm(x.position_no) == p]
        if len(relaxed) == 1:
            return MatchResult(relaxed[0], True, True)
    return MatchResult(None, False, False)


# --------------------------------------------------------------------------- #
# пересчёт остатков
# --------------------------------------------------------------------------- #
def recalc_position_totals(db: Session, position_ids: set[int] | None = None, *, commit: bool = True) -> int:
    """изготовлено (цех) / смонтировано (линия) / остаток по позициям свода."""
    manufactured: dict[int, float] = {}
    q = select(ShopRecord.position_id, func.coalesce(func.sum(ShopRecord.weight), 0.0)).where(
        ShopRecord.position_id.is_not(None)
    )
    if position_ids:
        q = q.where(ShopRecord.position_id.in_(position_ids))
    for pid, w in db.execute(q.group_by(ShopRecord.position_id)).all():
        manufactured[int(pid)] = float(w or 0)

    installed: dict[int, float] = {}
    for pid, _, _, weight, _ in rebar_install_rows(db):
        if pid is not None and (not position_ids or pid in position_ids):
            installed[pid] = installed.get(pid, 0.0) + float(weight or 0)

    ids = set(manufactured) | set(installed) | (position_ids or set())
    updated = 0
    for pid in ids:
        pos = db.get(RebarPosition, int(pid))
        if not pos:
            continue
        pos.manufactured_weight = round(manufactured.get(int(pid), 0.0), 3)
        pos.installed_weight = round(installed.get(int(pid), 0.0), 3)
        updated += 1
    if commit:
        db.commit()
    else:
        db.flush()
    return updated


def rebar_kpi(db: Session, site_id: int | None = None, *, rows=None, installs=None) -> dict:
    """KPI страницы /rebar: проект / изготовлено / смонтировано / остаток / готовность."""
    installs = rebar_install_rows(db) if installs is None else installs
    rows = rebar_view(db, installs) if rows is None else rows
    rows = [p for p in rows if not site_id or (p.album and p.album.site_id == site_id)]
    planned = sum(p.planned_weight or 0 for p in rows)
    man = sum(p.manufactured_weight for p in rows)
    if not site_id:
        man += db.scalar(select(func.sum(ShopRecord.weight)).where(ShopRecord.position_id.is_(None))) or 0
    inst = sum(p.installed_weight for p in rows)
    return {
        "planned": round(planned, 1),
        "manufactured": round(man, 1),
        "installed": round(inst, 1),
        "remaining": round(sum(p.remaining_weight or 0 for p in rows), 1),
        "readiness": round(inst / planned * 100, 2) if planned else 0.0,
        "manufacture_readiness": round(man / planned * 100, 2) if planned else 0.0,
    }


def rebar_install_details():
    """Keep shift details and fact details, preferring the shift copy for a linked position."""
    from sqlalchemy import exists
    from ..models import ShiftWorkItem, ShiftWorkRebarItem

    shifts = select(ShiftWorkRebarItem.position_id, ShiftWorkItem.album_id,
                    ShiftWorkItem.construction_id, ShiftWorkRebarItem.weight, ShiftWorkRebarItem.count, ShiftWorkItem.fact_id).join(
        ShiftWorkItem, ShiftWorkItem.id == ShiftWorkRebarItem.work_item_id)
    duplicate = exists(select(ShiftWorkRebarItem.id).join(
        ShiftWorkItem, ShiftWorkItem.id == ShiftWorkRebarItem.work_item_id).where(
        ShiftWorkItem.fact_id == FactRebarItem.fact_id,
        ShiftWorkRebarItem.position_id.is_not_distinct_from(FactRebarItem.position_id)))
    facts = select(FactRebarItem.position_id, WorkFact.album_id, WorkFact.construction_id,
                   FactRebarItem.weight, FactRebarItem.count, FactRebarItem.fact_id).join(WorkFact, WorkFact.id == FactRebarItem.fact_id).where(~duplicate)
    return shifts.union_all(facts).subquery()


def rebar_install_rows(db):
    items = native_install_events(db)
    return [(pid, aid, cid, weight, count) for _, _, _, _, pid, aid, cid, weight, count in items]


def native_install_events(db):
    from sqlalchemy import exists
    from ..models import ShiftWorkItem, ShiftWorkRebarItem, WorkType
    from .album_specialty_plan import unit_factor

    details = rebar_install_details().c
    from sqlalchemy import case
    # A bar belongs to its specification, even when a historic report header names another album.
    aid = func.coalesce(RebarPosition.album_id, details.album_id)
    cid = case((aid.is_not_distinct_from(details.album_id), details.construction_id), else_=None)
    rows = list(db.execute(select(func.coalesce(DrawingAlbum.site_id, WorkFact.site_id), WorkFact.fact_date,
                                  WorkFact.section_id, WorkFact.zone_id, details.position_id, aid, cid,
                                  details.weight, details.count).select_from(details.weight.table)
                           .join(WorkFact, WorkFact.id == details.fact_id)
                           .outerjoin(RebarPosition, RebarPosition.id == details.position_id)
                           .outerjoin(DrawingAlbum, DrawingAlbum.id == aid)))
    # A scoped installation can be reported as a mass without a detailed bar position.
    # Details take precedence over the volume of their parent work.
    with_shift_details = exists(select(ShiftWorkRebarItem.id).join(
        ShiftWorkItem, ShiftWorkItem.id == ShiftWorkRebarItem.work_item_id).where(
        ShiftWorkItem.fact_id == WorkFact.id))
    with_fact_details = exists(select(FactRebarItem.id).where(FactRebarItem.fact_id == WorkFact.id))
    for fact in db.scalars(select(WorkFact).join(WorkType, WorkType.id == WorkFact.work_type_id).where(
        WorkFact.construction_id.is_not(None), WorkFact.volume != 0,
        WorkType.is_rebar.is_(True), WorkType.is_shop.is_(False), ~with_shift_details, ~with_fact_details,
    )):
        factor = unit_factor(fact.work_type.unit, "rebar")
        if factor:
            rows.append((fact.site_id, fact.fact_date, fact.section_id, fact.zone_id, None, fact.album_id,
                         fact.construction_id, fact.volume * factor, 0))
    return rows


def rebar_view(db, installs=None, *, position_catalog=False):
    """Combine detailed specifications with mass plans from the album."""
    from collections import defaultdict
    from .excel_history import workbook_entries
    from ..models import AlbumMaterialItem, AlbumConstructionMember
    from .album_pdf_plan import rows_by_album, scope_key
    from .album_specialty_plan import plan_rows
    from .site_catalog import normalize

    available = RebarPosition.is_active.is_(True)
    if not position_catalog:
        # Keep historical workshop production after the detail leaves the current RD revision.
        available |= (RebarPosition.source == "rd_pdf") & RebarPosition.id.in_(
            select(ShopRecord.position_id).where(ShopRecord.position_id.is_not(None)))
    rows = list(db.scalars(select(RebarPosition).where(available)))
    originals = {p.id: p for p in rows}
    published = rows_by_album(db)
    excel_plan, excel_count, historical = {}, {}, {}
    excel_albums = set()
    manufactured, made_count, install_count = defaultdict(float), defaultdict(float), defaultdict(float)
    for pid, weight, count in db.execute(select(ShopRecord.position_id, func.sum(ShopRecord.weight),
            func.sum(ShopRecord.count)).where(ShopRecord.position_id.is_not(None)).group_by(ShopRecord.position_id)):
        manufactured[pid], made_count[pid] = weight, count
    excel_install = defaultdict(float)
    excel_execution = []
    for album, entry in workbook_entries(db, ("rebar_plan", "rebar_install", "rebar_shop")):
        v = entry.details
        if album.id in published and entry.stream == "rebar_plan" and not position_catalog:
            continue
        pid = entry.catalog.position_id if entry.catalog else None
        if pid not in originals:
            coord = v.get("plan_row") or (entry.row_no if entry.stream == "rebar_plan" else f"{entry.stream}:{entry.row_no}")
            pid = f"excel:{entry.batch_id}:{coord}"
            if pid not in historical:
                historical[pid] = RebarPosition(id=pid, album_id=album.id, album=album, album_code=album.code,
                        construct=v["construct"], element=v["element"], position_no=v["position"],
                        diameter=v["diameter"], grade=v["grade"], length=v["length"], source="Excel")
        if entry.stream == "rebar_plan":
            excel_albums.add(album.id)
            excel_plan[pid] = (excel_plan.get(pid) or 0) + entry.amount if v["plan"] is not None else excel_plan.get(pid)
            if v.get("bar_count") is not None and v.get("assembly_count") is not None:
                excel_count[pid] = excel_count.get(pid, 0) + v["bar_count"] * v["assembly_count"]
        elif album.id in published:
            excel_execution.append((album.id, entry, pid))
        elif entry.stream == "rebar_shop":
            manufactured[pid] += entry.amount
            made_count[pid] += v.get("quantity") or 0
        else:
            excel_install[pid] += entry.amount
            install_count[pid] += v.get("quantity") or 0
    rows.extend(historical.values())
    live = [p for p in rows if p.album_id not in published and (p.source != "workbook" or p.id in excel_plan)]
    detailed = {(p.album_id, normalize(label), p.material_type_id)
                for p in live if p.material_type_id is not None
                for label in (p.construct, p.element) if label}
    imported_albums = {p.album_id for p in live}
    scope_rows = defaultdict(list)
    pdf_material = defaultdict(list)
    pdf_designations = defaultdict(list)
    for album, plan, ref, weight in plan_rows(db, "rebar"):
        if plan.construction_id is None and not isinstance(plan, AlbumMaterialItem) and album.id in imported_albums:
            continue
        node = plan.construction
        kind = ref.material_type if isinstance(plan, AlbumMaterialItem) else None
        if album.id in excel_albums and not node:
            continue
        if (node and kind and (album.id, normalize(node.designation), kind.id) in detailed):
            continue  # The identified specification already represents this material.
        row = RebarPosition(
            id=f"rd:{plan.__tablename__}:{plan.id}", album=album, album_id=album.id, album_code=album.code,
            construct=f"{node.name} · {ref.name}" if node else ref.name, element=node.designation if node else None,
            position_no=None, diameter=kind.diameter if kind else None, grade=kind.grade if kind else None,
            material_type_id=kind.id if kind else None, material_type=kind,
            weight_per_meter=kind.weight_per_meter if kind else None,
            planned_weight=weight, manufactured_weight=0, source="rd", is_active=True,
        )
        rows.append(row)
        scope_rows[album.id, plan.construction_id].append(row.id)
        if album.id in published and node and isinstance(plan, AlbumMaterialItem):
            pdf_material[album.id, node.id, ref.id].append(row.id)
        if album.id in published and node and kind:
            pdf_designations[album.id, scope_key(node.designation), kind.id].append(row.id)

    def pdf_position(pid):
        p = originals.get(pid)
        if not position_catalog and p is not None and p.album_id in published:
            candidates = pdf_designations.get((p.album_id, scope_key(p.element), p.material_type_id), ())
            if len(candidates) == 1:
                return candidates[0]
        return pid

    for pid in list(manufactured):
        target = pdf_position(pid)
        if target != pid:
            # Move only native shop totals. Excel totals were linked separately.
            manufactured[target] += manufactured.pop(pid)
            made_count[target] += made_count.pop(pid)

    for aid, entry, pid in excel_execution:
        link = entry.catalog
        candidates = pdf_material.get((aid, link.construction_id, link.material_id), ()) if link else ()
        target = candidates[0] if not position_catalog and len(candidates) == 1 else pid
        if entry.stream == "rebar_shop":
            manufactured[target] += entry.amount
            made_count[target] += entry.details.get("quantity") or 0
        else:
            excel_install[target] += entry.amount
            install_count[target] += entry.details.get("quantity") or 0

    groups = defaultdict(list)
    if scope_rows:
        for group_id, member_id in db.execute(select(AlbumConstructionMember.group_id, AlbumConstructionMember.member_id)):
            groups[member_id].append(group_id)
    totals = defaultdict(float)
    for pid, aid, cid, weight, count in (rebar_install_rows(db) if installs is None else installs):
        if pid is not None:
            pid = pdf_position(pid)
            totals[pid] += weight
            install_count[pid] += count
        else:
            candidates = scope_rows.get((aid, cid)) or [
                key for gid in groups.get(cid, ()) for key in scope_rows.get((aid, gid), ())]
            if len(candidates) == 1:
                key = candidates[0]
            else:
                key = f"web:{aid}:{cid}"
                if key not in historical:
                    album = db.get(DrawingAlbum, aid) if aid else None
                    historical[key] = RebarPosition(id=key, album_id=aid, album=album,
                        album_code=album.code if album else None, construct="Монтаж без позиции",
                        planned_weight=None, source="web")
                    rows.append(historical[key])
            totals[key] += weight
            install_count[key] += count

    result = []
    for row in rows:
        pid = row.id
        plan = row.planned_weight
        if position_catalog and row.source == "workbook" and pid not in excel_plan:
            continue
        if row.album_id in published and not (isinstance(pid, str) and pid.startswith("rd:")):
            if not (position_catalog or manufactured[pid] or totals[pid] or excel_install[pid]):
                continue
            plan = None
        elif pid in excel_plan:
            plan = excel_plan[pid]
        elif row.source == "workbook" or (row.album_id in excel_albums and row.source == "import"):
            if not (manufactured[pid] or totals[pid] or excel_install[pid]):
                continue
            plan = None
        if (plan == row.planned_weight and row.installed_weight == round(totals[pid] + excel_install[pid], 3)
                and row.manufactured_weight == round(manufactured[pid], 3) and pid not in excel_count):
            row.manufactured_count, row.installed_count = made_count[pid], install_count[pid]
            result.append(row)
            continue
        attrs = {col.key: getattr(row, col.key) for col in RebarPosition.__table__.columns}
        attrs.update(album=row.album, section=row.section, material_type=row.material_type,
                     planned_weight=plan, installed_weight=round(totals[pid] + excel_install[pid], 3),
                     manufactured_weight=round(manufactured[pid], 3),
                     total_count=excel_count.get(pid, row.total_count))
        display = RebarPosition(**attrs)
        display.manufactured_count = made_count[pid]
        display.installed_count = install_count[pid]
        result.append(display)
    return result


def workbook_shop(db, start=None, end=None, **branch):
    """Historical shop operations for the same journal, filtered before pagination."""
    from .excel_history import workbook_entries
    entries = list(workbook_entries(db, ("rebar_shop",), start=start, end=end, **branch))
    ids = {row.catalog.position_id for _, row in entries if row.catalog and row.catalog.position_id}
    positions = {p.id: p for p in db.scalars(select(RebarPosition).where(RebarPosition.id.in_(ids)))} if ids else {}
    for album, row in entries:
        v = row.details
        pid = row.catalog.position_id if row.catalog else None
        p = positions.get(pid)
        yield ShopRecord(id=-row.id, record_date=row.record_date, position=p, position_id=pid,
                         album_code=album.code, construct=v["construct"], element=v["element"],
                         position_no=v["position"], diameter=v["diameter"], grade=v["grade"],
                         material_type_id=p.material_type_id if p else None, count=v["quantity"] or 0,
                         weight=row.amount, length=v["length"], linked=pid is not None, source="Excel")
