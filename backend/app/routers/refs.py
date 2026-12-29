"""Справочники (модули 3.11, 3.12, 12.1): чтение — всем ролям, CRUD — инженер/админ.

Правила этапа 2:
  * добавление/правка/удаление записей всех справочников;
  * удаление используемой записи → деактивация (409 + is_active=false);
  * дубли по уникальным полям → 409;
  * внешний ключ резолвится по названию (единицы, типы техники, организации,
    должности, специальности) — это же используется импортом из Excel.
"""
from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, status
from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from ..audit import write_audit
from ..models import utcnow
from ..database import get_db
from ..deps import full_worker, get_or_404, machinery_brief
from ..models import (
    AlbumMaterialItem,
    AlbumWorkItem,
    FactMachinery,
    FactMaterial,
    WorkbookCatalogLink,
    FactWorker,
    Machinery,
    MachineryType,
    Material,
    MaterialType,
    Organization,
    Position,
    RebarPosition,
    Section,
    ShiftMachineryItem,
    ShiftMaterialItem,
    ShiftRollcall,
    ShiftWorkItem,
    ShiftWorkWorker,
    Speciality,
    Unit,
    User,
    Worker,
    WorkFact,
    WorkPlan,
    WorkType,
    WorkTypeCategory,
)
from ..page_access import lock_access
from ..schemas import WorkerQuickIn
from ..security import (
    ADMIN,
    EDIT_REF_ROLES,
    FOREMAN,
    current_user,
    ensure_roles,
    require_roles,
)
from ..services.work_categories import ensure_work_type_category

router = APIRouter(tags=["refs"])
DbDep = Annotated[Session, Depends(get_db)]


# --------------------------------------------------------------------------- #
# реестр справочников
# --------------------------------------------------------------------------- #
class Spec:
    def __init__(self, model, fields: list[str], writable: list[str],
                 unique: list[str], title: str, fks: dict[str, tuple] | None = None,
                 floats: list[str] | None = None, bools: list[str] | None = None,
                 search_fields: list[str] | None = None, used_by: list[tuple] | None = None,
                 serializer=None):
        self.model = model
        self.fields = fields
        self.writable = writable
        self.unique = unique
        self.title = title
        self.fks = fks or {}
        self.floats = floats or []
        self.bools = bools or []
        self.search_fields = search_fields or []
        self.used_by = used_by or []
        self.serializer = serializer


def work_type_category_dict(obj) -> dict:
    return {
        "id": obj.id, "version": obj.version, "name": obj.name, "code": obj.code,
        "sort_order": obj.sort_order,
        "requires_construction": bool(obj.requires_construction),
        "is_active": obj.is_active,
    }


def work_type_dict(obj) -> dict:
    category = obj.category_ref
    return {
        "id": obj.id, "version": obj.version, "name": obj.name, "code": obj.code,
        "unit": obj.unit.name if obj.unit else None, "unit_id": obj.unit_id,
        "category": obj.category, "category_id": obj.category_id,
        "category_name": category.name if category else None,
        "requires_construction": bool(category.requires_construction) if category else False,
        "is_hidden": obj.is_hidden, "is_rebar": obj.is_rebar, "is_concrete": obj.is_concrete,
        "is_shop": obj.is_shop, "norm_hours": obj.norm_hours, "is_active": obj.is_active,
        "catalog_only": obj.catalog_only,
    }


