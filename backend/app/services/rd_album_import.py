"""Plan and apply a verified RD revision using the shared album catalog."""
from collections import Counter, defaultdict
from decimal import Decimal
from hashlib import sha256
import json
import logging
import sqlite3
from typing import Annotated
from math import isfinite
import re

from fastapi import HTTPException
from pydantic import BaseModel, Field, PositiveInt, field_validator, model_validator
from sqlalchemy import select

from ..models import (
    AlbumConstruction, AlbumMaterialItem, AlbumRdPublication, AlbumWorkItem, ConcreteStructure,
    DrawingAlbum, Material, MaterialType, RebarPosition, Unit, WorkType,
)
from ..rd import repository as rd
from ..rd.normalize import PROJECT_CODE, SHORT_ALBUM_CODE, amendment_revision, canon_cipher, canon_class
from ..rd.schemas import Group, TableKind
from ..rd.concrete_volume import reconciliation as concrete_reconciliation
from .album_pdf_plan import intersects, row_ids, scope_key
from .album_specialty_plan import plan_rows, unit_factor
from .catalog_identity import material_identity
from .excel_history import workbook_entries
from .rebar import GOST_REBAR_KG_PER_M, ensure_rebar_material, normalize_album_code
from .site_catalog import link_to_site, new_reference, normalize

MATERIALS = "materials"
WORKS = "works"
PLAN_MODEL = {MATERIALS: AlbumMaterialItem, WORKS: AlbumWorkItem}
QUANTITY = {MATERIALS: "planned_quantity", WORKS: "planned_volume"}
SAME_QUANTITY = "Позиция с таким объёмом уже сохранена"
REF_ID = {MATERIALS: "material_id", WORKS: "work_type_id"}
# Adapters convert extracted rows into plan quantities. Work choices never depend on PDF titles.
WORK_SPECS = {
    "spec_concrete": ("Бетон", "concrete", "м3", "material"),
    "spec_rebar": ("Арматура", "rebar", "кг", "material"),
    "spec_coupler": ("Муфты", "count", "шт", "material"),
    "spec_assembly": ("Каркасы", "count", "шт", "assembly"),
    "spec_embedded": ("Закладные", "count", "шт", "product"),
    "spec_anchor": ("Анкерные блоки", "count", "шт", "product"),
}
NUMBERED_SECTION = re.compile(r"секция\s+(\d+)", re.I)


class ManualQuantity(BaseModel):
    quantity: Decimal = Field(gt=0, le=1_000_000_000, max_digits=13, decimal_places=3, allow_inf_nan=False)
    reason: str = Field(min_length=1, max_length=300)

    @field_validator("reason")
    @classmethod
    def validate_reason(cls, value):
        value = value.strip()
        if not value:
            raise ValueError("Укажите источник количества")
        return value


class AuxiliaryWorkRule(BaseModel):
    source_id: PositiveInt
    factor: Decimal | None = Field(default=None, gt=0, le=1_000_000, max_digits=13, decimal_places=6, allow_inf_nan=False)
    manual: ManualQuantity | None = None

    @model_validator(mode="after")
    def one_measure(self):
        if (self.factor is None) == (self.manual is None):
            raise ValueError("Укажите коэффициент или ручной объём с основанием.")
        return self


class ImportOptions(BaseModel):
    concrete_work_id: int | None = Field(default=None, gt=0)
    rebar_work_id: int | None = Field(default=None, gt=0)
    replace_existing: bool = False
    restore_removed_works: bool = False
    auxiliary_work_rules: dict[PositiveInt, AuxiliaryWorkRule] | None = Field(default=None, max_length=2000)
    manual_quantities: dict[PositiveInt, ManualQuantity] | None = Field(default=None, max_length=2000)
    work_bindings: dict[PositiveInt, Annotated[list[PositiveInt], Field(max_length=30)]] | None = Field(
        default=None, max_length=2000,
    )


class ConfirmImport(ImportOptions):
    token: str = Field(pattern=r"^[a-f0-9]{64}$")


def digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def matching_codes(code):
    aliases = {canon_cipher(str(code or "")), canon_cipher(normalize_album_code(code) or "")} - {""}
    for candidate in tuple(aliases):
        if match := SHORT_ALBUM_CODE.fullmatch(candidate):
            aliases.add(match["short"])
    return aliases


def candidates(db, site_id, cipher):
    full = canon_cipher(cipher)
    suffix = PROJECT_CODE.fullmatch(full)
    aliases = matching_codes(cipher)
    if suffix:
        aliases.add(suffix["short"])
    return [
        album for album in db.scalars(select(DrawingAlbum).where(DrawingAlbum.site_id == site_id))
        if any(matching_codes(code) & aliases for code in [album.code, *(album.former_codes or [])])
    ]


def list_revisions(db, album):
    with rd.connection(initialized_rd()) as store:
        rows = store.execute("""
            SELECT r.id, r.filename, r.revision, r.status, r.reparse_of, d.cipher_norm
            FROM rd_revision r JOIN rd_document d ON d.id=r.document_id
            WHERE r.status IN ('review','committed')
                AND NOT EXISTS (SELECT 1 FROM rd_archived_revision a WHERE a.revision_id=r.id)
            ORDER BY r.id DESC
        """).fetchall()
    allowed = {cipher for cipher in {row["cipher_norm"] for row in rows}
               if {a.id for a in candidates(db, album.site_id, cipher)} == {album.id}}
    return [rd.revision_info(row) for row in rows if row["cipher_norm"] in allowed]


def initialized_rd():
    path = rd.root()
    rd.initialize(path)
    return path


def album_issue_rows(store, catalog, album, issue_id=None):
    rows = store.execute("""
        SELECT i.id, i.revision_id, i.code, i.sheet_no, i.pos, i.message, i.resolved,
               i.resolution_note, r.revision, d.cipher_norm
        FROM rd_issue i JOIN rd_revision r ON r.id=i.revision_id
        JOIN rd_document d ON d.id=r.document_id
        WHERE r.status='committed' AND i.severity='error' AND (? IS NULL OR i.id=?)
        ORDER BY i.resolved, r.id DESC, i.sheet_no, i.id
        """, (issue_id, issue_id)).fetchall()
    allowed = {cipher for cipher in {row["cipher_norm"] for row in rows}
               if {a.id for a in candidates(catalog, album.site_id, cipher)} == {album.id}}
    return [dict(row) for row in rows if row["cipher_norm"] in allowed]


def album_issues(catalog, album):
    with rd.connection(initialized_rd()) as store:
        return album_issue_rows(store, catalog, album)


def change_album_issue(catalog, album, issue_id, actor_id, *, note=None, close=False):
    with rd.connection(initialized_rd(), write=True) as store:
        rows = album_issue_rows(store, catalog, album, issue_id)
        if not rows:
            raise HTTPException(404, "Комментарий альбома не найден")
        row = rows[0]
        patch = {"resolution_note": row["resolution_note"] if close else note,
                 "resolved": 1 if close else row["resolved"]}
        before = {key: row[key] for key in patch}
        if before != patch:
            store.execute("UPDATE rd_issue SET resolution_note=?, resolved=? WHERE id=?",
                          (patch["resolution_note"], patch["resolved"], issue_id))
            rd.audit(store, row["revision_id"], actor_id,
                     "close_album_issue" if close else "edit_album_issue", issue_id, before, patch)
        return {**row, **patch}


def same_revision(publication, record):
    if not publication or publication.file_sha256 != record["file_sha256"]:
        return False
    saved_id = publication.options.get("rd_revision_id")
    # Before repeat drafts were supported, a PDF uniquely identified its original revision.
    return record["id"] == saved_id if saved_id is not None else record.get("reparse_of") is None


