"""Read vector table cells in displayed page coordinates."""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from decimal import Decimal
from functools import cache

import pymupdf
from rapidfuzz.fuzz import ratio

from .normalize import (
    APPENDIX_CODE, CLASS_RE, DASHES, MARK, NUMBER, PROJECT_CODE, UNCERTAIN, canon_cipher, canon_class, canon_diameter,
    amendment_revision, canon_mark, clean, code_in_field, elevation, join_split_number, num, parse_date,
)
from .schemas import BBox, DetailSketch, Group, Placement, Provenance, SpecRow, Stamp, Table, TableKind, VrsRow

SHEET_REF = re.compile(r"(?:см\.?\s*)?(?:лист(?:е|а)?|л\.)\s*(\d+)\b", re.I)
DETAIL_PARAM = re.compile(r"\b([A-EАВСДЕxх]['′]?|[αβ]|d\s?оп|don)\s*=\s*(\d+(?:[.,]\d+)?(?:\s*\.\.\.\s*\d+(?:[.,]\d+)?)?|<вариан[^>]*>)", re.I)
PARAM_KEY = str.maketrans("АВСДЕх′", "ABCDE x'".replace(" ", ""))
MM_PT = 72 / 25.4
EDGE_TOL = 0.65
BASELINE_TOL = 1.5
EMBEDDED_TITLE = "спецификация на закладную деталь"
COUPLER_TITLE = "спецификация на муфты"
COUPLER_SUMMARY = "ведомость расхода муфт"
TABLE_PREFIXES = (
    ("ведомость расхода стали на обрамление", TableKind.vrs_opening),
    ("ведомость расхода стали", TableKind.vrs),
    ("ведомость деталей", TableKind.details),
    ("спецификация к схеме расположения", TableKind.spec_concrete),
    (COUPLER_TITLE, TableKind.spec_coupler),
    (EMBEDDED_TITLE, TableKind.spec_embedded),
    ("спецификация на анкерный блок", TableKind.spec_anchor),
    ("спецификация на каркас", TableKind.spec_assembly),
)
SPEC_COLUMNS = {
    TableKind.spec_concrete: 6, TableKind.spec_rebar: 6, TableKind.spec_coupler: 6,
    TableKind.spec_embedded: 6, TableKind.spec_anchor: 7, TableKind.spec_assembly: 4, TableKind.spec_aux: 5,
    TableKind.spec_metal: 6,
}
COLUMN_MARK = r"[кk]м?\s*\d+(?:\.\d+)?[а-я]?"
COLUMN_SPEC = re.compile(rf"спецификация на колонну\s+({COLUMN_MARK})(?!\w)", re.I)
GENERIC_COLUMN_SPEC = re.compile(
    r"спецификация к схеме армирования монолитной (?:жб|ж/б|железобетонной) конструкции деталями", re.I,
)
COLUMN_CAPTION = re.compile(rf"колонна монолитная\s+({COLUMN_MARK})", re.I)
COLUMN_HEADING = re.compile(rf"колонна\s+{COLUMN_MARK}", re.I)
KG_TOTAL = re.compile(r"(\d+(?:[.,]\d+)?)\s*кг", re.I)
WALL_SPEC = re.compile(r"спецификация на (?:подпорн\w+\s+стен\w+|стены)\b", re.I)
BEAM_SPEC = re.compile(r"спецификация к (?:схеме )?армировани[яю] балок\b|спецификация на армирование банкеток\b", re.I)
BEAM_HEADING = re.compile(r"балка\s+монолитная\s+(Бм\s*\d+(?:\.\d+)?[а-я]?)", re.I)
GENERIC_MONOLITH_SPEC = re.compile(
    r"спецификация к схеме армирования монолитной (?:жб|ж/б|железобетонной) конструкции", re.I,
)
ONE_ELEMENT_NOTE = re.compile(r"спецификация элементов приведена на 1\s*шт\.?", re.I)
REBAR_LAYOUT = re.compile(r"спецификация к схеме расположения .+\bармирования\b", re.I)
REBAR_POSITION = re.compile(r"[а-яa-z]{0,5}\d+(?:\.\d+)?[а-яa-z]\*?", re.I)
BEAM_MARK = re.compile(r"Бм\d+(?:\.\d+)?[а-я]?", re.I)
STARTER_BAR_SPEC = re.compile(r"спецификация (?:к схеме (?:расположения )?выпусков|на выпуски)\b", re.I)
METAL_PROFILE_SPEC = re.compile(r"спецификация металлопроката\b", re.I)
SUPPORT_ASSEMBLY = re.compile(
    r"спецификация на (?:поддерживающий каркас|поддерживающие каркасы)\s+[кk][рp]\s*\d+(?:\.\d+)?", re.I,
)
SUPPORT_SPEC = re.compile(r"спецификация на поддерживающие каркасы\b", re.I)
SPECIAL_REBAR_SPEC = re.compile(r"спецификация (?:на приямок|к схеме расположения п-образных элементов)\b", re.I)
STAIR_SPEC = re.compile(
    r"спецификация элементов (?:лестничного маршк?а|лестничной площадки|крепления площадок лестницы)"
    r"\s+(л[мпк]-?\d+(?:\.\d+)?)$", re.I,
)
STAIR_COUNT = re.compile(
    r"расход стали привед[её]н для .+?\b(л[мп]\d+(?:\.\d+)?)\s*[-–—]\s*([1-9]\d{0,3})\s*шт\.?$", re.I,
)
STAIR_MARK = re.compile(r"\bЛ[МП]\d+(?:\.\d+)?\b", re.I)
MESH_SPEC = re.compile(r"спецификация сетки\s+([сc]\d+(?:\.\d+)?\*?)$", re.I)
PREPARATION_SPEC = re.compile(r"спецификация к схеме (?:устройства|устройтсва) бетонной подготовки$", re.I)
AUX_SPEC = re.compile(r"спецификация на вспомогательные материалы\b", re.I)
MATERIAL_SUMMARY = "ведомость расхода материалов"
FOUNDATION_LAYOUT = re.compile(r"спецификация к схеме фундаментов фасадных колонн", re.I)
FOUNDATION_PARTS = re.compile(r"спецификация элементов", re.I)
FOUNDATION_STAMP = re.compile(r"фундамент\s+(фсм\d+)\.\s+спецификация элементов\.", re.I)
ANCHOR_LAYOUT = re.compile(r"спецификация к схеме расположения анкерных блоков", re.I)
ANCHOR_MARK = r"АБ-?\d+"
REVISION = re.compile(r"(?:ревизи[яи]|рев)\s*(\d+(?:\s*[-–]\s*\d+)?)(?![\d-])", re.I)
CONCRETE = re.compile(r"Бетон\s*([BВ]\s*\d+(?:[.,]\d+)?)\s*(W\s*\d+\s*F\s*\d+)?", re.I)
CONCRETE_GRADE = re.compile(r"(?:^|[,;]\s*)([BВ]\s*\d+(?:[.,]\d+)?)\s*(W\s*\d+\s*F\s*\d+)?$", re.I)
VOLUME_M3 = re.compile(r"(\d+[.,]\d+|\d+)\s*м[³3]")
DASH = re.compile(r"[-–—]")
FOUNDATION_HEADERS = ("марка", "обозначение", "наименование", "масса, ед.кг", "примечание")
LINEAR_FRAME_HEADERS = ("поз.", "обозначение", "наименование", "кол.", "масса ед., кг", "примечание")
LINEAR_STOCK = re.compile(r"\b[LЛ]\s*=\s*(?:м\.\s*п|п\.\s*м)\.", re.I)


@dataclass(frozen=True)
class Text:
    box: BBox
    text: str

    @property
    def x(self):
        return (self.box[0] + self.box[2]) / 2

    @property
    def y(self):
        return (self.box[1] + self.box[3]) / 2


def bounds(parts: list[Text]) -> BBox:
    return (min(p.box[0] for p in parts), min(p.box[1] for p in parts),
            max(p.box[2] for p in parts), max(p.box[3] for p in parts))


def page_words(page, *, ignore_lines=()):
    ignored = set(ignore_lines)
    seen = set()
    grouped = defaultdict(list)
    words = []
    count = 0
    rotation = page.rotation_matrix if page.rotation else None
    for x0, y0, x1, y1, value, block, line, _ in page.get_text("words"):
        if (block, line) in ignored:
            continue
        if rotation is not None:
            x0, y0, x1, y1 = pymupdf.Rect(x0, y0, x1, y1) * rotation
        key = (round(x0, 1), round(y0, 1), value)
        if key in seen:
            count += 1
            continue
        seen.add(key)
        token = Text((x0, y0, x1, y1), value)
        words.append(token)
        grouped[block, line].append(token)
    lines = [Text(bounds(parts), " ".join(w.text for w in sorted(parts, key=lambda p: p.x)))
             for parts in grouped.values()]
    return words, sorted(lines, key=lambda p: (p.y, p.x)), count


def value(parts: list[Text]) -> str:
    baselines = []
    for p in sorted(parts, key=lambda w: (w.y, w.x)):
        if not baselines or p.y - baselines[-1][0].y > BASELINE_TOL:
            baselines.append([])
        baselines[-1].append(p)
    return "\n".join(" ".join(p.text for p in sorted(line, key=lambda w: w.x)) for line in baselines)


def headings(grid, words):
    return tuple(clean(value(cell).replace("-\n", "").replace("\n", " ")).casefold()
                 for cell in grid.cells(words, *grid.ys[:2]))


def number(parts: list[Text]) -> Decimal | None:
    if not parts:
        return None
    # Some cells contain a short, superseded value fully overlaid by the printed number.
    numeric = [p for p in parts if NUMBER.fullmatch(clean(p.text))]
    visible = [p for p in parts if not any(
        len(q.text) > len(p.text) and q.box[0] <= p.box[0] and q.box[2] >= p.box[2]
        and abs(p.y - q.y) <= 2.1 and p in numeric and q in numeric for q in parts)]
    pieces = [re.sub(r"\s+", "", clean(s)) for s in value(visible).splitlines()]
    if len(pieces) == 1 and NUMBER.fullmatch(pieces[0]):
        return num(pieces[0])
    if (len(pieces) == 2 and re.fullmatch(r"[+-]?\d+[.,]\d?", pieces[0])
            and re.fullmatch(r"\d{1,2}", pieces[1])):
        return join_split_number(pieces)
    return None


def merge_segments(segments):
    by_axis = defaultdict(list)
    for axis, start, end in sorted(set(segments)):
        if end - start > 0.3:
            by_axis[axis].append((start, end))
    output = []
    for axis, spans in by_axis.items():
        merged = []
        for start, end in spans:
            if merged and start <= merged[-1][1] + EDGE_TOL:
                merged[-1][1] = max(merged[-1][1], end)
            else:
                merged.append([start, end])
        output.extend((axis, start, end) for start, end in merged)
    return output


def vector_edges(page):
    horizontal, vertical = [], []
    rotation = page.rotation_matrix if page.rotation else None

    def add(a, b):
        if rotation is not None:
            a, b = a * rotation, b * rotation
        if abs(a.y - b.y) < 0.15:
            horizontal.append((round(a.y, 1), round(min(a.x, b.x), 1), round(max(a.x, b.x), 1)))
        if abs(a.x - b.x) < 0.15:
            vertical.append((round(a.x, 1), round(min(a.y, b.y), 1), round(max(a.y, b.y), 1)))

    for path in page.get_drawings():
        for item in path["items"]:
            if item[0] == "l":
                add(*item[1:])
            elif item[0] == "re":
                r = item[1]
                for a, b in ((r.tl, r.tr), (r.bl, r.br), (r.tl, r.bl), (r.tr, r.br)):
                    add(a, b)
            elif item[0] == "qu":
                q = item[1]
                for a, b in ((q.ul, q.ur), (q.ll, q.lr), (q.ul, q.ll), (q.ur, q.lr)):
                    add(a, b)
    return merge_segments(horizontal), merge_segments(vertical)


@dataclass(frozen=True)
class Grid:
    xs: list[float]
    ys: list[float]
    overlaps: tuple[tuple[list[float], list[float]], ...] = ()

    @property
    def box(self) -> BBox:
        return (self.xs[0], self.ys[0], self.xs[-1], self.ys[-1])

    def cells(self, words, top, bottom):
        return [[p for p in words if top <= p.y < bottom and left <= p.x < right]
                for left, right in zip(self.xs, self.xs[1:])]


def trim_frame(grid, kind, words):
    # Remove only one unambiguous, empty sliver at the edge of a known layout.
    if len(grid.xs) != SPEC_COLUMNS.get(kind, 0) + 2:
        return grid
    candidates = []
    for left, right, xs in ((grid.xs[0], grid.xs[1], grid.xs[1:]),
                            (grid.xs[-2], grid.xs[-1], grid.xs[:-1])):
        foundation_outer = (kind == TableKind.spec_concrete and xs == grid.xs[:-1]
                            and clean(value(grid.cells(words, *grid.ys[:2])[0])).casefold() == "марка"
                            and clean(value(grid.cells(words, *grid.ys[:2])[-2]).replace("-\n", "")).casefold() == "примечание")
        if right - left <= (4 if foundation_outer else 1.5) and not any(left <= p.x < right and grid.ys[0] <= p.y < grid.ys[-1] for p in words):
            candidates.append(xs)
    return Grid(candidates[0], grid.ys, grid.overlaps) if len(candidates) == 1 else grid


def joined_row_rules(horizontal, left, right, top, bottom):
    """Find row boundaries made of adjoining segments at nearly the same height."""
    fragments = [(y, a, b) for y, a, b in horizontal if top + EDGE_TOL < y < bottom - EDGE_TOL
                 and left - EDGE_TOL <= a < b <= right + EDGE_TOL]
    rules = []
    for y, a, b in fragments:
        if abs(a - left) > EDGE_TOL or b >= right - EDGE_TOL:
            continue
        cursor = b
        for start, stop in sorted((start, stop) for yy, start, stop in fragments if abs(yy - y) <= EDGE_TOL):
            if start > cursor + EDGE_TOL:
                break
            cursor = max(cursor, stop)
        if cursor >= right - EDGE_TOL:
            rules.append(y)
    return rules


