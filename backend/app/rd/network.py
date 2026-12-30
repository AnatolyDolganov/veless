"""Детерминированный разбор альбомов наружных инженерных сетей (например, НК-02).

Источники внутри PDF:
- Спецификация ``.СО`` — сетка из 9 колонок через существующие векторные примитивы РД
  (позиция, наименование, единица, количество, примечание). Подстроки ``pos="-"`` несут
  важные объёмы (песчаное основание, песчаная засыпка труб, марки колодцев) и не теряются.
- Ведомость/таблица колодцев (``К1.1`` … ``К1.30``) — состав и типы колодцев для перекрёстной сверки.
- Продольные профили — строка «Расстояние, м» и «Номер колодца, точки, угла» между горизонтальными
  линиями сетки таблицы. Для напорных сетей сюда входят углы поворотов ``УП…``.

Результат — JSON-сериализуемый словарь ``network_plan`` (план для предпросмотра инженером).
Общие ведомостные объёмы (песок, грунт, футляры, колодцы, бетон, мастика) размещаются на уровне
системы и НЕ делятся пропорционально длинам участков. Длины труб — на участках строго между
соседними контрольными точками.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation
import re
from typing import Any

import pymupdf

from .extract import EDGE_TOL, clean, page_words, value, vector_edges

NETWORK_CATEGORY_CODE = "ext_network"
NETWORK_CATEGORY_NAME = "Наружные сети"
NETWORK_CATEGORY_SORT = 135

# code, наименование, каноническое имя Unit в БД (м3/м2/шт/м — как в справочнике единиц приложения)
EXTERNAL_WORK_SPECS = [
    ("pipe_gravity", "Монтаж трубопровода самотечного", "м"),
    ("pipe_pressure", "Монтаж трубопровода напорного", "м"),
    ("wells", "Монтаж колодцев", "шт"),
    ("sleeve", "Устройство футляра / прохода в футляре", "м"),
    ("earthwork", "Разработка грунта траншеи", "м3"),
    ("backfill", "Обратная засыпка с уплотнением", "м3"),
    ("sand_bedding", "Устройство песчаного основания", "м3"),
    ("sand_backfill", "Песчаная засыпка труб", "м3"),
    ("concrete_base", "Бетонное основание / бетонные упоры", "м3"),
    ("bitumen", "Гидроизоляция битумной мастикой", "м2"),
]
WORK_SPEC_BY_CODE = {code: (name, unit) for code, name, unit in EXTERNAL_WORK_SPECS}
SPEC_BY_NAME = {name.casefold(): (code, unit) for code, name, unit in EXTERNAL_WORK_SPECS}

_UNIT_ALIASES = {
    "м": "м", "мп": "м", "м.п.": "м",
    "м3": "м3", "м³": "м3", "м^3": "м3",
    "м2": "м2", "м²": "м2", "м^2": "м2",
    "шт": "шт", "шт.": "шт",
}
_VALID_SO_UNITS = set(_UNIT_ALIASES) | {"шт/м3", "шт./м3", "шт./ м3"}

# Водяной знак штампа «В производство работ» накладывается на ячейки спецификации.
_WATERMARK_PATTERNS = [
    r'Генеральный\s+подрядчик\s+ООО\s*"?Велесстрой"?',
    r'подрядчик\s+ООО\s*"?Велесстрой"?',
    r'ООО\s*"?Велесстрой"?',
    r'Генеральный',
    r'подрядчик',
    r'Входной\s+контроль\s+пройден\s+для',
    r'Входной',
    r'контроль\s+пройден\s+для',
    r'В\s+О\s+Д\s+С\s+Т\s+В\s+О\s+Р\s+А\s+Б\s+О\s+Т"?',
    r'"?В\s*П\s*Р\s*О\s*И\s*З\s*В\s*О\s*Д\s*С\s*Т\s*В\s*О\s*Р\s*А\s*Б\s*О\s*Т"?\s*\*?',
    r'ФИО:\s*Э\.\s*Ф\.\s*Климкин',
    r'Климкин',
    r'ФИО:',
    r'дата:\s*01\s*октября\s*2026',
    r'дата:\s*01',
    r'октября\s*2026',
    r'Главный\s+инженер',
    r'Главный',
    r'инженер',
    r'проекта',
    r'до\s+штампа',
    r'до\s*штабм',
]
_WATERMARK_RE = re.compile("|".join(f"(?:{p})" for p in _WATERMARK_PATTERNS), re.IGNORECASE)

_SYSTEM_HEADERS = [
    ("К1н", "Канализация бытовая напорная (К1н)", "pressure"),
    ("К11н", "Канализация очищенных сточных вод (К11н)", "pressure"),
    ("К1", "Канализация бытовая (К1)", "gravity"),
    ("К3", "Канализация производственная", "gravity"),
]

_SUBSECTION_TITLES = {
    "трубопроводы", "материалы", "элементы сооружений на сети",
    "соединительные детали трубопроводов", "фасонные детали",
}


def strip_watermark(text: str | None) -> str:
    if not text:
        return ""
    cleaned = _WATERMARK_RE.sub(" ", text)
    cleaned = cleaned.replace('ООО "Велесстрой"', " ")
    # Дефис ведущий у подстрок («-для труб») сохраняем — по нему отличаем расшифровку от итога.
    return re.sub(r"\s+", " ", cleaned).strip(" ,")


def _norm_unit(raw: str | None) -> str | None:
    key = re.sub(r"\s+", "", (raw or "").strip().lower()).replace(". ", ".")
    if raw and "шт" in raw.lower() and "м3" in key:
        return "шт/м3"
    return _UNIT_ALIASES.get(key)


def _decimal(value_str: str | None) -> Decimal | None:
    if value_str is None:
        return None
    s = value_str.strip().replace("\u00a0", "").replace(" ", "")
    if not re.fullmatch(r"-?\d+(?:,\d+)?", s):
        return None
    try:
        return Decimal(s.replace(",", "."))
    except InvalidOperation:
        return None


def _read_so_grid(page) -> list[dict[str, Any]]:
    """Возвращает строки 9-колоночной таблицы .СО через векторную сетку."""
    words, lines, _ = page_words(page)
    h, v = vector_edges(page)
    anchor = next((q for q in lines if "Наименование и техническая характеристика" in clean(q.text)), None)
    if not anchor:
        return []
    cands = [(y, l, r) for y, l, r in h if 0 < anchor.y - y < 32 and l < anchor.x < r and r - l > 200]
    for top, left, right in sorted(cands, reverse=True):
        rules = sorted({y for y, l, r in h if y > top + 2 and abs(l - left) <= 1.1 and abs(r - right) <= 1.1})
        ys = [top]
        for y in rules:
            if y - ys[-1] > EDGE_TOL:
                ys.append(y)
        if len(ys) < 4:
            continue
        xs = [left]
        for x in sorted(x for x, a, b in v if left + EDGE_TOL < x < right - EDGE_TOL
                        and a <= top + EDGE_TOL and b >= ys[2] - EDGE_TOL):
            if x - xs[-1] > EDGE_TOL:
                xs.append(x)
        xs.append(right)
        if len(xs) != 10:  # ровно 9 колонок .СО (10 вертикальных линий)
            continue
        vext = [b for x, a, b in v if (abs(x - left) <= 1.1 or abs(x - right) <= 1.1) and a <= top + EDGE_TOL]
        bottom = max(vext) if vext else None
        if bottom:
            ys = [y for y in ys if y <= bottom + EDGE_TOL]
        rows = []
        for a, b in zip(ys, ys[1:]):
            cells = [clean(value([p for p in words if a <= p.y < b and l <= p.x < r]).replace("\n", " "))
                     for l, r in zip(xs, xs[1:])]
            rows.append(cells)
        return rows
    return []


def extract_so_rows(pdf) -> list[dict[str, Any]]:
    """Все строки .СО с признаком текущей системы и подраздела."""
    # Индекс листов .СО определяем по наличию заголовка таблицы спецификации (не по номеру штампа)
    out: list[dict[str, Any]] = []
    system = None
    system_title = None
    system_kind = None
    subsection = None
    for idx in range(pdf.page_count):
        raw_text = pdf[idx].get_text("text")
        if "Наименование и техническая" not in raw_text and "Спецификация оборудования" not in raw_text:
            continue
        rows = _read_so_grid(pdf[idx])
        if not rows:
            continue
        is_spec = any("Наименование и техническая характеристика" in (r[1] if len(r) > 1 else "") for r in rows)
        if not is_spec:
            continue
        for cells in rows:
            if len(cells) < 9:
                continue
            pos_raw, name_raw = cells[0], cells[1]
            if pos_raw == "Позиция" or (pos_raw == "1" and name_raw.strip() == "2"):
                continue
            pos_clean = strip_watermark(pos_raw)
            name_clean = strip_watermark(name_raw)
            unit_raw = cells[5]
            qty_raw = cells[6]
            note_clean = clean(cells[8])
            # Заголовок раздела системы или подраздела (без позиции, единицы и количества)
            if not pos_clean and name_clean and not _norm_unit(unit_raw) and not qty_raw.strip():
                matched_sys = None
                for code, label, kind in _SYSTEM_HEADERS:
                    if label.lower() in name_clean.lower():
                        matched_sys = (code, label, kind)
                        break
                if matched_sys:
                    system, system_title, system_kind = matched_sys
                    subsection = None
                    continue
                if name_clean.lower().rstrip(":") in _SUBSECTION_TITLES:
                    subsection = name_clean.rstrip(":")
                    continue
                continue
            if system is None:
                continue
            norm_unit = _norm_unit(unit_raw)
            if not norm_unit or norm_unit == "шт/м3" and "шт" not in unit_raw:
                continue
            # Количество: простое число либо составное "4 / 0,384" (шт. / м3)
            m_comp = re.fullmatch(r"\s*(\d+(?:,\d+)?)\s*/\s*(\d+(?:,\d+)?)\s*", qty_raw)
            if m_comp:
                qty = Decimal(m_comp[1].replace(",", "."))
                volume_qty = Decimal(m_comp[2].replace(",", "."))
            else:
                qty = _decimal(qty_raw)
                volume_qty = None
            if qty is None or not name_clean or len(name_clean) < 4:
                continue
            # Позиция: первый валидный шифр позиции в очищенной строке
            m_pos = re.search(r"\d+(?:\.\d+)*\.?", pos_clean)
            pos = m_pos.group(0) if m_pos else (pos_clean or "-")
            out.append({
                "page_index": idx,
                "page": idx + 1,
                "system": system,
                "system_title": system_title,
                "system_kind": system_kind,
                "subsection": subsection,
                "pos": pos,
                "is_leaf": pos == "-" or pos.count(".") >= 2 or not pos.endswith("."),
                "top_pos": bool(re.fullmatch(r"\d+\.", pos)),
                "name": name_clean,
                "unit": norm_unit,
                "unit_raw": unit_raw.strip(),
                "qty": str(qty),
                "volume_qty": str(volume_qty) if volume_qty is not None else None,
                "note": note_clean,
            })
    return out


def select_so_materials(so_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Закупочные (листовые) материалы из .СО без задвоения иерархии «в том числе:» и песка/грунта.

    - Родительские обёртки «... в том числе:» и группы одинаковых колодцев (за которыми идут строки `pos == '-'`
      с точными высотами h=... и марками) пропускаются в пользу детальных экземпляров: одна и та же высота
      колодца затем суммируется импортом по точному наименованию.
    - У групп с дефисными подпунктами (например, «Песок карьерный» = основание + засыпка труб + засыпка колодцев)
      берутся подпункты с дефисом с уточнением материала в наименовании, а не их сумма ещё раз.
    - «Разработка грунта» и её подпункты — это объёмы земляных работ, а не закупочные материалы; позиции с единицей
      «шт/м3» (бетонные упоры) в закупку материалов не включаются.
    """
    result: list[dict[str, Any]] = []
    dash_parent = None
    skip_dash = False
    for i, row in enumerate(so_rows):
        system = row.get("system")
        name = re.sub(r"\s+", " ", str(row.get("name") or "")).strip()
        unit = row.get("unit")
        if not name:
            continue
        nxt = so_rows[i + 1] if i + 1 < len(so_rows) else None
        same_sys_next = nxt if (nxt and nxt.get("system") == system) else None
        next_is_dash = bool(same_sys_next and str(same_sys_next.get("name") or "").lstrip().startswith("-"))
        is_dash = name.lstrip().startswith("-")

        if not is_dash:
            if next_is_dash:
                dash_parent = name.rstrip(":")
                skip_dash = ("грунт" in dash_parent.lower())
            else:
                dash_parent = None
                skip_dash = False

        if is_dash:
            if dash_parent and not skip_dash and unit in ("м", "м2", "м3", "шт"):
                tail = re.sub(r"^[-\s*]+", "", name).strip()
                try:
                    qty = float(row.get("qty") or 0)
                except (TypeError, ValueError):
                    qty = 0.0
                if qty > 0:
                    result.append({
                        "system": system, "pos": row.get("pos"), "page": row.get("page"),
                        "name": f"{dash_parent} — {tail}", "unit": unit, "quantity": qty,
                        "note": "",
                    })
            continue

        if unit not in ("м", "м2", "м3", "шт"):
            continue
        low = name.lower()
        if "в том числе:" in low or low.startswith("разработка грунта"):
            continue
        # Группа однотипных колодцев перед перечнем конкретных колодцев (pos == '-') — берём экземпляры ниже
        if same_sys_next and same_sys_next.get("pos") == "-" and re.fullmatch(r"\d+(?:\.\d+)*\.?", str(row.get("pos") or "")):
            continue
        try:
            qty = float(row.get("qty") or 0)
        except (TypeError, ValueError):
            qty = 0.0
        if qty <= 0:
            continue
        note = str(row.get("note") or "").strip()
        if re.fullmatch(r"К\d+(?:\.\d+)*", note):
            note = ""  # марка отдельного колодца не должна раздувать примечание общего материала
        result.append({
            "system": system, "pos": row.get("pos"), "page": row.get("page"),
            "name": name, "unit": unit, "quantity": qty, "note": note,
        })
    return result


