"""Классификация конструкций по марке и наименованию.

Детерминированный классификатор, общий для бэкфилла существующих
`album_constructions`, импорта РД и тестов. Код типа — из справочника
`construction_types`.
"""
from __future__ import annotations

import re

from ..rd.normalize import canon_mark, clean

CONSTRUCTION_TYPES: list[tuple[str, str, int]] = [
    ("column", "Колонна", 10),
    ("beam", "Балка/ригель", 20),
    ("wall", "Стена/диафрагма", 30),
    ("foundation", "Фундамент", 40),
    ("subcolumn", "Подколонник", 50),
    ("slab_base", "Фундаментная плита", 60),
    ("slab", "Плита перекрытия", 70),
    ("preparation", "Бетонная подготовка", 80),
    ("banquette", "Банкетка", 90),
    ("stair", "Лестничная конструкция", 100),
    ("support_frame", "Поддерживающий каркас", 110),
    ("other", "Прочее", 120),
]

CONSTRUCTION_TYPE_NAMES = {code: name for code, name, _ in CONSTRUCTION_TYPES}

_DASHES = str.maketrans("–—−‑", "----")
_EMPTY_MARKS = {"", "-", "—", "–", "нет", "б/м"}


def normalize_mark(value: str | None) -> str:
    """Каноническая марка: без пробелов, латиница-гомоглифы → кириллица.

    Регистр сохраняется, если он осмысленно задан (смешанный или верхний).
    Полностью строчная марка приводится к виду «Бм2.1», чтобы `бм2.1` и
    `Бм2.1` давали одну семью.
    """
    if not value:
        return ""
    text = clean(str(value)).translate(_DASHES).strip()
    text = re.sub(r"\s+", "", text)
    if not text or not any(ch.isalpha() for ch in text):
        return text
    text = canon_mark(text)
    if text == text.lower() and any(ch.isalpha() for ch in text):
        text = text[0].upper() + text[1:]
    return text


def family_key_of(mark: str | None) -> str | None:
    """Семейство марки: `Бм2.10` → `Бм2`, `Км1.1` → `Км1`, `Бм1` → `Бм1`."""
    normalized = normalize_mark(mark)
    if not normalized:
        return None
    # марка вида <буквы+цифры>.<цифры варианта>
    match = re.fullmatch(r"([^\W\d_]+[0-9]+)\.[0-9]+", normalized)
    return match.group(1) if match else normalized


def _is_empty_mark(mark: str) -> bool:
    return mark.strip().casefold() in _EMPTY_MARKS


def classify_construction(mark: str | None, name: str | None) -> str:
    """Вернуть код типа конструкции (`ConstructionType.code`).

    Порядок правил важен: банкетка раньше балки, плита-основание раньше
    фундамента, поддерживающий каркас раньше колонны.
    """
    norm = normalize_mark(mark).upper()
    title = (clean(str(name)) if name else "").strip().lower()
    title = re.sub(r"\s+", " ", title)

    # preparation (подбетонка, бетонная подготовка)
    if norm.startswith("ПБ") or title.startswith("бетонная подготовка"):
        return "preparation"

    # banquette — до правила балки (БНм…)
    if norm.startswith("БНМ") or norm.startswith("БН") or title.startswith("банкетка"):
        return "banquette"

    # support_frame — КП…, отдельно от колонн
    if re.match(r"^КП[0-9]", norm) or title.startswith("поддерживающ"):
        return "support_frame"

    # slab_base — Фундаментная плита (раньше «фундамент»)
    if norm.startswith("ПЛ") or title.startswith("фундаментная плита"):
        return "slab_base"

    # foundation — ФСм / Фм / ФП, «Фундамент…»
    if (norm.startswith("ФСМ") or norm.startswith("ФМ") or norm.startswith("ФП")
            or title.startswith("фундамент")):
        return "foundation"

    # subcolumn — Пм, «Подколонник»
    if norm.startswith("ПМ") or title.startswith("подколонник"):
        return "subcolumn"

    # slab перекрытия/покрытия — Пп
    if norm.startswith("ПП") or title.startswith("плита перекрытия") or title.startswith("плита покрытия"):
        return "slab"

    # wall — Ст…, «Стена», «Диафрагма»
    if (re.match(r"^СТ[0-9]", norm) or title.startswith("стена")
            or title.startswith("диафрагма")):
        return "wall"

    # stair — ЛМ/ЛП/ЛК/Л+цифра, «Лестничн…»
    if re.match(r"^(ЛМ|ЛП|ЛК)[0-9]", norm) or re.match(r"^Л[0-9]", norm) or title.startswith("лестничн"):
        return "stair"

    # column — Км / К+цифра, «Колонна»
    if (norm.startswith("КМ") or re.match(r"^К[0-9]", norm)
            or title.startswith("колонна")):
        return "column"

    # beam — Бм / Б+цифра, «Балка», «Ригель»
    if (norm.startswith("БМ") or re.match(r"^Б[0-9]", norm)
            or title.startswith("балка") or title.startswith("ригель")):
        return "beam"

    if not _is_empty_mark(norm) and re.search(r"[0-9]", norm):
        # нераспознанная марка с цифрами — «Прочее» (ручная переклассификация)
        return "other"
    return "other"


def clean_construction_name(name: str | None, designation: str | None = None,
                            type_code: str | None = None) -> str:
    """Убрать из наименования класс/марку бетона («бетон B25 …») и хвосты."""
    text = clean(str(name)) if name else ""
    text = re.split(r"\s*бетон\b", text, maxsplit=1, flags=re.I)[0]
    text = text.strip(" ,;")
    if not text:
        text = CONSTRUCTION_TYPE_NAMES.get(type_code or "", "")
    if text and designation and text.strip().casefold() == str(designation).strip().casefold():
        return text
    return text