def find_grid(title, horizontal, vertical, kind, words):
    if kind == TableKind.vrs:
        # Some schedules print their title inside the grid, beside a merged volume column.
        added = []
        for y, left, right in horizontal:
            if not (0 < title.y - y < 22 and left < title.x < right):
                continue
            for rule, start, end in horizontal:
                if not (0 < rule - title.y < 25 and abs(start - left) <= EDGE_TOL and left < end < right):
                    continue
                if any(abs(x - right) <= EDGE_TOL and top <= y + EDGE_TOL and bottom > rule + 20
                       for x, top, bottom in vertical):
                    added.append((rule, left, right))
        horizontal = sorted(set(horizontal) | set(added))
    min_cols = 3 if kind is None else 2 if kind == TableKind.details else 4
    candidates = []
    for y, left, right in horizontal:
        if not (title.y < y < title.box[3] + 42 and left < title.x < right and right - left > 75):
            continue
        sides = [v for v in vertical if v[1] <= y + EDGE_TOL and v[2] > y + 8
                 and (abs(v[0] - left) < EDGE_TOL or abs(v[0] - right) < EDGE_TOL)]
        if len(sides) < 2:
            continue
        # Adjacent panels can continue the same grid after a small gutter or shift.
        tolerance = 3.0
        bottom = min(max(v[2] for v in sides if abs(v[0] - edge) < EDGE_TOL) for edge in (left, right))
        overlaps = []
        beam = kind == TableKind.spec_rebar and BEAM_SPEC.match(clean(title.text))

        def full_rule_at(at):
            return any(abs(yy - at) <= EDGE_TOL and abs(l - left) < EDGE_TOL
                       and abs(r - right) < EDGE_TOL for yy, l, r in horizontal)

        def left_continuation(x, top, end):
            if abs(x - left) >= EDGE_TOL:
                return False
            if full_rule_at(top):
                return True
            # One border may restart just below the last row rule while the
            # opposite border continues uninterrupted through both panels.
            return (top <= bottom + 4 and full_rule_at(bottom)
                    and any(abs(xr - right) < EDGE_TOL and tr <= bottom + EDGE_TOL
                            and br >= end - EDGE_TOL for xr, tr, br in vertical))

        while kind == TableKind.spec_rebar:
            extended = [bb for x, tt, bb in vertical if bottom - EDGE_TOL <= tt <= bottom + 25
                        and bb > bottom + 8 and (abs(x - right) <= tolerance or left_continuation(x, tt, bb))]
            if not extended:
                # Some beam panels overlap vertically but have separately drawn
                # right borders and row rules. Keep the two rule series apart.
                continuations = [(x, tt, bb) for x, tt, bb in vertical if EDGE_TOL < abs(x - right) <= tolerance
                                 and 8 < bottom - tt <= 50 and bb > bottom + 23] if beam else []
                if len(continuations) != 1:
                    break
                other_right, start, end = continuations[0]
                old = sorted({yy for yy, l, r in horizontal if start < yy <= bottom + EDGE_TOL
                              and abs(l - left) < EDGE_TOL and abs(r - right) < EDGE_TOL})
                new = sorted({yy for yy, l, r in horizontal if start < yy <= end + EDGE_TOL
                              and abs(l - left) < EDGE_TOL and abs(r - other_right) < EDGE_TOL})
                stop = next((n + 1 for n, yy in enumerate(new) if yy > bottom + EDGE_TOL), None)
                if not old or abs(old[-1] - bottom) > EDGE_TOL or stop is None:
                    break
                overlaps.append(([start, *old], [start, *new[:stop]]))
                extended.append(end)
            bottom = max(extended)
        if kind == TableKind.spec_aux:
            # One side can restart at a shared rule while the other is continuous.
            while full_rule_at(bottom):
                ends = [max((bb for x, tt, bb in vertical if abs(x - edge) <= EDGE_TOL
                             and tt <= bottom + EDGE_TOL and bb > bottom + 8), default=bottom)
                        for edge in (left, right)]
                if min(ends) <= bottom:
                    break
                bottom = min(ends)
        if kind == TableKind.details:
            # A continuation can start at the same horizontal rule with slightly shifted sides.
            while True:
                ends = [[bb for x, tt, bb in vertical if abs(x - edge) < EDGE_TOL
                         and abs(tt - bottom) <= EDGE_TOL and bb > bottom + 8]
                        for edge in (left, right)]
                if not all(ends):
                    break
                bottom = min(map(max, ends))
        span_match = lambda l, r: (abs(l - left) <= tolerance and abs(r - right) <= tolerance)
        ys = sorted({yy for yy, l, r in horizontal if y <= yy <= bottom + 4
                     and (span_match(l, r) or (kind == TableKind.spec_anchor
                          and left < l < left + 55 and r > right - 120 and r - l > 200))})
        vrs = kind in (TableKind.vrs, TableKind.vrs_opening)
        if vrs and len(ys) >= 3:
            ys = sorted(set(ys + joined_row_rules(horizontal, left, right, ys[1], ys[-1])))
        ys = [yy for idx, yy in enumerate(ys) if idx == 0 or yy - ys[idx - 1] > EDGE_TOL]
        if len(ys) < 2:
            continue
        band = (ys[-2], ys[-1]) if vrs else (y, ys[1])
        xs = sorted({x for x, t, b in vertical if left + EDGE_TOL < x < right - EDGE_TOL
                     and t <= band[0] + EDGE_TOL and b >= band[1] - 4})
        xs = [left, *[x for idx, x in enumerate(xs) if idx == 0 or x - xs[idx - 1] > EDGE_TOL], right]
        if len(xs) - 1 < min_cols:
            continue
        if len(ys) == 2 and kind not in (TableKind.vrs, TableKind.vrs_opening):
            # Table with vertical rules only: use baselines under the ruled header.
            y0 = ys[1]
            baselines = sorted({p.y for p in words if left <= p.x < right and y0 < p.y < bottom})
            starts = [v for idx, v in enumerate(baselines) if idx == 0 or v - baselines[idx - 1] > BASELINE_TOL]
            ys.extend((a + b) / 2 for a, b in zip(starts, starts[1:]))
            if bottom > y0 + EDGE_TOL:
                ys.append(bottom)
        if kind == TableKind.spec_rebar and len(xs) == 7 and len(ys) >= 3:
            # A complete final row may have vertical borders but no closing rule.
            top = ys[-1]
            height = top - ys[-2]
            if abs(bottom - top - height) <= EDGE_TOL and all(
                any(abs(x - col) <= EDGE_TOL and start <= top + EDGE_TOL
                    and abs(end - bottom) <= EDGE_TOL for x, start, end in vertical)
                for col in xs
            ):
                grid = Grid(xs, ys)
                previous, prior_standard, prior_name, *_ = grid.cells(words, ys[-2], top)
                pos, standard, name, qty, mass, total = grid.cells(words, top, bottom)
                prior_mark, mark = canon_mark(value(previous)), canon_mark(value(pos))
                consecutive = (re.fullmatch(r"[0-9]{1,6}", prior_mark)
                               and re.fullmatch(r"[0-9]{1,6}", mark)
                               and int(mark) == int(prior_mark) + 1)
                # The bottom row can share its closing line with the drawing
                # frame: the rule extends past the table on both sides.
                shared_rule = any(abs(yy - bottom) <= EDGE_TOL
                                  and a < left - EDGE_TOL and b > right + EDGE_TOL
                                  for yy, a, b in horizontal)
                matching_rows = (
                    shared_rule and prior_mark != mark
                    and all(MARK.fullmatch(p) or REBAR_POSITION.fullmatch(p) for p in (prior_mark, mark))
                    and value(prior_standard) == value(standard)
                    and CLASS_RE.search(canon_diameter(value(prior_name)))
                )
                if ((consecutive or matching_rows)
                        and re.fullmatch(r"ГОСТ\s+\d+[-–]\d{4}", value(standard))
                        and CLASS_RE.search(canon_diameter(value(name)))
                        and all(number(cell) is not None for cell in (qty, mass, total))):
                    ys.append(bottom)
        if len(ys) >= 3:
            candidates.append(Grid(xs, ys, tuple(overlaps)))
    return min(candidates, key=lambda g: (g.ys[0], abs(title.x - (g.xs[0] + g.xs[-1]) / 2)), default=None)


def detail_grid(title, horizontal, vertical, words):
    grid = find_grid(title, horizontal, vertical, TableKind.details, words)
    if grid and len(grid.xs) == 3:
        return grid
    # A frame or adjacent panels may share one horizontal rule. Recover each
    # panel's bounds from its own ruled «Поз. / Эскиз» header.
    for pos in words:
        if clean(pos.text).casefold().rstrip(".") != "поз" or not title.y < pos.y < title.box[3] + 55:
            continue
        for sketch in words:
            if (clean(sketch.text).casefold().rstrip(".") != "эскиз"
                    or abs(pos.y - sketch.y) > BASELINE_TOL or not 0 < sketch.x - pos.x < 180):
                continue
            edges = sorted({x for x, top, bottom in vertical
                            if top < pos.y < bottom and abs(x - title.x) < 250})
            left = max((x for x in edges if x < pos.x), default=pos.x)
            middle = [x for x in edges if pos.x < x < sketch.x]
            right = min((x for x in edges if x > sketch.x), default=sketch.x)
            if len(middle) != 1 or not left < title.x < right or right - left <= 75:
                continue
            clipped = [(y, left, right) for y, a, b in horizontal
                       if a <= left + EDGE_TOL and b >= right - EDGE_TOL]
            candidate = find_grid(title, clipped, vertical, TableKind.details, words)
            if candidate and len(candidate.xs) == 3:
                return candidate
    return None


def title_kind(line):
    s = clean(line).casefold()
    if ratio(s.split(" ", 1)[0], "ведомость") < 85 and ratio(s.split(" ", 1)[0], "спецификация") < 85:
        return None
    if s == "ведомость расхода":
        return TableKind.vrs
    if s == COUPLER_SUMMARY or re.match(r"спецификация муфт\b", s):
        return TableKind.spec_coupler
    if PREPARATION_SPEC.fullmatch(s):
        return TableKind.spec_concrete
    if STAIR_SPEC.fullmatch(s):
        return TableKind.spec_rebar
    if MESH_SPEC.fullmatch(s) or SUPPORT_ASSEMBLY.fullmatch(s):
        return TableKind.spec_assembly
    if COLUMN_SPEC.match(s) or WALL_SPEC.match(s) or STARTER_BAR_SPEC.match(s):
        return TableKind.spec_rebar
    if SUPPORT_SPEC.match(s) or SPECIAL_REBAR_SPEC.match(s) or BEAM_SPEC.match(s):
        return TableKind.spec_rebar
    if re.fullmatch(
        r"спецификация к схеме расположения (?:"
        r"(?:фонового нижнего|нижнего дополнительного|верхнего фонового|верхнего дополнительного) "
        r"арм[и]?рования|п-образных (?:деталей|стержней)) фпм\d+(?:\.\d+)?", s
    ):
        return TableKind.spec_rebar
    if FOUNDATION_LAYOUT.fullmatch(s):
        return TableKind.spec_concrete
    if FOUNDATION_PARTS.fullmatch(s):
        return TableKind.spec_assembly
    if ANCHOR_LAYOUT.fullmatch(s):
        return TableKind.spec_anchor
    if METAL_PROFILE_SPEC.match(s):
        return TableKind.spec_metal
    if AUX_SPEC.match(s) or s == MATERIAL_SUMMARY:
        return TableKind.spec_aux
    if re.fullmatch(r"ведомость материалов(?:\s+.+)?", s):
        return TableKind.spec_aux
    if re.fullmatch(r"спецификация элементов\s+лк\s*-?\s*\d+", s):
        return TableKind.spec_aux
    if re.match(r"спецификация элементов\s+(?:крепления\s+площадок\s+лестницы|лестниц\b|лестницы\b)", s):
        return TableKind.spec_rebar
    if REBAR_LAYOUT.match(s):
        return TableKind.spec_rebar
    for prefix, kind in TABLE_PREFIXES:
        if ratio(s[:len(prefix)], prefix) >= 85:
            return kind
    if ratio(s.split(" ", 1)[0], "спецификация") >= 85 and "армирован" in s:
        return TableKind.spec_rebar
    return None


def is_linear_frame_schedule(title, grid, words):
    if clean(title).casefold() != "спецификация на каркасы" or headings(grid, words) != LINEAR_FRAME_HEADERS:
        return False
    rows = [cells for top, bottom in zip(grid.ys[1:], grid.ys[2:])
            if any(cells := grid.cells(words, top, bottom))]
    return bool(rows) and all(LINEAR_STOCK.search(value(cells[2])) for cells in rows)