def extract_wells_from_pdf(pdf) -> list[dict[str, Any]]:
    """Ведомость колодцев (лист с колонками DN диаметра и марками К1.x). Использует pdfplumber при наличии."""
    wells = []
    try:
        import pdfplumber
    except ImportError:  # pragma: no cover
        return wells
    path = pdf.name if isinstance(getattr(pdf, "name", None), str) else None
    if not path:
        # pymupdf может быть открыт из bytes: сохраняем во временный файл во внешней функции
        return wells
    with pdfplumber.open(path) as pl:
        for page in pl.pages:
            text = page.extract_text() or ""
            if "Люк" not in text or text.count("К1.") < 10:
                continue
            for table in page.extract_tables():
                for row in table:
                    if not row or not row[0]:
                        continue
                    first = row[0].strip()
                    if re.fullmatch(r"К\d+(?:\.\d+)*", first):
                        cells = [(c or "").replace("\n", " ").strip() for c in row]
                        wells.append({
                            "mark": first,
                            "diameter_mm": int(cells[1]) if len(cells) > 1 and cells[1].isdigit() else None,
                            "pipe_label": cells[4] if len(cells) > 4 else None,
                        })
            if wells:
                break
    return wells


def _clean_point_label(text: str) -> str:
    txt = re.sub(r"\s+", " ", text).strip(" ,")
    if txt in ("колодец", "Сущ колодец"):
        return "Сущ. колодец"
    return txt