RESOURCES: dict[str, Spec] = {
    "organizations": Spec(
        Organization,
        fields=["name", "inn", "kind", "contact", "code_prefix", "is_active"],
        writable=["name", "inn", "kind", "contact", "code_prefix", "is_active"],
        unique=["name"], title="Организации (подрядчики)",
        search_fields=["name", "inn", "contact"],
        used_by=[(Worker, Worker.organization_id), (User, User.organization_id)],
    ),
    "positions": Spec(
        Position, fields=["name", "kind", "is_active"], writable=["name", "kind", "is_active"],
        unique=["name"], title="Должности", search_fields=["name"],
        used_by=[(Worker, Worker.position_id)],
    ),
    "specialities": Spec(
        Speciality, fields=["name", "code", "is_active"], writable=["name", "code", "is_active"],
        unique=["name"], title="Специальности", search_fields=["name"],
        used_by=[(Worker, Worker.speciality_id)],
    ),
    "units": Spec(
        Unit, fields=["name", "code", "is_active"], writable=["name", "code", "is_active"],
        unique=["name"], title="Единицы измерения", search_fields=["name"],
        used_by=[(WorkType, WorkType.unit_id), (Material, Material.unit_id),
                 (AlbumMaterialItem, AlbumMaterialItem.unit_id), (AlbumWorkItem, AlbumWorkItem.unit_id),
                 (ShiftWorkItem, ShiftWorkItem.manual_unit_id), (ShiftMaterialItem, ShiftMaterialItem.unit_id)],
    ),
    "work-type-categories": Spec(
        WorkTypeCategory,
        fields=["name", "code", "sort_order", "requires_construction", "is_active"],
        writable=["name", "code", "sort_order", "requires_construction", "is_active"],
        unique=["name"], title="Категории видов работ", search_fields=["name", "code"],
        bools=["requires_construction", "is_active"], used_by=[(WorkType, WorkType.category_id)],
        serializer=work_type_category_dict,
    ),
    "work-types": Spec(
        WorkType,
        fields=["name", "code", "unit", "unit_id", "category", "category_id", "is_hidden", "is_rebar",
                "is_concrete", "is_shop", "norm_hours", "is_active", "catalog_only"],
        writable=["name", "code", "unit_id", "category", "category_id", "is_hidden", "is_rebar",
                  "is_concrete", "norm_hours", "is_active"],
        unique=["name"], title="Виды работ", search_fields=["name", "code", "category"],
        fks={"unit_id": (Unit, "name", "единица")},
        floats=["norm_hours"],
        bools=["is_hidden", "is_rebar", "is_concrete", "is_shop", "is_active"],
        used_by=[(WorkbookCatalogLink, WorkbookCatalogLink.work_type_id), (WorkFact, WorkFact.work_type_id), (WorkPlan, WorkPlan.work_type_id),
                 (AlbumWorkItem, AlbumWorkItem.work_type_id)],
        serializer=work_type_dict,
    ),
    "material-types": Spec(
        MaterialType,
        fields=["name", "is_rebar", "diameter", "grade", "weight_per_meter", "is_active"],
        writable=["name", "is_rebar", "diameter", "grade", "weight_per_meter", "is_active"],
        unique=["name"], title="Типы материалов", search_fields=["name", "grade"],
        floats=["diameter", "weight_per_meter"], bools=["is_rebar", "is_active"],
        used_by=[(Material, Material.material_type_id), (RebarPosition, RebarPosition.material_type_id)],
    ),
    "materials": Spec(
        Material,
        fields=["name", "code", "material_type", "material_type_id", "unit", "unit_id", "is_active", "catalog_only"],
        writable=["name", "code", "material_type_id", "unit_id", "is_active"],
        unique=["name"], title="Материалы", search_fields=["name", "code"],
        fks={"material_type_id": (MaterialType, "name", "тип материала"),
             "unit_id": (Unit, "name", "единица")},
        bools=["is_active"],
        used_by=[(WorkbookCatalogLink, WorkbookCatalogLink.material_id), (FactMaterial, FactMaterial.material_id),
                 (ShiftMaterialItem, ShiftMaterialItem.material_id),
                 (AlbumMaterialItem, AlbumMaterialItem.material_id)],
    ),
    "machinery-types": Spec(
        MachineryType, fields=["name", "is_active"], writable=["name", "is_active"],
        unique=["name"], title="Типы техники", search_fields=["name"],
        used_by=[(Machinery, Machinery.machinery_type_id)],
    ),
    "machinery": Spec(
        Machinery,
        fields=["plate_number", "model", "inventory_number", "type", "type_id",
                "organization", "organization_id", "is_active"],
        writable=["plate_number", "model", "inventory_number", "machinery_type_id",
                  "organization_id", "is_active"],
        unique=["plate_number"], title="Техника", search_fields=["plate_number", "model"],
        fks={"machinery_type_id": (MachineryType, "name", "тип техники"),
             "organization_id": (Organization, "name", "организация")},
        bools=["is_active"], serializer=machinery_brief,
        used_by=[(FactMachinery, FactMachinery.machinery_id),
                 (ShiftMachineryItem, ShiftMachineryItem.machinery_id)],
    ),
}

