"""Импорт из Excel (модуль 12.2 + расширение этапа 3): шаблон XLSX, предпросмотр
с автосопоставлением колонок, подсветка дублей (в файле и в БД), режимы
skip/update/delete, лог ошибок по строкам, резолв FK по названиям (единицы,
типы техники, организации, должности, специальности, типы материалов, зоны,
секции). Покрыты все справочники, база сотрудников и структура объекта
(секции, альбомы РД, зоны).

Режим delete: строка файла ищется в БД по уникальному ключу; неиспользуемая
запись удаляется физически, используемая — деактивируется (is_active=false),
ненайденная — фиксируется в логе (not_found). Семантика совпадает с ручным
удалением справочников.

Доступ: инженер и администратор (прорабу закрыт — 403).
"""
from __future__ import annotations

import io
import re
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, HTTPException, Request, Response, UploadFile, status
from openpyxl import load_workbook
from sqlalchemy import func, select
from sqlalchemy.exc import DataError, IntegrityError
from sqlalchemy.orm import Session

from ..audit import write_audit
from ..database import get_db
from ..load_staff import ensure_organization, ensure_position, ensure_speciality
from ..models import (
    ConcreteStructure,
    DrawingAlbum,
    ExcelHistoryRow,
    FactWorker,
    Machinery,
    MachineryType,
    Material,
    MaterialType,
    Organization,
    Position,
    RebarPosition,
    Section,
    ShiftRollcall,
    ShiftWorkItem,
    ShiftWorkWorker,
    Site,
    Speciality,
    Unit,
    User,
    FactMachinery,
    ShiftMachineryItem,
    Worker,
    WorkFact,
    WorkPlan,
    WorkType,
    WorkTypeCategory,
    Zone,
)
from ..page_access import lock_access
from ..schemas import ImportApplyIn
from ..security import EDIT_REF_ROLES, current_user, has_granted_page_read, require_roles
from ..services.exports import import_template
from ..services.work_categories import ensure_work_type_category
from ..services.xlsx import filename

router = APIRouter(prefix="/imports", tags=["imports"])
DbDep = Annotated[Session, Depends(get_db)]
StaffDep = Annotated[Any, Depends(require_roles(*EDIT_REF_ROLES))]

MAX_ROWS = 20000


class Spec:
    def __init__(self, model, columns: dict[str, str], required: list[str], title: str,
                 unique: list[str], create_fk: bool = False):
        self.model = model
        self.columns = columns          # поле модели → заголовок колонки в шаблоне
        self.required = required
        self.title = title
        self.unique = unique            # поля для поиска дублей в БД
        self.create_fk = create_fk      # создавать отсутствующие записи справочников