def stamp_from(lines, page, index, filename, *, words=(), use_filename_code=True):
    w, h = page.rect.width, page.rect.height
    box = (max(0, w - 185 * MM_PT), max(0, h - 55 * MM_PT), w, h)
    inside = [p for p in lines if p.x >= box[0] and p.y >= box[1]]
    below = lambda anchor, dx, dy: next((p.text for p in inside if 2 < p.y - anchor.y < dy and abs(p.x - anchor.x) < dx), None)
    def selected(regex, parts=inside):
        pattern = regex if isinstance(regex, re.Pattern) else re.compile(regex, re.I)
        return next((p for p in parts if pattern.search(p.text)), None)
    sheet_label = selected(r"^лист$") or next((
        p for p in words if clean(p.text).casefold() == "лист" and w - 145 < p.x < w - 60 and p.y >= box[1]
    ), None)
    # The upper edge of the printed stamp can sit a few points above the nominal
    # Form 3 rectangle. Match the code field, not a project reference in a note.
    supplement = next(
        ((p, match) for p in lines if p.y >= box[1] - 15 and w - 260 < p.x < w - 135
         and h - 180 < p.y < h - 12 and (match := APPENDIX_CODE.fullmatch(clean(p.text).translate(DASHES)))),
        None,
    )
    if supplement:
        code_line, match = supplement
        appendix = canon_class(match[2])
        printed = next((p.text for p in inside if p.text.isdecimal() and w - 47 < p.x < w - 27
                        and abs(p.y - code_line.y) < 12), None)
        label = below(sheet_label, 16, 30) if sheet_label else printed
        title = {"СО": "Спецификация оборудования, изделий и материалов",
                 "ВОР": "Ведомость объёмов работ", "ТУ": "Технические условия"}[appendix]
        return Stamp(cipher=match[1], cipher_norm=canon_cipher(match[1]), sheet_no=0,
                     sheet_label=f"{appendix} · {label}" if label and label.isdecimal() else None,
                     revision=amendment_revision(filename, "00"), title=title,
                     prov=Provenance(page=index, bbox=box, raw=code_line.text))
    glyphs = [p for p in lines if PROJECT_CODE.fullmatch(clean(p.text).translate(DASHES))]
    stamp_codes = [p for p in glyphs if p.x >= box[0] and p.y >= box[1] - 15]
    cipher_line = (min(stamp_codes, key=lambda p: abs(p.y - (sheet_label.y - 65)))
                   if sheet_label and stamp_codes else next(iter(stamp_codes), None))
    field = [(p, code) for p in lines if p.x >= box[0] and p.y >= box[1] - 15
             and (code := code_in_field(p.text))]
    if not field and sheet_label and not cipher_line:
        # Form 3 puts the designation above the sheet number, centred in the
        # wide cell at the right. Do not use code-like text elsewhere on the sheet.
        field = [(p, code) for p in lines if 52 < sheet_label.y - p.y < 77 and w - 290 < p.x < w - 100
                 and (code := code_in_field(p.text, positioned=True))]
    has_stamp_code = bool(field or cipher_line)
    fallback = PROJECT_CODE.search(filename.translate(DASHES)) if use_filename_code else None
    if len({canon_cipher(code) for _, code in field}) > 1:
        return None
    if field:
        cipher = field[0][1]
    elif cipher_line:
        cipher = clean(cipher_line.text).translate(DASHES)
    elif fallback:
        cipher = fallback[0]
    elif not sheet_label and len({canon_cipher(p.text) for p in glyphs}) == 1:
        cipher = clean(glyphs[0].text).translate(DASHES)
    else:
        return None
    sheet_value = below(sheet_label, 16, 30) if sheet_label else None
    sheet_no = int(sheet_value) if sheet_value and sheet_value.isdecimal() else None
    dotted_sheet = sheet_value if sheet_value and re.fullmatch(r"\d+\.\d+", sheet_value) else None
    revision_line = selected(r"ревизи[яи]\s*\d+", [p for p in lines if p.x >= box[0] and p.y >= box[1] - 100])
    revision = REVISION.search(revision_line.text if revision_line else filename)
    revision_no = amendment_revision(filename, re.sub(r"\D", "", revision[1]) if revision else "00")
    general_title = None
    if sheet_no is None and dotted_sheet is None and not sheet_label and has_stamp_code and any(
        clean(p.text).casefold() == "ведомость рабочих чертежей основного комплекта" for p in lines
    ):
        # Some general-data sheets omit stamp labels but retain the stage/number cells.
        stages = [p for p in inside if clean(p.text) in {"Р", "P"} and 90 < w - p.x < 170]
        for stage_cell in stages:
            numbers = [p for p in inside if p.text.isdecimal() and abs(p.y - stage_cell.y) < 2]
            number_cell = next((p for p in numbers if 36 < p.x - stage_cell.x < 44), None)
            total_cell = next((p for p in numbers if 85 < p.x - stage_cell.x < 100), None)
            if number_cell and total_cell and 0 < int(number_cell.text) <= int(total_cell.text):
                sheet_no = int(number_cell.text)
                general_title = selected(r"^общие данные$")
                break
    if sheet_no is None and dotted_sheet is None:
        return Stamp(cipher=cipher, cipher_norm=canon_cipher(cipher), sheet_no=0,
                     revision=revision_no, title="Титул" if any("РАБОЧАЯ ДОКУМЕНТАЦИЯ" in p.text.upper() for p in lines) else "Фрагмент без штампа",
                     prov=Provenance(page=index, bbox=box, confidence=0.7))
    stage_label = selected(r"^стадия$")
    stage = canon_class(below(stage_label, 16, 30) or "Р") if stage_label else "Р"
    total_label = selected(r"^листов$")
    total = below(total_label, 16, 30) if total_label else None
    note = selected(r"0[.,]000\s*=", [p for p in lines if p.x >= box[0] and p.y >= box[1] - 100])
    zero = re.search(r"=\s*(\d+[.,]\d+)", note.text) if note else None
    dated = selected(r"^\d{1,2}\.\d{1,2}\.\d{2,4}$")
    try:
        issued = parse_date(dated.text) if dated else None
    except ValueError:
        issued = None

    def field(rx):
        line = selected(rx)
        return line.text if line else None

    def person(rx):
        p = selected(rx)
        peers = [q for q in inside if p and 8 < q.box[0] - p.box[0] < 120 and abs(q.y - p.y) < 3]
        return min(peers, key=lambda q: q.x).text if peers else None

    org = selected(r'^АО\s+["«]')
    title_parts = [p.text for p in inside if org and org.y < p.y < h - 22
                   and w - 340 < p.x < org.box[0] and not re.fullmatch(r"[\d.]+", p.text)]
    if not title_parts and sheet_label and any(clean(p.text).casefold() == "внутриплощадочные сети" for p in inside):
        title_parts = [p.text for p in inside if sheet_label.y + 34 < p.y < h - 15
                       and w - 315 < p.x < w - 190]
    if not title_parts and sheet_label and any(PREPARATION_SPEC.fullmatch(clean(p.text)) for p in lines):
        title_parts = [p.text for p in inside if p.y > sheet_label.y
                       and clean(p.text).casefold() == "схема устройства бетонной подготовки"]
    fmt = selected(r"^формат")
    sizes = [p.text for p in inside if fmt and abs(p.y - fmt.y) <= 2 and p.x > fmt.x]
    return Stamp(
        cipher=cipher, cipher_norm=canon_cipher(cipher), sheet_no=sheet_no or 0, sheet_label=dotted_sheet,
        title=general_title.text if general_title else " ".join(title_parts),
        stage=stage if stage in ("Р", "П", "РД") else "Р",
        sheets_total=int(total) if total and total.isdecimal() else None,
        elevation=next((e for p in inside if (e := elevation(p.text)) is not None), None),
        revision=revision_no, issued_date=issued,
        zero_abs=num(zero[1]) if zero else None, object_name=field(r"^строительство"),
        section=field(r"^секция"), designer_org=org.text if org else None,
        developed_by=person(r"^разраб"), checked_by=person(r"^пров"), norm_control=person(r"^н\.?\s*контр"),
        format_label=" ".join([fmt.text, *sizes]) if fmt else None,
        prov=Provenance(page=index, bbox=box, raw="\n".join(p.text for p in inside)),
    )


def split_overlaid_spec(grid, words, top, bottom, cells):
    """Separate two independently painted rows when their corresponding cells overlap."""
    pos = cells[0]
    if len(pos) != 2 or any(not MARK.fullmatch(canon_mark(p.text)) for p in pos):
        return None
    if abs(pos[0].x - pos[1].x) > 3 or abs(pos[0].y - pos[1].y) > BASELINE_TOL:
        return None
    if any(len(cells[n]) != 2 or number(cells[n][:1]) is None or number(cells[n][1:]) is None
           or abs(cells[n][0].x - cells[n][1].x) > 3 for n in (3, 4, 5)):
        return None
    band = [p for p in words if top <= p.y < bottom and grid.xs[0] <= p.x < grid.xs[-1]]
    offset = band.index(pos[1])
    if band.index(pos[0]) != 0:
        return None
    first, second = (grid.cells(group, top, bottom) for group in (band[:offset], band[offset:]))
    if any(len(row[n]) != 1 for row in (first, second) for n in (0, 3, 4, 5)):
        return None
    # The shared designation and steel prefix have already been deduplicated.
    prefix = []
    for p in first[2]:
        if re.match(r"[LЛ]", p.text):
            break
        prefix.append(p)
    if not prefix or not second[2] or not re.match(r"[LЛ]", second[2][0].text):
        return None
    second[1] = second[1] or first[1]
    second[2] = prefix + second[2]
    return [first, second]


def extract_material_summary(table, grid, words):
    """Read the summary of couplers and concrete without duplicating the album plan."""
    headers = [clean(value(cell).replace("\n", " ")).casefold() for cell in grid.cells(words, *grid.ys[:2])]
    if (len(headers) != 6 or headers[0] != "поз." or headers[1] != "обозначение"
            or headers[2] not in ("наименование", "наименоваание") or not headers[3].startswith("кол.")):
        return False
    raw_rows = []
    for idx, (a, b) in enumerate(zip(grid.ys[1:], grid.ys[2:]), 1):
        cells = grid.cells(words, a, b)
        pos, standard, name, amount, mass, note = map(value, cells)
        name = clean(name.replace("\n", " "))
        if not any(cells):
            continue
        clean_amount = "" if DASH.fullmatch(clean(amount)) else clean(amount)
        clean_mass = "" if DASH.fullmatch(clean(mass)) else clean(mass)
        if not any((pos, standard, clean_amount, clean_mass, note)) and name:
            continue  # Section caption inside the schedule, not a material row.
        if clean_mass:
            return False
        concrete = CONCRETE.search(canon_diameter(name)) if name else None
        volume = VOLUME_M3.fullmatch(clean(note))
        diameter = re.fullmatch(r"муфта стандартная Ø(\d+)", canon_diameter(name), re.I)
        amount_with_unit = re.fullmatch(r"(\d+(?:[.,]\d+)?)\s*(м[²³23]|м\.?\s*п\.?|шт\.?)", clean_amount, re.I)
        if concrete and volume and not clean_amount:
            # No volume_basis here: qty is empty, so the volume is already total and source_rows
            # reads volume_m3 directly without needing review_document's volume_total_m3.
            row = dict(pos=canon_mark(pos) if pos else f"Строка {idx}", designation=standard or None,
                       concrete_class=canon_class(concrete[1]), concrete_grade=concrete[2],
                       volume_m3=num(volume[1]), unit="м³")
        elif diameter and MARK.fullmatch(canon_mark(pos)) and standard and (qty := number(cells[3])) is not None:
            row = dict(pos=pos, designation=standard, diameter_mm=int(diameter[1]), qty=qty, unit="шт")
        elif not pos and not standard and name and amount_with_unit:
            row = dict(pos=f"Строка {idx}", qty=num(amount_with_unit[1]), unit=amount_with_unit[2])
        elif not pos and not standard and name and not clean_amount and (weight := KG_TOTAL.fullmatch(clean(note))):
            row = dict(pos=f"Строка {idx}", mass_total_kg=num(weight[1]))
        else:
            return False
        raw_rows.append((idx, row, name, note, a, b, cells))
    # A materials summary containing only concrete volumes is the work concrete schedule,
    # not a reference list: give it spec_concrete kind and monolith rows so quantities transfer.
    concrete_only = bool(raw_rows) and all(item[1].get("concrete_class") and item[1].get("volume_m3") is not None
                                          for item in raw_rows)
    element = ""
    if concrete_only:
        table.kind = TableKind.spec_concrete
        m = re.fullmatch(r"ведомость материалов(?:\s+(.+))?", clean(table.title_raw or ""), re.I)
        element = clean(m[1]) if m and m[1] else ""
        element = re.sub(r"\s+копия\s+\d+$", "", element, flags=re.I).strip()
    rows = []
    for idx, row, name, note, a, b, cells in raw_rows:
        group = Group.monolith if concrete_only else Group.materials
        row_mark = row.get("pos", "")
        row_element = ((canon_mark(row_mark) if row_mark and not row_mark.startswith("Строка") else element)
                       if concrete_only else "")
        if concrete_only and row_element:
            row["pos"] = row_element
        rows.append(SpecRow(**row, name=name, note=note or None, group=group, element_mark=row_element or element or None,
                            prov=Provenance(
                                page=table.prov.page, bbox=(grid.xs[0], a, grid.xs[-1], b),
                                raw=" | ".join(map(value, cells)))))
    table.rows = rows
    return bool(rows)


def extract_aux(table, grid, words):
    if len(grid.xs) != 6:
        return False
    header = [clean(value(c).replace("\n", " ")).casefold() for c in grid.cells(words, *grid.ys[:2])]
    if header[:4] != ["поз.", "наименование", "ед. изм", "кол-во"]:
        return False
    rows = []
    for top, bottom in zip(grid.ys[1:], grid.ys[2:]):
        cells = grid.cells(words, top, bottom)
        pos, name, unit, _, note = map(value, cells)
        if not any(cells):
            continue
        pos = canon_mark(pos)
        qty = number(cells[3])
        if not MARK.fullmatch(pos) or not name or not unit or qty is None:
            return False
        name = clean(name.replace("\n", " "))
        concrete = re.fullmatch(r"бетонная подготовка\s+([BВ]\s*\d+(?:[.,]\d+)?)", name, re.I)
        rows.append(SpecRow(pos=pos, name=name, qty=qty, unit=clean(unit),
                            concrete_class=canon_class(concrete[1]) if concrete else None,
                            note=clean(note) or None, prov=Provenance(
                                page=table.prov.page, bbox=(grid.xs[0], top, grid.xs[-1], bottom),
                                raw=" | ".join(map(value, cells)))))
    table.rows = rows
    return bool(rows)


def extract_anchor_layout(table, grid, words):
    if len(grid.xs) != 7:
        return False
    rows = []
    for top, bottom in zip(grid.ys[1:], grid.ys[2:]):
        cells = grid.cells(words, top, bottom)
        if not any(cells):
            continue
        pos, designation, name, _, unit_mass, note = map(value, cells)
        mark = canon_mark(designation)
        qty = number(cells[3])
        if (pos or unit_mass or note or not re.fullmatch(ANCHOR_MARK, mark, re.I)
                or not re.fullmatch(rf"анкерный блок\s+{re.escape(mark)}", clean(name), re.I)
                or qty is None or qty <= 0 or qty != qty.to_integral_value()):
            return False
        rows.append(SpecRow(pos=mark, designation=mark, name=clean(name), group=Group.assembly, qty=qty, unit="шт",
                            prov=Provenance(page=table.prov.page, bbox=(grid.xs[0], top, grid.xs[-1], bottom),
                                            raw=" | ".join(map(value, cells)))))
    table.rows = rows
    return bool(rows)


