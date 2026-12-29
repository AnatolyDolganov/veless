"""Manual corrections on confirmed Excel rows; shared linked quantities stay on the row."""
from datetime import date

from fastapi import HTTPException
from sqlalchemy import select

from ..models import DrawingAlbum, ExcelHistoryRow, WorkbookCatalogLink
from .excel_history import BOOKS, NUMBERS, PLAN_BY_FACT, clean, fingerprint, identity, number
from .workbook_catalog import bind_rows


def snapshot(row):
    return {"details": row.details, "amount": row.amount,
            "date": row.record_date.isoformat() if row.record_date else None,
            "excluded": bool(row.is_excluded)}


def version(row, batch):
    return fingerprint([row.id, batch.id, batch.revision, batch.digest, snapshot(row)])


def fields(spec):
    return [{"key": key, "label": label, "format": (
        "date" if key == "day" else "number" if key in NUMBERS else "text"),
        "required": key == "day" or (key == spec.amount and not spec.plan)}
        for key, label in (*spec.fields.items(), *spec.optional) if key != "code"]


def source_key(album_id, stream, row_no, details):
    return fingerprint([album_id, stream, row_no, {k: v for k, v in details.items() if k != "plan_row"}])


def update(db, batch, row, changes, excluded):
    from .excel_history import active_branch

    album = db.get(DrawingAlbum, row.album_id)
    if not album or not active_branch(album):
        raise HTTPException(409, "Альбом или его ветка неактивны.")
    spec = BOOKS[batch.kind][row.stream]
    by_key = {field["key"]: field for field in fields(spec)}
    if changes.keys() - by_key.keys():
        raise HTTPException(422, "Поле не относится к этому листу Excel.")
    old = snapshot(row)
    values = dict(row.details)
    for key, value in changes.items():
        label = by_key[key]["label"]
        if key == "day":
            try:
                values[key] = date.fromisoformat(value).isoformat()
            except (TypeError, ValueError):
                raise HTTPException(422, "Укажите корректную дату.") from None
        elif key in NUMBERS:
            parsed = number(value) if isinstance(value, (int, float)) and 0 <= value <= 1e12 else None
            if value is not None and (parsed is None or parsed < 0 or parsed > 1e12):
                raise HTTPException(422, f"«{label}»: укажите допустимое неотрицательное число.")
            if parsed is None and by_key[key]["required"]:
                raise HTTPException(422, f"«{label}»: укажите значение.")
            if key == "diameter" and parsed is not None and parsed <= 0:
                raise HTTPException(422, "Диаметр должен быть больше нуля.")
            values[key] = parsed
        else:
            if not isinstance(value, str) or len(value) > 1000:
                raise HTTPException(422, f"«{label}»: допустим текст до 1000 символов.")
            values[key] = clean(value)
            if key == "grade" and batch.kind == "rebar":
                values[key] = values[key].upper().replace("A", "А")
    identity_fields = set(spec.identity) | {"construct", "length", "axis", "level", "weight_per_meter"}
    identities_changed = any(values.get(key) != row.details.get(key) for key in identity_fields)
    related = [row] if identities_changed else []
    if identities_changed:
        required = tuple(k for k in spec.identity if k != "element")
        if not (row.stream == "concrete_fact" and values["construct"]) and not all(
                values.get(key) not in (None, "") for key in required):
            raise HTTPException(422, "Заполните поля, определяющие позицию.")
        if spec.plan:
            related += [other for other in db.scalars(select(ExcelHistoryRow).where(
                ExcelHistoryRow.batch_id == batch.id, ExcelHistoryRow.album_id == row.album_id,
                ExcelHistoryRow.stream.in_(PLAN_BY_FACT))) if other.details.get("plan_row") == row.row_no]
        else:
            candidates = [plan for plan in db.scalars(select(ExcelHistoryRow).where(
                ExcelHistoryRow.batch_id == batch.id, ExcelHistoryRow.album_id == row.album_id,
                ExcelHistoryRow.stream == PLAN_BY_FACT[row.stream], ExcelHistoryRow.is_excluded.is_not(True)))
                if identity(plan.details, spec.identity) == identity(values, spec.identity)
                and all(not values.get(key) or not plan.details.get(key) or
                        identity(plan.details, (key,)) == identity(values, (key,))
                        for key in (("construct", "axis", "level") if batch.kind == "concrete" else ("length",)))]
            if len(candidates) > 1:
                raise HTTPException(409, "Найдено несколько строк с объёмами по РД. Уточните конструкцию или позицию.")
            if not candidates and not values.get("construct"):
                raise HTTPException(422, "Укажите конструкцию для факта без соответствующей строки РД.")
            values["plan_row"] = candidates[0].row_no if candidates else None
    if values != row.details and row.original_values is None:
        row.original_values = {k: old[k] for k in ("details", "amount", "date")}
    row.details = values
    if spec.amount in changes:
        row.amount = values[spec.amount] or 0
    if "day" in changes:
        row.record_date = date.fromisoformat(values["day"])
    if excluded is not None:
        row.is_excluded = excluded

    for item in related:
        link = db.get(WorkbookCatalogLink, item.id)
        if link:
            db.delete(link)
    if related:
        bind_rows(db)
    from .quantity_sources import migrate_excel_plans
    migrate_excel_plans(db, album_id=row.album_id)
    return old, snapshot(row)
