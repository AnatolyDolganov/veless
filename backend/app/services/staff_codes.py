"""Classification of job titles for user code series."""
import re


_LETTER_SUFFIX = re.compile(r"^(.*\d)-([^\W\d_])$", re.UNICODE)


def split_code_letter(code: str | None) -> tuple[str | None, str | None]:
    """Separate an optional one-letter suffix without changing legacy codes."""
    if not code:
        return code, None
    match = _LETTER_SUFFIX.fullmatch(code)
    return (match.group(1), match.group(2).casefold()) if match else (code, None)


def normalize_code_letter(value: str | None) -> str | None:
    if value is None or value == '':
        return None
    if not isinstance(value, str):
        raise ValueError('Укажите одну букву литеры')
    value = value.strip().casefold()
    if not value:
        return None
    if len(value) != 1 or not value.isalpha():
        raise ValueError('Укажите одну букву литеры')
    return value


def attach_code_letter(code: str | None, letter: str | None) -> str | None:
    if not letter:
        return code
    if not code or not code[-1].isdigit():
        raise ValueError('Сначала назначьте шифр, оканчивающийся цифрой')
    result = f"{code}-{letter}"
    if len(result) > 32:
        raise ValueError('Шифр с литерой должен быть не длиннее 32 символов')
    return result


def position_series(position: str | None) -> int:
    """Classify by title; unspecified or unrecognised titles are other ITR.

    More senior titles take precedence when a title mentions several groups.
    """
    name = ' '.join((position or '').casefold().replace('ё', 'е').split())
    if re.search(r'\bруководител', name):
        return 1
    if re.search(r'\bначальник', name):
        return 2
    if re.search(r'\bведущ\w*\b', name) and re.search(r'\bинженер', name):
        return 3
    if re.search(r'\bинженер', name):
        return 4
    if re.search(r'\b(?:производител\w*\s+работ|прораб\w*|мастер\w*)\b', name):
        return 5
    if re.search(r'\b(?:техник|специалист)', name):
        return 6
    return 7


def allocate_user_code(db, organization_id: int | None, position: str | None,
                       override: int | None = None) -> str:
    """Allocate under the caller's lock_access transaction, including deleted users."""
    from fastapi import HTTPException
    from sqlalchemy import select
    from ..models import Organization, User, UserCodeSequence

    org = db.get(Organization, organization_id) if organization_id is not None else None
    if org is None or not org.is_active:
        raise HTTPException(422, "Выберите действующую организацию")
    if not org.code_prefix:
        raise HTTPException(422, "Администратор должен указать сокращение организации в справочнике")
    if not (position or '').strip() and override is None:
        raise HTTPException(422, "Укажите должность или выберите серию шифра")
    series = override if override is not None else position_series(position)
    prefix = org.code_prefix
    sequence = db.get(UserCodeSequence, (prefix, series))
    previous = sequence.last_number if sequence else 0
    stem = f"{prefix}-"
    normalized_stem = stem.casefold()
    for code in db.scalars(select(User.code).where(User.code.is_not(None))):
        base, _ = split_code_letter(code.strip())
        normalized = base.casefold()
        if not normalized.startswith(normalized_stem):
            continue
        suffix = normalized[len(normalized_stem):]
        if (len(suffix) == 3 and suffix.isascii() and suffix.isdigit()
                and suffix[-1] == str(series)):
            previous = max(previous, int(suffix[:2]))
    number = previous + 1
    if number > 99:
        raise HTTPException(409, f"Серия {series:03d} организации «{prefix}» исчерпана (99 номеров)")
    if sequence is None:
        sequence = UserCodeSequence(code_prefix=prefix, series=series, last_number=number)
        db.add(sequence)
    else:
        sequence.last_number = number
    return f"{stem}{number:02d}{series}"