def partial_rules(grid, horizontal, left_col, right_col):
    """Rules inside merged outer cells are still boundaries for detail rows."""
    return {y for y, left, right in horizontal
            if grid.ys[1] < y < grid.ys[-1]
            and abs(left - grid.xs[left_col]) <= EDGE_TOL
            and abs(right - grid.xs[right_col]) <= EDGE_TOL}


def extract_support_parts(table, grid, words, lines, horizontal, unread):
    xs = grid.xs
    headings = [clean(value(cell).replace("\n", " ")).casefold() for cell in grid.cells(words, *grid.ys[:2])]
    if len(headings) != 6 or not headings[0].startswith("марка") or headings[1] != "поз. дет.":
        return False
    rules = partial_rules(grid, horizontal, 1, 5)
    drawing_marks = {canon_mark(m[1]) for line in lines
                     if line.y > grid.ys[-1]
                     and (m := re.fullmatch(r"каркас\s+(кр\d+(?:\.\d+)?)", clean(line.text), re.I))}
    rows = []
    for top, bottom in zip(grid.ys[1:], grid.ys[2:]):
        block = grid.cells(words, top, bottom)
        if not any(block):
            continue
        mark = canon_mark(value(block[0]))
        mass = number(block[-1])
        if not re.fullmatch(r"кр\d+(?:\.\d+)?", mark, re.I) or mass is None:
            return False
        mismatch = bool(drawing_marks - {mark})
        message = f"Марка в таблице: {mark}; на схеме: {', '.join(sorted(drawing_marks))}" if mismatch else None
        spans = [top, *sorted(y for y in rules if top < y < bottom), bottom]
        for a, b in zip(spans, spans[1:]):
            _, pos, name, qty, unit_mass, _ = grid.cells(words, a, b)
            if not any((pos, name, qty, unit_mass)):
                continue
            name = clean(value(name))
            detail = re.fullmatch(r"Ø(\d+)\s+(.+?)\s+[LЛ]\s*=\s*(\d+)", canon_diameter(name), re.I)
            count, weight = number(qty), number(unit_mass)
            pos = canon_mark(value(pos))
            if (not MARK.fullmatch(pos) or not detail or not CLASS_RE.fullmatch(detail[2])
                    or int(detail[1]) <= 0 or int(detail[3]) <= 0
                    or count is None or count <= 0 or count != count.to_integral_value() or weight is None):
                return False
            note = "; ".join(filter(None, (message, f"Масса каркаса по таблице: {value(block[-1])} кг"))) if not rows else message
            rows.append(SpecRow(pos=pos, parent_pos=mark, name=name, qty=count, unit="шт", group=Group.details,
                                diameter_mm=int(detail[1]), steel_class=canon_class(detail[2]),
                                length_mm=int(detail[3]), mass_unit_kg=weight, note=note, uncertain=mismatch,
                                prov=Provenance(page=table.prov.page, bbox=(xs[1], a, xs[5], b),
                                                raw=" | ".join((mark, pos, name, value(qty), value(unit_mass))))))
        if message:
            unread.append(message)
    table.rows = rows
    return bool(rows)


def extract_metal_matrix(table, grid, words):
    """Read a metal schedule with masses per element group and a total mass in tonnes."""
    if len(grid.xs) != 7:
        return False
    headers = [clean(value(c).replace("\n", " ")).casefold() for c in grid.cells(words, *grid.ys[:2])]
    if len(headers) != 6 or not (headers[0].startswith("наименование профиля") and headers[3] == "поз."
                                and headers[5].startswith("общая масса")):
        return False
    all_cells = grid.cells(words, grid.ys[0], grid.ys[-1])
    col3, col5 = all_cells[3], all_cells[5]
    pos_ys = sorted({round(w.y, 1) for w in col3 if re.fullmatch(r"\d{1,2}", clean(w.text))})
    if not pos_ys:
        return False
    number_row_y = next((w.y for w in col5 if clean(w.text) == "11"), pos_ys[0])
    stop_words = [w for j in (0, 1) for w in all_cells[j]
                  if clean(w.text).casefold().rstrip(":") in ("итого", "всего") and w.y > number_row_y + 10]
    stop_y = min((w.y for w in stop_words), default=grid.ys[-1])

    def join_col(j, y0, y1):
        ws = [w for w in all_cells[j] if y0 < w.y < y1]
        return " ".join(w.text for w in sorted(ws, key=lambda w: (round(w.y), w.x)))

    profile_name = join_col(0, number_row_y + 6, stop_y - 4)
    grade = join_col(1, number_row_y + 6, stop_y - 4)
    if not profile_name:
        return False
    label_words = [w for w in grid.cells(words, grid.ys[0], number_row_y - 4)[4]
                   if re.fullmatch(r"[ЛL][ОO]-\d+", clean(w.text))]
    rows = []
    for by in sorted({round(w.y, 1) for w in col3 if re.fullmatch(r"\d{1,2}", clean(w.text))
                      and number_row_y + 8 < w.y < stop_y - 4}):
        near = lambda j: [w for w in all_cells[j] if abs(w.y - by) < 5]
        pos_list, size_list = sorted(near(3), key=lambda w: w.x), sorted(near(2), key=lambda w: w.x)
        mass4_list, mass5_list = sorted(near(4), key=lambda w: w.x), near(5)
        if len(pos_list) != 1 or len(mass5_list) != 1 or not mass4_list:
            continue
        size = " ".join(w.text for w in size_list)
        if not re.search(r"\d", size) or size.isdigit():
            continue
        if not all(re.fullmatch(r"\d+(?:[.,]\d+)?", clean(w.text)) for w in (*mass4_list, *mass5_list)):
            continue
        total_t = num(clean(mass5_list[0].text))
        if not any(("," in w.text or "." in w.text) for w in mass4_list):
            continue
        parts = []
        for idx, vw in enumerate(mass4_list):
            labels = sorted({clean(h.text) for h in label_words if abs(h.x - vw.x) < 24},
                            key=lambda s: int(re.search(r"\d+", s)[0]))
            label = f"{labels[0]}–{labels[-1]}" if len(labels) == 2 else ("/".join(labels) if labels else f"Графа {idx + 5}")
            parts.append(f"{label} — {clean(vw.text)} т")
        total_txt = clean(mass5_list[0].text)
        pos_val = clean(pos_list[0].text)
        raw = " | ".join((profile_name, grade, size, pos_val, *(clean(w.text) for w in mass4_list), total_txt))
        rows.append(SpecRow(
            pos=pos_val, name=f"{profile_name} · {size}", designation=grade or None, group=Group.materials,
            mass_total_kg=total_t * Decimal("1000"),
            note=f"Общая масса: {total_txt} т; по элементам: " + "; ".join(parts),
            prov=Provenance(page=table.prov.page, bbox=(grid.xs[0], by - 10, grid.xs[-1], by + 10), raw=raw),
        ))
    table.rows = rows
    return bool(rows)


def extract_metal(table, grid, words, horizontal):
    headers = [clean(value(cell).replace("\n", " ")).casefold() for cell in grid.cells(words, *grid.ys[:2])]
    if len(headers) != 6 or not (headers[0].startswith("наименование профиля") and headers[3] == "поз."
                                and headers[4].startswith("масса")):
        return False
    rules = partial_rules(grid, horizontal, 1, 6)
    rows = []
    for top, bottom in zip(grid.ys[1:], grid.ys[2:]):
        profile = clean(value(grid.cells(words, top, bottom)[0]).replace("\n", " "))
        spans = [top, *sorted(y for y in rules if top < y < bottom), bottom]
        for a, b in zip(spans, spans[1:]):
            cells = grid.cells(words, a, b)
            values = [clean(value(cell).replace("\n", " ")) for cell in cells]
            _, material, size, pos, mass, other_mass = values
            if values == ["1", "2", "3", "4", "5", "6"] or not any(values[1:]):
                continue
            # Subtotals and breakdowns by grade have no profile dimensions.
            if not size:
                if not profile or profile.casefold().startswith(("всего", "в том числе")) or material.casefold().startswith("итого"):
                    continue
                return False
            if not (profile and material and pos.isdecimal() and number(cells[4]) is not None):
                return False
            note = f"Масса по ведомости: {mass}"
            if other_mass and other_mass != mass:
                note += f"; последняя графа: {other_mass}"
            rows.append(SpecRow(pos=pos, name=f"{profile} · {size}", designation=material,
                                group=Group.materials, note=note, prov=Provenance(page=table.prov.page,
                                bbox=(grid.xs[0], a, grid.xs[-1], b), raw=" | ".join((profile, *values[1:])))))
    table.rows = rows
    return bool(rows)


def beam_quantity(parts, mass_one, mass_total, *, linear):
    # Overlaid candidates on the same baseline are not consecutive digits.
    if competing_numbers(parts):
        first, second = (num(p.text) for p in parts)
        if first == second:
            return first
        if not grouped_thousands(parts):
            return None
    if linear and len(parts) == 2 and abs(parts[0].y - parts[1].y) > BASELINE_TOL:
        # A narrow length column can wrap an engineering decimal after any digit.
        # Join it only when the published unit and total masses corroborate it.
        top, bottom = sorted(parts, key=lambda p: p.y)
        first, last = clean(top.text), clean(bottom.text)
        if re.fullmatch(r"[0-9]+[.,][0-9]{0,4}", first) and re.fullmatch(r"[0-9]{1,4}", last):
            length = join_split_number([first, last])
            if mass_one and mass_total and abs(length * mass_one - mass_total) <= Decimal("0.005"):
                return length
            return None
    return number(parts)


