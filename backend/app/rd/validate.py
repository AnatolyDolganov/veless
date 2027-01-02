"""Validate source values without replacing them."""
from collections import Counter, defaultdict
from decimal import Decimal
from itertools import combinations
import re

from .extract import COUPLER_SUMMARY, MM_PT, SHEET_REF
from .normalize import CLASS_RE, UNCERTAIN, canon_class, clean
from .schemas import Group, Issue, Severity, TableKind

TOL = Decimal("0.02")
# Printed unit mass is rounded (usually to 0.01 kg); allow relative rounding noise on totals.
MASS_ROUNDING_REL = Decimal("0.005")
SPECIFIC_MASS = dict(zip(
    (6, 8, 10, 12, 14, 16, 18, 20, 22, 25, 28, 32, 36, 40),
    map(Decimal, "0.222 0.395 0.617 0.888 1.21 1.578 2.0 2.466 2.98 3.853 4.834 6.313 7.99 9.865".split()),
))


def issue(code, message, sheet=None, row=None, bbox=None, **payload):
    return Issue(code=code, severity=Severity.error if code.startswith("E") else Severity.warning,
                 message=message, sheet_no=sheet.sheet_no if sheet else None,
                 pos=row.pos if row else None,
                 payload={**payload, "bbox": bbox or (row.prov.bbox if row else None)})


def mixed_script(token):
    return bool(re.search(r"[A-Za-z]", token) and re.search(r"[А-Яа-я]", token))


def ambiguous_steel_class(raw, normalized):
    return mixed_script(raw) and not (
        CLASS_RE.fullmatch(raw) and normalized == canon_class(raw)
    )


def row_issues(row, sheet=None):
    results = []
    if None not in (row.qty, row.mass_unit_kg, row.mass_total_kg):
        expected = row.qty * row.mass_unit_kg
        if abs(expected - row.mass_total_kg) > max(TOL, abs(expected) * MASS_ROUNDING_REL):
            results.append(issue("E102", "Количество × масса единицы не равно указанной итоговой массе.", sheet, row,
                                 calculated=str(expected), declared=str(row.mass_total_kg)))
    reference = SPECIFIC_MASS.get(row.diameter_mm)
    if reference and row.steel_class and row.mass_unit_kg is not None:
        unit = row.mass_unit_kg if row.length_is_total else (
            row.mass_unit_kg * 1000 / row.length_mm if row.length_mm else None)
        if row.diameter_mm == 10 and row.mass_unit_kg == Decimal("0.623"):
            # This template prints 0.623 directly as the declared specific mass.
            unit = row.mass_unit_kg
        if unit is not None:
            delta = abs(unit - reference) / reference
            if delta > Decimal("0.02") or row.diameter_mm == 10 and row.mass_unit_kg == Decimal("0.623"):
                warning = issue("W103", "Удельная масса отличается от ГОСТ 34028-2016.", sheet, row,
                                specified_kg_m=str(unit), reference_kg_m=str(reference))
                if delta <= Decimal("0.02"):
                    warning.severity = Severity.info
                results.append(warning)
    if row.uncertain or row.length_variable or UNCERTAIN.search(" ".join((row.name, row.note or ""))):
        results.append(issue("W108", "Проект требует уточнения позиции.", sheet, row))
    if ((row.volume_m3 is not None and not Decimal("0.1") <= row.volume_m3 <= 100)
            or (row.length_mm and row.length_mm > 12000)):
        results.append(issue("W109", "Объём или длина выходят за типовой диапазон.", sheet, row))
    raw = row.steel_class_raw or ""
    if ambiguous_steel_class(raw, row.steel_class):
        results.append(issue("W112", "Класс арматуры содержит кириллицу и латиницу.", sheet, row, token=raw))
    return results


def frame_mass_issue(sheet, parent, parts):
    if parent and parent.mass_unit_kg is not None and all(None not in (p.qty, p.mass_unit_kg) for p in parts):
        calculated = sum(p.qty * p.mass_unit_kg for p in parts)
        if abs(calculated - parent.mass_unit_kg) > TOL:
            return issue("E106", "Масса каркаса не равна сумме массы деталей.", sheet, parent,
                         calculated=str(calculated), declared=str(parent.mass_unit_kg))
    return None