SPECS: dict[str, Spec] = {
    "workers": Spec(
        Worker,
        {"full_name": "ФИО", "position": "Фактическая должность", "organization": "Организация",
         "speciality": "Специальность", "personnel_number": "Табельный №", "phone": "Телефон"},
        required=["full_name"], title="База сотрудников (рабочие специальности)",
        unique=["full_name"], create_fk=True,
    ),
    "itr": Spec(
        Worker,
        {"full_name": "ФИО", "organization": "Организация", "position": "Должность",
         "personnel_number": "Табельный №", "phone": "Телефон"},
        required=["full_name", "organization"], title="Сотрудники ИТР",
        unique=["full_name", "organization"], create_fk=True,
    ),
    "machinery": Spec(
        Machinery,
        {"plate_number": "Гос. номер", "machinery_type": "Тип техники", "model": "Модель",
         "inventory_number": "Инвентарный №", "organization": "Организация"},
        required=["plate_number"], title="Техника", unique=["plate_number"], create_fk=True,
    ),
    "materials": Spec(
        Material,
        {"name": "Наименование", "material_type": "Тип материала", "unit": "Единица",
         "code": "Артикул/код"},
        required=["name"], title="Материалы", unique=["name"], create_fk=True,
    ),
    "work_types": Spec(
        WorkType,
        {"name": "Наименование", "code": "Шифр", "unit": "Единица", "category": "Категория",
         "is_hidden": "Скрытые работы", "is_rebar": "Армирование", "is_concrete": "Бетонные"},
        required=["name"], title="Виды работ", unique=["name"], create_fk=True,
    ),
    "units": Spec(Unit, {"name": "Наименование", "code": "Код"}, required=["name"],
                 title="Единицы измерения", unique=["name"]),
    "organizations": Spec(
        Organization,
        {"name": "Наименование", "inn": "ИНН", "kind": "Роль (general/subcontractor)",
         "contact": "Контакт"},
        required=["name"], title="Организации", unique=["name"],
    ),
    "positions": Spec(Position, {"name": "Наименование", "kind": "Тип (worker/itr)"},
                     required=["name"], title="Должности", unique=["name"]),
    "specialities": Spec(Speciality, {"name": "Наименование", "code": "Код"},
                         required=["name"], title="Специальности", unique=["name"]),
    "material_types": Spec(
        MaterialType,
        {"name": "Наименование", "is_rebar": "Арматура", "diameter": "Диаметр, мм",
         "grade": "Класс", "weight_per_meter": "Вес 1 м, кг"},
        required=["name"], title="Типы материалов", unique=["name"],
    ),
    "machinery_types": Spec(MachineryType, {"name": "Наименование"}, required=["name"],
                            title="Типы техники", unique=["name"]),
    "sections": Spec(
        Section,
        {"name": "Наименование", "code": "Код", "zone": "Зона",
         "is_subobject": "Подобъект"},
        required=["name"], title="Секции / подобъекты", unique=["name"], create_fk=True,
    ),
    "albums": Spec(
        DrawingAlbum,
        {"code": "Шифр", "name": "Наименование", "kind": "Вид (КЖ/КМ/АР)",
         "section": "Секция"},
        required=["code"], title="Альбомы рабочей документации", unique=["code"],
        create_fk=True,
    ),
    "zones": Spec(
        Zone,
        {"name": "Наименование", "code": "Код", "kind": "Тип узла",
         "parent": "Родительская зона"},
        required=["name"], title="Зоны (дерево объекта)", unique=["name"], create_fk=True,
    ),
}

# модели структуры требуют site_id — берём первую площадку (как create_zone)
def _default_site_id(db: Session) -> int:
    site = db.scalar(select(Site).order_by(Site.id))
    if not site:
        raise ValueError("Не определён объект (sites) — импорт структуры невозможен")
    return site.id


# использование записей для режима delete (модель, колонка FK)
STRUCT_USAGE: dict[str, list[tuple]] = {
    "sections": [(WorkFact, WorkFact.section_id), (DrawingAlbum, DrawingAlbum.section_id),
                 (ConcreteStructure, ConcreteStructure.section_id),
                 (RebarPosition, RebarPosition.section_id), (WorkPlan, WorkPlan.section_id),
                 (ShiftRollcall, ShiftRollcall.section_id), (ShiftWorkItem, ShiftWorkItem.section_id)],
    "albums": [(ExcelHistoryRow, ExcelHistoryRow.album_id), (WorkFact, WorkFact.album_id), (RebarPosition, RebarPosition.album_id),
               (ConcreteStructure, ConcreteStructure.album_id), (WorkPlan, WorkPlan.album_id),
               (ShiftRollcall, ShiftRollcall.album_id), (ShiftWorkItem, ShiftWorkItem.album_id)],
    "zones": [(Zone, Zone.parent_id), (Section, Section.zone_id),
              (WorkFact, WorkFact.zone_id), (WorkPlan, WorkPlan.zone_id),
              (ShiftRollcall, ShiftRollcall.zone_id), (ShiftWorkItem, ShiftWorkItem.zone_id)],
}
EXTRA_USAGE: dict[str, list[tuple]] = {
    "workers": [(ShiftRollcall, ShiftRollcall.worker_id), (FactWorker, FactWorker.worker_id),
                (ShiftWorkWorker, ShiftWorkWorker.worker_id), (User, User.worker_id),
                (FactMachinery, FactMachinery.driver_id), (ShiftMachineryItem, ShiftMachineryItem.driver_id)],
    "itr": [(ShiftRollcall, ShiftRollcall.worker_id), (FactWorker, FactWorker.worker_id),
            (ShiftWorkWorker, ShiftWorkWorker.worker_id), (User, User.worker_id),
            (FactMachinery, FactMachinery.driver_id), (ShiftMachineryItem, ShiftMachineryItem.driver_id)],
}