# «Персонал» — отдельная логика (поиск по ФИО, быстрый подбор в бригаду)
STAFF_SPEC = Spec(
    Worker,
    fields=["full_name", "personnel_number", "phone", "position", "speciality",
            "organization", "is_active", "source"],
    writable=["full_name", "personnel_number", "phone", "position_id", "speciality_id",
              "organization_id", "is_active"],
    unique=[], title="Персонал (рабочие специальности)",
    fks={"position_id": (Position, "name", "должность"),
         "speciality_id": (Speciality, "name", "специальность"),
         "organization_id": (Organization, "name", "организация")},
    bools=["is_active"], serializer=full_worker,
)
ITR_TITLE = "Сотрудники ИТР"


def _staff_scope(kind: str):
    itr = or_(Worker.staff_kind.is_not(None) & (Worker.staff_kind == "itr"),
              Worker.position.has(Position.kind == "itr"))
    return itr if kind == "itr" else ~itr


def _catalog_data(db: Session, resource: str, data: dict, obj=None) -> dict:
    if resource == "organizations" and "code_prefix" in data:
        data = dict(data)
        prefix = str(data["code_prefix"] or "").strip().upper()
        if prefix and (len(prefix) > 24 or not prefix.isalnum()):
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                                "Сокращение организации должно содержать до 24 букв или цифр")
        data["code_prefix"] = prefix or None
    if resource == "work-type-categories":
        data = dict(data)
        if "name" in data:
            name = str(data["name"] or "").strip()
            if not 1 <= len(name) <= 64:
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                                    "Укажите название категории длиной до 64 символов")
            data["name"] = name
        if "code" in data:
            code = str(data["code"] or "").strip().lower() or None
            if code is not None and (len(code) > 32 or not code.isalnum()):
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                                    "Код категории — до 32 латинских букв или цифр")
            duplicate = db.scalar(select(WorkTypeCategory.id).where(
                WorkTypeCategory.code == code,
                WorkTypeCategory.id != (obj.id if obj is not None else 0))) if code else None
            if duplicate:
                raise HTTPException(status.HTTP_409_CONFLICT,
                                    f"Категория с кодом «{code}» уже существует")
            data["code"] = code
        if "sort_order" in data:
            try:
                data["sort_order"] = int(data["sort_order"] or 0)
            except (TypeError, ValueError):
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                                    "Порядок сортировки должен быть целым числом")
        return data
    if resource == "work-types":
        data = dict(data)
        if "category_id" in data and data["category_id"] not in (None, ""):
            try:
                cid = int(str(data["category_id"]))
            except ValueError:
                cid = None
            if cid is None or db.get(WorkTypeCategory, cid) is None:
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Категория не найдена")
            data["category_id"] = cid
        elif "category" in data and "category_id" not in data:
            # Старые клиенты передают название вместо идентификатора.
            name = str(data["category"] or "").strip()
            if len(name) > 64:
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                                    "Название категории должно быть не длиннее 64 символов")
            data["category_id"] = ensure_work_type_category(db, name).id if name else None
        data.pop("category", None)
    return data


