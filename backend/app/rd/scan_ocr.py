"""Read ruled specifications and stamps from image-backed PDF sheets."""
from collections import Counter, defaultdict
from dataclasses import dataclass
from io import BytesIO
import logging
import os
import re
from statistics import median
import subprocess

import numpy as np
from PIL import Image, ImageFilter, ImageOps
import pymupdf
from rapidfuzz.fuzz import ratio

from .extract import (
    FRAME_ROW, FOUNDATION_PARTS, Grid, REVISION, SPEC_COLUMNS, VOLUME_M3, Text,
    extract_aux, extract_details, extract_metal, extract_spec, extract_untitled_frames, title_kind,
)
from .normalize import (CLASS_RE, DASHES, MARK, NUMBER, PROJECT_CODE, amendment_revision, canon_cipher, canon_class, canon_mark,
                        clean, code_in_field, num)
from .schemas import Group, Provenance, Source, SpecRow, Stamp, Table, TableKind, VrsRow
from .stamp_ocr import CODE_GLYPHS, recognize

log = logging.getLogger(__name__)
MAX_GRID_PIXELS = 18_000_000
MAX_CROP_PIXELS = 6_000_000
MAX_TABLES = 24
MAX_CELLS = 1000
OCR_TIMEOUT = 20
UNCLEAR_CUBIC_UNIT = re.compile(r"(\d+(?:[.,]\d+)?)\s*[мm][зеes8]", re.I)


def is_scan(page):
    """Check coverage, including multi-strip scans, without decoding pixels."""
    # Sample the page to count the union, rather than double-counting overlapping images.
    rect = page.rect
    if rect.is_empty:
        return False
    images = [pymupdf.Rect(i["bbox"]) * page.rotation_matrix for i in page.get_image_info()]
    images = [r & rect for r in images if (r & rect).get_area() >= rect.get_area() / 100]
    if not images:
        return False
    return sum(any((rect.width * (x + .5) / 10, rect.height * (y + .5) / 10) in r for r in images)
               for x in range(10) for y in range(10)) >= 70


def segment_runs(mask, minimum):
    """Collapse neighboring pixel runs into one centerline with its endpoints."""
    active, groups = [], []
    for axis, line in enumerate(mask):
        active = [run for run in active if axis - run[0][-1] <= 1]
        transitions = np.flatnonzero(np.diff(line, prepend=False, append=False)).reshape(-1, 2)
        for start, end in transitions:
            if end - start < minimum:
                continue
            peers = [r for r in active if r[0][-1] < axis
                     and abs(r[1][-1] - start) <= 4 and abs(r[2][-1] - end) <= 4]
            if peers:
                run = min(peers, key=lambda r: abs(r[1][-1] - start) + abs(r[2][-1] - end))
            else:
                run = ([], [], [])
                active.append(run)
                groups.append(run)
            run[0].append(axis)
            run[1].append(int(start))
            run[2].append(int(end))
    return [(median(axis), median(start), median(end)) for axis, start, end in groups]


def raster_edges(page):
    scale = min(3, (MAX_GRID_PIXELS / page.rect.get_area()) ** .5)
    pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale),
                          colorspace=pymupdf.csGRAY, alpha=False, annots=False)
    dark = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width) < 155
    return ([(y / scale, l / scale, r / scale) for y, l, r in segment_runs(dark, max(8, int(22 * scale)))],
            [(x / scale, t / scale, b / scale) for x, t, b in segment_runs(dark.T, max(6, int(11 * scale)))])


def table_boxes(horizontal, vertical):
    by_x = defaultdict(list)
    for edge in vertical:
        by_x[round(edge[0])].append(edge)
    bounds = defaultdict(set)

    def sides(x, y):
        return [edge for at in range(round(x) - 2, round(x) + 3) for edge in by_x[at]
                if abs(edge[0] - x) <= 2 and edge[1] - 2 <= y <= edge[2] + 2]

    for y, left, right in horizontal:
        if right - left < 75:
            continue
        for xl, tl, bl in sides(left, y):
            for xr, tr, br in sides(right, y):
                t, b = max(tl, tr), min(bl, br)
                if b - t >= 22:
                    bounds[xl, t, xr, b].add(round(y))
    candidates = [box for box, rules in bounds.items() if len(rules) >= 3
                  and any(box[0] + 3 < x < box[2] - 3 and t <= box[1] + 6 and b >= box[1] + 13
                          for x, t, b in vertical)]
    # Prefer the enclosing rectangle when a thick rule produced near-duplicate edges.
    kept = []
    for box in sorted(candidates, key=lambda r: (-(r[2]-r[0])*(r[3]-r[1]), r)):
        if not any(other[0] - 2 <= box[0] and other[1] - 2 <= box[1]
                   and other[2] + 2 >= box[2] and other[3] + 2 >= box[3] for other in kept):
            kept.append(box)
    return sorted(kept, key=lambda r: (r[1], r[0]))


