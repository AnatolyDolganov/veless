"""SQLite staging and publishing boundaries for RD. Decimals are stored as text."""
from collections import Counter
from contextlib import contextmanager
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import sqlite3

from .normalize import amendment_revision
from .schemas import Document, Sheet, Stamp, SpecRow, VrsRow, DetailSketch, Provenance, Source, Table, TableKind
from .validate import document_issues

SCHEMA = Path(__file__).with_name("db.sql")
REVIEW_ID_TABLES = ("rd_revision", "rd_sheet", "rd_table", "rd_item", "rd_vrs", "rd_detail", "rd_issue")


def root():
    return Path(os.getenv("RD_DATA_DIR", Path(__file__).resolve().parents[2] / "data" / "rd"))


@lru_cache(maxsize=4)
def initialize(path):
    path.mkdir(parents=True, exist_ok=True)
    schema = SCHEMA.read_text(encoding="utf-8")
    with connection(path) as db:
        # Колонки, участвующие в индексах db.sql, должны появиться ДО executescript.
        has_revision = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='rd_revision'").fetchone()
        if has_revision:
            existing = {row["name"] for row in db.execute("PRAGMA table_info(rd_revision)")}
            for column, ddl in (("ai_note", "TEXT"), ("purpose", "TEXT NOT NULL DEFAULT 'import'"),
                                ("analysis_json", "TEXT"), ("analysis_data_hash", "TEXT")):
                if column not in existing:
                    db.execute(f"ALTER TABLE rd_revision ADD COLUMN {column} {ddl}")
            db.execute("DROP INDEX IF EXISTS ix_rd_revision_original_pdf")
        migrate_reparse_drafts(db, schema)
        db.executescript(schema)


def migrate_reparse_drafts(db, schema):
    # Rebuild the table to remove the old inline UNIQUE constraint. Child rows
    # keep their IDs and foreign keys to rd_revision throughout the upgrade.
    db.execute("PRAGMA foreign_keys=OFF")
    try:
        db.execute("BEGIN IMMEDIATE")
        columns = [row["name"] for row in db.execute("PRAGMA table_info(rd_revision)")]
        if columns and "reparse_of" not in columns:
            ddl = schema.split("CREATE TABLE IF NOT EXISTS rd_revision (", 1)[1].split(";", 1)[0]
            db.execute("CREATE TABLE rd_revision_new (" + ddl)
            names = ",".join(columns)
            db.execute(f"INSERT INTO rd_revision_new({names}) SELECT {names} FROM rd_revision")
            db.execute("DROP TABLE rd_revision")
            db.execute("ALTER TABLE rd_revision_new RENAME TO rd_revision")
            if db.execute("PRAGMA foreign_key_check").fetchone():
                raise sqlite3.IntegrityError("RD revision migration would leave invalid references")
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.execute("PRAGMA foreign_keys=ON")


@contextmanager
def connection(path=None, *, write=False):
    path = path or root()
    db = sqlite3.connect(path / "rd.sqlite3", timeout=20)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA foreign_keys=ON")
        if write:
            db.execute("BEGIN IMMEDIATE")
        yield db
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