def approved_album_revisions(catalog, album, store):
    publication = catalog.get(AlbumRdPublication, album.id)
    applied_id = publication.options.get("rd_revision_id") if publication else None
    rows = store.execute("""
        SELECT r.id, r.file_sha256, r.revision, r.reparse_of, d.cipher_norm,
            (SELECT s.stamp_json FROM rd_sheet s WHERE s.revision_id=r.id AND s.sheet_no>0
             ORDER BY s.page_index LIMIT 1) AS stamp_json
        FROM rd_revision r JOIN rd_document d ON d.id=r.document_id
        WHERE r.status='committed' AND (
            r.id=? OR (? IS NULL AND r.reparse_of IS NULL AND r.file_sha256=?)
            OR NOT EXISTS (SELECT 1 FROM rd_archived_revision a WHERE a.revision_id=r.id))
        ORDER BY r.id DESC
        """, (applied_id, applied_id, publication.file_sha256 if publication else None)).fetchall()
    allowed = {}
    target = NUMBERED_SECTION.fullmatch(normalize(album.section.name)) if album.section else None
    for row in rows:
        cipher = row["cipher_norm"]
        if publication and cipher != publication.cipher_norm:
            continue
        if cipher not in allowed:
            owner = catalog.scalar(select(AlbumRdPublication.album_id).where(AlbumRdPublication.cipher_norm == cipher))
            allowed[cipher] = (owner in (None, album.id)
                               and {a.id for a in candidates(catalog, album.site_id, cipher)} == {album.id})
        if not allowed[cipher]:
            continue
        section = json.loads(row["stamp_json"]).get("section") if row["stamp_json"] else None
        actual = NUMBERED_SECTION.fullmatch(normalize(section))
        if not (actual and target and int(actual[1]) != int(target[1])):
            yield row


def rebar_status(db, album):
    publication = db.get(AlbumRdPublication, album.id)
    with rd.connection(initialized_rd()) as store:
        for revision in approved_album_revisions(db, album, store):
            has_rebar = store.execute("""
                SELECT 1 FROM rd_item i JOIN rd_table t ON t.id=i.table_id
                JOIN rd_sheet s ON s.id=t.sheet_id WHERE s.revision_id=? AND t.kind='spec_rebar' LIMIT 1
                """, (revision["id"],)).fetchone()
            if has_rebar:
                return "check_transfer" if same_revision(publication, dict(revision)) else "ready"
    return "not_found"


def album_sketches(db, album):
    with rd.connection(initialized_rd()) as store:
        for revision in approved_album_revisions(db, album, store):
            rows = store.execute("""
                SELECT d.id, d.pos, d.variant_idx, s.sheet_no, s.title, r.revision, s.id AS sheet_id,
                    d.payload_json, i.detail_id IS NOT NULL AS has_image
                FROM rd_detail d LEFT JOIN rd_detail_image i ON i.detail_id=d.id
                JOIN rd_sheet s ON s.id=d.sheet_id JOIN rd_revision r ON r.id=s.revision_id
                WHERE r.id=? ORDER BY s.page_index, d.id
                """, (revision["id"],)).fetchall()
            if rows:
                result = []
                for row in rows:
                    item = dict(row)
                    item["params"] = json.loads(item.pop("payload_json")).get("params", {})
                    result.append(item)
                return result
    return []


def _import_revision(store, revision_id, allow_archived):
    record = rd.revision(store, revision_id)
    if not record:
        raise HTTPException(404, "Ревизия РД не найдена")
    if record["status"] != "committed":
        raise HTTPException(409, "Сначала примите все листы и завершите проверку РД")
    if record["archived"] and not allow_archived:
        raise HTTPException(409, "Ревизия в архиве. Верните её из архива перед переносом.")
    sheets = rd.sheets(store, revision_id)
    stamp_section = next((section for sheet in sheets if sheet["sheet_no"] > 0
                          and (section := json.loads(sheet["stamp_json"]).get("section")) is not None), None)
    return dict(record, stamp_section=stamp_section), sheets


def revision_for_import(revision_id):
    with rd.connection(initialized_rd()) as store:
        record, _ = _import_revision(store, revision_id, False)
    return record


def source_snapshot(revision_id, *, allow_archived=False):
    # The archive is immutable after review. No PDF extraction runs in this request.
    with rd.connection(initialized_rd()) as store:
        record, sheets = _import_revision(store, revision_id, allow_archived)
        source = []
        tables = []
        for sheet in sheets:
            for table in rd.sheet_tables(store, sheet["id"]):
                tables.append({"id": table["id"], "sheet_no": sheet["sheet_no"], "kind": table["kind"],
                               "title": table["title_raw"]})
                source.extend((sheet["sheet_no"], table["kind"], {**row, "table_id": table["id"]})
                              for row in table["rows"])
        return dict(record, tables=tables), source


def units_match(unit, family):
    if family == "count":
        return 1 if unit and normalize(unit.name).rstrip(".") in ("шт", "штучная") else None
    return unit_factor(unit, family)


def auxiliary_unit(name):
    key = re.sub(r"[\s.^]", "", normalize(name)).translate(str.maketrans("m²³", "м23"))
    aliases = {"мп": "м.п.", "штучная": "шт"}
    known = {"м2", "м3", "м", "шт", "кг", "т", "л"}
    return aliases.get(key, key if key in known else normalize(name))


def integer_or_none(value):
    return int(value) if value and str(value).isdecimal() else None


def before(item, kind):
    if not item:
        return None
    return {
        "id": item.id, "ref_id": getattr(item, REF_ID[kind]), "unit_id": item.unit_id,
        "scope_id": item.construction_id, "quantity": str(getattr(item, QUANTITY[kind])),
        "note": item.note, "active": getattr(item, "is_active", True),
    }


def normalized_quantity(value):
    amount = Decimal(value)
    if amount < 0 or not isfinite(float(amount)) or amount > Decimal("1e12"):
        raise HTTPException(422, "Некорректное проектное количество в РД")
    return amount


def eligible_rows(source):
    def key(sheet, kind, row, field):
        # Equipment systems and per-element beam schedules number positions independently.
        scoped = kind == TableKind.spec_network or kind == TableKind.spec_rebar and row.get("assembly_count_required")
        return sheet, kind, row.get("element_mark") if scoped else None, row[field]

    blocked_marks = {key(sheet, kind, row, "pos") for sheet, kind, row in source
                     if row.get("group") != Group.materials and (row["uncertain"] or row["length_variable"]
                         or (row.get("assembly_count_required") and not row.get("assembly_count"))
                         or (row.get("volume_needs_basis") and not row.get("volume_basis")))}
    for sheet, kind, row in source:
        if (row["verified"] and row.get("group") != Group.materials
                and not (row.get("assembly_count_required") and not row.get("assembly_count"))
                and not (row.get("volume_needs_basis") and not row.get("volume_basis"))
                and key(sheet, kind, row, "pos") not in blocked_marks
                and key(sheet, kind, row, "parent_pos") not in blocked_marks):
            yield sheet, kind, row


SHOP_POSITION_SOURCE = "rd_pdf"


def assembly_parents(accepted):
    parents = defaultdict(list)
    for sheet, kind, row in accepted:
        if (kind in (TableKind.spec_rebar, TableKind.spec_assembly)
                and row["group"] == Group.assembly and not row["parent_pos"]):
            # A parent printed in the frame table describes only that table's parts.
            table_id = row["table_id"] if kind == TableKind.spec_assembly else None
            parents[sheet, scope_key(row["pos"]), table_id].append(row)
    return parents