# --------------------------------------------------------------------------- #
# служебное
# --------------------------------------------------------------------------- #
def _parse_since(raw: str):
    """ISO-метка для delta-запроса; tz-aware приводится к наивному UTC (как в БД)."""
    from datetime import datetime as _dt, timezone as _tz

    try:
        ts = _dt.fromisoformat(raw)
    except ValueError:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                            "since: ожидается ISO-дата/время, например 2026-10-30T12:00:00")
    if ts.tzinfo is not None:
        ts = ts.astimezone(_tz.utc).replace(tzinfo=None)
    return ts


def _coerce(spec: Spec, key: str, value: Any) -> Any:
    if value is None or value == "":
        return None
    if key in spec.bools:
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() in ("1", "true", "да", "yes", "y", "on")
    if key in spec.floats:
        try:
            return float(str(value).replace(",", ".").strip())
        except ValueError:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                                f"Поле «{key}» должно быть числом")
    return value


def _apply(spec: Spec, obj, data: dict, db: Session, *, partial: bool = False) -> dict:
    """Запись полей с резолвом FK по названиям."""
    applied: dict[str, Any] = {}
    for key, raw in data.items():
        if key not in spec.writable:
            # допускаем передачу «человеческих» имён FK: unit / material_type / …
            target = None
            for fk, (model, _name_field, label) in spec.fks.items():
                if key in (fk, fk.replace("_id", ""), model.__tablename__.rstrip("s")):
                    target = (fk, model, label)
                    break
            if not target:
                continue
            fk, model, label = target
            raw_name = raw
            raw = None
            if raw_name:
                found = db.scalar(select(model).where(model.name == str(raw_name).strip()))
                if not found:
                    raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                                        f"{label}: «{raw_name}» не найден в справочнике")
                raw = found.id
            key = fk
        value = _coerce(spec, key, raw)
        if not partial or raw is not None or key in data:
            setattr(obj, key, value)
            applied[key] = value
    return applied


def _check_version(obj, client_version, title: str) -> None:
    """Оптимистичная блокировка (этап B): если клиент прислал version и она
    не совпадает с текущей — запись менял кто-то другой → 409.
    Отсутствие version в запросе сохраняет прежнее поведение (совместимость)."""
    if client_version is None or not hasattr(obj, "version"):
        return
    try:
        cv = int(client_version)
    except (TypeError, ValueError):
        cv = -1
    if cv != int(obj.version or 0):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"{title}: запись изменена другим пользователем "
            f"(актуальная версия {obj.version or 0}, ваша {cv}). "
            f"Обновите список и повторите правку.")


def _check_unique(db: Session, spec: Spec, data: dict, obj=None) -> None:
    for field in spec.unique:
        value = data.get(field)
        if value in (None, ""):
            continue
        q = select(spec.model).where(getattr(spec.model, field) == value)
        if obj is not None:
            q = q.where(spec.model.id != obj.id)
        dup = db.scalar(q)
        if dup:
            raise HTTPException(status.HTTP_409_CONFLICT,
                                f"Запись с таким значением «{field}» уже существует: {value}")


def _usage_count(db: Session, spec: Spec, pk: int) -> dict[str, int]:
    out = {}
    for model, column in spec.used_by:
        if column is None:
            continue
        out[model.__tablename__] = db.scalar(select(func.count()).select_from(model)
                                             .where(column == pk)) or 0
    return out


# «человеческие» имена связанных справочников (для таблиц и подборов в UI)
DISPLAY_RELS = {
    "unit": ("unit", "name"),
    "material_type": ("material_type", "name"),
    "organization": ("organization", "name"),
    "type": ("machinery_type", "name"),
    "position": ("position", "name"),
    "speciality": ("speciality", "name"),
}


def _serialize(spec: Spec, obj) -> dict:
    if spec.serializer:
        result = spec.serializer(obj)
        if spec.model is Machinery:
            result.update(machinery_type_id=obj.machinery_type_id, version=obj.version)
        return result
    out: dict[str, Any] = {"id": obj.id}
    if hasattr(obj, "version"):
        out["version"] = obj.version   # оптимистичная блокировка (этап B)
    for f in spec.fields:
        rel = DISPLAY_RELS.get(f)
        if rel:
            linked = getattr(obj, rel[0], None)
            out[f] = getattr(linked, rel[1], None) if linked is not None else None
            continue
        out[f] = getattr(obj, f, None)
    return out