ALIASES = {
    "фио": "full_name", "ф.и.о": "full_name", "работник": "full_name", "сотрудник": "full_name",
    "фактическая должность": "position", "должность": "position",
    "организация": "organization", "подрядчик": "organization", "компания": "organization",
    "специальность": "speciality", "профессия": "speciality",
    "табельный №": "personnel_number", "табельный номер": "personnel_number",
    "телефон": "phone", "тел": "phone",
    "гос. номер": "plate_number", "гос номер": "plate_number", "госномер": "plate_number",
    "тип техники": "machinery_type", "вид техники": "machinery_type",
    "модель": "model", "марка": "model",
    "инвентарный №": "inventory_number", "инвентарный номер": "inventory_number",
    "наименование": "name", "название": "name",
    "тип материала": "material_type", "единица": "unit", "ед.": "unit", "ед. изм.": "unit",
    "артикул": "code", "артикул/код": "code", "код": "code", "шифр": "code",
    "категория": "category",
    "скрытые работы": "is_hidden", "армирование": "is_rebar", "бетонные": "is_concrete",
    "арматура": "is_rebar", "диаметр, мм": "diameter", "диаметр": "diameter",
    "класс": "grade", "марка": "grade", "вес 1 м, кг": "weight_per_meter",
    "вес 1 м": "weight_per_meter", "инн": "inn",
    "роль (general/subcontractor)": "kind", "роль": "kind", "тип (worker/itr)": "kind",
    "контакт": "contact",
    "зона": "zone", "секция": "section", "родительская зона": "parent",
    "родитель": "parent", "подобъект": "is_subobject",
    "вид (кж/км/ар)": "kind", "тип узла": "kind",
}

FLOAT_FIELDS = {"diameter", "weight_per_meter", "norm_hours"}
BOOL_FIELDS = {"is_hidden", "is_rebar", "is_concrete", "is_shop", "is_rebar", "is_active",
             "is_subobject"}
FK_FIELDS = {
    "position": (Position, ensure_position),
    "speciality": (Speciality, ensure_speciality),
    "organization": (Organization, ensure_organization),
    "machinery_type": (MachineryType, None),
    "material_type": (MaterialType, None),
    "unit": (Unit, None),
    "category": (WorkTypeCategory, ensure_work_type_category),
    "zone": (Zone, None),
    "section": (Section, None),
    "parent": (Zone, None),
}


def _norm_header(h: str) -> str:
    return re.sub(r"\s+", " ", str(h or "")).strip().lower()


def _row_key(value: Any) -> str:
    return " ".join(str(value or "").split()).casefold()


def _itr_key(name, organization):
    return (_row_key(name), _row_key(organization))


def _itr_rows(db: Session):
    from .refs import _staff_scope
    return db.scalars(select(Worker).where(_staff_scope("itr"))).all()


def _start_import_transaction(db: Session) -> None:
    conn = db.connection()
    # sqlite3 legacy mode does not open a transaction on SELECT or SAVEPOINT.
    if conn.dialect.name == "sqlite" and not conn.connection.driver_connection.in_transaction:
        conn.exec_driver_sql("BEGIN")


