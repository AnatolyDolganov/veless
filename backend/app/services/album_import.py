"""Validate and preview a workbook scoped to one drawing album."""
from hashlib import sha256
from io import BytesIO
import json
from math import isfinite
from zipfile import ZipFile

from fastapi import HTTPException
from openpyxl import Workbook, load_workbook
from sqlalchemy import select

from ..models import AlbumConstruction, AlbumMaterialItem, AlbumRdPublication, AlbumWorkItem, Unit
from .album_pdf_plan import row_ids
from .catalog_identity import material_identity
from .site_catalog import ENTRIES, new_reference, normalize

SHEETS = {"Работы": "works", "Материалы": "materials"}
LEGACY_HEADERS = ("Код", "Наименование", "Единица", "План", "Примечание", "Шифр альбома")
SCOPE_HEADERS = ("Наименование конструкции", "Обозначение", "Тип привязки")
LEGACY_SCOPED_HEADERS = LEGACY_HEADERS + SCOPE_HEADERS
HEADERS = (*LEGACY_HEADERS[:3], "Объём работ по РД", *LEGACY_HEADERS[4:], *SCOPE_HEADERS)
MATERIAL_HEADERS = (*HEADERS[:3], "Количество по РД", *HEADERS[4:])
MAX_BYTES = 12 * 1024 * 1024
MAX_ROWS = 5000


def template():
    book = Workbook()
    book.remove(book.active)
    for title in SHEETS:
        ws = book.create_sheet(title)
        ws.append(HEADERS if SHEETS[title] == "works" else MATERIAL_HEADERS)
        ws.freeze_panes = "A2"
        for column, width in zip("ABCDEFGHI", (20, 52, 14, 23, 38, 23, 42, 21, 22)):
            ws.column_dimensions[column].width = width
    buf = BytesIO()
    book.save(buf)
    return buf.getvalue()


def read_upload(file):
    if not (file.filename or "").lower().endswith(".xlsx"):
        raise HTTPException(422, "Выберите файл .xlsx")
    data = file.file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise HTTPException(413, "Файл больше 12 МБ")
    return data