def extract_spec(table, grid, words, lines, unread, *, headerless=False, overlay_layers=None):
    kind = table.kind
    group = Group.none
    scope = None
    parent = None
    stair = STAIR_SPEC.fullmatch(clean(table.title_raw))
    mesh = MESH_SPEC.fullmatch(clean(table.title_raw))
    preparation = PREPARATION_SPEC.fullmatch(clean(table.title_raw))
    column = COLUMN_SPEC.match(clean(table.title_raw))
    wall = WALL_SPEC.match(clean(table.title_raw))
    beam = kind == TableKind.spec_rebar and BEAM_SPEC.match(clean(table.title_raw))
    generic_beam = kind == TableKind.spec_rebar and GENERIC_MONOLITH_SPEC.fullmatch(clean(table.title_raw))
    per_element = bool(generic_beam and any(
        ONE_ELEMENT_NOTE.fullmatch(clean(line.text)) and 0 <= line.y - grid.ys[-1] <= 35
        and abs(line.box[0] - grid.xs[0]) <= 20 for line in lines
    ))
    if per_element:
        unread.append("спецификация приведена на одно изделие; укажите количество изделий для каждой позиции")
    support = SUPPORT_SPEC.match(clean(table.title_raw))
    counts = {int(m[2]) for line in lines if (m := STAIR_COUNT.fullmatch(clean(line.text)))
              and stair and m[1].casefold() == stair[1].casefold()}
    count = next(iter(counts)) if len(counts) == 1 else None
    if len(counts) > 1:
        unread.append("указаны разные количества одинаковых лестничных элементов")
    if stair:
        scope = canon_mark(stair[1].upper())
    if mesh:
        marks = {canon_mark(m[1].upper()) for line in lines if (m := STAIR_SPEC.fullmatch(clean(line.text)))}
        if len(marks) == 1:
            scope, = marks
    if column:
        scope = canon_mark(column[1])
    foundation = kind == TableKind.spec_assembly and FOUNDATION_PARTS.fullmatch(clean(table.title_raw))
    if kind == TableKind.spec_anchor:
        if ANCHOR_LAYOUT.fullmatch(clean(table.title_raw)):
            return extract_anchor_layout(table, grid, words)
        parent = canon_mark(table.title_raw.split()[-1])
    if kind == TableKind.spec_assembly:
        if foundation:
            parents = {canon_mark(match[1]) for line in lines
                       if line.y > grid.ys[-1] and (match := FOUNDATION_STAMP.fullmatch(clean(line.text)))}
            if len(parents) != 1:
                return False
            parent = scope = parents.pop()
        else:
            mark = ASSEMBLY_MARK.search(table.title_raw)
            parent = "Кр" + mark[1] if mark else canon_mark(table.title_raw.split()[-1])
        if not MARK.fullmatch(parent):
            return False
    if kind == TableKind.spec_embedded:
        region = (grid.xs[0], grid.ys[-1], grid.xs[-1], grid.ys[-1] + 40)
        caption = next((p.text for p in lines if region[0] <= p.x <= region[2]
                        and region[1] <= p.y <= region[3] and re.search(r"\bЗд\s*\d+", p.text)), "")
        if m := re.search(r"\bЗд\s*\d+", caption):
            parent = canon_mark(m[0])
    outcomes = []
    anchor = kind == TableKind.spec_anchor
    assembly = kind == TableKind.spec_assembly and not foundation
    # Some layout schedules put the volume in the note and omit the quantity column.
    without_qty = kind == TableKind.spec_concrete and headings(grid, words) == FOUNDATION_HEADERS
    headers = headings(grid, words) if kind == TableKind.spec_concrete else ()
    volume_in_mass = (headers[:5] == (*FOUNDATION_HEADERS[:3], "кол.", FOUNDATION_HEADERS[3])
                      and headers[5:] in (("примечание",), ("приме-чание",)))
    if not without_qty and len(grid.xs) != (7 if foundation else SPEC_COLUMNS[kind] + 1):
        return False
    if kind == TableKind.spec_coupler and clean(table.title_raw).casefold() == COUPLER_SUMMARY:
        if headings(grid, words)[:4] != ("поз.", "наименование", "обозначение", "кол."):
            return False
        rows = []
        has_printed_marks = False
        for top, bottom in zip(grid.ys[1:], grid.ys[2:]):
            cells = grid.cells(words, top, bottom)
            pos, standard, name, *_ = map(value, cells)
            pos = canon_mark(pos)
            diameter = re.search(r"Ø(\d+)", canon_diameter(name))
            qty = number(cells[3])
            named = bool(MARK.fullmatch(pos))
            if not standard or not diameter or qty is None or any(cells[4:]) or not (named or DASH.fullmatch(pos)):
                return False
            has_printed_marks |= named
            rows.append(SpecRow(
                pos=pos if named else f"Ø{diameter[1]}", name=name, designation=standard,
                diameter_mm=int(diameter[1]), qty=qty, unit="шт",
                prov=Provenance(page=table.prov.page, bbox=(grid.xs[0], top, grid.xs[-1], bottom),
                                raw=" | ".join(map(value, cells))),
            ))
        if has_printed_marks:
            # A marked album summary is a reference for checking the detail schedules.
            for row in rows:
                row.group = Group.materials
        table.rows = rows
        return bool(rows)
    anchor_total = None
    if anchor:
        vals = grid.cells(words, grid.ys[1], grid.ys[-1])
        anchor_total = number(vals[5])
    row_spans = []
    repairs = {old[0]: (old, new) for old, new in grid.overlaps}
    start_row = 0 if headerless else 1
    for top, bottom in zip(grid.ys[start_row:], grid.ys[start_row + 1:]):
        if top in repairs:
            old, new = repairs[top]
            recovered = Counter()
            for panel in (old, new):
                for a, b in zip(panel, panel[1:]):
                    center = (a + b) / 2
                    cells = grid.cells(words, max(a, center - 3), min(b, center + 3))
                    recovered.update(p for cell in cells for p in cell)
                    row_spans.append((a, b, cells))
            if recovered != Counter(p for cell in grid.cells(words, top, new[-1]) for p in cell):
                return False  # Do not silently omit or duplicate ambiguous text.
        if any(old[0] <= top < new[-1] for old, new in grid.overlaps):
            continue
        cells = grid.cells(words, top, bottom)
        overlay = split_overlaid_spec(grid, words, top, bottom, cells) if kind == TableKind.spec_rebar else None
        row_spans.extend((top, bottom, row) for row in (overlay if overlay else [cells]))
    for row_index, (top, bottom, cells) in enumerate(row_spans, 1):
        if without_qty:
            cells = [*cells[:3], [], *cells[3:]]
        raw_cells = list(map(value, cells))
        if not any(raw_cells):
            continue
        emit_group = None
        if anchor:
            _, pos, name, *_ = raw_cells
            designation = ""
            qty_ix, unit_ix, total_ix = 3, 4, None
        elif assembly:
            pos, name, *_ = raw_cells
            designation = ""
            qty_ix, unit_ix, total_ix = 2, 3, None
        else:
            pos, designation, name, *_ = raw_cells
            qty_ix, unit_ix, total_ix = 3, 4, 5
        short_pos = canon_mark(pos)
        name = clean(name.replace("\n", " "))
        if assembly and not short_pos and name.casefold().startswith("масса изделия"):
            continue
        if kind == TableKind.spec_rebar and not short_pos and not designation:
            trailing = re.search(r"([A-ZА-Я]{1,5}\s*-?\s*\d+(?:[.-]\d+)*)\s*$", name, re.I)
            if re.fullmatch(r"лестница\s+.+", name, re.I) and not (stair and not any(raw_cells[3:])):
                if any(raw_cells[3:]):
                    short_mark = re.fullmatch(r"лестница\s+([A-ZА-Я]{1,4}\s*-?\s*\d+(?:[.-]\d+)*)\s*", name, re.I)
                    if short_mark:
                        short_pos = canon_mark(short_mark[1].replace(" ", ""))
                        scope = short_pos
                    else:
                        short_pos = f"Строка {row_index}"
                        scope = clean(re.sub(r"^лестница\s+", "", name, flags=re.I))
                    emit_group = Group.assembly
                else:
                    continue
            elif not any(raw_cells[3:]) and re.match(
                    r"^(?:стены?|пилон\w*|колонн\w*|балк\w*|плит\w*|перемычк\w*|монолитн\w*)\b", name, re.I):
                if trailing:
                    scope = canon_mark(trailing[1].replace(" ", ""))
                group = Group.details
                continue
        if stair and not short_pos and not designation and not any(raw_cells[3:]) and re.fullmatch(
                r"лестничный марш лм\d+(?:\.\d+)?|лестничная площадка лп\d+(?:\.\d+)?|лестница лк-?\d+",
                name, re.I):
            continue
        if stair and not short_pos and designation and name and all(raw_cells[3:]):
            short_pos = f"Строка {row_index}"  # The drawing leaves the position cell empty.
        if preparation and not short_pos and re.fullmatch(r"бетонная подготовка\s+t\s*=\s*\d+", name, re.I):
            short_pos = "—"
        if support and not short_pos and not designation and not any(raw_cells[3:]) and re.fullmatch(r"(?:КП|Л)\d+", name, re.I):
            scope = canon_mark(name)
            continue
        if support and scope and len(cells[0]) == 2:
            marks = {canon_mark(p.text) for p in cells[0]}
            if scope in marks and any(mark.startswith("Лягушка") and mark.endswith(scope) for mark in marks):
                short_pos = scope
        printed_length = re.search(r"\b[LЛ]\s*=\s*(\d+(?:[.,]\d+)?)\s*п\s*\.\s*м\s*\.?", name, re.I)
        if support:
            standards = re.findall(r"ГОСТ\s+\d+-\d{4}", designation)
            if len(standards) == 2 and standards[0] == standards[1]:
                designation = standards[0]
        if beam or generic_beam:
            if (BEAM_MARK.fullmatch(short_pos) and not designation and not any(raw_cells[3:])
                    and (not name or name.casefold() == Group.details.casefold())):
                scope = short_pos
                beam = True
                if name:
                    group = Group.details
                continue
            if not any(raw_cells[3:]) and (heading := BEAM_HEADING.fullmatch(clean(" ".join(raw_cells[:3])))):
                scope = canon_mark(heading[1])
                continue
        group_name = name.rstrip(":").strip()
        if (kind == TableKind.spec_concrete and not pos and not designation and not any(raw_cells[3:])
                and group_name.casefold() == "монолитные конструкции фундаментна"):
            group_name = Group.monolith
        contractor_stamp = column and (
            re.match(r"^генеральный подрядчик\b", clean(f"{pos} {designation}"), re.I)
            or (clean(pos).casefold() == "генеральный"
                and re.search(r"^подрядчик\b", designation, re.I | re.M))
        )
        if (column and group_name == Group.materials and not any(raw_cells[3:])
                and (not pos and not designation or contractor_stamp)):
            group = Group.materials
            continue
        if ((column or kind == TableKind.spec_rebar) and group == Group.materials and not any(raw_cells[3:5])
                and (not short_pos or contractor_stamp)):
            concrete = CONCRETE.fullmatch(name)
            volume = VOLUME_M3.fullmatch(clean(raw_cells[-1]))
            standard = re.search(r"\bГОСТ\s+\d+[-–]\d{4}\b", designation, re.I)
            if concrete and volume and standard:
                outcomes.append(SpecRow(
                    pos=scope or f"Строка {row_index}", element_mark=scope, name=name, group=group, designation=standard[0],
                    concrete_class=canon_class(concrete[1]), concrete_grade=concrete[2],
                    volume_m3=num(volume[1]), unit="м³",
                    prov=Provenance(page=table.prov.page, bbox=(grid.xs[0], top, grid.xs[-1], bottom),
                                    raw=" | ".join(raw_cells)),
                ))
                continue
        section_groups = {g for g in Group if g and (g != Group.materials or kind == TableKind.spec_rebar)}
        if group_name in {g.value for g in section_groups} or (
                "\u0332" in raw_cells[2] and not designation and not any(raw_cells[3:])):
            found = next((g for g in section_groups if g.value.casefold() == group_name.casefold()), None)
            if found is None:
                return False
            group = found
            if short_pos:
                scope = short_pos
            continue
        if (not short_pos and not designation and not any(raw_cells[3:])
                and kind == TableKind.spec_rebar and STARTER_BAR_SPEC.match(clean(table.title_raw))
                and re.match(r"выпуски\s+(?:из|для|в)\s+\S", name, re.I)):
            continue  # Description of the layout, not a row with a quantity.
        if (not short_pos and not designation and not any(raw_cells[4:])
                and group == Group.none and (
                    column and COLUMN_HEADING.fullmatch(name)
                    or wall and re.fullmatch(r"стены\s+на отм\.?\s*[+-]?\d+[.,]\d+", name, re.I))):
            continue  # Heading with number of elements, not a material row.
        if (column and bottom == grid.ys[-1] and not name and not raw_cells[qty_ix]
                and re.fullmatch(r"(?:итого|всего)\s*:?", raw_cells[unit_ix], re.I)
                and KG_TOTAL.fullmatch(clean(raw_cells[-1]))
                and re.match(r"^генеральный подрядчик\b", clean(f"{pos} {designation}"), re.I)):
            # The contractor stamp can overlap the first cells of the totals row.
            continue
        if (kind == TableKind.spec_rebar and not short_pos and not designation
                and not any(raw_cells[3:]) and name.casefold() == "поддерживающий каркас"):
            group = Group.assembly
            continue
        # Строка сборки/элемента без номера в «Поз.», но с количеством и массой
        # (например, ['', '', 'КП1', '1', '39,58', '39,58'] в спецификации каркасов).
        if (kind == TableKind.spec_rebar and not short_pos and not designation and any(raw_cells[3:])
                and re.fullmatch(r"[А-ЯA-Z]{1,3}\d*(?:-\d+)?", clean(name), re.I)):
            short_pos = canon_mark(name)
            scope = short_pos
            emit_group = Group.assembly
        if group == Group.assembly and not short_pos and not designation and re.fullmatch(
                r"каркас(?:ы)?\s+Кр\s*\d+(?:\.\d+)?", name, re.I):
            short_pos = canon_mark(name.split()[-1])
        steel_name = canon_diameter(name)
        rebar_detail = (kind == TableKind.spec_rebar and re.search(r"Ø\d+\s*", steel_name)
                        and CLASS_RE.search(steel_name))
        # A mark printed as a letter alone can designate longitudinal stock.
        # A letter after a numbered mark identifies a separate detail variant.
        valid_rebar_mark = rebar_detail and (
            REBAR_POSITION.fullmatch(short_pos)
            or beam and scope and short_pos == "Ш"
            or re.fullmatch(r"[А-ЯA-Z]", short_pos) and re.search(r"[LЛ]\s*общ", name, re.I)
        )
        if rebar_detail and beam and scope:
            # The PDF layer can repeat a prefix alongside a complete range.
            # Only drop an isolated fragment that repeats the range's own prefix.
            grouped = re.fullmatch(r"(([а-яa-z]{1,5})\d+(?:\s*,\s*\d+)+)\s+([а-яa-z]{1,5})", clean(pos), re.I)
            if grouped and canon_mark(grouped[2]).casefold() == canon_mark(grouped[3]).casefold():
                short_pos = canon_mark(grouped[1])
        marks = short_pos.split(",")
        shared_rebar_row = (rebar_detail and len(marks) > 1
                            and all(MARK.fullmatch(mark) or REBAR_POSITION.fullmatch(mark) for mark in marks))
        if shared_rebar_row:
            unread.append(f"{short_pos}: количество дано на несколько марок; сверьте распределение")
        unlabelled_rebar = (not short_pos and rebar_detail and designation
                            and all(number(cells[i]) is not None for i in (qty_ix, unit_ix, total_ix)))
        if unlabelled_rebar:
            short_pos = f"Строка {row_index}"
            unread.append(f"{short_pos}: марка отсутствует или не читается")
        if not short_pos or not name or not (MARK.fullmatch(short_pos) or re.fullmatch(COLUMN_MARK, short_pos, re.I)
                 or valid_rebar_mark or unlabelled_rebar or shared_rebar_row
                 or (stair and short_pos == f"Строка {row_index}") or (preparation and short_pos == "—")
                 or emit_group == Group.assembly):
            # Section totals are not positions.
            if re.match(r"^(?:итого|всего|сборочные единицы)\b", name.casefold()) or (
                    not short_pos and not designation and not name and not raw_cells[qty_ix]
                    and re.fullmatch(r"(?:итого|всего)\s*:?", raw_cells[unit_ix], re.I)):
                continue
            return False

        note = raw_cells[-1] if total_ix is not None or anchor else ""
        printed_volume = (VOLUME_M3.fullmatch(clean(raw_cells[unit_ix].replace("\n", " ")))
                          if volume_in_mass and not note else None)

        def numeric(cell):
            if overlay_layers and (column or kind == TableKind.spec_coupler):
                visible = vrs_cell(cell, overlay_layers)
                if competing_numbers(visible):
                    return None
                cell = visible
            return number(cell)

        qty, mass_one = numeric(cells[qty_ix]), number(cells[unit_ix])
        if printed_length and clean(raw_cells[qty_ix]) in {"", "-", "—"}:
            qty = num(printed_length[1])
        mesh_area = ((kind == TableKind.spec_rebar or foundation) and re.fullmatch(r"[СC]\d+(?:\.\d+)?", short_pos)
                     and re.search(r"\bм[²2]\b", name, re.I))
        if mesh_area and mass_one is None:
            # Do not join punctuation without digits to a printed mesh weight.
            mass_one = number([p for p in cells[unit_ix] if not re.fullmatch(r"[.,]+", clean(p.text))])
        mass_total = numeric(cells[total_ix]) if total_ix is not None and not without_qty else None
        if assembly and total_ix is None and mass_total is None and qty is not None and mass_one is not None:
            # Component schedules print unit mass per part only; multiply by the part quantity.
            mass_total = qty * mass_one
        if kind == TableKind.spec_rebar and mass_total is None:
            kg = KG_TOTAL.fullmatch(clean(note))
            if kg:
                mass_total = num(kg[1])
        if rebar_detail and generic_beam and beam and scope:
            qty_parts = vrs_cell(cells[qty_ix], overlay_layers) if overlay_layers else cells[qty_ix]
            if qty_parts:
                qty = beam_quantity(qty_parts, mass_one, mass_total,
                                    linear=bool(re.search(r"[LЛ]\s*общ", name, re.I)))
        unread_quantity = bool(cells[qty_ix] and qty is None)
        bad_quantity = (unread_quantity and kind != TableKind.spec_concrete
                        or qty is None and kind not in (TableKind.spec_concrete, TableKind.spec_embedded))
        bad_unit_mass = bool(cells[unit_ix] and mass_one is None and not printed_volume)
        bad_total_mass = (kind not in (TableKind.spec_concrete, TableKind.spec_embedded) and total_ix is not None
                          and bool(cells[total_ix]) and mass_total is None and not UNCERTAIN.search(note))
        bad_numbers = bad_quantity or bad_unit_mass or bad_total_mass
        if bad_numbers:
            # A recognizable rebar position can be reviewed even if a numeric
            # cell is damaged. Keep the row and let the following rows be read.
            if not (designation and (rebar_detail or kind == TableKind.spec_coupler
                                      and re.search(r"Ø\d+", canon_diameter(name)))):
                return False
            fields = [label for flag, label in ((bad_quantity, "количество"), (bad_unit_mass, "масса единицы"),
                                                (bad_total_mass, "итоговая масса")) if flag]
            unread.append(f"{short_pos}: не удалось прочитать ({', '.join(fields)})")

        text = canon_diameter(name)
        diameter = re.search(r"Ø(\d+)", text)
        steel = CLASS_RE.search(re.sub(r"(Ø\d+)(?=[АВAB])", r"\1 ", text)) if diameter else None
        length = re.search(r"\b[LЛ]\s*=\s*(\d[\d ]*)", text, re.I)
        linear = bool(printed_length or re.search(r"[LЛ]\s*общ", text, re.I) or LINEAR_STOCK.search(text)
                      or re.search(r"\b[LЛ]\s*=\s*м\.?\s*п\.?\s*$", name, re.I))
        variable = bool(re.search(r"перемен|<вариан", text, re.I))
        concrete = CONCRETE.search(text)
        if concrete is None and kind == TableKind.spec_concrete:
            concrete = CONCRETE_GRADE.search(text)
        dims = re.search(r"(\d{3,})\s*[хx×]\s*(\d{2,})", text, re.I) if concrete else None
        thickness = re.search(r"\bt\s*=\s*(\d+)", text, re.I) if concrete or preparation else None
        m3 = VOLUME_M3.fullmatch(clean(note.replace("\n", " "))) if without_qty else VOLUME_M3.search(note)
        if printed_volume:
            m3 = printed_volume
        crossed_volume = (without_qty and any(DASH.fullmatch(clean(p.text)) for p in cells[-1])
                          and bool(VOLUME_M3.search(" ".join(p.text for p in cells[-1]
                                                            if not DASH.fullmatch(clean(p.text))))))
        ambiguous_volume = kind == TableKind.spec_concrete and len(re.findall(r"\bм[³3]", note)) > 1
        if ambiguous_volume or crossed_volume:
            # Overlaid revisions can leave two volume labels in the text layer.
            # Preserve the raw cell without selecting a value by its text order.
            m3 = None
        if kind == TableKind.spec_concrete and not (concrete or m3 or ambiguous_volume or crossed_volume):
            return False
        missing_volume = kind == TableKind.spec_concrete and not m3
        missing_class = kind == TableKind.spec_concrete and not concrete
        unclear_volume_basis = bool(printed_volume and qty is not None and qty > 1)
        if unread_quantity and kind == TableKind.spec_concrete:
            unread.append(f"{short_pos}: количество не читается")
        if crossed_volume:
            unread.append(f"{short_pos}: в примечании объём и прочерк; сверьте действующее значение")
        elif ambiguous_volume:
            unread.append(f"{short_pos}: в примечании несколько записей объёма; сверьте значение")
        elif missing_volume:
            unread.append(f"{short_pos}: объём бетона в м³ не указан или не читается")
            mass_one = None
        if missing_class:
            unread.append(f"{short_pos}: класс бетона не указан")
        if unclear_volume_basis:
            unread.append(f"{short_pos}: сверьте, объём указан на одну конструкцию или на всю позицию")
        unit = "м³" if m3 else "м²" if mesh_area else "м" if linear else "шт"
        if kind == TableKind.spec_concrete:
            # The quantity counts structures; the volume in the note has its own field.
            unit = "шт" if qty is not None else None
        row_note = clean(note) if note and number(cells[-1]) is None and not m3 else None
        raw = " | ".join(raw_cells)
        mesh_parent = stair and any(
            (m := MESH_SPEC.fullmatch(clean(line.text))) and canon_mark(m[1].upper()).rstrip("*") == short_pos.rstrip("*")
            for line in lines
        )
        outcomes.append(SpecRow(
            pos=short_pos, name=name, designation=clean(designation) or None,
            group=emit_group or (Group.assembly if mesh_parent else group),
            assembly_count=count,
            assembly_count_required=per_element,
            diameter_mm=int(diameter[1]) if diameter else None, steel_class=canon_class(steel[0]) if steel else None,
            steel_class_raw=steel[0] if steel else None,
            length_mm=int(length[1].replace(" ", "")) if length and not printed_length else None,
            length_is_total=linear, length_variable=variable, qty=qty, unit=unit,
            mass_unit_kg=mass_one, mass_total_kg=mass_total, note=row_note, parent_pos=parent,
            element_mark=scope,
            uncertain=bool(missing_volume or missing_class or unclear_volume_basis or unread_quantity or bad_numbers or unlabelled_rebar
                           or shared_rebar_row or UNCERTAIN.search(raw))
            or bool(stair and (not pos or len(counts) > 1)) or per_element,
            concrete_class=canon_class(concrete[1]) if concrete else None, concrete_grade=concrete[2] if concrete else None,
            volume_m3=num(m3[1]) if m3 else None, volume_needs_basis=unclear_volume_basis,
            section_mm=(int(dims[1]), int(dims[2])) if dims else None,
            plate_thickness_mm=int(thickness[1]) if thickness else None,
            prov=Provenance(page=table.prov.page, bbox=(grid.xs[0], top, grid.xs[-1], bottom), raw=raw),
        ))
    if anchor and outcomes:
        note = next((p.text for p in lines if p.y >= grid.ys[-1] and UNCERTAIN.search(p.text)), None)
        outcomes.insert(0, SpecRow(
            pos=parent, name=table.title_raw.removeprefix("Спецификация на "), group=Group.assembly,
            mass_unit_kg=anchor_total, unit="шт", uncertain=bool(note), note=note, prov=table.prov,
        ))
    table.rows = outcomes
    return bool(outcomes)


