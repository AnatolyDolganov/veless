from collections.abc import Callable
from hashlib import file_digest, sha256
from pathlib import Path
import re

import pymupdf

from .extract import SHEET_REF, STAIR_MARK, STAIR_SPEC, page_words, placements_from, read_tables, stamp_from
from .normalize import APPENDIX_CODE, DASHES, PROJECT_CODE, SHORT_REFERENCE, UNCERTAIN, canon_cipher, clean
from .pdf_text import repair_text_layer
from .scan_ocr import is_scan, read_scan
from .schemas import Document, Provenance, Sheet, Source, Stamp, TableKind
from .stamp_ocr import read_general_data_stamp, tesseract_command
from .validate import document_issues, issue

MAX_PAGES = 200
MAX_OCR_CANDIDATES = 12


def validate_pdf(pdf):
    if not pdf.is_pdf or pdf.needs_pass or not 1 <= pdf.page_count <= MAX_PAGES:
        raise ValueError(f"Нужен PDF без пароля, от 1 до {MAX_PAGES} страниц.")


def restore_general_data_sheet(pdf, doc, official):
    if any(s.sheet_no == 1 for s in doc.sheets):
        return
    candidates = [s for s in doc.sheets if s.stamp.prov.source == Source.rule
                  and s.stamp.title == "Фрагмент без штампа"
                  and s.stamp.cipher_norm == official.cipher_norm]
    if not 0 < len(candidates) <= MAX_OCR_CANDIDATES or not (exe := tesseract_command()):
        return
    matches = []
    for sheet in candidates:
        if stamp := read_general_data_stamp(exe, pdf[sheet.page_index], sheet.stamp, official.revision):
            matches.append((sheet, stamp))
    if len(matches) != 1:
        return
    sheet, stamp = matches[0]
    for finding in doc.issues:
        if finding.sheet_no == sheet.sheet_no:
            finding.sheet_no = stamp.sheet_no
    sheet.stamp, sheet.sheet_no = stamp, stamp.sheet_no


