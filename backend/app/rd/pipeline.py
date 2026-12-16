from collections.abc import Callable
from hashlib import file_digest, sha256
from pathlib import Path
import re

import pymupdf

from .extract import CIPHER, METAL_PROFILE_SPEC, REF, SHEET_REF, page_words, placements_from, read_tables, stamp_from
from .normalize import UNCERTAIN, canon_cipher, clean
from .pdf_text import repair_text_layer
from .schemas import Document, Sheet
from .validate import document_issues, issue

MAX_PAGES = 200


def parse_document(path: Path, *, filename: str | None = None, file_sha256: str | None = None,
                   progress: Callable[[int, int], None] | None = None,
                   render: Callable | None = None) -> Document:
    filename = filename or path.name
    if file_sha256 is None:
        with path.open("rb") as f:
            file_sha256 = file_digest(f, "sha256").hexdigest()
    doc = Document(file_sha256=file_sha256, filename=filename, cipher_norm="", revision="00")
    seen = {}
    numbered = set()
    with pymupdf.open(path) as pdf:
        if not pdf.is_pdf or pdf.needs_pass or not 1 <= pdf.page_count <= MAX_PAGES:
            raise ValueError(f"Нужен PDF без пароля, от 1 до {MAX_PAGES} страниц.")
        repair_text_layer(pdf)
        for index, page in enumerate(pdf):
            words, lines, removed = page_words(page)
            signature = sha256(repr((round(page.rect.width, 1), round(page.rect.height, 1),
                                     sorted((round(p.x, 1), round(p.y, 1), clean(p.text))
                                            for p in words))).encode()).digest()
            if words and signature in seen:
                doc.issues.append(issue("E001", f"Дубликат PDF-страницы {index + 1} исключён.",
                                        seen[signature], page_index=index))
            else:
                stamp = stamp_from(lines, page, index, filename)
                if not stamp:
                    doc.issues.append(issue("E114", f"Не распознан шифр на PDF-странице {index + 1}.",
                                            page_index=index))
                else:
                    if not stamp.sheet_no:
                        # Keep cover and fragments distinct from numbered drawing sheets.
                        stamp.sheet_no = -index
                    sheet = Sheet(sheet_no=stamp.sheet_no, page_index=index, width_pt=page.rect.width,
                                  height_pt=page.rect.height, stamp=stamp)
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
                        full = list(CIPHER.finditer(line.text))
                        refs.update(canon_cipher(m[0]) for m in full)
                        short_only = CIPHER.sub("", line.text)
                        refs.update(canon_cipher(m[0]) for m in REF.finditer(short_only)
                                    if not stamp.cipher_norm.endswith("-" + canon_cipher(m[0])))
                    sheet.refs = sorted(refs - {stamp.cipher_norm})
                    if not words:
                        doc.issues.append(issue("E114", "Нет векторного текста; необходима ручная проверка.", sheet))
                    sheet.tables, failed = read_tables(page, words, lines, index)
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
                    for line in lines:
                        if METAL_PROFILE_SPEC.match(clean(line.text)):
                            doc.issues.append(issue("E114", f"Таблица «{line.text}» требует ручной проверки: "
                                                    "разбор спецификаций металлопроката пока не поддерживается.",
                                                    sheet, bbox=line.box))
                    doc.sheets.append(sheet)
                    if render:
                        render(page, index, sheet)
            if progress:
                progress(index + 1, pdf.page_count)
    official = next((s.stamp for s in doc.sheets if s.sheet_no > 0), None)
    if official is None or not any(s.tables for s in doc.sheets):
        raise ValueError("В PDF не найдены листы РД КЖ с распознаваемыми заголовками таблиц.")
    doc.cipher_norm, doc.revision = official.cipher_norm, official.revision
    for sheet in doc.sheets:
        if sheet.sheet_no > 0 and (sheet.stamp.cipher_norm, sheet.stamp.revision) != (doc.cipher_norm, doc.revision):
            doc.issues.append(issue("E114", "Шифр или ревизия листа отличаются от первого листа комплекта.",
                                    sheet, bbox=sheet.stamp.prov.bbox))
    doc.issues.extend(document_issues(doc))
    return doc