def ci_search(obj, fields: list[str], needle: str) -> bool:
    """Регистронезависимый поиск по кириллице (SQLite LIKE/LOWER ASCII-only)."""
    n = needle.strip().casefold()
    for f in fields:
        v = getattr(obj, f, None)
        if v is not None and n in str(v).casefold():
            return True
    return False


# --------------------------------------------------------------------------- #
# каталог и CRUD
# --------------------------------------------------------------------------- #
@router.get("/refs/catalog")
def catalog(db: DbDep, user=Depends(current_user)):
    can_edit = user.effective_role in EDIT_REF_ROLES
    items = []
    for key, spec in RESOURCES.items():
        items.append({
            "key": key, "title": spec.title,
            "count": db.scalar(select(func.count(spec.model.id))) or 0,
            "fields": spec.writable, "unique": spec.unique,
            "can_edit": can_edit,
        })
    for key, title, kind in (("workers", STAFF_SPEC.title, "worker"), ("itr", ITR_TITLE, "itr")):
        items.append({"key": key, "title": title,
                      "count": db.scalar(select(func.count(Worker.id)).where(_staff_scope(kind))) or 0,
                      "fields": STAFF_SPEC.writable, "unique": [], "can_edit": can_edit})
    return {"items": items, "can_edit": can_edit}


@router.get("/refs/{resource}")
def list_ref(resource: str, db: DbDep, user=Depends(current_user),
             active: bool | None = None, search: str | None = None,
             limit: int = Query(default=1000, le=5000), offset: int = 0,
             spec_id: int | None = None, organization_id: int | None = None,
             since: str | None = None, staff_kind: Literal["worker", "itr"] | None = None):
    """Список справочника.

    Delta-синхронизация (этап C): передайте `since` (ISO-дата/время, UTC) —
    вернутся только записи, изменённые после этой метки, плюс `server_time`
    для следующего запроса. Удалённые записи в дельту не попадают (физическое
    удаление) — периодически сверяйтесь полным списком. Для `workers`
    параметр `since` игнорируется (персонал отдаётся полным списком).
    """
    if resource in ("workers", "itr"):
        return list_workers(db, user, active=active, search=search, limit=limit, offset=offset,
                            speciality_id=spec_id, organization_id=organization_id,
                            kind="itr" if resource == "itr" else staff_kind, resource=resource)
    spec = RESOURCES.get(resource)
    if not spec:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Справочник «{resource}» не найден")
    q = select(spec.model)
    if since:
        q = q.where(spec.model.updated_at > _parse_since(since))
    if active is not None and hasattr(spec.model, "is_active"):
        q = q.where(spec.model.is_active.is_(active))
    q = q.order_by(spec.model.id)
    if search and spec.search_fields:
        # кириллица: сравниваем в Python (LOWER() в SQLite не знает не-ASCII)
        rows = list(db.scalars(q.limit(5000)).all())
        rows = [x for x in rows if ci_search(x, spec.search_fields, search)]
        total = len(rows)
        items = [_serialize(spec, x) for x in rows[offset:offset + limit]]
    else:
        total = db.scalar(select(func.count()).select_from(q.subquery())) or 0
        items = [_serialize(spec, x) for x in db.scalars(q.limit(limit).offset(offset)).all()]
    return {"items": items, "total": int(total), "limit": limit, "offset": offset,
            "resource": resource, "title": spec.title,
            "can_edit": user.effective_role in EDIT_REF_ROLES,
            # delta-синхронизация (этап C): метку server_time клиент сохраняет
            # и передаёт следующим запросом в `since`
            "server_time": utcnow().isoformat(), "delta": bool(since)}