def _is_point_label(txt: str) -> bool:
    if not txt or len(txt) > 26:
        return False
    if re.fullmatch(r"[\d,.]+", txt):
        return False
    if any(bad in txt for bad in ("Номер", "колодца,", "Расстояние", "работ", "заказчика", "при")):
        return False
    return bool(re.search(r"^(К\d|КНС-\d|КОС|УП\d)", txt) or txt == "колодец")


def _profile_labels(page, r_name, x_max) -> list[dict[str, Any]]:
    chars = [c for c in page.chars if r_name[0] + 0.3 < c["top"] and c["bottom"] < r_name[1] - 0.3
             and 185 < c["x0"] < x_max and c["text"].strip()]
    tgroups: list[list] = []
    for c in sorted(chars, key=lambda c: c["top"]):
        if tgroups and abs(c["top"] - tgroups[-1][0]) < 1.8:
            tgroups[-1][1].append(c)
        else:
            tgroups.append([c["top"], [c]])
    labels = []
    for _, cs in tgroups:
        cs.sort(key=lambda c: c["x0"])
        runs = []
        cur, px = [], None
        for c in cs:
            if cur and c["x0"] - px > 6.0:
                runs.append(cur)
                cur = []
            cur.append(c)
            px = c["x0"]
        if cur:
            runs.append(cur)
        for g in runs:
            txt = "".join(c["text"] for c in g)
            if not _is_point_label(txt):
                continue
            x0, x1 = g[0]["x0"], g[-1]["x1"]
            labels.append({"x0": x0, "x1": x1, "cx": (x0 + x1) / 2, "text": _clean_point_label(txt)})
    # «сущ.» на строке выше «колодец» — дополним название ближайшей подписи 'колодец'
    labels.sort(key=lambda l: l["cx"])
    merged = []
    for lab in labels:
        if lab["text"] == "Сущ. колодец" and merged and merged[-1]["text"] == "сущ.":
            merged.pop()
        merged.append(lab)
    return merged


