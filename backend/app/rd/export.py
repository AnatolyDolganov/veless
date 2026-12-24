from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

from .repository import dumps, issues, sheet_tables, sheets, unpack_sheet
from .schemas import Group

SPECS = {
    "spec_concrete": "Бетон", "spec_rebar": "Арматура", "spec_assembly": "Арматура",
    "spec_coupler": "Муфты", "spec_embedded": "Закладные", "spec_anchor": "Закладные",
    "spec_aux": "Вспомогательные материалы", "spec_metal": "Металлопрокат",
    "spec_network": "Материалы НВК", "work_quantities": "Ведомость работ", "vrs": "Бетон", "vrs_opening": "Бетон",
}
SPEC_FIELDS = (
    "group", "element_mark", "parent_pos", "pos", "name", "designation", "concrete_class", "concrete_grade",
    "section_mm", "plate_thickness_mm", "volume_m3", "steel_class", "diameter_mm", "length_mm", "length_variable",
    "qty", "unit", "mass_unit_kg", "mass_total_kg", "note", "uncertain", "verified", "assembly_count",
    "volume_source_m3", "volume_unit_m3", "volume_basis", "volume_basis_reason",
)
NUMBER_FIELDS = {
    "volume_m3", "volume_source_m3", "volume_unit_m3", "qty", "assembly_count", "mass_unit_kg", "mass_total_kg", "diameter_mm", "length_mm", "plate_thickness_mm",
}
SPEC_HEADERS = (
    "Группа", "Марка элемента", "Родительская позиция", "Позиция", "Наименование", "Обозначение",
    "Класс бетона", "Марка бетона", "Сечение, мм", "Толщина плиты, мм", "Объём работ по РД (м³)", "Класс стали",
    "Диаметр, мм", "Длина, мм", "Переменная длина", "Количество", "Ед.", "Масса ед., кг",
    "Масса всего, кг", "Примечание", "Неопределённо", "Проверено", "Количество изделий по ВРС",
    "Исходный объём, м³", "Объём на изделие, м³", "Основание объёма", "Источник подтверждения",
)


def workbook(db, r, order_only):
    book = Workbook()
    book.remove(book.active)

    def sheet(name, headers):
        ws = book.create_sheet(name)
        ws.append(headers)
        ws.freeze_panes = "B2"
        return ws

    def append(ws, values):
        ws.append(values)
        # Preserve literal source strings, including ones beginning with '='.
        for cell in ws[ws.max_row]:
            if isinstance(cell.value, str):
                cell.data_type = "s"

    passport = sheet("Паспорт", ("Поле", "Значение", "Лист"))
    for key, label in (("cipher_norm", "Шифр"), ("revision", "Ревизия"), ("filename", "Файл"),
                       ("file_sha256", "SHA256"), ("status", "Статус")):
        append(passport, (label, r[key]))
    aux_name = SPECS["spec_aux"]
    specs = {name: sheet(name, ("Лист", "Тип", *SPEC_HEADERS))
             for name in dict.fromkeys(SPECS.values()) if name not in (aux_name, SPECS["spec_metal"], SPECS["spec_network"], SPECS["work_quantities"])}
    vrs = sheet("ВРС", ("Лист", "Область", "Марка", "Класс", "Диаметр", "Масса, кг", "Подытог", "Всего, кг", "Итого по классу, кг"))
    details = sheet("Детали", ("Лист", "Позиция", "Вариант", "Параметры", "Переменные"))
    findings = sheet("Проблемы", ("Лист", "Код", "Важность", "Позиция", "Описание", "Закрыто", "Обоснование"))
    for row in sheets(db, r["id"]):
        s = unpack_sheet(row)
        stamp = s["stamp"]
        label = stamp.get("sheet_label") or (s["sheet_no"] if s["sheet_no"] > 0 else f"PDF {s['page_index'] + 1}")
        append(passport, ("Лист", stamp["title"], label))
        for key in ("issued_date", "designer_org", "elevation", "object_name", "section", "format_label"):
            if stamp[key] is not None:
                append(passport, (key, stamp[key], label))
        tables = sheet_tables(db, row["id"])
        uncertain_parents = {r["pos"] for t in tables for r in t["rows"] if r["uncertain"] or r["length_variable"]
                             or (r.get("volume_needs_basis") and not r.get("volume_basis"))}
        variable_details = {d["pos"] for t in tables for d in t["details"] if d["variable"]}
        for t in tables:
            for item in t["rows"]:
                if order_only and (item["uncertain"] or item["length_variable"] or not item["verified"]
                                   or item.get("assembly_count_required") and not item.get("assembly_count")
                                   or (item.get("volume_needs_basis") and not item.get("volume_basis"))
                                   or item["parent_pos"] in uncertain_parents or item["pos"] in variable_details
                                   or item["group"] == Group.materials or t["kind"] in ("spec_assembly", "work_quantities")):
                    continue
                values = [item.get(field) for field in SPEC_FIELDS]
                values[SPEC_FIELDS.index("volume_source_m3")] = item.get("volume_m3")
                if item.get("volume_basis"):
                    values[SPEC_FIELDS.index("volume_m3")] = item.get("volume_total_m3")
                elif item.get("volume_needs_basis"):
                    values[SPEC_FIELDS.index("volume_m3")] = None
                for n, field in enumerate(SPEC_FIELDS):
                    if values[n] is not None and field in NUMBER_FIELDS:
                        values[n] = float(values[n])
                    elif isinstance(values[n], list):
                        values[n] = " × ".join(map(str, values[n]))
                name = SPECS[t["kind"]]
                if name not in specs:
                    specs[name] = sheet(name, ("Лист", "Тип", *SPEC_HEADERS))
                append(specs[name], (label, t["kind"], *values))
            if not order_only:
                for item in t["vrs"]:
                    subtotal = item["subtotal_label"]
                    mass = float(item["mass_kg"])
                    append(vrs, (label, item["scope"], item["element_mark"],
                                 None if subtotal == "Всего" else item["steel_class"], item["diameter_mm"],
                                 None if item["is_subtotal"] else mass, subtotal,
                                 mass if subtotal == "Всего" else None, mass if subtotal == "Итого" else None))
                for item in t["details"]:
                    append(details, (label, item["pos"], item["variant_idx"], dumps(item["params"]), item["variable"]))
    for item in issues(db, r["id"]):
        append(findings, (item["sheet_no"], item["code"], item["severity"], item["pos"], item["message"],
                          bool(item["resolved"]), item["resolution_note"]))
    for ws in book.worksheets:
        ws.auto_filter.ref = ws.dimensions
        for n, cell in enumerate(ws[1], 1):
            cell.font = Font(bold=True)
            ws.column_dimensions[get_column_letter(n)].width = min(38, max(13, len(str(cell.value)) + 3))
    output = BytesIO()
    book.save(output)
    return output.getvalue()