def unique_axes(axes, tolerance=1.5):
    groups = []
    for axis in sorted(axes):
        if not groups or axis - groups[-1][0] > tolerance:
            groups.append([])
        groups[-1].append(axis)
    return [median(g) for g in groups]


def grid_for(box, horizontal, vertical, *, from_body=False):
    l, top, r, bottom = box
    ys = unique_axes([top, bottom, *(y for y, a, b in horizontal if top + 2 < y < bottom - 2
                                     and abs(a - l) <= 3 and abs(b - r) <= 3)])
    if len(ys) < 3:
        return None
    start, end = (ys[-2], ys[-1]) if from_body else (top, ys[1])
    xs = unique_axes([l, r, *(x for x, a, b in vertical if l + 2 < x < r - 2
                              and a <= start + 2 and b >= end - 2)])
    return Grid(xs, ys)


def render_crop(page, box, scale=5):
    clip = pymupdf.Rect(box) & page.rect
    scale = min(scale, (MAX_CROP_PIXELS / clip.get_area()) ** .5)
    pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), clip=clip, colorspace=pymupdf.csGRAY,
                          alpha=False, annots=False)
    return Image.frombytes("L", (pix.width, pix.height), pix.samples), scale, pix.x, pix.y


def ocr_cells(exe, images, *, psm="6", language="rus+eng"):
    """One TIFF frame per cell; page indexes keep empty cells in their original columns."""
    if not images:
        return []
    output = [[] for _ in images]
    for offset in range(0, len(images), 64):
        batch = images[offset:offset + 64]
        stream = BytesIO()
        batch[0].save(stream, format="TIFF", save_all=True, append_images=batch[1:],
                      compression="tiff_deflate", dpi=(300, 300))
        args = [exe, "stdin", "stdout", "-l", language, "--psm", psm, "tsv"]
        result = subprocess.run(args, input=stream.getvalue(), capture_output=True, check=True,
                                timeout=OCR_TIMEOUT, env={**os.environ, "OMP_THREAD_LIMIT": "1"})
        for line in result.stdout.decode("utf-8").split("\n"):
            parts = line.split("\t", 11)
            if len(parts) != 12 or parts[0] != "5" or not parts[1].isdecimal():
                continue
            page_no = int(parts[1])
            if 1 <= page_no <= len(batch) and (word := clean(parts[11])):
                output[offset + page_no - 1].append(word)
    return [" ".join(words) for words in output]


def cell_image(crop, left, top, right, bottom, *, thicken=True):
    im, scale, ox, oy = crop
    mx, my = min(1.8, (right - left) / 6), min(1.8, (bottom - top) / 6)
    rect = (round((left + mx) * scale - ox), round((top + my) * scale - oy),
            round((right - mx) * scale - ox), round((bottom - my) * scale - oy))
    if rect[0] >= rect[2] or rect[1] >= rect[3]:
        return Image.new("L", (24, 24), 255)
    cell = ImageOps.autocontrast(im.crop(rect))
    if thicken:
        cell = cell.filter(ImageFilter.MinFilter(3))
    return ImageOps.expand(cell, border=10, fill=255)


def read_cells(exe, page, grid, *, header_only=False):
    crop = render_crop(page, grid.box)
    ys = grid.ys[:2] if header_only else grid.ys
    images = [cell_image(crop, left, top, right, bottom)
              for top, bottom in zip(ys, ys[1:]) for left, right in zip(grid.xs, grid.xs[1:])]
    cols = len(grid.xs) - 1
    results = ocr_cells(exe, images)
    return [results[i:i + cols] for i in range(0, len(results), cols)]


def recover_concrete_volumes(exe, page, grid, cells):
    # The small superscript in м³ may merge with the neighbouring м. Re-read
    # only these cells in Russian, without thickening. Keep the number only
    # when both readings agree and the second one confirms the cubic unit.
    candidates = [(i, match[1]) for i, row in enumerate(cells[1:], 1)
                  if (match := UNCLEAR_CUBIC_UNIT.fullmatch(row[-1]))]
    if not candidates:
        return
    crop = render_crop(page, grid.box, scale=4)
    images = [cell_image(crop, grid.xs[-2], grid.ys[i], grid.xs[-1], grid.ys[i + 1], thicken=False)
              for i, _ in candidates]
    try:
        readings = ocr_cells(exe, images, psm="7", language="rus")
    except (OSError, subprocess.SubprocessError, UnicodeError, ValueError):
        return  # Keep the original cells available for human review.
    for (i, initial), text in zip(candidates, readings):
        if (volume := VOLUME_M3.fullmatch(text.casefold())) and num(initial) == num(volume[1]):
            cells[i][-1] = text.casefold()