@router.post("/refs/{resource}", status_code=status.HTTP_201_CREATED)
def create_ref(resource: str, request: Request, db: DbDep,
               admin=Depends(require_roles(*EDIT_REF_ROLES)),
               data: dict = Body(..., embed=True)):
    if resource in ("workers", "itr"):
        return create_worker(request=request, db=db, admin=admin, data=data, resource=resource)
    spec = RESOURCES.get(resource)
    if not spec:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Справочник «{resource}» не найден")
    payload = data.get("data", data)
    if resource == "organizations" and "code_prefix" in payload and admin.effective_role != ADMIN:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Сокращение организации задаёт администратор")
    if resource == "organizations":
        lock_access(db)
    payload = _catalog_data(db, resource, payload)
    _check_unique(db, spec, payload)
    obj = spec.model()
    applied = _apply(spec, obj, payload, db)
    for field in spec.unique:
        if not getattr(obj, field, None):
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                                f"Поле «{field}» обязательно")
    if hasattr(obj, "is_active") and obj.is_active is None:
        obj.is_active = True
    db.add(obj)
    db.commit()
    db.refresh(obj)
    write_audit(db, action="ref_create", user=admin, request=request, entity=resource,
                entity_id=obj.id, detail=applied)
    return _serialize(spec, obj)


@router.patch("/refs/{resource}/{pk}")
def update_ref(resource: str, pk: int, request: Request, db: DbDep,
               admin=Depends(require_roles(*EDIT_REF_ROLES)),
               data: dict = Body(..., embed=True)):
    if resource in ("workers", "itr"):
        return update_worker(pk=pk, request=request, db=db, admin=admin, data=data, resource=resource)
    spec = RESOURCES.get(resource)
    if not spec:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Справочник «{resource}» не найден")
    if resource == "organizations":
        # User creation reads the prefix under the same lock.
        lock_access(db)
    obj = get_or_404(db, spec.model, pk, spec.title)
    payload = dict(data.get("data", data))
    if resource == "organizations" and "code_prefix" in payload and admin.effective_role != ADMIN:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Сокращение организации задаёт администратор")
    _check_version(obj, payload.pop("version", None), spec.title)
    payload = _catalog_data(db, resource, payload, obj)
    _check_unique(db, spec, payload, obj)
    renamed = resource == "work-type-categories" and "name" in payload and payload["name"] != obj.name
    applied = _apply(spec, obj, payload, db, partial=True)
    if hasattr(obj, "version"):
        obj.version = (obj.version or 0) + 1
    if renamed:
        # The category name is part of the work type's cached API representation.
        db.execute(update(WorkType).where(WorkType.category_id == pk)
                   .values(version=WorkType.version + 1, updated_at=utcnow()))
    db.commit()
    write_audit(db, action="ref_update", user=admin, request=request, entity=resource,
                entity_id=pk, detail=applied)
    return _serialize(spec, obj)


@router.delete("/refs/{resource}/{pk}")
def delete_ref(resource: str, pk: int, request: Request, db: DbDep,
               admin=Depends(require_roles(*EDIT_REF_ROLES),),
               force: bool = False):
    """Удаление; если запись используется — 409 и деактивация."""
    if resource in ("workers", "itr"):
        return delete_worker(pk=pk, request=request, db=db, admin=admin, resource=resource)
    spec = RESOURCES.get(resource)
    if not spec:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Справочник «{resource}» не найден")
    if resource == "organizations":
        lock_access(db)
    obj = get_or_404(db, spec.model, pk, spec.title)
    usage = _usage_count(db, spec, pk)
    used = {k: v for k, v in usage.items() if v}
    if used and (not force or resource == "work-type-categories" or
                 resource == "organizations" and "users" in used or
                 {"album_work_items", "album_material_items"}.intersection(used) or
                 resource == "units" and {"shift_work_items", "shift_material_items"}.intersection(used)):
        if hasattr(obj, "is_active"):
            obj.is_active = False
            if hasattr(obj, "version"):
                obj.version = (obj.version or 0) + 1
            db.commit()
        write_audit(db, action="ref_deactivate", user=admin, request=request, entity=resource,
                    entity_id=pk, detail={"used_by": used})
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"Запись используется ({used}) — выполнена деактивация вместо удаления",
        )
    db.delete(obj)
    db.commit()
    write_audit(db, action="ref_delete", user=admin, request=request, entity=resource, entity_id=pk)
    return {"ok": True, "deleted": pk}