def prepare(db, album, data, update):
    try:
        with ZipFile(BytesIO(data)) as archive:
            if sum(x.file_size for x in archive.infolist()) > 64 * 1024 * 1024:
                raise HTTPException(413, "Книга Excel слишком большая")
        book = load_workbook(BytesIO(data), read_only=True, keep_links=False)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(422, "Не удалось прочитать книгу .xlsx") from exc
    publication = db.get(AlbumRdPublication, album.id)
    pdf_ids = row_ids(publication)
    rows, issues, states = [], [], []
    unit_key = lambda value: normalize(value).replace("³", "3").replace("²", "2")
    units = {}
    for unit in db.scalars(select(Unit).where(Unit.is_active.is_(True))):
        for key in {unit_key(unit.name), unit_key(unit.code)} - {""}:
            units.setdefault(key, set()).add(unit.id)
    counts = dict(create=0, update=0, skip=0, new_refs=0, new_constructions=0)
    constructions = {c.designation_key: c for c in db.scalars(select(AlbumConstruction).where(
        AlbumConstruction.album_id == album.id))}
    new_scopes = {}
    try:
        if not set(book.sheetnames).intersection(SHEETS):
            raise HTTPException(422, "Добавьте хотя бы один лист: «Работы» или «Материалы»")
        for sheet, kind in SHEETS.items():
            if sheet not in book:
                continue
            data_rows = book[sheet].iter_rows(max_col=len(HEADERS))
            headers = tuple(c.value for c in next(data_rows, ()))
            quantity_title = (HEADERS if kind == "works" else MATERIAL_HEADERS)[3]
            if len(headers) > 3 and headers[3] == quantity_title:
                headers = (*headers[:3], LEGACY_HEADERS[3], *headers[4:])
            legacy = headers in (LEGACY_HEADERS + (None, None, None),
                                 LEGACY_HEADERS[:-1] + (None, None, None, None))
            if headers != LEGACY_SCOPED_HEADERS and not legacy:
                issues.append({"sheet": sheet, "row": 1, "error": "Используйте заголовки шаблона"})
                continue
            ref, _, _, plan, column = ENTRIES[kind]
            name_key = material_identity if kind == "materials" else normalize
            names, codes = {}, {}
            for obj in db.scalars(select(ref)):
                for key, index in ((name_key(obj.name), names), (normalize(obj.code), codes)):
                    if key:
                        index.setdefault(key, []).append(obj)
            plans = {(getattr(x, column.key), x.construction_id): x for x in db.scalars(
                select(plan).where(plan.album_id == album.id))}
            seen, new_refs, new_codes = set(), {}, {}
            field = "planned_volume" if kind == "works" else "planned_quantity"
            for number, cells in enumerate(data_rows, 2):
                if number > MAX_ROWS + 1:
                    raise HTTPException(413, f"На листе «{sheet}» больше {MAX_ROWS} строк")
                code, name, unit, amount, note, album_code, scope_name, designation, scope_type = (
                    c.value for c in cells)
                if all(c.value in (None, "") for c in cells):
                    continue
                try:
                    if any(c.data_type == "f" for c in cells):
                        raise ValueError("Замените формулу значением")
                    code, name, note = (str(x).strip() if x is not None else "" for x in (code, name, note))
                    if len(code) > 32 or len(name) > 255 or len(note) > 2000:
                        raise ValueError("Слишком длинный код, наименование или примечание")
                    if not code and not name:
                        raise ValueError("Укажите код или наименование")
                    if album_code and normalize(album_code) not in {
                        normalize(x) for x in [album.code, *(album.former_codes or [])]
                    }:
                        raise ValueError("Шифр не соответствует открытому альбому")
                    candidates = codes.get(normalize(code), []) if code else names.get(name_key(name), [])
                    if len(candidates) > 1:
                        raise ValueError("Справочник содержит несколько совпадений")
                    obj = candidates[0] if candidates else None
                    named = names.get(name_key(name), [])
                    if code and ((obj and name and name_key(obj.name) != name_key(name)) or (not obj and named)):
                        raise ValueError("Код и наименование не совпадают со справочником")
                    if obj and (not obj.is_active or getattr(obj, "is_shop", False)):
                        raise ValueError("Позиция неактивна или формируется из журнала цеха")
                    if not obj and not name:
                        raise ValueError("Для новой позиции требуется наименование")
                    unit_ids = units.get(unit_key(unit), set())
                    if len(unit_ids) != 1:
                        raise ValueError("Укажите однозначную единицу из справочника")
                    unit_id = next(iter(unit_ids))
                    if obj and obj.unit_id != unit_id:
                        raise ValueError("Единица не совпадает со справочником")
                    try:
                        qty = float(str(amount).replace(" ", "").replace(",", "."))
                    except ValueError:
                        raise ValueError("Объём должен быть числом") from None
                    if not isfinite(qty) or qty < 0:
                        raise ValueError("Объём должен быть конечным неотрицательным числом")
                    scope = None
                    scope_key = None
                    scope_name, designation = (str(v).strip() if v is not None else "" for v in (scope_name, designation))
                    if not legacy:
                        scope_key = normalize(designation)
                        if not scope_key or len(designation) > 64 or len(scope_name) > 255:
                            raise ValueError("Укажите обозначение (до 64 знаков) и наименование (до 255)")
                        scope = constructions.get(scope_key)
                        scope_kind = normalize(scope_type)
                        if scope_kind not in ("", "конструкция", "группа"):
                            raise ValueError("Тип привязки: «Конструкция» или «Группа»")
                        group = scope.is_group if scope and not scope_kind else scope_kind == "группа"
                        if group and kind == "works":
                            raise ValueError("Работу можно привязать только к отдельной конструкции")
                        if scope:
                            if group != scope.is_group or (not publication and scope_name and
                                                          normalize(scope_name) != normalize(scope.name)):
                                raise ValueError("Обозначение уже имеет другое наименование или тип в альбоме")
                            scope_name, designation = scope.name, scope.designation
                        elif group:
                            raise ValueError("Сначала создайте группу и её состав в карточке альбома")
                        elif not scope_name:
                            raise ValueError("Для новой конструкции требуется наименование")
                        elif scope_key in new_scopes and normalize(scope_name) != normalize(new_scopes[scope_key]):
                            raise ValueError("Наименование конструкции для этого обозначения различается в книге")
                    elif scope_name or designation or scope_type:
                        raise ValueError("Для привязки к конструкции используйте новый шаблон")
                    ref_key = name_key(name)
                    code_key = normalize(code)
                    if not obj:
                        candidate = (code_key, unit_id)
                        if (ref_key in new_refs and new_refs[ref_key] != candidate) or (
                            code_key and code_key in new_codes and new_codes[code_key] != ref_key
                        ):
                            raise ValueError("Код, название или единица новой позиции различаются в книге")
                    key = (obj.id if obj else ref_key, scope_key)
                    if key in seen:
                        raise ValueError("Повтор позиции для одной конструкции или группы")
                    current = plans.get((obj.id, scope.id if scope else None)) if obj and (scope or not scope_key) else None
                    if current and current.unit_id not in (None, unit_id):
                        raise ValueError("Единица не совпадает с ранее сохранённой позицией")
                    if current and kind == "works" and not current.is_active:
                        raise ValueError("Позиция ВОР неактивна, сначала восстановите её в карточке альбома")
                    overlap = bool(current and current.id in pdf_ids[kind])
                    before = getattr(current, field) if current and (not publication or overlap) else None
                    action = "skip" if publication or (current and kind == "works" and current.rd_sheet_sources) else "create" if not current else (
                        "update" if update and (before != qty or (current.note or "") != note) else "skip"
                    )
                    seen.add(key)
                    if not publication and not obj and ref_key not in new_refs:
                        new_refs[ref_key] = candidate
                        if code_key:
                            new_codes[code_key] = ref_key
                        counts["new_refs"] += 1
                    if not publication and scope_key and not scope and scope_key not in new_scopes:
                        new_scopes[scope_key] = scope_name
                        counts["new_constructions"] += 1
                    rows.append(dict(kind=kind, sheet=sheet, row=number, name=obj.name if obj else name,
                                     code=code, unit=str(unit), unit_id=unit_id, quantity=qty,
                                     before=before, note=note, ref_id=obj.id if obj else None, action=action, pdf_overlap=overlap,
                                     scope_id=scope.id if scope else None, scope_key=scope_key,
                                     construction_name=scope_name, designation=designation))
                    states.append([current.note, getattr(current, "is_active", True)] if current else None)
                    counts[action] += 1
                except ValueError as exc:
                    issues.append({"sheet": sheet, "row": number, "error": str(exc)})
    except (OSError, SyntaxError) as exc:
        raise HTTPException(422, "Не удалось прочитать строки книги") from exc
    finally:
        book.close()
    if not rows and not issues:
        issues.append({"sheet": "", "row": 0, "error": "В книге нет позиций"})
    token = sha256(json.dumps([album.id, album.code, sha256(data).hexdigest(),
                               update, bool(publication), rows, issues, states], sort_keys=True).encode()).hexdigest()
    return dict(rows=rows, issues=issues, counts=counts, token=token, review_only=bool(publication),
                can_apply=bool(rows and not issues and not publication))