def shop_positions(source):
    """Adapt verified piece specifications, separately from the mass-only album plan."""
    accepted = list(eligible_rows(source))
    parents = assembly_parents(accepted)

    result = {}
    for sheet, kind, row in accepted:
        if (kind not in ("spec_rebar", "spec_assembly") or not row["steel_class"] or not row["diameter_mm"]
                or not row["length_mm"] or row["length_is_total"] or row["qty"] is None
                or normalize(row["unit"]).rstrip(".") != "шт"):
            continue
        qty = normalized_quantity(row["qty"])
        if not qty:
            continue
        grade, diameter = canon_class(row["steel_class"]), row["diameter_mm"]
        length = row["length_mm"] / 1000
        mass = Decimal(row["mass_unit_kg"]) if row["mass_unit_kg"] is not None else None
        if mass is not None and mass > 0 and isfinite(float(mass / Decimal(str(length)))):
            # This source sometimes declares specific mass directly for Ø10.
            kg_m = float(mass if diameter == 10 and mass == Decimal("0.623") else mass / Decimal(str(length)))
        else:
            kg_m = GOST_REBAR_KG_PER_M.get(diameter)
        if kg_m is None:
            continue

        mark, pos, total = row["element_mark"], row["pos"], qty * (row.get("assembly_count") or 1)
        if parent := row["parent_pos"]:
            pos = f"{parent}/{pos}"
            key = (sheet, scope_key(parent))
            matches = parents[*key, None] + parents[*key, row["table_id"]]
            matches = [p for p in matches if p["qty"] is not None and normalize(p["unit"]).rstrip(".") == "шт"]
            total = None
            if len(matches) == 1:
                mark = mark or matches[0]["element_mark"]
                total = normalized_quantity(qty * Decimal(matches[0]["qty"]) * (matches[0].get("assembly_count") or 1))
        construct = mark or "Арматурные детали"
        if len(pos) > 32 or len(construct) > 255 or len(grade) > 16:
            continue
        # A specification with the same dimensions and unit mass is one catalogue option.
        key = (construct, mark, pos, diameter, grade, length, round(kg_m, 6))
        if key not in result:
            result[key] = {"construct": construct, "element": mark, "position_no": pos,
                           "diameter": diameter, "grade": grade, "length": length,
                           "weight_per_meter": key[-1], "total_count": float(total) if total is not None else None}
        else:
            current = result[key]["total_count"]
            if total is not None and current is not None:
                result[key]["total_count"] = current + float(total)
            else:
                result[key]["total_count"] = None
    return list(result.values())


def bind_shop_positions(db, album, positions):
    def identity(row):
        return tuple(row[field] for field in fields)

    fields = ("construct", "element", "position_no", "diameter", "grade", "length", "weight_per_meter")
    existing = {}
    for position in db.scalars(select(RebarPosition).where(
            RebarPosition.album_id == album.id, RebarPosition.source == SHOP_POSITION_SOURCE).order_by(RebarPosition.id)):
        position.is_active = False
        existing.setdefault(tuple(getattr(position, field) for field in fields), position)
    types = {}
    for row in positions:
        position = existing.get(identity(row))
        if position is None:
            position = RebarPosition(album_id=album.id, source=SHOP_POSITION_SOURCE, **row)
            db.add(position)
        key = (row["diameter"], row["grade"])
        if key not in types:
            types[key] = ensure_rebar_material(db, *key, row["weight_per_meter"]).id
        position.album_code = album.code
        position.section_id = album.section_id
        position.material_type_id = types[key]
        position.total_count = row["total_count"]
        position.is_active = True


def backfill_published_shop_positions(db):
    """Restore positions from the exact published archive without altering the plan."""
    path = rd.root()
    if not (path / "rd.sqlite3").is_file():
        return
    publications = list(db.scalars(select(AlbumRdPublication).join(
        DrawingAlbum, DrawingAlbum.id == AlbumRdPublication.album_id
    ).where(DrawingAlbum.is_active.is_(True))))
    for publication in publications:
        if publication.options.get("shop_positions_synced"):
            continue
        try:
            with rd.connection(path) as store:
                archived = store.execute("""
                    SELECT r.id FROM rd_revision r JOIN rd_document d ON d.id=r.document_id
                    WHERE r.file_sha256=? AND d.cipher_norm=? AND r.status='committed'
                      AND (r.id=? OR (? IS NULL AND r.reparse_of IS NULL))
                """, (publication.file_sha256, publication.cipher_norm,
                      publication.options.get("rd_revision_id"), publication.options.get("rd_revision_id"))).fetchone()
            if archived is None:
                continue
            _, source = source_snapshot(archived["id"], allow_archived=True)
            positions = shop_positions(source)
        except (sqlite3.Error, HTTPException, ValueError):
            logging.getLogger(__name__).warning(
                "Не удалось восстановить детали РД для альбома %s", publication.album_id, exc_info=True)
            continue
        bind_shop_positions(db, db.get(DrawingAlbum, publication.album_id), positions)
        publication.options = {**publication.options, "shop_positions_synced": True}
        db.flush()


def source_rows(source, *, catalog_only=False):
    construction = {}
    rows = {}
    excluded = Counter()
    accepted = list(eligible_rows(source))
    excluded["uncertain"] = len(source) - len(accepted)

    def add(family, scope, name, value, unit, row, note=None, steel=None):
        if catalog_only:
            # The catalog describes the material, not the planned amount.
            value = Decimal(1)
        elif value is None:
            excluded["missing_amount"] += 1
            return
        amount = normalized_quantity(value)
        key = (family, scope, material_identity(name), unit)
        output = rows.setdefault(key, {
            "family": family, "scope": scope, "name": name, "amount": Decimal(0), "unit": unit,
            "steel": steel, "notes": set(), "source_ids": [], "parts": [],
        })
        output["amount"] += amount
        output["source_ids"].append(row["id"])
        output["parts"].append((row["table_id"], row["id"], amount))
        if note:
            output["notes"].add(note)

    for _, kind, row in accepted:
        pos, parent = row["pos"], row["parent_pos"]
        if kind == "spec_concrete":
            key = scope_key(pos)
            name = re.split(r"\s*Бетон", row["name"], 1, flags=re.I)[0].strip() or pos
            construction.setdefault(key, {"designation": pos, "name": name})
            if row["concrete_class"]:
                volume = row.get("volume_total_m3") if row.get("volume_basis") else row["volume_m3"]
                add("concrete", key, f"Бетон {row['concrete_class']}", volume, "м3",
                    row, row["concrete_grade"])
            else:
                excluded["missing_material"] += 1
        elif kind == "spec_rebar":
            scope = row["element_mark"]
            key = scope_key(scope)
            if scope:
                construction.setdefault(key, {"designation": scope, "name": scope})
            if parent:
                excluded["assembly_detail"] += 1
            elif row["steel_class"] and row["diameter_mm"]:
                steel = (canon_class(row["steel_class"]), row["diameter_mm"])
                mass = row["mass_total_kg"]
                if mass is not None:
                    mass = Decimal(mass) * (row.get("assembly_count") or 1)
                add("rebar", key, f"Арматура {steel[0]} Ø{steel[1]}", mass, "кг", row, steel=steel)
            elif row["group"] == "Сборочные единицы":
                add("rebar", key, f"Арматурная деталь {pos}", row["mass_total_kg"], "кг", row)
            else:
                excluded["missing_material"] += 1
        elif kind in ("spec_aux", "spec_network"):
            unit = auxiliary_unit(row["unit"])
            if unit and len(unit) <= 32:
                add("aux", "", row["name"], row["qty"], unit, row, row["note"])
            else:
                excluded["missing_amount"] += 1
        elif kind == "spec_assembly":
            if parent:
                excluded["assembly_detail"] += 1
        elif kind == "spec_coupler" and row["diameter_mm"]:
            add("count", "", f"Муфта {pos} Ø{row['diameter_mm']}", row["qty"], "шт", row)
        elif kind in ("spec_embedded", "spec_anchor"):
            if parent:
                label = "Закладная" if kind == "spec_embedded" else "Анкерный блок"
                add("count", "", f"{label} {parent} · {pos}: {row['name']}", row["qty"], "шт", row)
            else:
                excluded["missing_amount"] += 1
    return construction, list(rows.values()), {k: v for k, v in excluded.items() if v}


