"""Compare a fresh extraction to stored rows without modifying the revision."""
from collections import Counter
import json

from . import repository as rd
from .schemas import Source


def table_entries(sheet_no, kind, rows, vrs, details):
    for records, keys in (
        (rows, ("group", "element_mark", "parent_pos", "pos", "diameter_mm")),
        (vrs, ("scope", "element_mark", "steel_class", "diameter_mm", "is_subtotal", "subtotal_label")),
        (details, ("pos", "variant_idx")),
    ):
        for row in records:
            identity = [row.get(key) for key in keys]
            mark = row.get("pos") or row.get("element_mark")
            values = {key: value for key, value in row.items()
                      if key not in {"id", "prov", "verified", "steel_class_raw", "sketch_bbox", "has_image"}}
            if values.get("assembly_count") is None:
                values.pop("assembly_count", None)
            if not values.get("assembly_count_required"):
                values.pop("assembly_count_required", None)
            for field in ("volume_basis", "volume_unit_m3", "volume_total_m3", "volume_basis_reason", "volume_needs_basis"):
                if values.get(field) in (None, False):
                    values.pop(field, None)
            yield (sheet_no, kind, mark, *identity), values


def report(db, revision_id, doc):
    before, after = {}, {}
    candidates = []
    ocr_sheets = []
    deleted_tables = rd.tables_with_deleted_items(db, revision_id)

    def collect(target, sheet_no, kind, rows, vrs, details):
        for key, values in table_entries(sheet_no, kind, rows, vrs, details):
            target.setdefault(key, Counter())[rd.dumps(values)] += 1

    for sheet in rd.sheets(db, revision_id):
        for table in rd.sheet_tables(db, sheet["id"]):
            collect(before, sheet["sheet_no"], table["kind"], table["rows"], table["vrs"], table["details"])
    saved_sheets = {s["page_index"]: s for s in rd.sheets(db, revision_id)}
    for sheet in doc.sheets:
        saved = saved_sheets.get(sheet.page_index)
        if saved and saved["sheet_no"] != sheet.sheet_no and sheet.stamp.prov.source == Source.ocr:
            ocr_sheets.append({"page_index": sheet.page_index, "sheet_no": sheet.sheet_no})
        saved_tables = rd.sheet_tables(db, saved["id"]) if saved and saved["sheet_no"] == sheet.sheet_no else []
        for table in sheet.tables:
            # Only recover a completely empty rebar table with an unambiguous match.
            matches = [t for t in saved_tables if t["kind"] == table.kind == "spec_rebar"
                       and t["title_raw"] == table.title_raw and t["bbox"] == list(table.prov.bbox or ())]
            parsed_matches = [t for t in sheet.tables if t.kind == table.kind and t.title_raw == table.title_raw
                              and t.prov.bbox == table.prov.bbox]
            if (len(matches) == len(parsed_matches) == 1 and not matches[0]["rows"] and table.rows
                    and matches[0]["id"] not in deleted_tables):
                candidates.append({
                    "table_id": matches[0]["id"], "sheet_id": saved["id"],
                    "sheet_no": sheet.sheet_no, "title": table.title_raw,
                    "bbox": list(table.prov.bbox), "rows": [r.model_dump(mode="json") for r in table.rows],
                })
            collect(after, sheet.sheet_no, table.kind,
                    [r.model_dump(mode="json") for r in table.rows],
                    [r.model_dump(mode="json") for r in table.vrs],
                    [r.model_dump(mode="json") for r in table.details])

    changes = []
    for key in sorted(before.keys() | after.keys(), key=str):
        a, b = before.get(key, Counter()), after.get(key, Counter())
        if a != b:
            changes.append({"sheet_no": key[0], "kind": key[1], "mark": key[2],
                            "change": "changed" if a and b else "added" if b else "removed",
                            "before": [json.loads(row) for row in (a - b).elements()],
                            "after": [json.loads(row) for row in (b - a).elements()]})
    return {"changes": changes, "restore_candidates": candidates, "ocr_sheets": ocr_sheets, "errors": [
        {"code": issue.code, "message": issue.message, "sheet_no": issue.sheet_no, "pos": issue.pos}
        for issue in doc.issues if issue.severity == "error"
    ]}