def sheet_issues(sheet):
    for table in sheet.tables:
        a, b = table.title_elevation, sheet.stamp.elevation
        if a is not None and b is not None and a != b:
            yield issue("W101", f"Отметка заголовка {a} отличается от отметки штампа {b}.",
                        sheet, bbox=table.prov.bbox)
        if re.search(r"копия\s+\d|наименоваание", table.prov.raw or "", re.I):
            yield issue("W113", "Заголовок содержит имя вида или опечатку.", sheet, bbox=table.prov.bbox)
        for row in table.rows:
            yield from row_issues(row, sheet)
        mixed_classes = {r.steel_class_raw for r in table.vrs
                         if r.steel_class_raw and ambiguous_steel_class(r.steel_class_raw, r.steel_class)}
        for token in sorted(mixed_classes):
            yield issue("W112", f"Не удалось однозначно распознать класс арматуры «{token}» в ВРС.",
                        sheet, bbox=table.prov.bbox, token=token)
        for detail in table.details:
            if detail.variable:
                yield issue("W108", f"Эскиз {detail.pos} содержит переменный параметр.", sheet, bbox=detail.prov.bbox)
    for note in sheet.notes:
        if UNCERTAIN.search(note):
            yield issue("W108", note, sheet)
        if re.search(r"копия\s+\d", note, re.I):
            yield issue("W113", note, sheet)
    sizes = re.search(r"(\d{3,})\s*[xх×]\s*(\d{3,})", sheet.stamp.format_label or "", re.I)
    if sizes and any(abs(a - b) > 2 for a, b in zip(
            sorted((sheet.width_pt / MM_PT, sheet.height_pt / MM_PT)), sorted(map(int, sizes.groups())))):
        yield issue("W115", "Указанный формат отличается от размеров страницы PDF.", sheet,
                    bbox=sheet.stamp.prov.bbox)

    rebar = [r for t in sheet.tables if t.kind == TableKind.spec_rebar for r in t.rows]
    parents = {r.pos: r for r in rebar if r.group == Group.assembly}
    children = defaultdict(list)
    for table in sheet.tables:
        if table.kind != TableKind.spec_assembly:
            continue
        local_parents = {r.pos: r for r in table.rows if r.group == Group.assembly and not r.parent_pos}
        local_parts = defaultdict(list)
        for row in table.rows:
            if row.parent_pos:
                target = local_parts if row.parent_pos in local_parents else children
                target[row.parent_pos].append(row)
        for pos, parts in local_parts.items():
            if finding := frame_mass_issue(sheet, local_parents[pos], parts):
                yield finding
    for pos, parts in children.items():
        if finding := frame_mass_issue(sheet, parents.get(pos), parts):
            yield finding
    for row in rebar:
        if row.parent_pos in parents:
            yield issue("W107", "Деталь включена в общий итог вместе со сборочной единицей.", sheet, row)

    main, opening = mass_by_diameter(sheet, "main"), mass_by_diameter(sheet, "opening")
    # Detail-only tables describe one assembly, while VRS can cover the whole sheet.
    if any(not row.parent_pos for row in rebar) and (main or opening):
        specification = Counter()
        for row in rebar:
            if row.diameter_mm and row.mass_total_kg is not None and not row.parent_pos:
                specification[row.diameter_mm] += row.mass_total_kg * (row.assembly_count or 1)
        # An assembly is included once under its only diameter when its whole mass
        # is printed in that VRS column and is absent from the specification sum.
        for pos, parent in parents.items():
            diameters = {p.diameter_mm for p in children[pos]}
            if len(diameters) == 1 and parent.diameter_mm is None and parent.mass_total_kg is not None:
                d = next(iter(diameters))
                if any(r.diameter_mm == d and r.mass_kg == parent.mass_total_kg
                       for t in sheet.tables for r in t.vrs if not r.is_subtotal):
                    specification[d] += parent.mass_total_kg
        remaining = Counter(specification)
        if opening:
            # A separate opening schedule can account for a trailing block of the
            # specification. Verify that block independently before subtracting it.
            tail = Counter()
            for row in reversed(rebar):
                if row.diameter_mm is None or row.mass_total_kg is None or row.parent_pos:
                    break
                tail[row.diameter_mm] += row.mass_total_kg * (row.assembly_count or 1)
                if not mismatch(tail, opening):
                    break
                if any(tail[d] - opening[d] > TOL for d in tail):
                    break
            if mismatch(tail, opening):
                yield issue("E104", "Спецификация обрамления не сходится с отдельной ВРС.", sheet,
                            scope="opening", differences=mismatch(tail, opening))
            else:
                remaining.subtract(tail)
        if common := mismatch(remaining, main):
            yield issue("E104", "Спецификация не сходится с ВРС по диаметрам.",
                        sheet, scope="main", differences=common)