def extract_profile_segments(page) -> list[dict[str, Any]]:
    """Извлекает цепочку точек и расстояний продольного профиля со страницы pdfplumber."""
    hs = sorted(set(round(e["top"], 1) for e in page.horizontal_edges
                    if 735 < e["top"] < 832 and e["x1"] - e["x0"] > 800))
    if len(hs) < 4:
        return []
    r_dist, r_name = (hs[1], hs[2]), (hs[2], hs[3])
    x_max = page.width - 380
    grid = sorted(set(round(l["x0"], 1) for l in page.lines
                      if abs(l["x0"] - l["x1"]) < 0.5 and l["top"] <= r_dist[0] + 2
                      and l["bottom"] >= r_dist[1] - 1 and l["height"] >= 20
                      and 150 < l["x0"] < x_max))
    labels = _profile_labels(page, r_name, x_max)
    if len(labels) < 2:
        return []

    # Чистый случай линейного профиля: N точек и ровно N-1 расстояний — цепочка подряд.
    dist_words = [w for w in page.extract_words(x_tolerance=1.5)
                  if r_dist[0] + 2 < w["top"] < r_dist[1] - 2 and 185 < w["x0"] < x_max
                  and re.fullmatch(r"\d+,\d+", w["text"])]
    dist_words.sort(key=lambda w: w["x0"])
    if len(dist_words) == len(labels) - 1:
        return [{
            "point_from": labels[i]["text"], "point_to": labels[i + 1]["text"],
            "length": labels_dist(dist_words[i]), "needs_review": False,
        } for i in range(len(dist_words))]

    # Ветвистый/прерывистый профиль: сопоставляем через границы ячеек и чиним цепочку слева.
    grid_pt: dict[float, str] = {}
    for lab in sorted(labels, key=lambda l: l["cx"]):
        cand = sorted(grid, key=lambda g: abs(g - lab["cx"]))
        chosen = next((g for g in cand if abs(g - lab["cx"]) < 16 and g not in grid_pt), None)
        if chosen is not None:
            grid_pt[chosen] = lab["text"]

    segs: list[dict[str, Any]] = []
    prev_full = None
    prev_dc = None
    for w in dist_words:
        dc = (w["x0"] + w["x1"]) / 2
        left_idx = max((i for i, x in enumerate(grid[:-1]) if x <= dc), default=None)
        if left_idx is None:
            continue
        xa, xb = grid[left_idx], grid[left_idx + 1]
        left, right = grid_pt.get(xa), grid_pt.get(xb)
        needs_review = False
        if (left is None and right is not None and prev_full is not None and prev_dc is not None
                and (dc - prev_dc) < 175):
            left = prev_full[1]
            needs_review = True  # стык восстановлен по непрерывности цепочки — проверить инженером
        if left is None or right is None or left == right:
            needs_review = True
        segs.append({"point_from": left, "point_to": right, "length": labels_dist(w),
                     "needs_review": needs_review})
        if left and right:
            prev_full = (left, right)
        prev_dc = dc
    # Сегменты с одинаковой парой точек на одном листе не дублируем
    dedup = []
    seen = set()
    for s in segs:
        key = (s["point_from"], s["point_to"], s["length"])
        if key in seen:
            continue
        seen.add(key)
        dedup.append(s)
    return dedup


