"""Review concrete quantities without modifying archived source rows."""
from decimal import Decimal


def revision_source(db, revision_id):
    from . import repository as rd
    return [(sheet["sheet_no"], table["kind"], {**row, "sheet_id": sheet["id"], "table_id": table["id"]})
            for sheet in rd.sheets(db, revision_id) for table in rd.sheet_tables(db, sheet["id"])
            for row in table["rows"]]


def reconciliation(source):
    result = []
    for stem, label in (("колонн", "Колонны"), ("стен", "Стены")):
        positions = [(sheet, row) for sheet, kind, row in source if kind == "spec_concrete"
                     and stem in (row.get("name") or "").casefold()]
        references = [(sheet, row) for sheet, kind, row in source if kind == "vrs"
                      and stem in (row.get("pos") or "").casefold() and row.get("volume_m3") is not None]
        if not positions or not references:
            continue
        def unresolved(row):
            return (not row.get("verified") or row.get("uncertain") or row.get("volume_m3") is None
                    or (not row.get("volume_basis") and row.get("qty") is not None and Decimal(str(row["qty"])) > 1))
        pending = [(sheet, row) for sheet, row in positions if unresolved(row)]
        total = sum((Decimal(str(row.get("volume_total_m3") if row.get("volume_basis") else row["volume_m3"]))
                     for _, row in positions if row.get("volume_m3") is not None
                     and not unresolved(row)), Decimal(0))
        # Only a unique reference can be compared; the engineer must also check its scope.
        reference = Decimal(str(references[0][1]["volume_m3"])) if len(references) == 1 else None
        multiple_tables = len({row.get("table_id") for _, row in positions}) > 1
        result.append({"label": label, "calculated": str(total), "incomplete": len(pending),
                       "reference": str(reference) if reference is not None else None,
                       "reference_sheet": references[0][0] if reference is not None else None,
                       "multiple_tables": multiple_tables,
                       "difference": str(total - reference) if reference is not None and not pending and not multiple_tables else None})
    return result


def candidates(source):
    return [{"id": row["id"], "sheet_id": row["sheet_id"], "table_id": row["table_id"], "sheet_no": sheet, "pos": row["pos"],
             "qty": row.get("qty"), "volume": row.get("volume_m3"), "uncertain": row.get("uncertain")}
            for sheet, kind, row in source if kind == "spec_concrete" and not row.get("volume_basis")
            and row.get("qty") is not None and Decimal(str(row["qty"])) > 1 and row.get("volume_m3") is not None]
