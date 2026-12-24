"""Local OCR fallback for the stamp of a general-data sheet in form 3."""
from functools import cache
from io import BytesIO
import logging
import os
import re
import shutil
import subprocess

import pymupdf
from PIL import Image, ImageFilter, ImageOps

from .extract import REVISION
from .normalize import canon_cipher, clean
from .schemas import Provenance, Source

log = logging.getLogger(__name__)
SCALE = 5
TIMEOUT = 4
CODE_GLYPHS = "ABCDEFGHIJKLMNOPQRSTUVWXYZАБВГДЕЁЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯ0123456789-./_:"


@cache
def tesseract_command():
    exe = shutil.which("tesseract")
    if exe:
        try:
            result = subprocess.run([exe, "--list-langs"], capture_output=True, text=True,
                                    check=True, timeout=TIMEOUT)
            if {"rus", "eng"}.issubset(result.stdout.splitlines()):
                return exe
        except (OSError, subprocess.SubprocessError):
            pass
    log.warning("OCR РД недоступен: требуются Tesseract и языки rus, eng.")
    return None


def recognize(exe, page, box, *, psm="11", digits=False, scale=SCALE, alphabet=None):
    pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), clip=box,
                          colorspace=pymupdf.csGRAY, alpha=False)
    image = ImageOps.autocontrast(Image.frombytes("L", (pix.width, pix.height), pix.samples))
    if psm != "11":
        # Thicken thin CAD glyphs and leave whitespace around the isolated cell.
        image = ImageOps.expand(image.filter(ImageFilter.MinFilter(3)), border=12, fill=255)
    stream = BytesIO()
    image.save(stream, format="PNG")
    args = [exe, "stdin", "stdout", "-l", "rus+eng", "--psm", psm]
    if digits or alphabet:
        args += ["-c", f"tessedit_char_whitelist={alphabet or '0123456789.'}"]
    result = subprocess.run(args, input=stream.getvalue(), capture_output=True, check=True,
                            timeout=TIMEOUT, env={**os.environ, "OMP_THREAD_LIMIT": "1"})
    return result.stdout.decode("utf-8").strip()


def read_general_data_stamp(exe, page, stamp, expected_revision):
    """Require the printed album code, title, and first-sheet number."""
    w, h = page.rect.width, page.rect.height
    if w < 525 or h < 203:
        return None
    sheet_box = (w - 109, h - 82, w - 75, h - 61)
    total_box = (w - 68, h - 82, w - 21, h - 61)
    try:
        lines = [clean(s) for s in recognize(exe, page, (w - 525, h - 163, w, h)).splitlines()]
        # The CAD glyphs for Cyrillic О and zero are easily confused. Use the
        # substitution only when checking against an already known vector code.
        expected = canon_cipher(stamp.cipher_norm).replace("О", "0")
        if "общие данные" not in {s.casefold() for s in lines}:
            return None
        if expected not in {canon_cipher(s).replace("О", "0") for s in lines}:
            # At low contrast the sparse stamp OCR can break a narrow code
            # into several lines. Read its dedicated cell with code glyphs.
            code = recognize(exe, page, (w - 285, h - 165, w - 67, h - 148),
                             psm="7", scale=3, alphabet=CODE_GLYPHS)
            if canon_cipher(code).replace("О", "0") != expected:
                return None
        # A revision can itself be outlined above the stamp. Do not inherit a
        # different revision unless that printed label confirms the change.
        rev_text = recognize(exe, page, (w - 160, h - 203, w - 8, h - 168), psm="7")
        match = REVISION.search(rev_text)
        revision = re.sub(r"\D", "", match[1]) if match else stamp.revision
        if revision != expected_revision:
            return None
        sheet = recognize(exe, page, sheet_box, psm="8", digits=True)
        total = recognize(exe, page, total_box, psm="8", digits=True)
    except (OSError, subprocess.SubprocessError, UnicodeError):
        log.warning("Не удалось выполнить OCR штампа на странице PDF %s.", stamp.prov.page + 1)
        return None
    # This fallback serves the first general-data sheet only. Other numbers
    # and dotted labels remain the responsibility of the vector parser.
    if sheet != "1" or (total and not re.fullmatch(r"[1-9][0-9]{0,2}", total)):
        return None
    raw = f"Общие данные | Лист {sheet}"
    if total:
        raw += f" | Листов {total}"
    if match:
        raw += f" | Ревизия {revision}"
    return stamp.model_copy(update={
        "sheet_no": 1, "sheets_total": int(total) if total else None, "title": "Общие данные", "revision": revision,
        "prov": Provenance(page=stamp.prov.page, bbox=sheet_box, source=Source.ocr,
                           confidence=stamp.prov.confidence, raw=raw),
    })