def labels_dist(word) -> str:
    return word["text"]


def _find_pages(pdf) -> dict[str, list[int]]:
    """Классифицирует страницы альбома по тексту pdfplumber (0-based индексы)."""
    import pdfplumber
    found: dict[str, list[int]] = defaultdict(list)
    path = pdf.name
    with pdfplumber.open(path) as pl:
        for i, page in enumerate(pl.pages):
            if i < 4 or i > 24:
                continue
            txt = (page.extract_text() or "")[:6000]
            low = txt.lower()
            if "номер колодца, точки" in low and "расстояние" in low:
                tail_txt = " ".join((page.extract_text() or "").splitlines()[-14:])
                tl = tail_txt.lower()
                if "к11н" in tl:
                    found["profile_К11н"].append(i)
                elif "напорной" in tl and "к1н" in tl:
                    found["profile_К1н"].append(i)
                elif "к11н" not in tl and "напорной" not in tl:
                    found["profile_К1"].append(i)
    return found


def _trace_length_from_notes(so_rows, system_code) -> Decimal | None:
    for r in so_rows:
        if r["system"] == system_code and r["unit"] == "м":
            m = re.search(r"(\d+,\d+)\s*\+\s*10\s*%", r["note"] or "")
            if m:
                return Decimal(m[1].replace(",", "."))
    return None