def apply(db, album, preview):
    new_refs, new_scopes = {}, {}
    for row in preview["rows"]:
        if row["action"] == "skip":
            continue
        works = row["kind"] == "works"
        ref_key = (row["kind"], (normalize if works else material_identity)(row["name"]))
        ref_id = row["ref_id"] or new_refs.get(ref_key)
        if ref_id is None:
            ref_id = new_reference(db, row["kind"], row["name"], row["unit_id"], row["code"] or None).id
            new_refs[ref_key] = ref_id
        scope_key = row["scope_key"]
        scope_id = row["scope_id"] or new_scopes.get(scope_key)
        if scope_key and scope_id is None:
            scope = AlbumConstruction(album_id=album.id, name=row["construction_name"],
                                      designation=row["designation"], designation_key=scope_key, is_group=False)
            db.add(scope)
            db.flush()
            scope_id = new_scopes[scope_key] = scope.id
        model = AlbumWorkItem if works else AlbumMaterialItem
        field = model.work_type_id if works else model.material_id
        item = db.scalar(select(model).where(model.album_id == album.id, field == ref_id,
                                             model.construction_id == scope_id))
        if item is None:
            item = model(album_id=album.id, construction_id=scope_id, unit_id=row["unit_id"], **{field.key: ref_id})
            db.add(item)
        if works:
            item.planned_volume = row["quantity"]
        else:
            item.planned_quantity = row["quantity"]
        item.note = row["note"] or None