def dumps(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def pdf_path(digest):
    return root() / digest[:2] / f"{digest}.pdf"


def preview_path(digest, index):
    return pdf_path(digest).with_suffix(f".{index}.webp")


def ai_parser_settings(db):
    row = db.execute("""SELECT enabled,address,port,username,host_key,timeout_seconds
                        FROM rd_ai_ssh_settings WHERE id=1""").fetchone()
    return dict(row, enabled=bool(row["enabled"])) if row else {"enabled": False}


def next_review_id(db, table):
    assert table in REVIEW_ID_TABLES
    return db.execute(f"""SELECT max(
        coalesce((SELECT max(id) FROM {table}),0),
        coalesce((SELECT last_id FROM rd_id_floor WHERE table_name=?),0)
    ) + 1""", (table,)).fetchone()[0]


def clear_reparsed_data(db, revision_id):
    # Preserve old ID ranges, so requests from a stale review cannot edit new rows.
    db.executemany("""INSERT INTO rd_id_floor(table_name,last_id) VALUES (?,?)
                   ON CONFLICT(table_name) DO UPDATE SET last_id=excluded.last_id""",
                   ((table, next_review_id(db, table) - 1) for table in REVIEW_ID_TABLES))
    db.execute("DELETE FROM rd_sheet WHERE revision_id=?", (revision_id,))
    db.execute("DELETE FROM rd_issue WHERE revision_id=?", (revision_id,))
    db.execute("DELETE FROM rd_link WHERE revision_id=?", (revision_id,))


def save_item(db, table_id, row_no, row, item_id=None):
    values = (row.group, row.pos, row.diameter_mm, row.length_mm, row.element_mark, row.name,
              row.note, row.model_dump_json(), row.prov.source, row.verified)
    if item_id is not None:
        db.execute("""
            UPDATE rd_item SET grp=?,pos=?,diameter_mm=?,length_mm=?,element_mark=?,name=?,note=?,
                payload_json=?,source=?,verified=? WHERE id=?""", (*values, item_id))
        return item_id
    return db.execute("""
        INSERT INTO rd_item (id,table_id,row_no,grp,pos,diameter_mm,length_mm,element_mark,name,note,
                             payload_json,source,verified) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                      (next_review_id(db, "rd_item"), table_id, row_no, *values)).lastrowid


def insert_issue(db, revision_id, issue, generated):
    db.execute("""
        INSERT INTO rd_issue(id,revision_id,sheet_no,pos,code,severity,message,payload_json,generated)
        VALUES(?,?,?,?,?,?,?,?,?)""", (next_review_id(db, "rd_issue"), revision_id, issue.sheet_no, issue.pos, issue.code,
                                    issue.severity, issue.message, dumps(issue.payload), generated))


def persist(db, revision_id, doc, sketches=None):
    sketches = sketches or {}
    matching = [s for s in doc.sheets if (s.stamp.cipher_norm, s.stamp.revision) == (doc.cipher_norm, doc.revision)]
    official = min(matching or doc.sheets,
                   key=lambda s: (s.stamp.prov.confidence < 1, s.sheet_no <= 0,
                                  s.stamp.prov.source != Source.rule, s.page_index)).stamp
    s = official.model_dump(mode="json")
    db.execute("""
        INSERT INTO rd_document(cipher_norm,cipher_raw,object_name,section,elevation,zero_abs,designer_org)
        VALUES(:cipher_norm,:cipher,:object_name,:section,:elevation,:zero_abs,:designer_org)
        ON CONFLICT(cipher_norm) DO NOTHING""", s)
    doc_id = db.execute("SELECT id FROM rd_document WHERE cipher_norm=?", (doc.cipher_norm,)).fetchone()[0]
    for sheet in doc.sheets:
        stamp = sheet.stamp
        sheet_id = db.execute("""
            INSERT INTO rd_sheet(id,revision_id,sheet_no,page_index,width_pt,height_pt,title,format_label,stamp_json,notes_json)
            VALUES(?,?,?,?,?,?,?,?,?,?)""", (next_review_id(db, "rd_sheet"), revision_id, sheet.sheet_no, sheet.page_index,
                                           sheet.width_pt, sheet.height_pt, stamp.title, stamp.format_label,
                                           stamp.model_dump_json(), dumps(sheet.notes))).lastrowid
        for n, table in enumerate(sheet.tables):
            table_id = db.execute("""
                INSERT INTO rd_table(id,sheet_id,kind,title_raw,title_elevation,bbox,ord) VALUES(?,?,?,?,?,?,?)""",
                                  (next_review_id(db, "rd_table"), sheet_id, table.kind, table.title_raw,
                                   str(table.title_elevation) if table.title_elevation is not None else None,
                                   dumps(table.prov.bbox), n)).lastrowid
            for r, row in enumerate(table.rows, 1):
                save_item(db, table_id, r, row)
            for r in table.vrs:
                db.execute("""
                    INSERT INTO rd_vrs(id,sheet_id,table_id,scope,element_mark,diameter_mm,payload_json)
                    VALUES(?,?,?,?,?,?,?)""", (next_review_id(db, "rd_vrs"), sheet_id, table_id, r.scope,
                                             r.element_mark, r.diameter_mm, r.model_dump_json()))
            for detail in table.details:
                detail_id = db.execute("""
                    INSERT INTO rd_detail(id,sheet_id,table_id,pos,variant_idx,payload_json) VALUES(?,?,?,?,?,?)""",
                    (next_review_id(db, "rd_detail"), sheet_id, table_id, detail.pos,
                     detail.variant_idx, detail.model_dump_json())).lastrowid
                if image := sketches.get((sheet.page_index, detail.sketch_bbox)):
                    link_sketch(db, sheet_id, detail_id, detail.sketch_bbox, image.read_bytes())
        db.executemany("INSERT INTO rd_placement(sheet_id,pos,payload_json) VALUES(?,?,?)",
                       ((sheet_id, r.pos, r.model_dump_json()) for r in sheet.placements))
        db.executemany("INSERT OR IGNORE INTO rd_link(revision_id,target_cipher_norm) VALUES(?,?)",
                       ((revision_id, target) for target in sheet.refs))
    for finding in doc.issues:
        insert_issue(db, revision_id, finding, finding.code not in ("E001", "E114", "W113"))
    db.execute("""
        UPDATE rd_revision SET document_id=?, revision=?, issued_date=?, status='review',
            parsed_at=CURRENT_TIMESTAMP, failure=NULL WHERE id=?""", (doc_id, doc.revision, official.issued_date, revision_id))


def revision_info(row):
    # Older workers saved 00 for these PDFs. Correct the label on read,
    # without modifying the reviewed rows or the publication status.
    return dict(row, revision=amendment_revision(row["filename"], row["revision"]))


def revision(db, revision_id):
    row = db.execute("""
        SELECT r.*, d.cipher_norm, a.revision_id IS NOT NULL AS archived
        FROM rd_revision r LEFT JOIN rd_document d ON r.document_id=d.id
        LEFT JOIN rd_archived_revision a ON a.revision_id=r.id WHERE r.id=?""", (revision_id,)).fetchone()
    return revision_info(row) if row else None


def link_sketch(db, sheet_id, detail_id, bbox, image):
    box = dumps(bbox)
    db.execute("INSERT INTO rd_sketch_image(sheet_id,bbox,webp) VALUES(?,?,?) ON CONFLICT DO NOTHING",
               (sheet_id, box, image))
    db.execute("""INSERT INTO rd_detail_image(detail_id,image_id)
                  SELECT ?,id FROM rd_sketch_image WHERE sheet_id=? AND bbox=? ON CONFLICT DO NOTHING""",
               (detail_id, sheet_id, box))


def sheets(db, revision_id):
    return db.execute("SELECT * FROM rd_sheet WHERE revision_id=? ORDER BY page_index", (revision_id,)).fetchall()


def unpack_sheet(row):
    result = dict(row)
    result["stamp"] = json.loads(result.pop("stamp_json"))
    result["notes"] = json.loads(result.pop("notes_json"))
    return result


def unpack_issue(row):
    result = dict(row)
    result["payload"] = json.loads(result.pop("payload_json"))
    return result


def unpack_item(row, kind):
    data = json.loads(row["payload_json"])
    # Older parsers copied the concrete volume unit onto the quantity.
    if kind == TableKind.spec_concrete and row["source"] == Source.rule and data["unit"] == "м³":
        data["unit"] = "шт" if data["qty"] is not None else None
    return {**data, "id": row["id"], "verified": bool(row["verified"])}


_NUMERIC_SHEET_LABEL = re.compile(r"\d+(?:\.\d+)*")


def issues(db, revision_id, severity=None):
    """Открытые/закрытые замечания с точным местом в PDF (page_index и номер листа)."""
    rows = db.execute("""
        SELECT i.*, s.page_index AS sheet_page_index, s.stamp_json AS sheet_stamp_json
        FROM rd_issue i
        LEFT JOIN rd_sheet s ON s.revision_id=i.revision_id AND s.sheet_no=i.sheet_no
        WHERE i.revision_id=? AND (? IS NULL OR i.severity=?)
        ORDER BY i.resolved, CASE i.severity WHEN 'error' THEN 0 WHEN 'warning' THEN 1 ELSE 2 END,i.id""",
                       (revision_id, severity, severity))
    output = []
    for row in rows:
        item = unpack_issue(row)
        page_index = row["sheet_page_index"]
        if page_index is None:
            page_index = item["payload"].get("page_index")
        if page_index is None and item["sheet_no"] is not None and item["sheet_no"] < 0:
            page_index = -item["sheet_no"]
        label = None
        if row["sheet_stamp_json"]:
            try:
                label = json.loads(row["sheet_stamp_json"]).get("sheet_label")
            except (TypeError, ValueError):
                label = None
        label = str(label or "").strip()
        if not _NUMERIC_SHEET_LABEL.fullmatch(label):
            label = str(item["sheet_no"]) if item["sheet_no"] and item["sheet_no"] > 0 else None
        item["page_index"] = page_index
        item["sheet_label"] = label
        if page_index is not None and item["payload"].get("page_index") is None:
            item["payload"] = {**item["payload"], "page_index": page_index}
        output.append(item)
    return output


def sheet_tables(db, sheet_id):
    output = []
    for table in db.execute("SELECT * FROM rd_table WHERE sheet_id=? ORDER BY ord", (sheet_id,)):
        output.append({
            **dict(table), "bbox": json.loads(table["bbox"]),
            "rows": [unpack_item(row, table["kind"]) for row in db.execute(
                "SELECT * FROM rd_item WHERE table_id=? ORDER BY row_no", (table["id"],))],
            "vrs": [{**json.loads(row["payload_json"]), "id": row["id"]} for row in db.execute(
                "SELECT id,payload_json FROM rd_vrs WHERE table_id=? ORDER BY id", (table["id"],))],
            "details": [{**json.loads(row["payload_json"]), "id": row["id"], "has_image": bool(row["has_image"])}
                        for row in db.execute("""
                SELECT d.id,d.payload_json,i.detail_id IS NOT NULL AS has_image FROM rd_detail d
                LEFT JOIN rd_detail_image i ON i.detail_id=d.id WHERE d.table_id=? ORDER BY d.id""", (table["id"],))],
        })
    return output


def audit(db, revision_id, actor_id, action, entity_id, before=None, after=None):
    db.execute("""INSERT INTO rd_audit(revision_id,actor_id,action,entity_id,before_json,after_json)
                  VALUES(?,?,?,?,?,?)""", (revision_id, actor_id, action, entity_id, dumps(before), dumps(after)))


def tables_with_deleted_items(db, revision_id):
    return {row[0] for row in db.execute("""
        SELECT DISTINCT json_extract(before_json, '$.table_id') FROM rd_audit
        WHERE revision_id=? AND action='delete_item'
    """, (revision_id,))}


def revalidate(db, revision_id):
    """Recheck arithmetic after edits. Keep acknowledgement only for the identical finding."""
    r = revision(db, revision_id)
    doc = Document(file_sha256=r["file_sha256"], filename=r["filename"],
                   cipher_norm=r["cipher_norm"], revision=r["revision"])
    for s in sheets(db, revision_id):
        sheet = Sheet(sheet_no=s["sheet_no"], page_index=s["page_index"], width_pt=s["width_pt"],
                      height_pt=s["height_pt"], stamp=Stamp.model_validate_json(s["stamp_json"]),
                      notes=json.loads(s["notes_json"]))
        for src in sheet_tables(db, s["id"]):
            sheet.tables.append(Table(
                kind=src["kind"], title_raw=src["title_raw"], title_elevation=src["title_elevation"],
                prov=Provenance(page=sheet.page_index, bbox=src["bbox"]),
                rows=[SpecRow.model_validate(it) for it in src["rows"]],
                vrs=[VrsRow.model_validate(it) for it in src["vrs"]],
                details=[DetailSketch.model_validate(it) for it in src["details"]],
            ))
        doc.sheets.append(sheet)

    def key(sheet_no, pos, code, severity, message, payload):
        return (sheet_no, pos, code, severity, message, payload)
    previous = {}
    for row in db.execute("SELECT * FROM rd_issue WHERE revision_id=? AND generated=1", (revision_id,)):
        previous.setdefault(key(row["sheet_no"], row["pos"], row["code"], row["severity"],
                                row["message"], row["payload_json"]), []).append(row["id"])
    for f in document_issues(doc):
        # Parser findings and source text warnings remain immutable.
        if f.code == "W113":
            continue
        ids = previous.get(key(f.sheet_no, f.pos, f.code, f.severity, f.message, dumps(f.payload)))
        if ids:
            ids.pop()
        else:
            insert_issue(db, revision_id, f, True)
    db.executemany("DELETE FROM rd_issue WHERE id=?", ((i,) for ids in previous.values() for i in ids))


def diff(db, current, previous):
    def groups(revision_id):
        rows = {}
        for s in sheets(db, revision_id):
            for t in sheet_tables(db, s["id"]):
                for r in t["rows"]:
                    key = (s["sheet_no"], t["kind"], r["group"], r["element_mark"],
                           r["parent_pos"], r["pos"], r["diameter_mm"], r["length_mm"])
                    values = {k: v for k, v in r.items() if k not in ("id", "prov", "verified", "steel_class_raw")}
                    rows.setdefault(key, []).append(values)
        return rows
    now, before = groups(current), groups(previous)
    result = []
    for key in sorted(now.keys() | before.keys(), key=str):
        a, b = before.get(key, []), now.get(key, [])
        if Counter(map(dumps, a)) != Counter(map(dumps, b)):
            result.append({"key": key, "before": a, "after": b,
                           "change": "added" if not a else "removed" if not b else "changed"})
    return result


def bridge_settings(db):
    row = db.execute("SELECT enabled,url,token,timeout_seconds,proposal_timeout_seconds "
                     "FROM rd_ai_bridge_settings WHERE id=1").fetchone()
    if row is None:
        return {"enabled": False, "url": "", "token": "", "timeout_seconds": 1500, "proposal_timeout_seconds": 900}
    return {"enabled": bool(row["enabled"]), "url": row["url"] or "", "token": row["token"] or "",
            "timeout_seconds": row["timeout_seconds"], "proposal_timeout_seconds": row["proposal_timeout_seconds"]}


def save_bridge_settings(db, values):
    db.execute("""INSERT INTO rd_ai_bridge_settings(id,enabled,url,token,timeout_seconds,proposal_timeout_seconds)
                VALUES(1,:enabled,:url,:token,:timeout_seconds,:proposal_timeout_seconds)
                ON CONFLICT(id) DO UPDATE SET enabled=excluded.enabled,url=excluded.url,
                    token=excluded.token,timeout_seconds=excluded.timeout_seconds,
                    proposal_timeout_seconds=excluded.proposal_timeout_seconds""",
               {**values, "enabled": int(values["enabled"])})