def build_network_plan(pdf_path: str) -> dict[str, Any] | None:
    """Строит план внешних сетей по PDF. Возвращает None, если это не сетевой альбом."""
    import pdfplumber

    # Быстрый отбор: для наружных сетей в ведомости .СО должны встречаться «Канализация … (К…)»
    with pymupdf.open(pdf_path) as pdf:
        if not _looks_like_external_network(pdf):
            return None
        so_rows = extract_so_rows(pdf)
    if not so_rows or not any(r["system"] for r in so_rows):
        return None

    with pymupdf.open(pdf_path) as pdf:
        fast_texts = [pdf[i].get_text("text") for i in range(pdf.page_count)]
    with pdfplumber.open(pdf_path) as pl:
        pages_map = _find_pages_from_plumber(pl, fast_texts)
        wells = _extract_wells_plumber(pl, fast_texts)

    systems_order = []
    systems_info: dict[str, dict] = {}
    for r in so_rows:
        code = r["system"]
        if code not in systems_info:
            systems_order.append(code)
            systems_info[code] = {"code": code, "title": r["system_title"], "kind": r["system_kind"]}

    segments: list[dict[str, Any]] = []
    warnings: list[str] = []

    # Участки напорных сетей и К1 с продольных профилей
    profile_specs = [("К1н", "profile_К1н", "pipe_pressure"), ("К11н", "profile_К11н", "pipe_pressure"),
                     ("К1", "profile_К1", "pipe_gravity")]
    with pdfplumber.open(pdf_path) as pl:
        for sys_code, key, wcode in profile_specs:
            pages = pages_map.get(key, [])
            trace_expected = _trace_length_from_notes(so_rows, sys_code)
            all_raw = []
            for pidx in pages:
                raw = extract_profile_segments(pl.pages[pidx])
                for s in raw:
                    s["page"] = pidx + 1
                all_raw.extend(raw)
            if sys_code in ("К1н", "К11н") and trace_expected is not None and all_raw:
                total = sum(Decimal(s["length"].replace(",", ".")) for s in all_raw)
                if abs(total - trace_expected) > Decimal("0.05"):
                    warnings.append(
                        f"{sys_code}: сумма длин профиля ({total}) расходится с трассовой длиной "
                        f"в примечании .СО ({trace_expected}) — проверьте участки на предпросмотре.")
                    for s in all_raw:
                        s["needs_review"] = True
            wname, wunit = WORK_SPEC_BY_CODE[wcode]
            for idx, s in enumerate(all_raw, 1):
                length_dec = Decimal(s["length"].replace(",", "."))
                pf = s["point_from"] or None
                pt = s["point_to"] or None
                seg_id = f"seg-{sys_code}-{len(segments) + 1}"
                label_pair = f"{pf or '?'} → {pt or '?'}"
                note_bits = [f"Профиль PDF стр. {s['page']}"]
                if s["needs_review"]:
                    note_bits.append("Стык/участок требует подтверждения инженером")
                segments.append({
                    "id": seg_id, "system": sys_code, "point_from": pf, "point_to": pt,
                    "length_m": float(length_dec), "needs_review": bool(s["needs_review"]),
                    "source_page": s["page"], "work_code": wcode,
                })

    # Системные (не размечаемые по участкам) объёмы из .СО
    work_items: list[dict[str, Any]] = []
    # Сначала добавляем трубы по участкам (каждой сегментной строке — своя длина)
    seg_by_id = {s["id"]: s for s in segments}
    for s in segments:
        if s["point_from"] and s["point_to"]:
            wname, wunit = WORK_SPEC_BY_CODE[s["work_code"]]
            work_items.append({
                "key": f"seg:{s['id']}:{s['work_code']}",
                "scope": "segment",
                "system": s["system"],
                "segment_id": s["id"],
                "work_code": s["work_code"],
                "name": wname,
                "unit": wunit,
                "quantity": s["length_m"],
                "note": f"{s['system']}: {s['point_from']} → {s['point_to']} (профиль, стр. PDF {s['source_page']})",
                "needs_confirmation": bool(s["needs_review"]),
            })

    # Группируем строки .СО по системам (по (system, pos) — без повторов)
    by_system: dict[str, list[dict]] = defaultdict(list)
    seen_so = set()
    for r in so_rows:
        k = (r["system"], r["pos"], r["name"], r["qty"])
        # Подстроки с pos="-" различаем по наименованию/примечанию (они уже в ключе)
        if k in seen_so and r["pos"] != "-":
            continue
        seen_so.add(k)
        by_system[r["system"]].append(r)

    for sys_code in systems_order:
        rows = by_system[sys_code]
        info = systems_info[sys_code]
        well_parents = [r for r in rows if r["unit"] == "шт" and r["top_pos"] and "колодец" in r["name"].lower()]
        well_sub_marks = [r["note"] for r in rows if r["pos"] == "-" and r["unit"] == "шт"
                          and "колодец" in r["name"].lower() and re.fullmatch(r"К\d[\d.]*", r["note"] or "")]
        well_total = sum((Decimal(r["qty"]) for r in well_parents), Decimal(0))
        info["wells_count_so"] = float(well_total) if well_total else (len(well_sub_marks) or None)
        info["well_marks_so"] = sorted(set(well_sub_marks)) if well_sub_marks else []

        pipe_rows = [r for r in rows if r["unit"] == "м" and "труба" in r["name"].lower()
                     and "футляр" not in (r["note"] or "").lower()
                     and not (r["name"].lower().startswith("труба стальная"))]
        info["pipe_procurement"] = [{"qty": float(Decimal(r["qty"])), "note": r["note"], "name": r["name"]}
                                    for r in pipe_rows]

        items_for_sys: list[dict] = []

        def add_sys_item(wcode: str, quantity: Decimal, note: str, needs_confirmation=False):
            wname, wunit = WORK_SPEC_BY_CODE[wcode]
            items_for_sys.append({
                "key": f"sys:{sys_code}:{wcode}",
                "scope": "system",
                "system": sys_code,
                "segment_id": None,
                "work_code": wcode,
                "name": wname,
                "unit": wunit,
                "quantity": float(quantity),
                "note": note,
                "needs_confirmation": bool(needs_confirmation),
            })

        if well_total > 0:
            parts = [f"поз. {r['pos']}: {Decimal(r['qty']):g}" for r in well_parents]
            add_sys_item("wells", well_total,
                         f"По .СО сумма головных позиций колодцев ({'; '.join(parts)})" +
                         (f". Сверено марок в подстроках: {len(set(well_sub_marks))}" if well_sub_marks else ""))

        sleeve_rows = [r for r in rows if r["unit"] == "м" and
                       ("футляр" in (r["note"] or "").lower() or
                        (r["name"].lower().startswith("труба стальная") and r["subsection"] == "Трубопроводы"))]
        if sleeve_rows:
            total = sum((Decimal(r["qty"]) for r in sleeve_rows), Decimal(0))
            det = "; ".join(f"{r['name'].split()[-2] if len(r['name'].split())>1 else ''} — {r['qty']} м" for r in sleeve_rows)
            dn_det = "; ".join(re.findall(r"Ø\d+(?:х[\d,]+)?", " ".join(r["name"] for r in sleeve_rows)))
            add_sys_item("sleeve", total, f"Стальные футляры по .СО: {dn_det or det} (суммарно, без деления на участки)")

        # Песчаные основание и засыпка труб — раздельно, без «под колодцы»
        sand_bed = [r for r in rows if r["unit"] in ("м3", "м³") and "основания под трубопровод" in r["name"].lower()]
        sand_fill = [r for r in rows if r["unit"] in ("м3", "м³") and "засыпки трубопровод" in r["name"].lower()]
        if sand_bed:
            r0 = sand_bed[0]
            add_sys_item("sand_bedding", Decimal(r0["qty"]),
                         f"Песчаное основание под трубопровод (.СО стр. PDF {r0['page']}, поз. {r0['pos']}; суммарно по системе)")
        if sand_fill:
            r0 = sand_fill[0]
            add_sys_item("sand_backfill", Decimal(r0["qty"]),
                         f"Песчаная засыпка трубопровода (.СО стр. PDF {r0['page']}, поз. {r0['pos']}; не включает засыпку колодцев)")

        # Разработка грунта: берём ветку «- для труб», чтобы не суммировать итог и расшифровку
        earth_sub = [r for r in rows if r["unit"] in ("м3", "м³") and re.fullmatch(r"-\s*для\s+труб", r["name"].lower())]
        earth_top = [r for r in rows if r["unit"] in ("м3", "м³") and r["name"].lower().startswith("разработка грунта")]
        if earth_sub:
            r0 = earth_sub[0]
            add_sys_item("earthwork", Decimal(r0["qty"]),
                         f"Разработка грунта «для труб» (.СО стр. PDF {r0['page']}, поз. {r0['pos']})")
        elif earth_top:
            r0 = earth_top[0]
            add_sys_item("earthwork", Decimal(r0["qty"]),
                         f"Разработка грунта итого (.СО стр. PDF {r0['page']}, поз. {r0['pos']})")

        # Бетонное основание / бетонные упоры (у упоров единица дробью «шт./ м3», объём в volume_qty)
        concrete_rows = [r for r in rows if (r["unit"] in ("м3", "м³") or r.get("volume_qty")) and
                         "бетон" in r["name"].lower() and
                         ("основан" in r["name"].lower() or "упор" in r["name"].lower())]
        for r0 in concrete_rows:
            q = Decimal(r0["volume_qty"]) if r0.get("volume_qty") and "упор" in r0["name"].lower() else Decimal(r0["qty"])
            extra = (f" ({r0['qty']} шт. бетонных упоров; объём взят из дроби {r0['qty']})"
                     if r0.get("volume_qty") and "упор" in r0["name"].lower() else "")
            add_sys_item("concrete_base", q,
                         f"{r0['name']} (.СО стр. PDF {r0['page']}, поз. {r0['pos']}){extra}")

        # Гидроизоляция / битумная мастика
        bit_rows = [r for r in rows if r["unit"] in ("м2", "м²") and
                    ("мастик" in r["name"].lower() or "гидроизоляц" in r["name"].lower())]
        if bit_rows:
            total = sum((Decimal(r["qty"]) for r in bit_rows), Decimal(0))
            det = " + ".join(f"{Decimal(r['qty']):g} (поз. {r['pos']})" for r in bit_rows)
            add_sys_item("bitumen", total, f"Битумная мастика / гидроизоляция по .СО: {det}")

        # Подозрительные совпадения объёмов земляных работ между разными системами — честно помечаем
        if sys_code == "К11н" and "К1н" in by_system:
            k1n_sand = next((r["qty"] for r in by_system["К1н"] if "основания под трубопровод" in r["name"].lower()), None)
            if k1n_sand and sand_bed and Decimal(sand_bed[0]["qty"]) == Decimal(k1n_sand):
                for it in items_for_sys:
                    if it["work_code"] in ("sand_bedding", "sand_backfill", "earthwork"):
                        it["needs_confirmation"] = True
                        it["note"] += ". Внимание: цифры совпадают с системой К1н — сверить с проектировщиком/РГИ"

        # К3 без профиля: труба по .СО на уровне системы с пометкой о сверке
        if sys_code == "К3" and not any(s["system"] == sys_code for s in segments) and pipe_rows:
            q = Decimal(pipe_rows[0]["qty"])
            extra = ""
            if len(pipe_rows) > 1:
                extra = (f" В .СО также указана «{pipe_rows[1]['name']}» {pipe_rows[1]['qty']} м — "
                         f"уточнить, отдельный выпуск или тот же участок.")
            add_sys_item("pipe_gravity", q,
                         f"Труба К3 по .СО ({pipe_rows[0]['note'] or 'без примечания'}).{extra}",
                         needs_confirmation=bool(len(pipe_rows) > 1 or True))

        work_items.extend(items_for_sys)
        info["missing_volume_note"] = (
            "В .СО нет прямого объёма «Обратная засыпка с уплотнением» местным грунтом — позиция не загружается "
            "с выдуманным числом; вид работ заведён в справочнике «Наружные сети»."
        )

    warnings.append(
        "Общие ведомостные объёмы (песок, грунт, футляры, колодцы, бетон, мастика) размещены на систему "
        "и не делятся пропорционально длинам участков — прораб вводит факт, приложение суммирует и сравнивает."
    )
    return {
        "kind": "external_network",
        "version": 1,
        "systems": [systems_info[c] for c in systems_order],
        "wells": wells,
        "materials": select_so_materials(so_rows),
        "segments": segments,
        "work_items": work_items,
        "warnings": warnings,
        "so_rows_count": len(so_rows),
    }