def auto_map(headers: list[str], spec: Spec) -> dict[str, int]:
    """Автосопоставление колонок файла полям справочника."""
    mapping: dict[str, int] = {}
    norm = [_norm_header(h) for h in headers]
    wanted = {field: _norm_header(title) for field, title in spec.columns.items()}
    # 1) точное совпадение заголовков
    for field, w in wanted.items():
        for i, h in enumerate(norm):
            if h == w and i not in mapping.values():
                mapping[field] = i
                break
    # 2) начало заголовка
    for field, w in wanted.items():
        if field in mapping:
            continue
        for i, h in enumerate(norm):
            if h.startswith(w) and i not in mapping.values():
                mapping[field] = i
                break
    # 3) алиасы
    for field in wanted:
        if field in mapping:
            continue
        for i, h in enumerate(norm):
            if ALIASES.get(h) == field and i not in mapping.values():
                mapping[field] = i
                break
    return mapping


def _read_rows(data: bytes) -> tuple[list[str], list[tuple], str | None]:
    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as e:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                            f"Не удалось прочитать XLSX: {e}")
    ws = wb[wb.sheetnames[0]]
    rows = list(ws.iter_rows(values_only=True))
    sheet = wb.sheetnames[0]
    wb.close()
    if not rows:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Файл пуст")
    headers = [str(c or "").strip() for c in rows[0]]
    return headers, rows[1:MAX_ROWS], sheet


def _to_bool(v: Any) -> bool:
    if isinstance(v, bool):
        return v
    return str(v or "").strip().lower() in ("1", "true", "да", "yes", "y", "+", "on")


def _to_float(v: Any) -> float | None:
    if v in (None, ""):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    m = re.search(r"-?\d+(?:[.,]\d+)?", str(v).replace(" ", ""))
    return float(m.group().replace(",", ".")) if m else None


@router.get("/resources")
def resources(db: DbDep, user=Depends(current_user)):
    if user.effective_role not in EDIT_REF_ROLES and not has_granted_page_read(user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Импорт доступен инженеру и администратору")
    return {"items": [{
        "key": k, "title": s.title, "columns": list(s.columns.values()),
        "required": [s.columns[r] for r in s.required],
        "unique": [s.columns[u] for u in s.unique],
        "count": len(_itr_rows(db)) if k == "itr" else (db.scalar(select(func.count(s.model.id))) or 0),
    } for k, s in SPECS.items()]}


@router.get("/template")
def template(resource: str, db: DbDep, user=Depends(current_user)):
    if user.effective_role not in EDIT_REF_ROLES and not has_granted_page_read(user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Импорт доступен инженеру и администратору")
    spec = SPECS.get(resource)
    if not spec:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Ресурс «{resource}» не найден")
    columns = list(spec.columns.values())
    example = {
        "itr": ["Иванов Иван Иванович", "ООО «Монтаж»", "Инженер", "Т-1001", "+7 900 000-00-00"],
        "workers": ["Иванов Иван Иванович", "Бетонщик 4 разряда", "ООО «ВелесстройМонтаж»",
                    "Бетонщик", "Т-1001", "+7 900 000-00-00"],
        "machinery": ["А 123 ВС 04", "Автокран", "Ивановец 25 т", "ИНВ-1001",
                      "ООО «ВелесстройМонтаж»"],
        "materials": ["Бетон В25", "Бетон", "м3", "Б-25"],
        "work_types": ["Бетонирование конструкций В25", "WT-07", "м3", "Бетонные работы",
                       "да", "", "да"],
        "sections": ["Секция 5", "С-5", "Терминал", ""],
        "albums": ["1234-КЖ-01", "Фундаменты терминала", "КЖ", "Секция 1"],
        "zones": ["Ось 1-4", "З-01", "захватка", "Терминал"],
        "units": ["куб. м", "м3"],
        "organizations": ["ООО «МонтажСервис»", "7701234567", "subcontractor",
                          "Иванов И.И., +7 700 000-00-00"],
    }.get(resource)
    data = import_template(spec.title, columns, example)
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition":
                             f'attachment; filename="shablon_{resource}.xlsx"'})


