"""Run as a separate process: python -m app.rd.worker."""
import argparse
import fcntl
from hashlib import file_digest
from io import BytesIO
import json
import logging
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time

from PIL import Image
import pymupdf

from .pipeline import parse_document
from . import ai_parser, analysis as rd_analysis, bridge_client, comparison
from .extract import page_words, read_tables
from .pdf_text import repair_text_layer
from .repository import ai_parser_settings, bridge_settings as load_bridge_settings, clear_reparsed_data, connection, dumps, initialize, link_sketch, pdf_path, persist, preview_path, revision, root

log = logging.getLogger(__name__)
DPI = 150
MAX_RENDER_PIXELS = 20_000_000


def stamp_ocr_enabled():
    return os.getenv("RD_OCR_STAMPS", "1") != "0"


def table_ocr_enabled():
    return os.getenv("RD_OCR_TABLES", "1") != "0"


def cache_preview(page, index, digest):
    target = preview_path(digest, index)
    if target.is_file():
        return
    scale = min(DPI / 72, (MAX_RENDER_PIXELS / page.rect.get_area()) ** 0.5)
    pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csRGB, alpha=False)
    image = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    temp = target.with_suffix(".tmp")
    try:
        image.save(temp, format="WEBP", quality=86)
        os.replace(temp, target)
    finally:
        temp.unlink(missing_ok=True)


def render_sketch(page, box):
    clip = pymupdf.Rect(box) & page.rect
    if clip.is_empty:
        return None
    scale = min(180 / 72, (1_000_000 / clip.get_area()) ** 0.5)
    pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), clip=clip, colorspace=pymupdf.csRGB, alpha=False)
    out = BytesIO()
    Image.frombytes("RGB", (pix.width, pix.height), pix.samples).save(out, format="WEBP", lossless=True)
    return out.getvalue()


def run_next():
    with connection(write=True) as db:
        row = db.execute("SELECT * FROM rd_revision WHERE status='queued' ORDER BY id LIMIT 1").fetchone()
        if not row:
            return False
        revision_id, digest = row["id"], row["file_sha256"]
        purpose = row["purpose"] if "purpose" in row.keys() else "import"
        agent_settings = ai_parser_settings(db)
        bridge_settings = bridge_client.BridgeSettings.model_validate(load_bridge_settings(db))
        reparse = bool(db.execute("SELECT 1 FROM rd_reparse_job WHERE revision_id=?", (revision_id,)).fetchone())
        db.execute("UPDATE rd_revision SET status='parsing',pages_done=0,ai_note=NULL WHERE id=?", (revision_id,))

    def notify(note):
        with connection(write=True) as db:
            db.execute("UPDATE rd_revision SET ai_note=? WHERE id=?", (note, revision_id))

    def progress(done, total):
        with connection(write=True) as db:
            db.execute("UPDATE rd_revision SET pages_done=?,pages=? WHERE id=?", (done, total, revision_id))

    sketches = {}

    def render(page, index, sheet):
        cache_preview(page, index, digest)
        boxes = {detail.sketch_bbox for table in sheet.tables for detail in table.details if detail.sketch_bbox}
        for box in boxes:
            if image := render_sketch(page, box):
                path = Path(temp) / f"{len(sketches)}.webp"
                path.write_bytes(image)
                sketches[index, box] = path

    try:
        with TemporaryDirectory(prefix="veles-sketches-") as temp:
            source = pdf_path(digest)
            if reparse or row["reparse_of"] is not None:
                with source.open("rb") as pdf:
                    if file_digest(pdf, "sha256").hexdigest() != digest:
                        raise ValueError("Сохранённый PDF не совпадает с исходным файлом ревизии.")
            llm_analysis = None
            doc = None
            if purpose == "audit":
                audit_out = ai_parser.try_parse_audit(source, filename=row["filename"], digest=digest,
                                                     bridge_settings=bridge_settings, progress=progress,
                                                     render=render, notify=notify)
                if audit_out is not None:
                    doc, llm_analysis = audit_out
            else:
                doc = ai_parser.try_parse(source, filename=row["filename"], digest=digest, settings=agent_settings,
                                          progress=progress, render=render, bridge_settings=bridge_settings,
                                          notify=notify)
            if doc is None:
                doc = parse_document(source, filename=row["filename"], file_sha256=digest,
                                     progress=progress, render=render, ocr_stamps=stamp_ocr_enabled(),
                                     ocr_tables=table_ocr_enabled())
                if purpose == "audit":
                    with connection(write=True) as db:
                        db.execute("UPDATE rd_revision SET ai_note=? WHERE id=?",
                                   ("Анализ выполнен программно (без ИИ-моста). Повторная загрузка того же PDF не запускает проверку заново.",
                                    revision_id))
            with connection(write=True) as db:
                if reparse:
                    clear_reparsed_data(db, revision_id)
                persist(db, revision_id, doc, sketches)
                if purpose == "audit":
                    data = rd_analysis.build_for_revision(
                        db, revision_id, digest, llm_analysis=llm_analysis,
                        mode="ai+program" if llm_analysis else "program",
                    )
                    db.execute("UPDATE rd_revision SET analysis_json=?,analysis_data_hash=? WHERE id=?",
                               (dumps(data), data["data_hash"], revision_id))
                if reparse:
                    db.execute("DELETE FROM rd_reparse_job WHERE revision_id=?", (revision_id,))
        log.info("Revision %s is ready for review", revision_id)
    except Exception as exc:
        log.exception("Could not process revision %s", revision_id)
        failure = str(exc) if isinstance(exc, ValueError) else "Ошибка разбора PDF."
        if reparse:
            failure = f"Повторный разбор не удался. Предыдущий результат сохранён. {failure}"
        with connection(write=True) as db:
            db.execute("UPDATE rd_revision SET status=?,failure=? WHERE id=?",
                       ("review" if reparse else "failed", failure, revision_id))
            if reparse:
                db.execute("UPDATE rd_revision SET pages_done=coalesce(pages,0) WHERE id=?", (revision_id,))
                db.execute("DELETE FROM rd_reparse_job WHERE revision_id=?", (revision_id,))
    return True