# --------------------------------------------------------------------------- #
# персонал
# --------------------------------------------------------------------------- #
def list_workers(db: Session, user, *, active: bool | None = True, search: str | None = None,
                 limit: int = 50, offset: int = 0, speciality_id: int | None = None,
                 organization_id: int | None = None, kind: str | None = None,
                 resource: str = "workers") -> dict:
    q = select(Worker)
    if kind:
        q = q.where(_staff_scope(kind))
    if active is not None:
        q = q.where(Worker.is_active.is_(active))
    if speciality_id:
        q = q.where(Worker.speciality_id == speciality_id)
    if organization_id:
        q = q.where(Worker.organization_id == organization_id)
    q = q.order_by(Worker.full_name, Worker.id)
    if search:
        s = search.strip().casefold()
        matches = [w for w in db.scalars(q.limit(5000)) if s in w.full_name.casefold()
                   or (w.position and s in w.position.name.casefold())
                   or (not kind and (s in (w.personnel_number or "").casefold()
                                     or (w.speciality and s in w.speciality.name.casefold())))]
        items = matches[offset:offset + min(limit, 500)]
        total = len(matches)
    else:
        total = db.scalar(select(func.count()).select_from(q.order_by(None).subquery())) or 0
        items = db.scalars(q.limit(min(limit, 500)).offset(offset)).all()
    return {"items": [full_worker(w) for w in items], "total": int(total),
            "limit": limit, "offset": offset, "resource": resource,
            "can_edit": user.effective_role in EDIT_REF_ROLES,
            "title": ITR_TITLE if resource == "itr" else STAFF_SPEC.title}


@router.get("/workers/search")
def search_workers(db: DbDep, user=Depends(current_user), q: str = "", limit: int = 20):
    """Поиск по ФИО для подбора бригады (перекличка)."""
    s = (q or "").strip().lower()
    query = select(Worker).where(Worker.is_active.is_(True))
    workers = list(db.scalars(query.order_by(Worker.full_name).limit(3000)).all())
    if s:
        workers = [w for w in workers if s in w.full_name.lower()]
    return {"items": [full_worker(w) for w in workers[:max(1, min(limit, 200))]],
            "count": len(workers[:max(1, min(limit, 200))])}


@router.post("/workers/quick", status_code=status.HTTP_201_CREATED)
def quick_worker(payload: WorkerQuickIn, request: Request, db: DbDep, user=Depends(current_user)):
    """Быстрое добавление нового сотрудника в базу прямо из подбора бригады.

    Доступно прорабу (нужно для переклички) и офису; должности/специальности/
    организации создаются автоматически, если их нет в справочниках.
    """
    from ..load_staff import ensure_organization, ensure_position, ensure_speciality, _speciality_for

    name = " ".join(payload.full_name.split())
    if db.scalar(select(Worker).where(Worker.full_name == name)):
        raise HTTPException(status.HTTP_409_CONFLICT, f"Сотрудник «{name}» уже есть в базе")
    pos = ensure_position(db, payload.position) if payload.position else None
    spec_name = payload.speciality or (_speciality_for(payload.position) if payload.position else None)
    spec = ensure_speciality(db, spec_name) if spec_name else None
    org = ensure_organization(db, payload.organization) if payload.organization else None
    w = Worker(full_name=name, position_id=pos.id if pos else None,
               speciality_id=spec.id if spec else None,
               organization_id=org.id if org else (user.organization_id if user.effective_role == FOREMAN else None),
               personnel_number=payload.personnel_number, phone=payload.phone, source="manual")
    db.add(w)
    db.commit()
    db.refresh(w)
    write_audit(db, action="worker_quick_create", user=user, request=request,
                entity="worker", entity_id=w.id, detail={"full_name": name})
    return full_worker(w)