def add_accepted_sheet_materials(db, tables, sheet_no):
    """Register new confirmed material references without publishing any quantities."""
    source = [(sheet_no, table["kind"], {**row, "table_id": table["id"]})
              for table in tables for row in table["rows"]]
    _, proposals, _ = source_rows(source, catalog_only=True)
    if not proposals:
        return []
    material_names = defaultdict(list)
    for ref in db.scalars(select(Material)):
        material_names[material_identity(ref.name)].append(ref)
    steel_types = defaultdict(list)
    for mt in db.scalars(select(MaterialType).where(MaterialType.is_rebar.is_(True))):
        steel_types[canon_class(mt.grade or ""), mt.diameter].append(mt)
    existing_types = {ref.material_type_id for refs in material_names.values() for ref in refs}
    units = list(db.scalars(select(Unit).order_by(Unit.id)))
    expected_units = defaultdict(set)
    for proposal in proposals:
        expected_units[material_identity(proposal["name"])].add(auxiliary_unit(proposal["unit"]))
    created = []
    for proposal in proposals:
        name, label, steel = proposal["name"], proposal["unit"], proposal["steel"]
        key = material_identity(name)
        if (len(name) > 255 or len(expected_units[key]) != 1 or material_names[key]
                or proposal["amount"] <= 0):
            continue
        types = steel_types[steel] if steel else []
        if len(types) > 1 or (types and types[0].id in existing_types):
            continue
        exact_units = [unit for unit in units if auxiliary_unit(unit.name) == auxiliary_unit(label)]
        unit = next((unit for unit in exact_units if unit.is_active), None)
        if unit is None:
            if exact_units:
                continue  # Keep the existing catalog entry and surface the conflict at transfer.
            unit = Unit(name=label)
            db.add(unit)
            db.flush()
            units.append(unit)
        ref = new_reference(db, MATERIALS, name, unit.id)
        if steel:
            mt = types[0] if types else ensure_rebar_material(db, steel[1], steel[0])
            ref.material_type_id = mt.id
            existing_types.add(mt.id)
        material_names[key].append(ref)
        created.append(ref.id)
    return created


def work_sources(record, source, proposals, construction):
    """Return per-table work measures and the portions backed by a material plan."""
    entries = {}
    for table in record["tables"]:
        if table["kind"] in WORK_SPECS:
            label, family, unit, adapter = WORK_SPECS[table["kind"]]
            entries[table["id"]] = {**table, "label": label, "family": family, "unit": unit,
                                    "adapter": adapter, "parts": []}

    def add(entry, scope, row_id, amount):
        if amount > 0:
            entry["parts"].append((scope, row_id, amount))

    for proposal in proposals:
        for table_id, row_id, amount in proposal["parts"]:
            spec = entries.get(table_id)
            if spec and spec["adapter"] == "material":
                add(spec, proposal["scope"], row_id, amount)

    accepted = list(eligible_rows(source))
    for _, kind, row in accepted:
        if kind == "spec_concrete" and not row["concrete_class"] and row.get("volume_basis") and row.get("volume_total_m3") is not None:
            entry = entries.get(row["table_id"])
            if entry:
                add(entry, scope_key(row["pos"]), row["id"], normalized_quantity(row["volume_total_m3"]))
    assemblies = assembly_parents(accepted)
    references = defaultdict(set)
    for sheet, kind, row in accepted:
        if kind == "spec_assembly":
            mark = row["parent_pos"] or (row["pos"] if row["group"] == Group.assembly else None)
            if mark:
                references[sheet, scope_key(mark)].add(row["table_id"])

    for key, ids in references.items():
        if len(ids) != 1:
            continue
        table_id, = ids
        parents = assemblies[*key, None] + assemblies[*key, table_id]
        if len(parents) == 1:
            row, = parents
            if row["qty"] is not None and normalize(row["unit"]).rstrip(".") == "шт":
                add(entries[table_id], scope_key(row["element_mark"]), row["id"], normalized_quantity(row["qty"]))

    for _, kind, row in accepted:
        entry = entries.get(row["table_id"])
        if (entry and entry["adapter"] == "product" and not row["parent_pos"] and row["qty"] is not None
                and normalize(row["unit"]).rstrip(".") == "шт"):
            scope = scope_key(row["pos"])
            construction.setdefault(scope, {"designation": row["pos"], "name": row["name"]})
            add(entry, scope, row["id"], normalized_quantity(row["qty"]))
    return entries


def add_manual_quantities(specs, manual):
    for table_id, value in manual.items():
        entry = specs.get(table_id)
        if not entry or entry["parts"]:
            raise HTTPException(422, "Ручной объём доступен только для спецификации без подтверждённого объёма.")
        if entry["family"] == "count" and value.quantity != value.quantity.to_integral_value():
            raise HTTPException(422, "Количество в штуках должно быть целым.")
        entry["parts"].append(("", f"manual:{table_id}", value.quantity))
        entry["manual"] = value


def work_factor(work, family, *, legacy=False):
    if not work or not work.is_active or work.is_shop or not work.unit or not work.unit.is_active:
        return None
    if (work.is_concrete and family != "concrete") or (work.is_rebar and family != "rebar"):
        return None
    if legacy and not getattr(work, f"is_{family}"):
        return None
    return units_match(work.unit, family)


def publication_revision(publication):
    if not publication or integer_or_none(publication.revision) != 0:
        return publication.revision if publication else None
    with rd.connection(initialized_rd()) as store:
        source = store.execute("""
            SELECT r.filename FROM rd_revision r JOIN rd_document d ON d.id=r.document_id
            WHERE r.file_sha256=? AND d.cipher_norm=? AND r.status='committed'
              AND (r.id=? OR (? IS NULL AND r.reparse_of IS NULL)) LIMIT 1
        """, (publication.file_sha256, publication.cipher_norm,
              publication.options.get("rd_revision_id"), publication.options.get("rd_revision_id"))).fetchone()
    return amendment_revision(source["filename"], publication.revision) if source else publication.revision


def validate_target(db, album, record, *, allow_older=False):
    def fail(message):
        raise HTTPException(409, message)

    cipher = record["cipher_norm"]
    if len(cipher) > 64:
        fail("Шифр превышает размер поля альбома")
    publication = db.get(AlbumRdPublication, album.id)
    owner = db.scalar(select(AlbumRdPublication).where(AlbumRdPublication.cipher_norm == cipher))
    if owner and owner.album_id != album.id:
        fail("Комплект уже связан с другим альбомом")
    if {a.id for a in candidates(db, album.site_id, cipher)} != {album.id}:
        fail("Шифр РД должен однозначно совпадать с текущим или прежним шифром открытого альбома")
    if publication and publication.cipher_norm != cipher:
        fail("С этим альбомом уже связан другой комплект РД")
    source_section = NUMBERED_SECTION.fullmatch(normalize(record["stamp_section"]))
    target_section = NUMBERED_SECTION.fullmatch(normalize(album.section.name)) if album.section else None
    if source_section and target_section and int(source_section[1]) != int(target_section[1]):
        fail("Номер секции в штампе РД отличается от секции альбома")
    old = integer_or_none(publication_revision(publication)) if not allow_older else None
    new = integer_or_none(record["revision"])
    if not allow_older and old is not None and new is not None and new < old:
        fail(f"Более новая ревизия уже сохранена в альбоме (сохранённая: {old:02d}, выбрана: {new:02d}).")
    return publication


def resolve_import_album(db, record, *, album_id=None, allow_older=False):
    if album_id is None:
        sites = db.scalars(select(DrawingAlbum.site_id).where(DrawingAlbum.is_active.is_(True)).distinct()).all()
        matches = [a for site in sites for a in candidates(db, site, record["cipher_norm"]) if a.is_active]
        if len(matches) != 1:
            raise HTTPException(409, "По шифру РД не найден единственный действующий альбом. Откройте альбом в «Древе объекта».")
        album = matches[0]
    else:
        album = db.get(DrawingAlbum, album_id)
        if not album:
            raise HTTPException(404, "Альбом РД не найден")
        if not album.is_active:
            raise HTTPException(409, "Альбом неактивен")
    validate_target(db, album, record, allow_older=allow_older)
    return album