def vrs_cell(parts, overlay_layers):
    if len(parts) == 2 and all(NUMBER.fullmatch(clean(p.text)) or p.text == "-"
                               or re.fullmatch(r"\d+/\d+", p.text) for p in parts):
        # PDF edits can paint an opaque patch and replacement over the old value.
        # Require paint order and a patch covering both words before discarding either.
        patches, spans = overlay_layers()
        for rect, seq in patches:
            if not all(rect.x0 - 1.5 <= p.box[0] and p.box[2] <= rect.x1 + 1.5
                       and rect.y0 <= p.y <= rect.y1 for p in parts):
                continue

            def starts_at(span, word):
                chars = span["chars"]
                codes = tuple(map(ord, word.text))
                return any(char == codes[0] and abs(x - word.box[0]) < 0.1
                           and word.box[1] <= y <= word.box[3]
                           and tuple(c[0] for c in chars[i:i + len(codes)]) == codes
                           for i, (char, _, (x, y), _) in enumerate(chars))

            replacement = spans.get(seq + 1)
            if replacement is None:
                continue
            visible = [p for p in parts if starts_at(replacement, p)]
            if len(visible) != 1:
                continue
            stale = next(p for p in parts if p != visible[0])
            if any(start < seq and bbox[0] <= stale.x <= bbox[2]
                   and bbox[1] <= stale.y <= bbox[3] and starts_at(span, stale)
                   for start, span in spans.items() for bbox in (span["bbox"],)):
                return visible
    return parts


def competing_numbers(parts):
    return (len(parts) == 2 and abs(parts[0].y - parts[1].y) <= BASELINE_TOL
            and all(NUMBER.fullmatch(clean(p.text)) for p in parts))


def grouped_thousands(parts):
    left, right = sorted(parts, key=lambda p: p.x)
    return (left.box[2] <= right.box[0] + EDGE_TOL
            and re.fullmatch(r"[1-9]\d{0,2}", clean(left.text))
            and re.fullmatch(r"\d{3}(?:[.,]\d+)?", clean(right.text)))


def extract_vrs(table, grid, words, vertical, overlay_layers, unread):
    scope = "opening" if table.kind == TableKind.vrs_opening else "main"
    header = grid.cells(words, grid.ys[0], grid.ys[1])
    classes = [p for c in header for p in c if CLASS_RE.fullmatch(p.text)]
    if not classes:
        return False
    # At the class label height the vertical rules enclose the merged class cell.
    # In the diameter band, extra rules divide that same cell into child columns.
    groups = []
    for label in classes:
        edges = [x for x, top, bottom in vertical
                 if grid.xs[0] - EDGE_TOL <= x <= grid.xs[-1] + EDGE_TOL
                 and top <= label.y and bottom >= grid.ys[1] - EDGE_TOL]
        left = max((x for x in edges if x < label.x), default=grid.xs[0])
        right = min((x for x in edges if x > label.x), default=grid.xs[-1])
        groups.append((left, right, label))

    def steel_for(token):
        owners = [label for left, right, label in groups if left < token.x < right]
        return min(owners or classes, key=lambda label: (abs(label.x - token.x), label.x)).text

    cols = {}
    volume_col = None
    plate_columns = set()
    captions = [clean(value(cell).replace("\n", " ")).casefold() for cell in header]
    # Some schedules print a separate rolled-steel part to the right of the rebar
    # total. Its dimensions and masses are not rebar diameters or rebar totals.
    plate_starts = [n for n, caption in enumerate(captions) if "прокат" in caption.split()]
    if len(plate_starts) == 1:
        start = plate_starts[0]
        volume_at_end = captions[-1] in ("объем бетона", "объём бетона")
        end = len(header) - volume_at_end
        plate_text = " ".join(captions[start:end])
        if (start > 1 and captions[start - 1].rstrip(":") == "всего"
                and "закладные" in plate_text.split() and start + 1 < end):
            plate_columns = set(range(start, end))
    if not plate_columns and len(plate_starts) == 1 and "закладные" in " ".join(captions).split():
        # The embedded-parts heading can span multiple diameter columns, with
        # embedded reinforcement preceding the rolled-steel columns.
        totals = [n for n, caption in enumerate(captions)
                  if any(part.casefold().rstrip(":") == "всего" for part in caption.split())]
        if len(totals) == 2 and 1 < totals[0] < plate_starts[0] < totals[1] == len(header) - 2 and (
                captions[-1] in ("объем бетона", "объём бетона")):
            plate_columns = set(range(totals[0] + 1, totals[1] + 1))
    for n, cell in enumerate(header[1:], 1):
        if n in plate_columns:
            continue
        if n == len(header) - 1 and clean(value(cell).replace("\n", " ")).casefold() in ("объем бетона", "объём бетона"):
            volume_col = n
            continue
        for p in cell:
            s = canon_diameter(clean(p.text))
            if m := re.fullmatch(r"Ø(\d+)", s):
                cols[n] = (int(m[1]), steel_for(p), None)
            elif s.casefold().rstrip(":") in ("итог", "итого", "всего"):
                cols[n] = (None, steel_for(p), "Всего" if s.casefold().rstrip(":") == "всего" else "Итого")
        if n not in cols and (diameter := re.fullmatch(r"Ø(\d+)", canon_diameter(value(cell).split("\n")[-1]))):
            # The diameter sign and its numeric value can be distinct PDF words.
            token = max(cell, key=lambda part: part.y)
            cols[n] = (int(diameter[1]), steel_for(token), None)
    if (len(cols) != len(header) - 1 - len(plate_columns) - (volume_col is not None)
            or not any(d for d, _, _ in cols.values())):
        return False

    rows, volumes = [], []
    for top, bottom in zip(grid.ys[1:], grid.ys[2:]):
        cells = grid.cells(words, top, bottom)
        element = canon_mark(value(cells[0]))
        if not element and not any(cells):
            continue
        if not element:
            return False
        if (volume_col is not None and (raw_volume := clean(value(cells[volume_col]).replace("\n", " ")))
                and not DASH.fullmatch(raw_volume)):
            volume_match = VOLUME_M3.fullmatch(raw_volume)
            volume = num(volume_match[1]) if volume_match else number(cells[volume_col])
            if volume is None:
                unread.append(f"{element}: объём бетона не прочитан")
            else:
                volumes.append(SpecRow(
                    pos=element, name="Объём бетона по ведомости стали", group=Group.materials,
                    volume_m3=volume, unit="м³",
                    prov=Provenance(page=table.prov.page, bbox=(grid.xs[volume_col], top, grid.xs[-1], bottom),
                                    raw=value(cells[volume_col])),
                ))
        visible = {n: vrs_cell(cells[n], overlay_layers) for n in cols}
        def competing_dash_zero(parts):
            return len(parts) == 2 and {clean(p.text) for p in parts} == {"-", "0"}

        numbers = {n: None if competing_numbers(parts) and not grouped_thousands(parts) else number(parts)
                   for n, parts in visible.items()}
        for n, (_, _, label) in cols.items():
            if numbers[n] is not None or not visible[n] or value(visible[n]) == "-":
                continue
            if competing_dash_zero(visible[n]):
                continue  # Neither representation declares a nonzero mass.
            # A printed malformed subtotal does not invalidate the other cells.
            raw = value(visible[n])
            if not plate_columns and not competing_numbers(visible[n]) and (
                    not label or not re.fullmatch(r"\d+/\d+", raw)):
                return False
            if label and re.fullmatch(r"\d+/\d+", raw):
                unread.append(f"{element}, «{label}»: «{raw}» не является числом")
            else:
                field = label or f"Ø{cols[n][0]}"
                unread.append(f"{element}, «{field}»: «{raw}» неоднозначно; сверьте значение")
        declared = next((numbers[n] for n, (_, _, label) in cols.items() if label == "Всего"), None)
        for n, (diameter, steel, label) in cols.items():
            if numbers[n] is not None:
                rows.append(VrsRow(
                    element_mark=element, steel_class=canon_class(steel), steel_class_raw=steel,
                    diameter_mm=diameter, mass_kg=numbers[n],
                    scope=scope, is_subtotal=label is not None, declared_total=declared, subtotal_label=label,
                    prov=Provenance(page=table.prov.page, bbox=(grid.xs[n], top, grid.xs[n+1], bottom),
                                    raw=value(cells[n])),
                ))
    table.vrs = rows
    table.rows = volumes
    if rows and plate_columns:
        unread.append("прочитаны арматура и объёмы бетона; раздел закладных и проката требует проверки по чертежу")
    return bool(rows)