def normalize_caption(line):
    first, _, rest = clean(line).partition(" ")
    choices = ("спецификация", "ведомость")
    best = max(choices, key=lambda w: ratio(first.casefold(), w))
    if rest and ratio(first.casefold(), best) >= 66:
        return f"{best.capitalize()} {rest}"
    return clean(line)


def scan_kind(headings, lines):
    # A schedule needs recognized column names as well as a ruling. Drawing
    # callouts and the frame around the title block can also form rectangles.
    names = [clean(s).casefold().strip(".") for s in headings]
    captions = [normalize_caption(line) for line in lines]
    if len(names) == 2 and ratio(names[0], "поз") >= 72 and ratio(names[1], "эскиз") >= 74:
        if caption := next((s for s in captions if title_kind(s) == TableKind.details), None):
            return TableKind.details, caption
    if len(names) >= 4 and "марка" in names[0]:
        for caption in captions:
            if (kind := title_kind(caption)) in (TableKind.vrs, TableKind.vrs_opening):
                return kind, caption
    if len(names) < 4 or not any(ratio(s, "наименование") >= 80 for s in names):
        return None, ""
    if len(names) == 4 and ratio(names[0], "поз") >= 72 and ratio(names[2], "кол") >= 72:
        return TableKind.spec_assembly, "Спецификация каркасов (без заголовка)"
    matches = [(kind, caption) for caption in captions
               if (kind := title_kind(caption)) in SPEC_COLUMNS
               and (len(names) == SPEC_COLUMNS[kind] or kind == TableKind.spec_assembly
                    and len(names) == 6 and FOUNDATION_PARTS.fullmatch(caption))]
    if len({k for k, _ in matches}) == 1:
        return matches[-1]
    return None, ""


def raster_words(grid, cells):
    return [Text((l, t, r, b), value) for (t, b), row in zip(zip(grid.ys, grid.ys[1:]), cells)
            for (l, r), value in zip(zip(grid.xs, grid.xs[1:]), row) if value]


def partial_rows(table, grid, cells):
    if len(grid.xs) == 5 and table.kind == TableKind.spec_assembly:
        # Assembly counts are printed independently of the parts below them.
        # Preserve readable parents; never infer part marks from the order.
        for top, bottom, (pos, name, qty, mass) in zip(grid.ys[1:], grid.ys[2:], cells[1:]):
            if pos or not (frame := FRAME_ROW.fullmatch(name)):
                continue
            if not qty.isdecimal() or int(qty) <= 0 or not NUMBER.fullmatch(mass) or num(mass) <= 0:
                continue
            prov = Provenance(page=table.prov.page, bbox=(grid.xs[0], top, grid.xs[-1], bottom),
                              raw=" | ".join((pos, name, qty, mass)))
            table.rows.append(SpecRow(pos="Кр" + frame[1], name=name, qty=num(qty), mass_unit_kg=num(mass),
                                      unit="шт", group=Group.assembly, prov=prov))
        return
    if table.kind not in (TableKind.spec_concrete, TableKind.spec_coupler, TableKind.spec_rebar):
        return  # Other tables may carry a scope or parent from a preceding row.
    for i, (top, bottom) in enumerate(zip(grid.ys[1:], grid.ys[2:]), 1):
        row_grid = Grid(grid.xs, [grid.ys[0], top, bottom])
        probe = table.model_copy(update={"rows": []})
        if extract_spec(probe, row_grid, raster_words(row_grid, [cells[0], cells[i]]), [], []):
            if table.kind == TableKind.spec_rebar:
                for row in probe.rows:
                    # A failing table may have preceding merged scope cells.
                    row.uncertain = True
                    row.note = row.note or "Сверьте марку и привязку позиции на скане."
            table.rows.extend(probe.rows)