def parse_document(path: Path, *, filename: str | None = None, file_sha256: str | None = None,
                   progress: Callable[[int, int], None] | None = None,
                   render: Callable | None = None, ocr_stamps: bool = False, ocr_tables: bool = False) -> Document:
    filename = filename or path.name
    if file_sha256 is None:
        with path.open("rb") as f:
            file_sha256 = file_digest(f, "sha256").hexdigest()
    doc = Document(file_sha256=file_sha256, filename=filename, cipher_norm="", revision="00")
    seen = {}
    numbered = set()
    scans = []
    scan_without_engine = False
    with pymupdf.open(path) as pdf:
        validate_pdf(pdf)
        repair_text_layer(pdf)
        for index, page in enumerate(pdf):
            words, lines, removed = page_words(page)
            stamp = stamp_from(lines, page, index, filename, words=words)
            vector_tables = None
            appendix = bool(stamp and APPENDIX_CODE.fullmatch(clean(stamp.prov.raw or "").translate(DASHES)))
            if ocr_tables and not appendix and is_scan(page):
                if words:
                    # Retain material from an intact vector table on a sheet
                    # that also happens to contain a large raster image.
                    vector_tables = read_tables(page, words, lines, index, stamp)
                has_vector_tables = vector_tables and any(t.rows or t.vrs or t.details for t in vector_tables[0])
                exe = None if has_vector_tables else tesseract_command()
                if exe:
                    # Some sheets have raster tables but a native stamp. Only
                    # prefer text from the actual stamp, not a filename fallback.
                    native_stamp = stamp_from(lines, page, index, filename, words=words,
                                              use_filename_code=False) if words else None
                    if native_stamp and not (native_stamp.sheet_no > 0 or native_stamp.sheet_label):
                        native_stamp = None
                    result = read_scan(exe, page, index, filename, native_stamp=native_stamp)
                    stamp = result.stamp or Stamp(cipher="", cipher_norm="", sheet_no=0, title="Скан без штампа",
                                                   prov=Provenance(page=index, source=Source.ocr, confidence=0))
                    duplicate_label = stamp.sheet_label and any(s.stamp.sheet_label == stamp.sheet_label for s in scans)
                    duplicate = (stamp.sheet_no > 0 and stamp.sheet_no in numbered) or duplicate_label
                    # A scanner can also produce covers and fragments. Keep the
                    # original PDF page, but never invent a drawing number for it.
                    if duplicate or not stamp.sheet_no:
                        stamp.sheet_no = -index
                    numbered.add(stamp.sheet_no)
                    sheet = Sheet(sheet_no=stamp.sheet_no, page_index=index, width_pt=page.rect.width,
                                  height_pt=page.rect.height, stamp=stamp, tables=result.tables)
                    variable = {detail.pos for table in sheet.tables for detail in table.details if detail.variable}
                    for table in sheet.tables:
                        for row in table.rows:
                            if row.pos in variable:
                                row.length_variable = row.uncertain = True
                    if duplicate:
                        doc.issues.append(issue("E114", "OCR обнаружил повторяющийся номер листа. Сверьте штамп.", sheet))
                        for table in sheet.tables:
                            for row in table.rows:
                                row.uncertain = True
                    if result.stamp is None or (stamp.sheet_no <= 0 and not stamp.sheet_label):
                        doc.issues.append(issue("E114", "OCR не подтвердил шифр или номер листа. Сверьте штамп.", sheet))
                    elif stamp.prov.confidence < 1:
                        doc.issues.append(issue("E114", "В штампе OCR есть нечитаемый символ шифра. Сверьте его с оригиналом.",
                                                sheet, bbox=stamp.prov.bbox))
                    if not result.tables and stamp.title != "Общие данные":
                        doc.issues.append(issue("E114", "OCR не распознал спецификацию на скане. Сверьте лист.", sheet))
                    for table, message in result.findings:
                        doc.issues.append(issue("E114", message, sheet, bbox=table.prov.bbox if table else None))
                    scans.append(sheet)
                    doc.sheets.append(sheet)
                    if render:
                        render(page, index, sheet)
                    if progress:
                        progress(index + 1, pdf.page_count)
                    continue
                elif not has_vector_tables:
                    scan_without_engine = True
            signature = sha256(repr((round(page.rect.width, 1), round(page.rect.height, 1),
                                     sorted((round(p.x, 1), round(p.y, 1), clean(p.text))
                                            for p in words))).encode()).digest()
            if words and signature in seen:
                doc.issues.append(issue("E001", f"Дубликат PDF-страницы {index + 1} исключён.",
                                        seen[signature], page_index=index))
            else:
                if not stamp:
                    cover = any("РАБОЧАЯ ДОКУМЕНТАЦИЯ" in p.text.upper() for p in lines)
                    stamp = Stamp(cipher="", cipher_norm="", sheet_no=-index,
                                  title="Титул" if cover else "Фрагмент без штампа",
                                  prov=Provenance(page=index, confidence=0))
                if not stamp.sheet_no:
                    # Keep cover and fragments distinct from numbered drawing sheets.
                    stamp.sheet_no = -index
                sheet = Sheet(sheet_no=stamp.sheet_no, page_index=index, width_pt=page.rect.width,
                              height_pt=page.rect.height, stamp=stamp)
                scanned_match = next((s for s in scans if s.sheet_no == sheet.sheet_no > 0), None)
                if scanned_match:
                    # Prefer the stamped number from a vector sheet when the
                    # raster fallback found the same number on another page.
                    numbered.discard(scanned_match.sheet_no)
                    for finding in doc.issues:
                        if finding.sheet_no == scanned_match.sheet_no:
                            finding.sheet_no = -scanned_match.page_index
                    scanned_match.sheet_no = scanned_match.stamp.sheet_no = -scanned_match.page_index
                    doc.issues.append(issue("E114", "OCR обнаружил повторяющийся номер листа. Сверьте штамп.",
                                            scanned_match))
                if sheet.sheet_no in numbered:
                    doc.issues.append(issue("E114", "Несовпадающие PDF-страницы с одним номером листа.",
                                            page_index=index, duplicate_sheet_no=sheet.sheet_no))
                    sheet.sheet_no = sheet.stamp.sheet_no = -index
                numbered.add(sheet.sheet_no)
                seen[signature] = sheet
                if removed:
                    doc.issues.append(issue("E001", f"Удалены повторяющиеся слова: {removed}.", sheet,
                                            removed=removed))
                sheet.notes = [p.text for p in lines if UNCERTAIN.search(p.text) or SHEET_REF.search(p.text)
                               or re.search(r"копия\s+\d", p.text, re.I)]
                refs = set()
                for line in lines:
                    text = line.text.translate(DASHES)
                    refs.update(canon_cipher(m[0]) for m in PROJECT_CODE.finditer(text))
                    short_only = PROJECT_CODE.sub("", text)
                    refs.update(canon_cipher(m[0]) for m in SHORT_REFERENCE.finditer(short_only)
                                if not stamp.cipher_norm.endswith("-" + canon_cipher(m[0])))
                sheet.refs = sorted(refs - {stamp.cipher_norm})
                if not words:
                    doc.issues.append(issue("E114", "Нет векторного текста; необходима ручная проверка.", sheet))
                sheet.tables, failed = vector_tables if vector_tables is not None else read_tables(page, words, lines, index, stamp)
                variable = {d.pos for t in sheet.tables for d in t.details if d.variable}
                for table in sheet.tables:
                    for row in table.rows:
                        if row.pos in variable:
                            row.length_variable = row.uncertain = True
                sheet.placements = placements_from(lines, sheet.tables, index)
                for table, unread in failed:
                    message = (f"{table.title_raw}: {unread}." if unread else
                               f"Не удалось разобрать таблицу: {table.title_raw}")
                    doc.issues.append(issue("E114", message, sheet, bbox=table.prov.bbox, kind=table.kind))
                doc.sheets.append(sheet)
                if render:
                    render(page, index, sheet)
            if progress:
                progress(index + 1, pdf.page_count)
        official = next((s.stamp for s in doc.sheets if s.sheet_no > 0 and s.stamp.prov.source == Source.rule), None)
        if official is None:
            confirmed = [s for s in scans if s.stamp.cipher_norm and s.stamp.prov.confidence == 1]
            official = (next((s.stamp for s in confirmed if s.sheet_no > 0), None)
                        or next((s.stamp for s in confirmed), None))
        if official is None:
            official = next((s.stamp for s in doc.sheets if s.stamp.cipher_norm and s.stamp.sheet_label
                             and s.stamp.prov.source == Source.rule), None)
        if official is None or (not scans and not any(s.tables for s in doc.sheets)):
            if scan_without_engine:
                raise ValueError("Для импорта сканов установите Tesseract с языками rus и eng в воркере РД.")
            if scans:
                raise ValueError("OCR не смог подтвердить шифр альбома на сканах. Проверьте читаемость штампов.")
            raise ValueError("В PDF не найден читаемый штамп альбома или распознаваемые таблицы.")
        if ocr_stamps:
            restore_general_data_sheet(pdf, doc, official)
    doc.cipher_norm, doc.revision = official.cipher_norm, official.revision
    for sheet in scans:
        # A scan with incomplete or conflicting identity is reviewable, but
        # its extracted rows cannot silently contribute to another album's plan.
        same_album = (sheet.stamp.cipher_norm, sheet.stamp.revision) == (doc.cipher_norm, doc.revision)
        if not same_album or (sheet.sheet_no <= 0 and not sheet.stamp.sheet_label):
            for table in sheet.tables:
                for row in table.rows:
                    row.uncertain = True
    for sheet in doc.sheets:
        if not sheet.stamp.cipher_norm and sheet.stamp.prov.source == Source.rule and sheet.tables:
            doc.issues.append(issue("E114", "Не распознан шифр листа. Сверьте штамп.", sheet))
            for table in sheet.tables:
                for row in table.rows:
                    row.uncertain = True
        stamp = sheet.stamp
        has_identity = sheet.sheet_no > 0 or bool(stamp.sheet_label) or (
            stamp.prov.source == Source.rule and bool(stamp.prov.raw)
        )
        different_cipher = stamp.cipher_norm != doc.cipher_norm
        revision_checked = sheet.sheet_no > 0 or stamp.prov.source == Source.ocr or bool(
            APPENDIX_CODE.fullmatch(clean(stamp.prov.raw or "").translate(DASHES))
        )
        if has_identity and (different_cipher or (revision_checked and stamp.revision != doc.revision)):
            doc.issues.append(issue("E114", "Шифр или ревизия листа отличаются от первого листа комплекта.",
                                    sheet, bbox=stamp.prov.bbox))
            if different_cipher:
                for table in sheet.tables:
                    for row in table.rows:
                        row.uncertain = True
        if stamp_mark := STAIR_MARK.search(sheet.stamp.title):
            for table in sheet.tables:
                if (mark := STAIR_SPEC.fullmatch(clean(table.title_raw))) and stamp_mark[0].casefold() != mark[1].casefold():
                    doc.issues.append(issue(
                        "E114", f"Марка в штампе ({stamp_mark[0]}) отличается от спецификации ({mark[1]}).",
                        sheet, bbox=table.prov.bbox, kind=table.kind,
                    ))
                    for row in table.rows:
                        row.uncertain = True
    # The next numbered page of the same appendix may resume a group without
    # printing its heading again. Only carry it across a confirmed boundary.
    preceding = {}
    for sheet in doc.sheets:
        label = sheet.stamp.sheet_label or ""
        for table in sheet.tables:
            if table.kind not in (TableKind.spec_network, TableKind.work_quantities) or not table.rows:
                continue
            key = (sheet.stamp.cipher_norm, table.kind)
            match = re.fullmatch(r"(?:СО|ВОР) · (\d+)", label)
            if not match:
                continue
            page_no = int(match[1])
            first = table.rows[0]
            if (prior := preceding.get(key)) and prior[0] + 1 == page_no and prior[1] + 1 == sheet.page_index:
                previous = prior[2]
                if (not first.element_mark and first.pos.isdecimal() and previous.pos.isdecimal()
                        and int(previous.pos) + 1 == int(first.pos)):
                    for row in table.rows:
                        if row.element_mark:
                            break
                        row.element_mark = previous.element_mark
            preceding[key] = (page_no, sheet.page_index, table.rows[-1])
    doc.issues.extend(document_issues(doc))
    return doc