def create_worker(request: Request, db: Session, admin, data: dict, resource: str):
    payload = data.get("data", data)
    fio = " ".join(str(payload.get("full_name") or "").split())
    if not fio:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Поле «ФИО» обязательно")
    duplicate = select(Worker).where(Worker.full_name == fio)
    if resource == "itr":
        duplicate = duplicate.where(Worker.organization_id == (payload.get("organization_id") or None))
    if db.scalar(duplicate):
        raise HTTPException(status.HTTP_409_CONFLICT, f"Сотрудник «{fio}» уже есть в базе")
    w = Worker(full_name=fio, source="manual", staff_kind="itr" if resource == "itr" else None)
    _apply(STAFF_SPEC, w, {k: v for k, v in payload.items() if k != "full_name"}, db)
    db.add(w)
    db.commit()
    db.refresh(w)
    write_audit(db, action="ref_create", user=admin, request=request, entity=resource,
                entity_id=w.id, detail={"full_name": w.full_name})
    return full_worker(w)


def _get_staff(db: Session, pk: int, resource: str) -> Worker:
    w = get_or_404(db, Worker, pk, "Сотрудник")
    if resource == "itr" and w.staff_kind != "itr" and (not w.position or w.position.kind != "itr"):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Сотрудник ИТР не найден")
    return w


def update_worker(pk: int, request: Request, db: Session, admin, data: dict, resource: str):
    w = _get_staff(db, pk, resource)
    payload = dict(data.get("data", data))
    _check_version(w, payload.pop("version", None), "Сотрудник")
    if "full_name" in payload and payload["full_name"]:
        w.full_name = " ".join(str(payload["full_name"]).split())
    _apply(STAFF_SPEC, w, {k: v for k, v in payload.items() if k != "full_name"}, db, partial=True)
    if resource == "itr":
        w.staff_kind = "itr"
    w.version = (w.version or 0) + 1
    db.commit()
    write_audit(db, action="ref_update", user=admin, request=request, entity=resource,
                entity_id=pk, detail=payload)
    return full_worker(w)


def delete_worker(pk: int, request: Request, db: Session, admin, resource: str):
    w = _get_staff(db, pk, resource)
    used = {
        "shift_rollcall": db.scalar(select(func.count()).select_from(ShiftRollcall)
                                    .where(ShiftRollcall.worker_id == pk)) or 0,
        "work_facts": db.scalar(select(func.count()).select_from(FactWorker)
                                .where(FactWorker.worker_id == pk)) or 0,
        "timesheet": db.scalar(select(func.count()).select_from(ShiftWorkWorker)
                               .where(ShiftWorkWorker.worker_id == pk)) or 0,
        "users": db.scalar(select(func.count()).where(User.worker_id == pk)) or 0,
        "fact_drivers": db.scalar(select(func.count()).where(FactMachinery.driver_id == pk)) or 0,
        "report_drivers": db.scalar(select(func.count()).where(ShiftMachineryItem.driver_id == pk)) or 0,
    }
    if any(used.values()):
        w.is_active = False
        w.version = (w.version or 0) + 1
        db.commit()
        write_audit(db, action="ref_deactivate", user=admin, request=request,
                    entity=resource, entity_id=pk, detail=used)
        raise HTTPException(status.HTTP_409_CONFLICT,
                            f"Сотрудник используется в системе ({used}) — выполнен перевод в неактивные")
    db.delete(w)
    db.commit()
    write_audit(db, action="ref_delete", user=admin, request=request, entity=resource, entity_id=pk)
    return {"ok": True, "deleted": pk}