def read_steel_schedule(table, grid, cells):
    # A single printed class is sufficient. Other layouts require the extended
    # header to associate each diameter with a class and stay for manual review.
    classes = {canon_class(m[0]) for cell in cells[0] for m in CLASS_RE.finditer(cell)}
    if len(classes) != 1:
        return False
    steel, = classes
    columns = []
    for title in cells[0][1:]:
        if m := re.search(r"[Ø⌀∅øФф®@]\s*(\d{1,2})(?!\d)", title):
            columns.append((int(m[1]), None))
        elif m := re.search(r"\b(итого|итог|всего)\b", title, re.I):
            columns.append((None, "Всего" if m[1].casefold() == "всего" else "Итого"))
        else:
            return False
    if not any(diameter for diameter, _ in columns):
        return False
    for y, b, row in zip(grid.ys[1:], grid.ys[2:], cells[1:]):
        if not any(row):
            continue
        mark = canon_mark(row[0])
        if not MARK.fullmatch(mark) or any(v and v not in ("-", "—") and not NUMBER.fullmatch(v)
                                           for v in row[1:]):
            table.vrs.clear()
            return False
        for i, (value, (diameter, label)) in enumerate(zip(row[1:], columns), 1):
            if NUMBER.fullmatch(value):
                table.vrs.append(VrsRow(element_mark=mark, steel_class=steel, diameter_mm=diameter,
                                       mass_kg=num(value), is_subtotal=bool(label), subtotal_label=label,
                                       scope="opening" if table.kind == TableKind.vrs_opening else "main",
                                       prov=Provenance(page=table.prov.page, source=Source.ocr,
                                                       bbox=(grid.xs[i], y, grid.xs[i+1], b), raw=value)))
    return bool(table.vrs)


def recognize_table(exe, page, grid, index, horizontal, vertical, variants):
    l, t, r, _ = grid.box
    caption_box = (max(0, l-8), max(0, t-38), min(r+8, page.rect.width), t-1)
    lines = recognize(exe, page, caption_box).splitlines() if caption_box[1] < caption_box[3] else []
    if any(title_kind(normalize_caption(s)) in (TableKind.vrs, TableKind.vrs_opening) for s in lines):
        grid = grid_for(grid.box, horizontal, vertical, from_body=True)
        if not grid or len(grid.xs) < 5:
            return None, "Ведомость расхода стали найдена, но её колонки не распознаны. Сверьте лист."
    headings, = read_cells(exe, page, grid, header_only=True)
    kind, title = scan_kind(headings, lines)
    if kind is None:
        return None, None
    table = Table(kind=kind, title_raw=title,
                  prov=Provenance(source=Source.ocr, page=index, bbox=grid.box, raw=" | ".join(headings)))
    if (len(grid.ys) - 1) * (len(grid.xs) - 1) > MAX_CELLS:
        return table, "Таблица превышает лимит ячеек OCR."
    cells = read_cells(exe, page, grid)
    if kind == TableKind.spec_concrete:
        recover_concrete_volumes(exe, page, grid, cells)
    words = raster_words(grid, cells)
    warnings = []
    if kind == TableKind.details:
        success = extract_details(table, grid, words, variants)
    elif kind in (TableKind.vrs, TableKind.vrs_opening):
        success = read_steel_schedule(table, grid, cells)
    elif kind == TableKind.spec_aux:
        success = extract_aux(table, grid, words)
    elif kind == TableKind.spec_metal:
        success = extract_metal(table, grid, words, [])
    elif len(headings) == 4 and not any(FRAME_ROW.fullmatch(row[1]) for row in cells[1:]):
        return None, None
    elif len(headings) == 4:
        success = extract_untitled_frames(table, grid, words)
    else:
        success = extract_spec(table, grid, words, [], warnings)
    if not success:
        partial_rows(table, grid, cells)
    for row in (*table.rows, *table.details):
        row.prov.source = Source.ocr
    if not success:
        return table, "Проверьте колонки и добавьте нечитаемые позиции вручную."
    return table, "; ".join(warnings) or None