def extract_details(table, grid, words, variants):
    rows = []
    for top, bottom in zip(grid.ys[1:], grid.ys[2:]):
        cells = grid.cells(words, top, bottom)
        if len(cells) != 2:
            return False
        marks, raw = map(value, cells)
        params = {}
        for key, val in DETAIL_PARAM.findall(raw):
            key = key.translate(PARAM_KEY)
            key = "dоп" if key.casefold().replace(" ", "") in ("dоп", "don") else key
            params[key] = val
        for mark in re.split(r"[,;/]", marks):
            pos = canon_mark(mark)
            if not pos or not (MARK.fullmatch(pos) or REBAR_POSITION.fullmatch(pos)):
                continue
            rows.append(DetailSketch(pos=pos, variant_idx=variants[pos], params=params,
                                     variable=any(v.startswith("<") for v in params.values()),
                                     sketch_bbox=(grid.xs[1], top, grid.xs[2], bottom),
                                     prov=Provenance(page=table.prov.page, raw=raw,
                                                     bbox=(grid.xs[0], top, grid.xs[-1], bottom))))
            variants[pos] += 1
    table.details = rows
    return bool(rows)


ASSEMBLY_MARK = re.compile(r"\b[КK]\s*[рp]\s*(\d+(?:\.\d+)?)\b", re.I)


FRAME_ROW = re.compile(r"каркас\s+[кk]\s*[рp]\s*(\d+(?:\.\d+)?)", re.I)
FRAME_HEADERS = ("поз.", "наименование", "кол.", "масса ед., кг")


def untitled_frame_grids(words, headers, horizontal, vertical, tables):
    """Find ruled frame schedules by their cells when the drawing has no caption."""
    for header in headers:
        boxes = [t.prov.bbox for t in tables if t.prov.bbox]
        if any(x0 <= header.x <= x1 and y0 <= header.y <= y1 for x0, y0, x1, y1 in boxes):
            continue
        candidates = []
        for y, left, right in horizontal:
            if not (left < header.x < right and 0 < header.y - y < 42):
                continue
            anchor = Text((header.x, y - 1, header.x, y - 1), "")
            grid = find_grid(anchor, horizontal, vertical, TableKind.spec_assembly, words)
            if not grid or grid.ys[0] != y or not y < header.y < grid.ys[1]:
                continue
            if any(max(x0, grid.xs[0]) < min(x1, grid.xs[-1])
                   and max(y0, grid.ys[0]) < min(y1, grid.ys[-1]) for x0, y0, x1, y1 in boxes):
                continue
            headings = tuple(clean(value(cell).replace("\n", " ")).casefold()
                             for cell in grid.cells(words, *grid.ys[:2]))
            if headings != FRAME_HEADERS:
                continue
            first = next((cells for a, b in zip(grid.ys[1:], grid.ys[2:])
                          if any(cells := grid.cells(words, a, b))), None)
            if first and not first[0] and FRAME_ROW.fullmatch(clean(value(first[1]).replace("\n", " "))):
                candidates.append(grid)
        if len(candidates) == 1:
            yield candidates[0]


def extract_untitled_frames(table, grid, words):
    rows = []
    parents = set()
    parts = set()
    parent = None
    for top, bottom in zip(grid.ys[1:], grid.ys[2:]):
        cells = grid.cells(words, top, bottom)
        if not any(cells):
            continue
        raw = list(map(value, cells))
        pos, name = canon_mark(raw[0]), clean(raw[1].replace("\n", " "))
        qty, mass = number(cells[2]), number(cells[3])
        if qty is None or qty <= 0 or qty != qty.to_integral_value() or mass is None or mass <= 0:
            return False
        prov = Provenance(page=table.prov.page, bbox=(grid.xs[0], top, grid.xs[-1], bottom),
                          raw=" | ".join(raw))
        frame = FRAME_ROW.fullmatch(name) if not pos else None
        if frame:
            new_parent = "Кр" + frame[1]
            if new_parent in parents or (parent and not parts):
                return False
            parent = new_parent
            parents.add(parent)
            parts.clear()
            rows.append(SpecRow(pos=parent, name=name, group=Group.assembly, qty=qty, unit="шт",
                                mass_unit_kg=mass, prov=prov))
        else:
            detail = re.fullmatch(r"Ø\s*(\d+)\s+(.+?)\s+[LЛ]\s*=\s*(\d+)", canon_diameter(name), re.I)
            if (not parent or not MARK.fullmatch(pos) or pos in parts or not detail
                    or not CLASS_RE.fullmatch(detail[2]) or int(detail[1]) <= 0 or int(detail[3]) <= 0):
                return False
            parts.add(pos)
            rows.append(SpecRow(pos=pos, parent_pos=parent, name=name, group=Group.details, qty=qty, unit="шт",
                                diameter_mm=int(detail[1]), steel_class=canon_class(detail[2]),
                                steel_class_raw=detail[2], length_mm=int(detail[3]), mass_unit_kg=mass, prov=prov))
    if not parts:
        return False
    table.rows = rows
    return True


def table_anchors(lines):
    consumed = set()
    for index, line in enumerate(lines):
        if index in consumed:
            continue
        if line.box[2] - line.box[0] < line.box[3] - line.box[1]:
            continue  # Rotated entries in a sheet index are not material-table captions.
        prefix = clean(line.text).casefold()
        fixed_titles = tuple(title for title, kind in TABLE_PREFIXES
                             if kind != TableKind.spec_assembly and title.startswith(prefix + " "))
        column = prefix in ("спецификация на", "спецификация на колонну")
        rebar = prefix.startswith("спецификация к схеме ") and elevation(prefix) is None
        assembly = prefix in ("спецификация на", "спецификация на каркас")
        if fixed_titles or rebar or assembly or column:
            for other_index in range(index + 1, len(lines)):
                other = lines[other_index]
                if other.y - line.y > 24:
                    break
                if other.y - line.y <= BASELINE_TOL:
                    continue
                if not (abs(other.x - line.x) <= 12 or abs(other.box[0] - line.box[0]) <= 6):
                    continue
                raw = f"{line.text} {other.text}"
                continuation = clean(other.text).casefold()
                joined = f"{prefix} {continuation}"
                if (any(joined == title or joined.startswith(title + " ") for title in fixed_titles)
                        or (column and COLUMN_SPEC.fullmatch(joined))
                        or (assembly and title_kind(raw) == TableKind.spec_assembly
                            and re.fullmatch(r"(?:каркас )?[кk]\s*[рp]\s*\d+(?:\.\d+)?", continuation))
                        or (rebar and re.fullmatch(
                            r"(?:(?:нижнего |верхнего )?(?:фонового )?армирования (?:плиты )?|плиты )?"
                            r"на отм\.?\s*[+-]?\d+[.,]\d+|[+-]\d+[.,]\d+", continuation)
                            and (not continuation.startswith(("+", "-")) or re.search(r"\bотм\.?$", prefix))
                            and title_kind(raw) == TableKind.spec_rebar)):
                    consumed.add(other_index)
                    line = Text(bounds([line, other]), raw)
                    break
        if re.fullmatch(r"ведомость расхода стали\s+привед[её]на\b.*", prefix):
            continue  # Scope note below a schedule, not a second caption.
        if kind := title_kind(line.text):
            yield line, kind


APPENDIX_HEADERS = {
    TableKind.spec_network: (
        "позиция", "наименование и техническая характеристика",
        "тип, марка, обозначение документа, опросного листа", "код оборудования, изделия, материала",
        "завод-изготовитель", "единица измерения", "количество", "масса единицы, кг примечание",
    ),
    TableKind.work_quantities: (
        "№ п/п", "наименование работ", "ед. изм.", "кол-во", "ссылка на чертежи, спецификации",
        "формула расчета, расчет объемов работ и расхода материалов",
    ),
}


def appendix_table(stamp, words, lines, horizontal, vertical, index):
    appendix = (stamp.sheet_label or "").split(" · ")[0]
    kind = {"СО": TableKind.spec_network, "ВОР": TableKind.work_quantities}.get(appendix)
    if not kind:
        return None, []
    table = Table(kind=kind, title_raw=stamp.title, prov=Provenance(page=index, raw=stamp.prov.raw))
    headers = APPENDIX_HEADERS[kind]
    anchor = next((p for p in lines if clean(p.text).casefold() == headers[1]), None)
    if anchor is None:
        return table, ["заголовок таблицы не найден"]
    # Anchor on the ruled column header. The inner border on some continuation
    # panels shifts slightly, but the printed rows remain in the same columns.
    def flat(parts):
        return clean(value(parts).replace("\n", " "))

    candidates = [(y, l, r) for y, l, r in horizontal
                  if 0 < anchor.y - y < 32 and l < anchor.x < r and r - l > 200]
    for top, left, right in sorted(candidates, reverse=True):
        rules = sorted({y for y, l, r in horizontal if y > top + 2
                        and abs(l - left) <= 1.1 and abs(r - right) <= 1.1})
        ys = [top]
        for y in rules:
            if y - ys[-1] > EDGE_TOL:
                ys.append(y)
        if len(ys) < 4:
            continue
        xs = [left]
        for x in sorted(x for x, a, b in vertical if left + EDGE_TOL < x < right - EDGE_TOL
                        and a <= top + EDGE_TOL and b >= ys[2] - EDGE_TOL):
            if x - xs[-1] > EDGE_TOL:
                xs.append(x)
        grid = Grid([*xs, right], ys)
        if len(grid.xs) != len(headers) + 1:
            continue
        captured = [flat(c).casefold() for c in grid.cells(words, top, ys[1])]
        # "Масса единицы, кг" and "Примечание" can share one open cell.
        expected_numbers = [str(i + 1) for i in range(len(headers))]
        if kind == TableKind.spec_network:
            captured[-1] = headers[-1] if all(s in captured[-1] for s in ("масса", "единицы", "кг", "примечание")) else captured[-1]
            expected_numbers[-1] = "8 9"
        numbers = [flat(c) for c in grid.cells(words, ys[1], ys[2])]
        if tuple(captured) != headers or numbers != expected_numbers:
            continue
        break
    else:
        return table, ["не подтверждена сетка или колонки таблицы"]

    table.prov.bbox = grid.box
    heading = None
    unread = []
    for a, b in zip(grid.ys[2:], grid.ys[3:]):
        cells = grid.cells(words, a, b)
        raw = list(map(flat, cells))
        if not any(raw):
            continue
        if kind == TableKind.spec_network:
            pos, name, designation, code, maker, unit, _, note = raw
            qty = number(cells[6])
            designation = "; ".join(filter(None, (designation, code, maker)))
            is_heading = not pos and name and not any(raw[2:])
        else:
            pos, name, unit, _, designation, note = raw
            qty = number(cells[3])
            # In a merged group heading the text can span numeric columns.
            is_heading = not pos and not any(NUMBER.fullmatch(part) for part in raw[2:4]) and not note and bool(name or raw[3])
        if is_heading:
            heading = " ".join(filter(None, raw[1:5])).rstrip(":")

            continue
        if not re.fullmatch(r"\d+(?:\.\d+)?\.?", pos) or not name or not unit or qty is None:
            unread.append(f"не прочитана строка {pos or len(table.rows) + 1}")
            continue
        table.rows.append(SpecRow(
            pos=pos.rstrip("."), name=name, designation=designation or None, qty=qty, unit=unit,
            element_mark=heading, note=note or None,
            uncertain=bool(UNCERTAIN.search(" ".join(raw))) or (
                unit.casefold().rstrip(".") == "шт" and qty != qty.to_integral_value()),
            prov=Provenance(page=index, bbox=(grid.xs[0], a, grid.xs[-1], b), raw=" | ".join(raw)),
        ))
    return table, unread or ([] if table.rows else ["позиции не найдены"])


def work_schedule_text(page):
    blocks = [b for b in page.get_text("dict", flags=pymupdf.TEXTFLAGS_TEXT)["blocks"] if "lines" in b]
    stamp_spans = [s for block in blocks for line in block["lines"] for s in line["spans"]
                   if clean(s["text"]).casefold().startswith("генеральный подрядчик ")]
    colors = {(s["font"], s["color"]) for s in stamp_spans if s["color"]}
    excluded = [
        (block["number"], index) for block in blocks for index, line in enumerate(block["lines"])
        if (line["spans"] and any(abs(line["bbox"][1] - s["bbox"][1]) < 80 for s in stamp_spans)
            and all((span["font"], span["color"]) in colors or not clean(span["text"])
                    for span in line["spans"]))
    ]
    return page_words(page, ignore_lines=excluded)[:2]


def beam_continuation_grids(lines, words, horizontal, vertical, tables):
    """Recognize a headerless panel beside a beam specification."""
    for table in tables:
        if table.kind != TableKind.spec_rebar or not BEAM_SPEC.match(clean(table.title_raw)) or not table.rows:
            continue
        left, top, right, _ = table.prov.bbox
        width = right - left
        for label in lines:
            if not (right < label.x < right + width / 8 and abs(label.y - top) < 15
                    and BEAM_MARK.fullmatch(canon_mark(label.text))):
                continue
            grid = find_grid(label, horizontal, vertical, TableKind.spec_rebar, words)
            if not grid or len(grid.xs) != SPEC_COLUMNS[TableKind.spec_rebar] + 1 or not (
                    right < grid.xs[0] < label.x < grid.xs[1]
                    and grid.xs[0] - right < width / 10
                    and abs(grid.xs[-1] - grid.xs[0] - width) < EDGE_TOL):
                continue
            starts = [y for y, a, b in horizontal if 0 < label.y - y < 15
                      and abs(a - grid.xs[0]) < EDGE_TOL and abs(b - grid.xs[-1]) < EDGE_TOL]
            if len(starts) == 1:
                panel = Grid(grid.xs, [starts[0], *grid.ys])
                yield table, panel