def sheet_work_context(db, revision_id, sheet_id, album_id=None):
    """Resolve an active target using the same catalogue rules as PDF import."""
    with rd.connection(initialized_rd()) as store:
        revision = rd.revision(store, revision_id)
        if not revision:
            raise HTTPException(404, "Ревизия РД не найдена")
        if revision["status"] not in ("review", "committed") or revision["archived"]:
            raise HTTPException(409, "Лист доступен для работ после разбора, пока ревизия не в архиве")
        sheets = rd.sheets(store, revision_id)
    sheet = next((s for s in sheets if s["id"] == sheet_id), None)
    if sheet is None:
        raise HTTPException(404, "Лист не относится к этой ревизии")
    stamp = json.loads(sheet["stamp_json"])
    if stamp["cipher_norm"] and stamp["cipher_norm"] != revision["cipher_norm"]:
        raise HTTPException(409, "Шифр листа не совпадает с шифром комплекта РД")
    first = next((s for s in sheets if s["sheet_no"] > 0), None)
    record = dict(revision, stamp_section=json.loads(first["stamp_json"]).get("section") if first else None)

    album = resolve_import_album(db, record, album_id=album_id, allow_older=True)
    source = {"revision_id": revision_id, "revision": revision["revision"], "cipher": revision["cipher_norm"],
              "file_sha256": revision["file_sha256"], "page": sheet["page_index"] + 1,
              "label": stamp.get("sheet_label") or (str(sheet["sheet_no"]) if sheet["sheet_no"] > 0 else None),
              "title": sheet["title"]}
    return album, source


def same_work_sheet(left, right):
    return ((left["file_sha256"], left["page"]) == (right["file_sha256"], right["page"])
            or bool(left["label"] and left["cipher"] == right["cipher"] and left["label"] == right["label"]))




def auxiliary_sources(record, source):
    sheets = {table["id"]: table.get("sheet_label") or table["sheet_no"] for table in record["tables"]}
    return {
        row["id"]: {"id": row["id"], "table_id": row["table_id"], "sheet": sheets[row["table_id"]],
                    "pos": row["pos"], "name": row["name"], "qty": str(row["qty"]),
                    "unit": auxiliary_unit(row["unit"]), "note": row["note"]}
        for _, kind, row in eligible_rows(source)
        if kind == "spec_aux" and row["qty"] is not None and Decimal(row["qty"]) > 0
        and 0 < len(auxiliary_unit(row["unit"])) <= 32
    }


def auxiliary_work_available(ref):
    return bool(ref and ref.is_active and ref.unit and ref.unit.is_active)


def auxiliary_work_matches(ref, unit):
    return auxiliary_work_available(ref) and auxiliary_unit(ref.unit.name) == unit


def work_choice(ref):
    available = auxiliary_work_available(ref)
    return {"id": ref.id, "name": ref.name, "unit": ref.unit.name,
            "is_concrete": ref.is_concrete, "is_rebar": ref.is_rebar, "is_shop": ref.is_shop,
            "auxiliary_available": available,
            "auxiliary_unit": auxiliary_unit(ref.unit.name) if available else None}


def work_options(db, album, record, source):
    publication = validate_target(db, album, record)
    construction, proposals, _ = source_rows(source)
    entries = work_sources(record, source, proposals, construction)
    refs = list(db.scalars(select(WorkType).where(WorkType.is_active.is_(True)).order_by(WorkType.name, WorkType.id)))
    auxiliary = list(auxiliary_sources(record, source).values())
    units = {row["unit"] for row in auxiliary}
    aux_by_unit = {unit: [ref.id for ref in refs if auxiliary_work_matches(ref, unit)] for unit in units}
    aux_ids = {ref.id for ref in refs if auxiliary and auxiliary_work_available(ref)}
    return {
        "auxiliary_sources": [row | {"work_ids": aux_by_unit[row["unit"]]} for row in auxiliary],
        "sources": [{k: v for k, v in entry.items() if k not in ("family", "adapter", "parts")} | {
            "quantity": str(sum(part[2] for part in entry["parts"])),
            "manual_allowed": not entry["parts"],
            "work_ids": [ref.id for ref in refs if work_factor(ref, entry["family"])],
        } for entry in entries.values()],
        "works": [work_choice(ref)
                  for ref in refs if ref.unit and (ref.id in aux_ids or any(work_factor(ref, family)
                      for family in {entry["family"] for entry in entries.values()}))],
        "options": publication.options if publication else {},
        "same_file": bool(same_revision(publication, record)),
    }


def create_work(db, album, record, source, table_id, name, counts_in_summary=False, manual_quantity=None,
                auxiliary_source_id=None):
    validate_target(db, album, record)
    if auxiliary_source_id is not None:
        row = auxiliary_sources(record, source).get(auxiliary_source_id)
        if not row or row["table_id"] != table_id or counts_in_summary or manual_quantity is not None:
            raise HTTPException(422, "Выберите подтверждённую строку вспомогательных материалов.")
        entry = {"family": "aux", "unit": row["unit"]}
        match_work = lambda ref: auxiliary_work_matches(ref, entry["unit"])
        match_unit = lambda unit: auxiliary_unit(unit.name) == entry["unit"]
    else:
        construction, proposals, _ = source_rows(source)
        specs = work_sources(record, source, proposals, construction)
        if manual_quantity:
            add_manual_quantities(specs, {table_id: manual_quantity})
        entry = specs.get(table_id)
        if not entry or not entry["parts"]:
            raise HTTPException(422, "В спецификации нет подтверждённого количества для работы")
        if counts_in_summary and entry["family"] not in ("concrete", "rebar"):
            raise HTTPException(422, "Этот вид работ нельзя учитывать в своде бетона или арматуры")
        match_work = lambda ref: work_factor(ref, entry["family"])
        match_unit = lambda unit: units_match(unit, entry["family"]) == 1
    name = " ".join(name.split())
    if not name:
        raise HTTPException(422, "Введите название вида работ")
    matches = [ref for ref in db.scalars(select(WorkType)) if normalize(ref.name) == normalize(name)]
    if matches:
        if len(matches) != 1 or not match_work(matches[0]):
            raise HTTPException(409, "Такое название уже есть в справочнике. Проверьте единицу и статус работы.")
        if counts_in_summary and not getattr(matches[0], f"is_{entry['family']}"):
            raise HTTPException(409, "Работа с таким названием уже есть, но не учитывается в своде. Выберите её или измените название.")
        return matches[0], False
    units = list(db.scalars(select(Unit).order_by(Unit.id)))
    unit = next((u for u in units if u.is_active and match_unit(u)), None)
    if not unit:
        if any(u.name == entry["unit"] or (entry["family"] == "aux" and match_unit(u)) for u in units):
            raise HTTPException(409, f"Единица «{entry['unit']}» неактивна")
        unit = Unit(name=entry["unit"])
        db.add(unit)
        db.flush()
    work = new_reference(db, WORKS, name, unit.id)
    if counts_in_summary:
        setattr(work, f"is_{entry['family']}", True)
    link_to_site(db, WORKS, album.site_id, work.id)
    return work, True


def normalized_bindings(options, publication, record):
    bindings = options.work_bindings
    if bindings is None:
        # Older clients may omit the field when reopening a saved revision.
        bindings = publication.options.get("work_bindings", {}) if (
            same_revision(publication, record)) else {}
    return {int(k): sorted(set(v)) for k, v in bindings.items() if v}


def normalized_manual(options, publication, record):
    if options.manual_quantities is not None:
        return options.manual_quantities
    saved = publication.options.get("manual_quantities", {}) if (
        same_revision(publication, record)) else {}
    return {int(k): ManualQuantity.model_validate(value) for k, value in saved.items()}


def manual_json(manual):
    return {str(k): value.model_dump(mode="json") for k, value in sorted(manual.items())}