@router.post("/preview")
async def preview(resource: str, request: Request, db: DbDep,
                  user=Depends(require_roles(*EDIT_REF_ROLES)),
                  file: UploadFile = File(...)):
    """Предпросмотр: автосопоставление колонок, подсветка дублей (файл + БД)."""
    spec = SPECS.get(resource)
    if not spec:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Ресурс «{resource}» не найден")
    data = await file.read()
    if len(data) > 25 * 1024 * 1024:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "Файл больше 25 МБ")
    headers, rows, sheet = _read_rows(data)
    mapping = auto_map(headers, spec)

    missing_required = [spec.columns[r] for r in spec.required if r not in mapping]
    # дубли в БД
    db_keys = set()
    if resource == "itr":
        db_keys = {_itr_key(w.full_name, w.organization.name if w.organization else "")
                   for w in db.scalars(select(Worker))}
    else:
        for u in spec.unique:
            for (v,) in db.execute(select(getattr(spec.model, u))
                                   .where(getattr(spec.model, u).is_not(None))).all():
                db_keys.add(_row_key(v))
    parsed, dups_file, dups_db, errors = [], {}, {}, []
    blocking: list[dict] = []
    seen: set[str] = set()
    for i, row in enumerate(rows, start=2):
        item: dict[str, Any] = {"_row": i}
        problem = None
        for field, idx in mapping.items():
            v = row[idx] if idx < len(row) else None
            if field in BOOL_FIELDS:
                v = _to_bool(v) if v not in (None, "") else False
            elif field in FLOAT_FIELDS:
                v = _to_float(v)
            else:
                v = str(v).strip() if v is not None else None
            item[field] = v
        for r in spec.required:
            if not item.get(r):
                problem = f"не заполнено обязательное поле «{spec.columns[r]}»"
        key = (_itr_key(item.get("full_name"), item.get("organization")) if resource == "itr"
               else _row_key(item.get(spec.unique[0])) if spec.unique else "")
        if key:
            if key in seen:
                problem = problem or "дубль в файле"
                dups_file[i] = key
            seen.add(key)
            if key in db_keys:
                dups_db[i] = key
        if problem:
            entry = {"row": i, "error": problem}
            errors.append(entry)
            # дубли (в файле и в БД) обрабатываются режимами skip/update — это не ошибка
            if "дубль" not in problem:
                blocking.append(entry)
        item["_duplicate_in_file"] = i in dups_file
        item["_duplicate_in_db"] = i in dups_db
        parsed.append(item)

    return {
        "resource": resource, "title": spec.title, "sheet": sheet,
        "headers": headers, "mapping": {k: headers[v] for k, v in mapping.items()},
        "mapping_indexes": mapping,
        "columns_expected": list(spec.columns.values()),
        "missing_required": missing_required,
        "rows": parsed[:500], "rows_total": len(parsed),
        "duplicates": {"in_file": len(dups_file), "in_db": len(dups_db),
                       "in_file_rows": list(dups_file)[:100],
                       "in_db_rows": list(dups_db)[:100]},
        "errors": errors[:200],
        "blocking_errors": blocking[:200],
        "modes": ["skip", "update", "delete"],
        "fk_fields": [f for f in mapping if f in FK_FIELDS],
        "ok": not missing_required and not blocking,
    }


def _used_counts(db: Session, resource: str, pk: int) -> dict[str, int]:
    """Счётчики использования записи (для режима delete — как в ручном удалении)."""
    pairs = STRUCT_USAGE.get(resource) or EXTRA_USAGE.get(resource)
    if pairs is None:
        from .refs import RESOURCES
        ref_key = resource.replace("_", "-")
        ref_spec = RESOURCES.get(ref_key)
        pairs = ref_spec.used_by if ref_spec else []
    out = {}
    for model, column in pairs:
        out[model.__tablename__] = db.scalar(
            select(func.count()).select_from(model).where(column == pk)) or 0
    return out


def _row_error(error: Exception) -> str:
    return str(error) if isinstance(error, ValueError) else "значения нарушают ограничения базы данных"