def _looks_like_external_network(pdf) -> bool:
    text = ""
    for i in range(min(pdf.page_count, 24)):
        t = pdf[i].get_text("text")
        if "Канализация" in t and "НК-02" in t.replace(" ", "") or "Спецификация оборудования" in t and "Канализация" in t:
            text += t
    compact = re.sub(r"\s+", "", text)
    return ("канализация" in compact.lower() and
            any(s in compact for s in ("К1н", "К11н", "НК-02", "Канализациябытовая")))


def _extract_wells_plumber(pl, fast_texts: list[str]) -> list[dict[str, Any]]:
    for i, page in enumerate(pl.pages):
        if i < 15 or i > min(len(fast_texts) - 1, 25):
            continue
        if "Люк" not in fast_texts[i] and "Ведомость" not in fast_texts[i] and "DN/OD" not in fast_texts[i]:
            continue
        text = page.extract_text() or ""
        if text.count("К1.") < 10:
            continue
        wells = []
        for table in page.extract_tables():
            for row in table:
                if not row or not row[0]:
                    continue
                first = row[0].strip()
                if re.fullmatch(r"К\d+(?:\.\d+)*", first):
                    cells = [(c or "").replace("\n", " ").strip() for c in row]
                    wells.append({
                        "mark": first,
                        "diameter_mm": int(cells[1]) if len(cells) > 1 and cells[1].isdigit() else None,
                        "pipe_label": cells[4] if len(cells) > 4 else None,
                    })
        if wells:
            return wells
    return []


def _find_pages_from_plumber(pl, fast_texts: list[str]) -> dict[str, list[int]]:
    found: dict[str, list[int]] = defaultdict(list)
    candidates = [i for i in range(min(len(pl.pages), 25))
                  if "Номер колодца" in fast_texts[i] and "Продольный профиль" in fast_texts[i]]
    for i in candidates:
        page = pl.pages[i]
        # Нижняя полоса таблицы профиля и штампа содержит и марки точек, и название раздела
        band = page.crop((0, max(0, page.height - 70), page.width, page.height))
        lines = (band.extract_text() or "").splitlines()
        if not lines:
            continue
        low_all = "\n".join(lines).lower()
        tail_txt = " ".join(lines).lower()
        if "к11н" in tail_txt:
            found["profile_К11н"].append(i)
        elif "напорной" in tail_txt and "к1н" in tail_txt:
            found["profile_К1н"].append(i)
        elif "к11н" not in tail_txt and "напорной" not in tail_txt:
            found["profile_К1"].append(i)
    return found