def scan_stamp(exe, page, index, filename):
    w, h = page.rect.width, page.rect.height
    box = (max(0, w - 525), max(0, h - 203), w, h)
    # Read the code separately from the revision label. A crop without other
    # project references can be matched against the complete cipher grammar.
    code_box = (max(0, w - 371), max(0, h - 164), max(0, w - 15), max(0, h - 143))
    code_text = recognize(exe, page, code_box, psm="7") if code_box[1] < code_box[3] else ""
    stamp_text = recognize(exe, page, (box[0], max(0, h-164), w, h))
    candidates = set()
    hinted = False
    filename_match = PROJECT_CODE.search(filename.translate(DASHES))
    expected = canon_cipher(filename_match[0]) if filename_match else ""
    for line in [code_text, *stamp_text.splitlines()]:
        text = clean(line).translate(DASHES).upper()
        # Correct the familiar OCR confusion only in the standard project ID
        # shape, not inside arbitrary alphabetic portions of a custom code.
        legacy_text = re.sub(r"(?<=[А-ЯA-Z])[ОO](?=\d\s*-)", "0", text)
        # A suffix of a noisy OCR line can look like a complete project code.
        if match := PROJECT_CODE.fullmatch(legacy_text.strip("- |")):
            candidates.add(canon_cipher(match[0]))
        elif code := code_in_field(text):
            candidates.add(canon_cipher(code))
        # An unreadable digit is a hint only. The printed rest must match
        # exactly and another sheet must establish the printed cipher.
        compact = canon_cipher(text.lstrip("—- ").rstrip(" |"))
        if expected and (unknown := re.fullmatch(r"([\w-]*)[&%?]([\w-]*)", compact)):
            start, end = unknown.groups()
            hinted |= bool(re.fullmatch(re.escape(start) + r"\d" + re.escape(end), expected))
    confidence = 1.0
    custom_crop = False
    if not candidates:
        if hinted:
            candidates.add(expected)
            confidence = .7
        elif code_box[1] < code_box[3]:
            code = code_in_field(code_text.strip(" |"), positioned=True)
            if not code:
                alternative = recognize(exe, page, code_box, psm="7", alphabet=CODE_GLYPHS)
                code = code_in_field(alternative, positioned=True)
            if code:
                candidates.add(canon_cipher(code))
                custom_crop = True
    if len(candidates) != 1:
        return None
    cipher, = candidates
    rev_box = (max(0, w-160), max(0, h-203), max(0, w-8), max(0, h-168))
    found = REVISION.search(recognize(exe, page, rev_box, psm="7")) if rev_box[1] < rev_box[3] else None
    rev = found or REVISION.search(filename)
    revision = amendment_revision(filename, re.sub(r"\D", "", rev[1]) if rev else "00")
    sheet_box = (max(0, w-109), max(0, h-82), max(0, w-75), max(0, h-61))
    labels = {clean(s).casefold() for s in stamp_text.splitlines()}
    label_box = (max(0, w-155), max(0, h-97), max(0, w-17), max(0, h-86))
    form = recognize(exe, page, label_box, psm="7").casefold() if label_box[1] < label_box[3] else ""
    has_sheet_label = any(re.search(r"\bлист\b", text) for text in (*labels, form)) or "листов" in form
    sheet_number = recognize(exe, page, sheet_box, psm="8", digits=True) if has_sheet_label else ""
    is_general = "общие данные" in labels
    valid = re.fullmatch(r"[1-9][0-9]{0,2}(?:\.[0-9]{1,2})?", sheet_number)
    if custom_crop and not valid:
        return None
    no = int(sheet_number) if valid and "." not in sheet_number else 0
    return Stamp(cipher=cipher, cipher_norm=cipher, sheet_no=no,
                 sheet_label=sheet_number if valid and "." in sheet_number else None,
                 revision=revision, title="Общие данные" if is_general else "Скан листа",
                 prov=Provenance(page=index, bbox=sheet_box if valid else box, source=Source.ocr,
                                 confidence=confidence, raw=f"{code_text} | {revision} | {sheet_number}"))


@dataclass
class ScanResult:
    stamp: Stamp | None
    tables: list[Table]
    findings: list[tuple[Table | None, str]]


def read_scan(exe, page, index, filename, *, native_stamp=None):
    stamp = native_stamp
    tables, findings = [], []
    if stamp is None:
        try:
            stamp = scan_stamp(exe, page, index, filename)
        except (OSError, subprocess.SubprocessError, UnicodeError, ValueError, RuntimeError):
            log.info("Не распознан штамп скана PDF, страница %s.", index + 1)
    try:
        horizontal, vertical = raster_edges(page)
    except (RuntimeError, ValueError):
        return ScanResult(stamp, [], [(None, "Не удалось восстановить линии таблиц из изображения.")])
    boxes = table_boxes(horizontal, vertical)
    variants = Counter()
    for box in boxes[:MAX_TABLES]:
        grid = grid_for(box, horizontal, vertical)
        if not grid or not 2 <= len(grid.xs) - 1 <= 18:
            continue
        try:
            table, warning = recognize_table(exe, page, grid, index, horizontal, vertical, variants)
        except (OSError, subprocess.SubprocessError, UnicodeError, ValueError, RuntimeError):
            findings.append((None, "Не удалось выполнить OCR одной из таблиц. Сверьте лист с оригиналом."))
            continue
        if table:
            tables.append(table)
        if warning:
            findings.append((table, warning))
    if len(boxes) > MAX_TABLES:
        findings.append((None, "Достигнут лимит областей OCR на листе. Проверьте остальные таблицы вручную."))
    return ScanResult(stamp, tables, findings)