def run_comparison():
    with connection(write=True) as db:
        row = db.execute("""
            SELECT r.id,r.filename,r.file_sha256 FROM rd_comparison c
            JOIN rd_revision r ON r.id=c.revision_id WHERE c.status='queued' ORDER BY r.id LIMIT 1
        """).fetchone()
        if not row:
            return False
        db.execute("UPDATE rd_comparison SET status='parsing' WHERE revision_id=?", (row["id"],))
    try:
        source = pdf_path(row["file_sha256"])
        with source.open("rb") as pdf:
            if file_digest(pdf, "sha256").hexdigest() != row["file_sha256"]:
                raise ValueError("Сохранённый PDF не совпадает с исходным файлом ревизии.")
        doc = parse_document(source, filename=row["filename"], file_sha256=row["file_sha256"],
                             ocr_stamps=stamp_ocr_enabled(), ocr_tables=table_ocr_enabled())
        with connection(write=True) as db:
            data = comparison.report(db, row["id"], doc)
            db.execute("UPDATE rd_comparison SET status='ready',report_json=? WHERE revision_id=?",
                       (dumps(data), row["id"]))
    except Exception:
        log.exception("Could not compare revision %s", row["id"])
        with connection(write=True) as db:
            db.execute("UPDATE rd_comparison SET status='failed',failure=? WHERE revision_id=?",
                       ("Не удалось сравнить результаты разбора PDF.", row["id"]))
    return True


def backfill_sketches(revision_id):
    with connection() as db:
        record = revision(db, revision_id)
        if not record or record["status"] not in ("review", "committed"):
            raise ValueError("Нужна ревизия на проверке или опубликованная ревизия.")
        candidates = db.execute("""
            SELECT d.id,d.sheet_id,d.payload_json,s.page_index FROM rd_detail d
            JOIN rd_sheet s ON s.id=d.sheet_id
            LEFT JOIN rd_detail_image i ON i.detail_id=d.id
            WHERE s.revision_id=? AND i.detail_id IS NULL ORDER BY s.page_index
            """, (revision_id,)).fetchall()
    pages = {}
    for row in candidates:
        bbox = json.loads(row["payload_json"])["prov"]["bbox"]
        if bbox:
            pages.setdefault(row["page_index"], []).append((row, tuple(bbox)))
    added = 0
    if not pages:
        return added
    with pymupdf.open(pdf_path(record["file_sha256"])) as pdf:
        repair_text_layer(pdf, pages)
        for index, rows in pages.items():
            page = pdf[index]
            words, lines, _ = page_words(page)
            tables, _ = read_tables(page, words, lines, index)
            boxes = {detail.prov.bbox: detail.sketch_bbox for table in tables for detail in table.details}
            images = {box: render_sketch(page, box) for box in {boxes.get(bbox) for _, bbox in rows} if box}
            with connection(write=True) as db:
                for row, bbox in rows:
                    box = boxes.get(bbox)
                    if image := images.get(box):
                        link_sketch(db, row["sheet_id"], row["id"], box, image)
                        added += 1
    return added


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="Process at most one queued revision")
    mode.add_argument("--backfill-sketches", type=int, metavar="REVISION_ID", help="Render sketches for an existing revision")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    initialize(root())
    with (root() / "worker.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.backfill_sketches is not None:
            log.info("Linked %s sketch rows", backfill_sketches(args.backfill_sketches))
            return
        # The lock also covers crash recovery and prevents competing PDF renders.
        with connection(write=True) as db:
            db.execute("""UPDATE rd_revision SET status='review', pages_done=coalesce(pages,0),
                          failure='Воркер прервался при повторном разборе. Предыдущий результат сохранён.'
                          WHERE status='parsing' AND id IN (SELECT revision_id FROM rd_reparse_job)""")
            db.execute("""DELETE FROM rd_reparse_job WHERE revision_id IN
                          (SELECT id FROM rd_revision WHERE status='review')""")
            db.execute("""UPDATE rd_revision
                           SET status=CASE WHEN failure IS NULL THEN 'queued' ELSE 'failed' END,
                               failure='Воркер прервался при разборе PDF.'
                           WHERE status='parsing'""")
            db.execute("UPDATE rd_comparison SET status='failed',failure=? WHERE status='parsing'",
                       ("Воркер прервался при сравнении PDF. Загрузите файл повторно.",))
        while True:
            processed = run_next() or run_comparison()
            if args.once:
                return
            if not processed:
                time.sleep(2)


if __name__ == "__main__":
    main()