def mass_by_diameter(sheet, scope):
    result = Counter()
    for t in sheet.tables:
        for r in t.vrs:
            if r.scope == scope and not r.is_subtotal and r.diameter_mm:
                result[r.diameter_mm] += r.mass_kg
    return result


def mismatch(a, b):
    return {str(d): str(a[d] - b[d]) for d in a.keys() | b.keys() if abs(a[d] - b[d]) > TOL}


def nearby_accounts_for(delta, missing):
    # Cap an ambiguous cross-sheet search; no combination is used to change values.
    return len(missing) <= 12 and any(abs(sum(group) - delta) <= TOL
                                    for n in range(1, len(missing) + 1)
                                    for group in combinations(missing, n))


def document_issues(doc):
    known = {s.sheet_no for s in doc.sheets}
    fragments = [s.page_index + 1 for s in doc.sheets
                 if s.sheet_no <= 0 and not s.stamp.sheet_label and s.stamp.title == "Фрагмент без штампа"]
    by_vrs_key = defaultdict(list)
    couplers = defaultdict(set)
    detailed_couplers = Counter()
    summaries = []
    for sheet in doc.sheets:
        yield from sheet_issues(sheet)
        for table in sheet.tables:
            for r in table.vrs:
                by_vrs_key[r.element_mark, r.scope].append((sheet, r))
            if table.kind == TableKind.spec_coupler:
                if (clean(table.title_raw).casefold() == COUPLER_SUMMARY and table.rows
                        and all(r.group == Group.materials and r.diameter_mm and r.qty is not None for r in table.rows)):
                    summaries.append((sheet, table))
                else:
                    for r in table.rows:
                        if r.diameter_mm and r.group != Group.materials:
                            couplers[r.pos].add(r.diameter_mm)
                            if r.qty is not None:
                                detailed_couplers[r.diameter_mm] += r.qty
        missing = {int(m[1]) for note in sheet.notes for m in SHEET_REF.finditer(note)} - known
        for ref in sorted(missing):
            message = f"В комплекте отсутствует лист {ref}."
            if fragments:
                pages = ", ".join(map(str, fragments))
                message = f"Лист {ref} не распознан. Проверьте страницы PDF без номера листа: {pages}."
            yield issue("E110", message, sheet, target_sheet=ref)
    for pos, diameters in couplers.items():
        if len(diameters) > 1:
            yield Issue(code="W111", severity="warning", pos=pos,
                        message="Марка муфты используется с несколькими диаметрами.",
                        payload={"diameters": sorted(diameters)})
    if len(summaries) == 1 and detailed_couplers:
        sheet, table = summaries[0]
        totals = Counter()
        for row in table.rows:
            totals[row.diameter_mm] += row.qty
        differences = {str(d): {"summary": str(totals[d]), "details": str(detailed_couplers[d])}
                       for d in sorted(totals.keys() | detailed_couplers.keys()) if totals[d] != detailed_couplers[d]}
        if differences:
            values = "; ".join(f"Ø{d}: {v['summary']} / {v['details']}" for d, v in differences.items())
            yield issue("E116", f"Расход муфт по диаметрам не совпадает (ведомость / спецификации): {values}.",
                        sheet, bbox=table.prov.bbox, coupler_quantities=differences)
    for (mark, _), entries in by_vrs_key.items():
        grouped = defaultdict(list)
        for s, r in entries:
            grouped[s.sheet_no].append((s, r))
        for sheet_no, local in grouped.items():
            sheet = local[0][0]
            for _, subtotal in local:
                if not subtotal.is_subtotal:
                    continue
                own = [r for _, r in local if not r.is_subtotal
                       and (subtotal.subtotal_label == "Всего" or r.steel_class == subtotal.steel_class)]
                delta = subtotal.mass_kg - sum(r.mass_kg for r in own)
                if abs(delta) <= TOL:
                    continue
                columns = {(r.steel_class, r.diameter_mm) for r in own}
                missing = [r.mass_kg for s, r in entries if abs(s.sheet_no - sheet_no) == 1 and not r.is_subtotal
                           and r.mass_kg > 0 and (r.steel_class, r.diameter_mm) not in columns
                           and (subtotal.subtotal_label == "Всего" or r.steel_class == subtotal.steel_class)]
                if not nearby_accounts_for(delta, missing):
                    yield Issue(code="W105", severity="warning", sheet_no=sheet_no, pos=mark,
                                message=f"Колонки ВРС не сходятся с полем «{subtotal.subtotal_label}».",
                                payload={"difference_kg": str(delta), "bbox": subtotal.prov.bbox})