def normalized_auxiliary_rules(options, publication, record):
    if options.auxiliary_work_rules is not None:
        return options.auxiliary_work_rules
    saved = publication.options.get("auxiliary_work_rules", {}) if same_revision(publication, record) else {}
    return {int(k): AuxiliaryWorkRule.model_validate(value) for k, value in saved.items()}


def auxiliary_rules_json(rules):
    return {str(k): value.model_dump(mode="json", exclude_none=True) for k, value in sorted(rules.items())}


def removed_work_scopes(publication):
    options = (publication.options or {}) if publication else {}
    return {tuple(key) for key in options.get("removed_work_scopes", [])}


def remember_removed_works(publication, items):
    removed = removed_work_scopes(publication)
    removed.update((item.work_type_id, scope_key(item.construction.designation if item.construction else None))
                   for item in items)
    publication.options = {**publication.options, "removed_work_scopes": sorted(removed)}


def prepare(db, album, record, source, options):
    publication = validate_target(db, album, record)
    same_mapping = publication and all(publication.options.get(k) == getattr(options, k)
                                       for k in ("concrete_work_id", "rebar_work_id"))
    bindings = normalized_bindings(options, publication, record)
    manual = normalized_manual(options, publication, record)
    aux_rules = normalized_auxiliary_rules(options, publication, record)
    construction, proposals, excluded = source_rows(source)
    fabrication = shop_positions(source)
    shop_refresh = bool(fabrication and publication and not publication.options.get("shop_positions_synced"))
    specs = work_sources(record, source, proposals, construction)
    add_manual_quantities(specs, manual)
    if any(not bindings.get(table_id) for table_id in manual):
        raise HTTPException(422, "Выберите вид работ для введённого количества.")
    restore = options.restore_removed_works and bool(removed_work_scopes(publication))
    removed_works = set() if restore else removed_work_scopes(publication)
    same_publication = (not restore and same_mapping and publication.options.get("work_bindings", {}) == {str(k): v for k, v in bindings.items()}
            and publication.options.get("manual_quantities", {}) == manual_json(manual)
            and publication.options.get("auxiliary_work_rules", {}) == auxiliary_rules_json(aux_rules)
            and same_revision(publication, record)
            and (not options.replace_existing or publication.options.get("replace_existing")))
    has_auxiliary = any(p["family"] == "aux" for p in proposals)
    if (same_publication and not shop_refresh and not bindings and not (has_auxiliary or aux_rules)
            and "pdf_plan_rows" in publication.options):
        return {"already_applied": True, "rows": [], "excluded": {}, "issues": [],
                "can_apply": False, "counts": {}, "token": None}

    nodes = defaultdict(list)
    for node in db.scalars(select(AlbumConstruction).where(AlbumConstruction.album_id == album.id)):
        nodes[scope_key(node.designation)].append(node)
    material_names = defaultdict(list)
    for material in db.scalars(select(Material)):
        material_names[material_identity(material.name)].append(material)
    steel_types = defaultdict(list)
    for mt in db.scalars(select(MaterialType).where(MaterialType.is_rebar.is_(True))):
        steel_types[canon_class(mt.grade or ""), mt.diameter].append(mt)
    units = list(db.scalars(select(Unit).order_by(Unit.id)))
    inactive_units = {unit.name for unit in units if not unit.is_active}
    existing = {kind: {(item.construction_id, getattr(item, REF_ID[kind])): item
                        for item in db.scalars(select(model).where(model.album_id == album.id))}
                for kind, model in PLAN_MODEL.items()}
    managed = {(m["kind"], m["id"]): m["hash"] for m in publication.managed} if publication else {}
    book = list(workbook_entries(db, ("concrete_plan", "rebar_plan"), album_id=album.id))
    original_rebar = list(db.scalars(select(RebarPosition).where(
        RebarPosition.album_id == album.id, RebarPosition.is_active.is_(True),
        RebarPosition.planned_weight > 0,
    )))
    original_concrete = list(db.scalars(select(ConcreteStructure).where(
        ConcreteStructure.album_id == album.id, ConcreteStructure.is_active.is_(True), ConcreteStructure.volume > 0,
    )))
    specialty_plans = {kind: [(p, ref) for _, p, ref, _ in plan_rows(db, kind, pdf_only=False, album_ids=[album.id])]
                       for kind in ("concrete", "rebar")}
    rows, issues, touched = [], [], set()
    if publication and any(kind == TableKind.spec_concrete and row.get("group") != Group.materials
                           and row.get("volume_needs_basis") and not row.get("volume_basis")
                           for _, kind, row in source):
        issues.append("Подтвердите основание объёма для неоднозначных бетонных позиций перед обновлением плана: "
                      "иначе существующие объёмы могут быть исключены.")

    for key, info in construction.items():
        matches = nodes[key]
        if len(matches) > 1 or (matches and matches[0].is_group):
            issues.append(f"Обозначение {info['designation']} занято группой или несколькими конструкциями.")
            continue
        if len(info["designation"]) > 64 or len(info["name"]) > 255:
            issues.append("Наименование или обозначение конструкции слишком длинное.")
            continue
        current = matches[0] if matches else None
        rows.append({"kind": "constructions", "action": "skip" if current else "create",
                     "name": info["name"], "scope": info["designation"], "scope_key": key,
                     "scope_id": current.id if current else None, "before": current.name if current else None})

    def plan(kind, proposal, ref, unit, factor, reason=None, steel_type_id=None, excel_overlaps=None):
        key = proposal["scope"]
        node = nodes[key][0] if len(nodes[key]) == 1 else None
        current = existing[kind].get((node.id if node else None, ref.id)) if ref and (node or not key) else None
        old_state = before(current, kind)
        amount = proposal["amount"] / factor
        note = " · ".join(sorted(proposal["notes"])) or None
        if current:
            touched.add((kind, current.id))
        if kind == WORKS and current and current.rd_sheet_sources:
            reason = "Объём сохранён: по этой позиции есть ручные работы с листов РД."
        if kind == WORKS and current is None and (ref.id, key) in removed_works:
            reason = "Позиция исключена вручную. Для возврата разрешите восстановление удалённых работ из РД."
        if not reason and current and current.unit_id != unit.id:
            message = f"Единица существующей позиции «{proposal['name']}» отличается от справочника."
            issues.append(message)
            return "skip", message
        if reason:
            action = "skip"
        elif current is None:
            action = "create"
        elif abs(Decimal(old_state["quantity"]) - amount) < Decimal("0.0000001") and old_state["active"]:
            if (note and ("Ручной ввод:" in note or proposal.get("auxiliary_work")) and note != old_state["note"]
                    and managed.get((kind, current.id)) == digest(old_state)):
                action = "update"
            else:
                reason, action = SAME_QUANTITY, "skip"
        elif (managed.get((kind, current.id)) == digest(old_state) or options.replace_existing):
            action = "update"
        else:
            reason, action = "Ранее внесённый объём сохранён. Для замены включите обновление объёмов при совпадении позиций.", "skip"
        rows.append({
            "kind": kind, "action": action, "name": ref.name if ref else proposal["name"],
            "scope": construction[key]["designation"] if key else None, "scope_key": key,
            "scope_id": node.id if node else None, "before": old_state, "quantity": str(amount),
            "unit": unit.name if unit else proposal["unit"], "unit_id": unit.id if unit else None,
            "ref_id": ref.id if ref else None, "note": note, "reason": reason, "steel": proposal["steel"],
            "source_ids": proposal["source_ids"], "steel_type_id": steel_type_id,
            "family": proposal.get("family"),
            "excel_overlaps": excel_overlaps or [],
        })
        return action, reason

    def book_overlaps(proposal, ref):
        family = proposal["family"]
        return [{"id": row.id, "sheet": row.sheet, "row_no": row.row_no, "amount": row.amount}
                for _, row in book if row.stream == family + "_plan" and row.details.get("plan") is not None
                and intersects(row.details, family, proposal["scope"], material=proposal["name"],
                               steel=proposal["steel"], material_id=ref.id if ref else None,
                               excel_material_id=row.catalog.material_id if row.catalog else None)]

    allowed_material_rows = set()
    # Confirmed concrete quantities can feed work plans without inventing a material class.
    classless_concrete = {row["id"] for _, kind, row in eligible_rows(source)
                          if kind == "spec_concrete" and not row["concrete_class"]
                          and row.get("volume_basis") and row.get("volume_total_m3") is not None}
    allowed_material_rows.update(classless_concrete)
    material_skip_reasons = {}
    proposal_units = defaultdict(set)
    for proposal in proposals:
        proposal_units[material_identity(proposal["name"])].add(auxiliary_unit(proposal["unit"]))
    for proposal in proposals:
        family, steel = proposal["family"], proposal["steel"]
        identity = material_identity(proposal["name"])
        if family == "aux" and len(proposal_units[identity]) > 1:
            issues.append(f"Для материала «{proposal['name']}» в РД указаны разные единицы.")
            continue
        def match_unit(unit):
            if family == "aux":
                return 1 if unit and auxiliary_unit(unit.name) == proposal["unit"] else None
            return units_match(unit, family)

        matches = material_names[identity]
        mt = steel_types[steel][0] if steel and len(steel_types[steel]) == 1 else None
        if mt:
            matches = list({m.id: m for m in [*matches, *(m for refs in material_names.values()
                            for m in refs if m.material_type_id == mt.id)]}.values())
            if any(m.material_type_id not in (None, mt.id) for m in matches):
                issues.append(f"Несовместимый тип материала «{proposal['name']}».")
                continue
        if (steel and len(steel_types[steel]) > 1) or len(matches) > 1:
            issues.append(f"Несколько записей справочника для «{proposal['name']}».")
            continue
        ref = matches[0] if matches else None
        unit = ref.unit if ref else next((u for u in units if u.is_active and match_unit(u) == 1), None)
        if not unit and (proposal["unit"] in inactive_units or (family == "aux"
                and any(auxiliary_unit(name) == proposal["unit"] for name in inactive_units))):
            issues.append(f"Единица «{proposal['unit']}» уже есть в справочнике и неактивна.")
            continue
        factor = match_unit(unit) if unit else 1
        if ref and (not ref.is_active or not unit or not unit.is_active or not factor):
            if not ref.is_active:
                reason = "неактивен в справочнике"
            elif unit and not unit.is_active:
                reason = f"использует неактивную единицу «{unit.name}»"
            else:
                actual = unit.name if unit else "не указано"
                reason = f"имеет другую единицу: в справочнике — «{actual}», в РД — «{proposal['unit']}»"
            issues.append(f"Материал «{ref.name}» {reason}.")
            continue
        if len(proposal["name"]) > 255:
            issues.append(f"Наименование материала «{proposal['name'][:80]}…» слишком длинное.")
            continue
        action, reason = plan(MATERIALS, proposal, ref, unit, factor, steel_type_id=mt.id if mt else None,
                              excel_overlaps=book_overlaps(proposal, ref))
        # Do not backfill works from a material whose conflicting plan was kept.
        if action != "skip" or reason == SAME_QUANTITY:
            allowed_material_rows.update(proposal["source_ids"])
        elif reason:
            material_skip_reasons.update(dict.fromkeys(proposal["source_ids"], reason))

    work_totals = {}
    blocked_work = defaultdict(set)
    protected_work = set()
    protected_sources = defaultdict(list)
    legacy = {family: getattr(options, f"{family}_work_id") for family in ("concrete", "rebar")}
    for family, work_id in legacy.items():
        if work_id and not work_factor(db.get(WorkType, work_id), family, legacy=True):
            issues.append("Выберите действующий вид работ соответствующей специализации и единицы.")

    for table_id, work_ids in bindings.items():
        if work_ids and (table_id not in specs or not specs[table_id]["parts"]):
            issues.append("Выбранная спецификация недоступна для переноса работ.")

    for entry in specs.values():
        family, table_id = entry["family"], entry["id"]
        if entry.get("manual") and family in ("concrete", "rebar"):
            has_external_plan = any(
                managed.get((WORKS if isinstance(item, AlbumWorkItem) else MATERIALS, item.id))
                != digest(before(item, WORKS if isinstance(item, AlbumWorkItem) else MATERIALS))
                for item, _ in specialty_plans[family]
            )
            if has_external_plan or (original_concrete if family == "concrete" else original_rebar):
                issues.append(f"Лист {entry['sheet_no']}: в альбоме уже есть объём по РД для {family == 'concrete' and 'бетона' or 'арматуры'}; "
                              "нельзя сопоставить его с ручным объёмом без привязки к конструкции.")
                continue
        explicit = set(bindings.get(table_id, []))
        inherited = legacy.get(family) if entry["adapter"] == "material" and not entry.get("manual") else None
        for work_id in sorted(explicit | ({inherited} if inherited else set())):
            ref = db.get(WorkType, work_id)
            factor = work_factor(ref, family, legacy=work_id not in explicit)
            if not factor:
                if work_id in explicit:
                    issues.append(f"Лист {entry['sheet_no']}: выбранный вид работ не подходит к единице «{entry['unit']}».")
                continue
            for scope, row_id, amount in entry["parts"]:
                # Independent operations do not feed the specialist material plan.
                # Keep the overlap guard for work types that can feed that plan.
                if (entry["adapter"] == "material" and not entry.get("manual")
                        and row_id not in allowed_material_rows
                        and (work_id not in explicit or ref.is_concrete or ref.is_rebar)):
                    blocked_work[table_id, ref.id].add(material_skip_reasons.get(
                        row_id, "Не удалось подготовить связанный объём материалов"))
                    # A skipped contribution must not remove an existing work plan.
                    node = nodes[scope][0] if len(nodes[scope]) == 1 else None
                    if node or not scope:
                        current = existing[WORKS].get((node.id if node else None, ref.id))
                        if current:
                            touched.add((WORKS, current.id))
                            protected_work.add((ref.id, scope))
                            protected_sources[ref.id, scope].append(row_id)
                    continue
                # The same operation and construction can be supplied by several tables.
                key = (work_id, scope)
                target = work_totals.setdefault(key, {"scope": scope, "name": ref.name, "unit": entry["unit"],
                    "steel": None, "notes": set(), "source_ids": [], "amount": Decimal(0), "factor": factor,
                    "ref": ref})
                if entry.get("manual"):
                    target["notes"].add(
                        f"Ручной ввод: лист {entry['sheet_no']}, {entry['manual'].quantity} {entry['unit']}. "
                        f"Основание: {entry['manual'].reason}")
                if row_id not in target["source_ids"]:
                    target["amount"] += amount
                    target["source_ids"].append(row_id)

    aux_sources = auxiliary_sources(record, source) if aux_rules else {}
    for work_id, rule in sorted(aux_rules.items()):
        row = aux_sources.get(rule.source_id)
        ref = db.get(WorkType, work_id)
        if not row or not auxiliary_work_available(ref):
            issues.append("Для расчёта выберите подтверждённый материал и действующий вид работ.")
            continue
        if rule.manual is None and not auxiliary_work_matches(ref, row["unit"]):
            issues.append(f"Для работы «{ref.name}» выберите материал с той же единицей или укажите объём вручную.")
            continue
        if (work_id, "") in work_totals or (work_id, "") in protected_work:
            issues.append(f"Для работы «{ref.name}» уже назначен объём по альбому. Выберите один источник.")
            continue
        if row["id"] not in allowed_material_rows:
            issues.append(f"Нельзя рассчитать «{ref.name}»: объём материала «{row['name']}» не принят к переносу.")
            continue
        qty = Decimal(row["qty"])
        amount = normalized_quantity(rule.manual.quantity if rule.manual else qty * rule.factor)
        if auxiliary_unit(ref.unit.name) == "шт" and amount != amount.to_integral_value():
            issues.append(f"Для работы «{ref.name}» расчёт должен давать целое количество штук.")
            continue
        location = f"По материалу РД: лист {row['sheet']}, поз. {row['pos']}."
        note = (f"{location} Ручной ввод: {amount.normalize():f} {ref.unit.name}. Основание: {rule.manual.reason}"
                if rule.manual else
                f"{location} {qty} {row['unit']} × {rule.factor} = {amount.normalize():f} {ref.unit.name}.")
        work_totals[work_id, ""] = {"scope": "", "name": ref.name, "unit": ref.unit.name, "steel": None,
                                   "notes": {note}, "source_ids": [row["id"]], "amount": amount,
                                   "factor": Decimal(1), "ref": ref, "auxiliary_work": True}

    for proposal in work_totals.values():
        ref = proposal["ref"]
        reason = ("Ранее внесённый объём работ сохранён: часть объёма пересекается с другой позицией"
                  if (ref.id, proposal["scope"]) in protected_work else None)
        plan(WORKS, proposal, ref, ref.unit, proposal["factor"], reason)
    for (work_id, scope), source_ids in protected_sources.items():
        if (work_id, scope) in work_totals:
            continue
        ref = db.get(WorkType, work_id)
        proposal = {"scope": scope, "name": ref.name, "unit": ref.unit.name,
                    "steel": None, "notes": set(), "source_ids": source_ids, "amount": Decimal(0)}
        plan(WORKS, proposal, ref, ref.unit, Decimal(1),
             "Ранее внесённый объём работ сохранён: связанный объём материалов изменён вручную")
    work_warnings = [
        f"Лист {specs[table_id]['sheet_no']} · {specs[table_id]['title'] or specs[table_id]['label']}: "
        f"«{db.get(WorkType, work_id).name}» — объём полностью или частично пропущен. "
        + "; ".join(sorted(reasons))
        for (table_id, work_id), reasons in sorted(blocked_work.items())
    ]

    for (kind, item_id), old_hash in managed.items():
        if (kind, item_id) in touched:
            continue
        item = db.get(PLAN_MODEL[kind], item_id)
        if not item or item.album_id != album.id:
            continue
        state = before(item, kind)
        same = old_hash == digest(state) and not (kind == WORKS and item.rd_sheet_sources)
        ref = db.get(Material if kind == MATERIALS else WorkType, state["ref_id"])
        rows.append({
            "kind": kind, "action": "remove" if same else "skip",
            "name": ref.name, "scope": item.construction.designation if item.construction else None,
            "before": state, "quantity": None, "unit": item.unit.name if item.unit else None,
            "reason": "Позиция отсутствует в новой ревизии РД" if same else "Изменено вручную, позиция сохранена",
        })

    counts = dict(Counter(r["action"] for r in rows))
    if (same_publication and not shop_refresh and "pdf_plan_rows" in publication.options and not issues and not work_warnings
            and not any(row["kind"] in PLAN_MODEL and row["action"] != "skip" for row in rows)):
        return {"already_applied": True, "rows": [], "excluded": {}, "issues": [],
                "can_apply": False, "counts": {}, "token": None}
    return {
        "already_applied": False, "rows": rows, "excluded": excluded, "issues": issues,
        "counts": counts, "work_warnings": work_warnings, "can_apply": bool(rows or fabrication) and not issues,
        "volume_reconciliation": concrete_reconciliation(source),
        "classless_concrete": len(classless_concrete),
        "shop_positions": fabrication,
        "token": digest([album.id, album.site_id, album.section_id, album.code, album.former_codes,
                         record["id"], record["file_sha256"], options.model_dump(mode="json") | {
                             "work_bindings": bindings, "manual_quantities": manual_json(manual),
                             "auxiliary_work_rules": auxiliary_rules_json(aux_rules)},
                         rows, issues, work_warnings, fabrication, publication.file_sha256 if publication else None]),
    }