def side_by_side_rebar_panel(grid, title, horizontal, vertical, words):
    """Separate adjoining specifications whose two header rules were merged."""
    header = ("поз.", "обозначение", "наименование", "кол.", "масса ед.,кг", "примечание")
    if len(grid.xs) != 13 or headings(grid, words) != header * 2:
        return None
    mid = grid.xs[6]
    xs = grid.xs[:7] if title.x < mid else grid.xs[6:]
    left, right = xs[0], xs[-1]
    top, header_end = grid.ys[:2]
    # The panels have independent row heights. Do not reuse the merged rules.
    rules = sorted({y for y, a, b in horizontal if header_end + EDGE_TOL < y <= grid.ys[-1] + EDGE_TOL
                    and abs(a - left) <= EDGE_TOL and abs(b - right) <= EDGE_TOL})
    if len(rules) < 2:
        return None
    # The last row can close on the drawing frame instead of a table-width rule.
    end = grid.ys[-1]
    if (abs((end - rules[-1]) - (rules[-1] - rules[-2])) <= EDGE_TOL
            and any(abs(y - end) <= EDGE_TOL and a <= left and b >= right for y, a, b in horizontal)
            and all(any(abs(x - col) <= EDGE_TOL and start <= rules[-1] + EDGE_TOL
                        and stop >= end - EDGE_TOL for x, start, stop in vertical) for col in xs)):
        rules.append(end)
    return Grid(xs, [top, header_end, *rules])


def read_tables(page, words, lines, index, stamp=None):
    if stamp and stamp.prov.raw and APPENDIX_CODE.fullmatch(clean(stamp.prov.raw).translate(DASHES)):
        horizontal, vertical = vector_edges(page)
        if stamp.sheet_label and stamp.sheet_label.startswith("ВОР · "):
            words, lines = work_schedule_text(page)
        table, unread = appendix_table(stamp, words, lines, horizontal, vertical, index)
        return ([table], [(table, "; ".join(unread))] if unread else []) if table else ([], [])
    anchors = list(table_anchors(lines))
    vrs_headers = [p for p in lines if clean(p.text).casefold() == "изделия арматурные"
                   and p.box[2] - p.box[0] > p.box[3] - p.box[1]]
    frame_headers = [p for p in lines if clean(p.text).casefold() == "наименование"]
    if not anchors and not vrs_headers and not frame_headers:
        return [], []
    horizontal, vertical = vector_edges(page)

    index_boxes = []
    for caption in lines:
        if clean(caption.text).casefold() not in (
            "ведомость спецификаций", "ведомость рабочих чертежей основного комплекта",
        ):
            continue
        grid = find_grid(caption, horizontal, vertical, None, words)
        if grid and tuple(clean(value(cell).replace("\n", " ")).casefold() for cell in grid.cells(words, *grid.ys[:2])) == (
            "лист", "наименование", "примечание",
        ):
            index_boxes.append(grid.box)

    @cache
    def overlay_layers():
        patches = [(d["rect"], d["seqno"]) for d in page.get_drawings()
                   if d["type"] == "f" and d["fill_opacity"] == 1 and len(d["items"]) == 1
                   and d["items"][0][0] == "re"]
        spans = {s["seqno"]: s for s in page.get_texttrace()} if patches else {}
        if page.rotation:
            rotation = page.rotation_matrix
            patches = [(rect * rotation, seq) for rect, seq in patches]
            spans = {
                seq: {**span, "bbox": tuple(pymupdf.Rect(span["bbox"]) * rotation),
                      "chars": [(code, glyph, tuple(pymupdf.Point(origin) * rotation),
                                 tuple(pymupdf.Rect(box) * rotation))
                                for code, glyph, origin, box in span["chars"]]}
                for seq, span in spans.items()
            }
        return patches, spans

    tables, failed = [], []
    split_panels = set()
    variants = Counter()
    for title, kind in anchors:
        if any(x0 <= title.x <= x1 and y0 <= title.y <= y1 for x0, y0, x1, y1 in index_boxes):
            continue  # A listed title refers to a table on another sheet.
        if stamp and stamp.prov.bbox and clean(stamp.title).casefold().startswith(clean(title.text).casefold()):
            x0, y0, x1, y1 = stamp.prov.bbox
            if x0 <= title.x <= x1 and y0 <= title.y <= y1:
                continue
        if kind == TableKind.vrs and clean(title.text).casefold() == "ведомость расхода" and any(
            FOUNDATION_STAMP.fullmatch(clean(line.text)) and 0 < title.y - line.y < 18
            and abs(title.x - line.x) < 16 for line in lines
        ):
            continue  # Second line of the sheet title in the stamp.
        grid = (detail_grid(title, horizontal, vertical, words) if kind == TableKind.details
                else find_grid(title, horizontal, vertical, kind, words))
        if grid:
            grid = trim_frame(grid, kind, words)
            if kind == TableKind.spec_rebar and (panel := side_by_side_rebar_panel(grid, title, horizontal, vertical, words)):
                grid = panel
                if grid.box in split_panels:
                    continue
                split_panels.add(grid.box)
            if kind == TableKind.spec_assembly and is_linear_frame_schedule(title.text, grid, words):
                kind = TableKind.spec_rebar
        raw = title.text
        table = Table(kind=kind, title_raw=raw, title_elevation=elevation(raw),
                      prov=Provenance(page=index, bbox=grid.box if grid else title.box, raw=raw))
        tables.append(table)
        if not grid:
            failed.append((table, None))
            continue
        unread = []
        inside = [p for p in words if grid.box[0] - 3 <= p.x <= grid.box[2] + 3 and grid.box[1] <= p.y < grid.box[3]]
        if kind == TableKind.details:
            success = extract_details(table, grid, inside, variants)
        elif kind in (TableKind.vrs, TableKind.vrs_opening):
            success = extract_vrs(table, grid, inside, vertical, overlay_layers, unread)
        elif kind == TableKind.spec_aux:
            success = extract_aux(table, grid, inside) or extract_material_summary(table, grid, inside)
            if success and any("Наименоваание" in p.text for p in inside):
                table.prov.raw += " | Наименоваание"
        elif kind == TableKind.spec_metal:
            success = extract_metal(table, grid, inside, horizontal) or extract_metal_matrix(table, grid, inside)
        elif kind == TableKind.spec_rebar and SUPPORT_SPEC.match(clean(raw)) and len(grid.xs) == 7 and (
            clean(value(grid.cells(inside, *grid.ys[:2])[1]).replace("\n", " ")).casefold() == "поз. дет."
        ):
            success = extract_support_parts(table, grid, inside, lines, horizontal, unread)
        else:
            success = extract_spec(table, grid, inside, lines, unread, overlay_layers=overlay_layers)
            if kind == TableKind.spec_embedded and any("Наименоваание" in p.text for p in inside):
                table.prov.raw += " | Наименоваание"
        if not success:
            failed.append((table, None))
        elif unread:
            failed.append((table, "; ".join(unread)))
    for source, grid in list(beam_continuation_grids(lines, words, horizontal, vertical, tables)):
        left, top, right, bottom = grid.box
        if any(max(left, box[0]) < min(right, box[2]) and max(top, box[1]) < min(bottom, box[3])
               for other in tables if (box := other.prov.bbox)):
            continue
        table = Table(kind=source.kind, title_raw=f"{source.title_raw} (продолжение)",
                      prov=Provenance(page=index, bbox=grid.box, raw=source.title_raw))
        unread = []
        inside = [p for p in words if left <= p.x < right and top <= p.y < bottom]
        tables.append(table)
        if not extract_spec(table, grid, inside, lines, unread, headerless=True):
            failed.append((table, None))
        elif unread:
            failed.append((table, "; ".join(unread)))
    for grid in untitled_frame_grids(words, frame_headers, horizontal, vertical, tables):
        title = "Спецификация каркасов (без заголовка)"
        table = Table(kind=TableKind.spec_assembly, title_raw=title,
                      prov=Provenance(page=index, bbox=grid.box, raw=" | ".join(FRAME_HEADERS)))
        tables.append(table)
        if not extract_untitled_frames(table, grid, words):
            failed.append((table, None))
    for header in vrs_headers:
        if any((box := table.prov.bbox) and box[0] <= header.x <= box[2]
               and box[1] <= header.y <= box[3] for table in tables):
            continue
        starts = [y for y, left, right in horizontal if left < header.x < right
                  and right - left > 75 and 0 < header.y - y < 24]
        if not starts:
            continue
        y = max(starts) - 1
        title = Text((header.x - 1, y, header.x + 1, y), "Ведомость расхода стали (без заголовка)")
        grid = find_grid(title, horizontal, vertical, TableKind.vrs, words)
        if not grid or not grid.ys[0] < header.y < grid.ys[1]:
            continue
        cells = grid.cells(words, *grid.ys[:2])
        mark_header = clean(value(cells[0]).replace("\n", " "))
        mixed_header = (not mark_header and any(
            clean(line.text).casefold() == "изделия закладные" and header.x < line.x < grid.xs[-1]
            and abs(line.y - header.y) <= BASELINE_TOL for line in lines
        ) and clean(value(cells[-1]).replace("\n", " ")).casefold() in ("объем бетона", "объём бетона"))
        if not mixed_header and not re.match(r"марка\s+(?:элемента|конструкции)\b", mark_header, re.I):
            continue
        table = Table(kind=TableKind.vrs, title_raw=title.text,
                      prov=Provenance(page=index, bbox=grid.box, raw=header.text))
        unread = []
        if extract_vrs(table, grid, words, vertical, overlay_layers, unread):
            tables.append(table)
            if unread:
                failed.append((table, "; ".join(unread)))
    # The specification caption can omit the mark. Require agreement between
    # a drawing caption and the only element in the sheet's main steel schedule.
    candidates = [t for t in tables if t.kind == TableKind.spec_rebar and t.rows]
    if len(candidates) == 1 and GENERIC_COLUMN_SPEC.fullmatch(clean(candidates[0].title_raw)):
        named = {canon_mark(m[1]).casefold(): canon_mark(m[1]) for line in lines
                 if (m := COLUMN_CAPTION.fullmatch(clean(line.text)))}
        scheduled = {canon_mark(r.element_mark).casefold() for t in tables if t.kind == TableKind.vrs
                     for r in t.vrs if not r.is_subtotal}
        if len(named) == 1 and named.keys() == scheduled:
            mark = next(iter(named.values()))
            for row in candidates[0].rows:
                if not row.element_mark:
                    row.element_mark = mark
    for panel in mark_preceding_beam_panels(candidates):
        failed.append((panel, "соседняя часть спецификации приведена на одно изделие; "
                              "сверьте и укажите количество изделий для каждой позиции"))
    mesh_parents = defaultdict(list)
    for table in tables:
        if STAIR_SPEC.fullmatch(clean(table.title_raw)):
            for row in table.rows:
                if row.group == Group.assembly:
                    mesh_parents[row.element_mark, row.pos.rstrip("*")].append(row.pos)
    for table in tables:
        if MESH_SPEC.fullmatch(clean(table.title_raw)):
            for row in table.rows:
                matches = mesh_parents[row.element_mark, (row.parent_pos or "").rstrip("*")]
                if len(matches) == 1:
                    row.parent_pos = matches[0]
    return tables, failed


def mark_preceding_beam_panels(tables):
    def beam_numbers(rows):
        marks = list(dict.fromkeys(r.element_mark or "" for r in rows))
        parsed = [re.fullmatch(r"(Бм\d+)\.(\d+)", mark, re.I) for mark in marks]
        if parsed and all(parsed) and len({m[1].casefold() for m in parsed}) == 1:
            sequence = [int(m[2]) for m in parsed]
            if all(b == a + 1 for a, b in zip(sequence, sequence[1:])):
                return parsed[0][1].casefold(), sequence[0], sequence[-1]
        return None

    panels = [(t, sequence) for t in tables if t.prov.bbox and t.rows
              and GENERIC_MONOLITH_SPEC.fullmatch(clean(t.title_raw))
              and (sequence := beam_numbers(t.rows))]
    for left, (family, _, last) in panels:
        if any(r.assembly_count_required for r in left.rows):
            continue
        x0, y0, x1, _ = left.prov.bbox
        for right, (next_family, first, _) in panels:
            rx0, ry0, rx1, _ = right.prov.bbox
            if (family == next_family and last + 1 == first
                    and clean(left.title_raw).casefold() == clean(right.title_raw).casefold()
                    and 0 <= rx0 - x1 <= 20 and abs(y0 - ry0) <= EDGE_TOL
                    and abs((x1 - x0) - (rx1 - rx0)) <= EDGE_TOL
                    and all(r.assembly_count_required for r in right.rows)):
                for row in left.rows:
                    row.assembly_count_required = row.uncertain = True
                yield left
                break


PLACEMENT = re.compile(r"([А-ЯA-Z]?\s*\d+(?:[.]\d+)?\*?)\s*,\s*L\s*=\s*(\d+)(?:\s*\.\.\.\s*(\d+))?", re.I)
SPACING = re.compile(r"шаг\s+(\d+)\b", re.I)


def placements_from(lines, tables, index):
    positions = {r.pos for t in tables for r in t.rows}
    spacings = [p for p in lines if SPACING.search(p.text)]
    output = []
    for line in lines:
        m = PLACEMENT.search(line.text)
        if not m or any(t.prov.bbox and t.prov.bbox[0] <= line.x <= t.prov.bbox[2]
                        and t.prov.bbox[1] <= line.y <= t.prov.bbox[3] for t in tables):
            continue
        mark = canon_mark(m[1])
        if mark.isdigit():
            matches = positions & {prefix + mark for prefix in ("П", "Д", "Г", "Х", "Ш")}
            if mark not in positions and len(matches) == 1:
                mark = matches.pop()
        peers = sorted((p for p in spacings if abs(line.y - p.y) < 24 and abs(line.x - p.x) < 44),
                       key=lambda p: abs(line.y - p.y) + abs(line.x - p.x))
        if peers:
            output.append(Placement(pos=mark, length_min_mm=int(m[2]), length_max_mm=int(m[3] or m[2]),
                                    spacing_mm=int(SPACING.search(peers[0].text)[1]),
                                    prov=Provenance(page=index, bbox=bounds([line, peers[0]]),
                                                    raw=line.text + "\n" + peers[0].text)))
    return output