def _apply_delete(payload: ImportApplyIn, spec: Spec, db: Session, user, request: Request):
    """Режим delete: неиспользуемые записи удаляются, используемые деактивируются."""
    _start_import_transaction(db)
    log: list[dict] = []
    for row in payload.rows:
        no = row.get("_row")
        try:
            with db.begin_nested():
                field = spec.unique[0]
                key = str(row.get(field) or "").strip()
                if not key:
                    raise ValueError(f"не заполнено уникальное поле «{spec.columns[field]}»")
                column = getattr(spec.model, field)
                if payload.resource == "itr":
                    org = str(row.get("organization") or "").strip()
                    if not org:
                        raise ValueError("не заполнено обязательное поле «Организация»")
                    matches = [w for w in _itr_rows(db) if _itr_key(w.full_name, w.organization.name if w.organization else "") == _itr_key(key, org)]
                else:
                    matches = db.scalars(select(spec.model).where(column == key).limit(2)).all()
                if len(matches) > 1:
                    raise ValueError("ключ совпал с несколькими записями")
                obj = matches[0] if matches else None
                entry = {"row": no, "key": key}
                if obj is None:
                    entry.update(status="not_found", error="запись не найдена в БД")
                else:
                    used = {k: v for k, v in _used_counts(db, payload.resource, obj.id).items() if v}
                    if used:
                        if not hasattr(obj, "is_active"):
                            raise ValueError(f"запись используется ({used}) и не поддерживает деактивацию")
                        obj.is_active = False
                        if hasattr(obj, "version"):
                            obj.version += 1
                        entry.update(status="deactivated", error=f"используется ({used}) — деактивирована")
                    else:
                        db.delete(obj)
                        entry.update(status="deleted")
            log.append(entry)
        except (ValueError, IntegrityError, DataError) as e:
            log.append({"row": no, "status": "error", "error": _row_error(e)})
    deleted, deactivated, not_found = (
        sum(entry["status"] == outcome for entry in log)
        for outcome in ("deleted", "deactivated", "not_found")
    )
    db.commit()
    total = len(_itr_rows(db)) if payload.resource == "itr" else (db.scalar(select(func.count(spec.model.id))) or 0)
    write_audit(db, action="excel_import_delete", user=user, request=request,
                entity=payload.resource,
                detail={"deleted": deleted, "deactivated": deactivated,
                        "not_found": not_found,
                        "errors": sum(1 for x in log if x["status"] == "error")})
    return {
        "ok": all(x["status"] != "error" for x in log),
        "resource": payload.resource, "mode": "delete",
        "created": 0, "updated": 0, "skipped": 0,
        "deleted": deleted, "deactivated": deactivated, "not_found": not_found,
        "errors": [x for x in log if x["status"] == "error"],
        "log": log[:500], "total_in_db": int(total),
    }