def apply(db, album, record, options, preview):
    publication = db.get(AlbumRdPublication, album.id)
    bindings = normalized_bindings(options, publication, record)
    manual = normalized_manual(options, publication, record)
    aux_rules = normalized_auxiliary_rules(options, publication, record)
    managed = {(p["kind"], p["id"]): p["hash"] for p in publication.managed} if publication else {}
    scopes, refs, units = {}, {}, {}
    pdf_plan = []
    previous_pdf = row_ids(publication)
    for row in preview["rows"]:
        if row["kind"] != "constructions":
            continue
        node_id = row["scope_id"]
        if node_id is None:
            node = AlbumConstruction(album_id=album.id, designation=row["scope"], name=row["name"],
                                     designation_key=normalize(row["scope"]), is_group=False)
            db.add(node)
            db.flush()
            node_id = node.id
        scopes[row["scope_key"]] = node_id
    for row in preview["rows"]:
        kind, action = row["kind"], row["action"]
        if kind == "constructions":
            continue
        state = row["before"]
        if action == "skip":
            if state and row.get("source_ids") and (
                row["reason"] == SAME_QUANTITY or state["id"] in previous_pdf[kind]
            ):
                pdf_plan.append({"kind": kind, "id": state["id"]})
            continue
        model = PLAN_MODEL[kind]
        if action == "remove":
            item = db.get(model, state["id"])
            db.delete(item)
            managed.pop((kind, item.id), None)
            continue
        ref_id = row["ref_id"]
        unit_id = row["unit_id"]
        if unit_id is None:
            label = row["unit"]
            if label not in units:
                unit = Unit(name=label)
                db.add(unit)
                db.flush()
                units[label] = unit.id
            unit_id = units[label]
        if kind == MATERIALS:
            if ref_id is None:
                name = material_identity(row["name"])
                if name not in refs:
                    refs[name] = new_reference(db, MATERIALS, row["name"], unit_id)
                ref_id = refs[name].id
            if row["steel"]:
                type_id = row["steel_type_id"]
                if type_id is None:
                    type_id = ensure_rebar_material(db, row["steel"][1], row["steel"][0]).id
                db.get(Material, ref_id).material_type_id = type_id
        else:
            work = db.get(WorkType, ref_id)
            if work.catalog_only:
                link_to_site(db, WORKS, album.site_id, work.id)
        item = db.get(model, state["id"]) if state else model(
            album_id=album.id, unit_id=unit_id, construction_id=scopes.get(row["scope_key"]),
            **{REF_ID[kind]: ref_id},
        )
        if not state:
            db.add(item)
        setattr(item, QUANTITY[kind], float(row["quantity"]))
        owned = bool(state and managed.get((kind, item.id)) == digest(state))
        if not state or owned:
            item.note = row["note"]
        if kind == WORKS:
            item.is_active = True
        db.flush()
        pdf_plan.append({"kind": kind, "id": item.id})
        # Own only new rows and rows already managed by the PDF importer.
        if not state or owned:
            managed[kind, item.id] = digest(before(item, kind))
        else:
            managed.pop((kind, item.id), None)
    if not publication:
        publication = AlbumRdPublication(album_id=album.id, cipher_norm=record["cipher_norm"])
        db.add(publication)
    publication.file_sha256 = record["file_sha256"]
    publication.revision = record["revision"]
    removed = [] if options.restore_removed_works else sorted(removed_work_scopes(publication))
    publication.options = options.model_dump(mode="json", exclude={"restore_removed_works"}) | {
        "removed_work_scopes": removed, "pdf_plan_rows": pdf_plan, "shop_positions_synced": True,
        "rd_revision_id": record["id"],
        "work_bindings": {str(k): v for k, v in bindings.items()}, "manual_quantities": manual_json(manual),
        "auxiliary_work_rules": auxiliary_rules_json(aux_rules)}
    publication.managed = [{"kind": k, "id": i, "hash": h} for (k, i), h in managed.items()]
    bind_shop_positions(db, album, preview["shop_positions"])
    db.flush()
