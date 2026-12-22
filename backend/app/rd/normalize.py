"""Нормализация только в пределах распознанного поля."""
import re
import unicodedata
from datetime import date
from decimal import Decimal

HOMO = str.maketrans("ABCEHKMOPTXYaeopcxy", "АВСЕНКМОРТХУаеорсху")
CLASS_RE = re.compile(r"(?<![A-Za-zА-Яа-я0-9])[ABАВ]\s?(?:240|400|500|600|800|1000)\s?[ACEАСЕ]{0,3}(?![A-Za-zА-Яа-я0-9])", re.I)
DIAMETER = re.compile(r"[⌀Øø∅ö]\s*")
UNCERTAIN = re.compile(r"уточня[ею]тся|уточнить|обрезать по месту|перемен\.?|<вариан[^>]*>", re.I)
MARK = re.compile(r"(?:[А-ЯA-Z]{1,3}[а-яa-z]{0,2}-?)?\d+(?:\.\d+)?\*?|[абвгде]", re.I)
NUMBER = re.compile(r"[+-]?\d+(?:[.,]\d+)?")
ELEVATION = re.compile(r"отм\.?\s*([+-]?\d+[.,]\d+)", re.I)

DASHES = str.maketrans("–—−‑", "----")
SHORT_CODE = r"[^\W\d_][^\W_]*(?:[._][^\W_]+)*\s*-\s*\d+(?:\.\d+)?"
# Only use this shape in free text and filenames. The code field itself does
# not require a project numbering scheme, discipline name or stage suffix.
PROJECT_CODE = re.compile(
    rf"(?<!\w)[^\W\d_][^\W_]*\d(?:\s*-\s*\d+){{2}}\s*-\s*(?P<short>{SHORT_CODE})\s*-\s*РД(?!\w)", re.I,
)
SHORT_REFERENCE = re.compile(rf"\b{SHORT_CODE}\s*-\s*РД\b", re.I)
SHORT_ALBUM_CODE = re.compile(rf"(?P<short>{SHORT_CODE})(?:\s*-\s*РД)?", re.I)
CODE_FIELD = r"[^\W_]+(?:\s*[-/_.:+#]\s*[^\W_]+)*"
APPENDIX_CODE = re.compile(rf"({CODE_FIELD})\.([СC][ОO]|[ВB][ОO][РP]|[ТT]У)", re.I)
CODE_LABEL = re.compile(r"^(?:шифр(?:\s+(?:альбома|документа|проекта))?|обозначение)(?:\s*[:№]\s*|\s+)", re.I)


# Match a change designation, not a date, sheet index or digits in the cipher.
AMENDMENT = re.compile(
    r"(?:^|[\s._–—-])изм(?:енени[ея])?\s*[.№]?\s*(\d{1,4})(?![^\W_]|[.\-–—]\s*\d)", re.I,
)


def amendment_revision(filename: str, revision: str | None) -> str | None:
    """Read ИЗМ1 / Изм.1 when the existing stamp or filename supplied only 00."""
    if revision is None or not revision.isdecimal() or int(revision) != 0:
        return revision
    stem = re.sub(r"\.pdf$", "", filename, flags=re.I)
    numbers = {int(m[1]) for m in AMENDMENT.finditer(stem)}
    if len(numbers) == 1:
        return f"{numbers.pop():02d}"
    return revision


def code_in_field(text: str, *, positioned: bool = False) -> str | None:
    """Read a code only from a labeled field or from the expected stamp slot."""
    label = CODE_LABEL.match(text := clean(text).translate(DASHES))
    if not label and not positioned:
        return None
    candidate = text[label.end():] if label else text
    candidate = candidate.strip(' «»"')
    if not candidate or not any(ch.isalnum() for ch in candidate):
        return None
    if label:
        return candidate
    if not re.fullmatch(CODE_FIELD, candidate):
        return None
    if (re.fullmatch(r"\d{1,2}[./-]\d{1,2}[./-]\d{2,4}", candidate)
                      or candidate.casefold() in {"шифр", "обозначение", "ревизия", "лист", "формат"}):
        return None
    return candidate


def clean(s: str) -> str:
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Cf")
    return re.sub(r"[ \t\u00a0]+", " ", s.replace("\u0332", "")).strip()


def canon_diameter(s: str) -> str:
    return DIAMETER.sub("Ø", s)


def canon_class(s: str) -> str:
    return re.sub(r"\s+", "", clean(s)).upper().translate(HOMO)


def canon_mark(s: str) -> str:
    return re.sub(r"\s+", "", clean(s)).translate(HOMO)


def canon_cipher(s: str) -> str:
    return canon_class(s.translate(DASHES))


def num(s: str) -> Decimal:
    return Decimal(re.sub(r"\s+", "", clean(s)).replace(",", "."))


def join_split_number(parts: list[str]) -> Decimal:
    return num("".join(parts))


def elevation(s: str) -> Decimal | None:
    m = ELEVATION.search(s)
    return num(m[1]) if m else None


def parse_date(s: str) -> str:
    d, m, y = map(int, s.split("."))
    return date((y if y >= 100 else y + (2000 if y < 50 else 1900)), m, d).isoformat()