@router.post("/apply")
def apply_import(payload: ImportApplyIn, request: Request, db: DbDep,
                 user=Depends(require_roles(*EDIT_REF_ROLES))):
    """Применение импорта: режимы skip/update, лог ошибок по строкам."""
    spec = SPECS.get(payload.resource)
    if not spec:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Ресурс «{payload.resource}» не найден")
    if payload.resource == "organizations":
        lock_access(db)
    if payload.mode == "delete":
        return _apply_delete(payload, spec, db, user, request)
    _start_import_transaction(db)
    log: list[dict] = []
    field_key = spec.unique[0]
    column = getattr(spec.model, field_key)
    keys: dict[str, list[tuple[int, str]]] = {}
    if payload.resource == "itr":
        for w in db.scalars(select(Worker)):
            keys.setdefault(_itr_key(w.full_name, w.organization.name if w.organization else ""), []).append((w.id, w.full_name))
    else:
        for pk, name in db.execute(select(spec.model.id, column).where(column.is_not(None))):
            keys.setdefault(_row_key(name), []).append((pk, name))

    def resolve_fk(field: str, value: Any):
        model, creator = FK_FIELDS[field]
        if value in (None, ""):
            return None
        name = str(value).strip()
        obj = db.scalar(select(model).where(model.name == name))
        if obj is None:
            if spec.create_fk:
                if creator:
                    obj = creator(db, name)
                else:
                    obj = model(name=name)
                    if hasattr(obj, "site_id"):
                        obj.site_id = _default_site_id(db)
                    db.add(obj)
                    db.flush()
            else:
                raise ValueError(f"{model.__tablename__}: «{name}» не найден в справочнике")
        return obj

    for row in payload.rows:
        no = row.get("_row")
        try:
            added = None
            with db.begin_nested():
                data = {k: v for k, v in row.items() if k in spec.columns}
                if any(v is not None and not isinstance(v, (str, int, float, bool)) for v in data.values()):
                    raise ValueError("ожидаются простые значения ячеек")
                for field in spec.required:
                    if not str(data.get(field) or "").strip():
                        raise ValueError(f"не заполнено обязательное поле «{spec.columns[field]}»")
                key = str(data[field_key]).strip()
                normalized = _itr_key(key, data.get("organization")) if payload.resource == "itr" else _row_key(key)
                matches = keys.get(normalized, [])
                if matches and payload.mode == "skip":
                    entry = {"row": no, "status": "skipped", "key": key,
                             "error": "дубль в БД (режим skip)"}
                else:
                    exact = [match for match in matches if match[1] == key]
                    candidates = matches if payload.resource == "itr" else (exact or matches)
                    if len(candidates) > 1:
                        raise ValueError("ключ совпал с несколькими записями")
                    existing = db.get(spec.model, candidates[0][0]) if candidates else None
                    obj = existing if existing is not None else spec.model()
                    for field, value in data.items():
                        if field == field_key:
                            if existing is None:
                                setattr(obj, field, key)
                        elif field in FK_FIELDS:
                            # Организация входит в ключ ИТР: сохраняем её FK, даже если
                            # написание в файле отличается регистром или пробелами.
                            if payload.resource == "itr" and field == "organization" and existing is not None:
                                continue
                            rel = resolve_fk(field, value)
                            if rel is not None or existing is None:
                                setattr(obj, field + "_id", getattr(rel, "id", None))
                        elif hasattr(obj, field) and (value is not None or existing is None):
                            if field in FLOAT_FIELDS:
                                value = _to_float(value)
                            elif field in BOOL_FIELDS:
                                value = _to_bool(value)
                            setattr(obj, field, value)
                    if payload.resource == "itr":
                        obj.staff_kind = "itr"
                    if hasattr(obj, "is_active"):
                        obj.is_active = True
                    if existing is None:
                        if hasattr(obj, "source"):
                            obj.source = "import"
                        if hasattr(obj, "site_id") and obj.site_id is None:
                            obj.site_id = _default_site_id(db)
                        db.add(obj)
                        db.flush()
                        added = (obj.id, key)
                    elif hasattr(obj, "version"):
                        obj.version += 1
                    entry = {"row": no, "status": "created" if added else "updated", "key": key}
            if added:
                keys.setdefault(normalized, []).append(added)
            log.append(entry)
        except (ValueError, IntegrityError, DataError) as e:
            log.append({"row": no, "status": "error", "error": _row_error(e)})
    created, updated, skipped = (
        sum(entry["status"] == outcome for entry in log)
        for outcome in ("created", "updated", "skipped")
    )

    db.commit()
    total = len(_itr_rows(db)) if payload.resource == "itr" else (db.scalar(select(func.count(spec.model.id))) or 0)
    write_audit(db, action="excel_import", user=user, request=request, entity=payload.resource,
                detail={"created": created, "updated": updated, "skipped": skipped,
                        "errors": sum(1 for x in log if x["status"] == "error")})
    return {
        "ok": all(x["status"] != "error" for x in log),
        "resource": payload.resource, "mode": payload.mode,
        "created": created, "updated": updated, "skipped": skipped,
        "errors": [x for x in log if x["status"] == "error"],
        "log": log[:500], "total_in_db": int(total),
    }
