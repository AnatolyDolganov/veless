"""TOTP (RFC 6238) и одноразовые резервные коды для двухфакторной аутентификации.

В БД хранится только секрет привязки и SHA-256 хеши резервных кодов; сами
резервные коды показываются пользователю один раз — в ответе `enable`.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import io
import json
import secrets
import time

import pyotp
import qrcode

# Алфавит без визуально неоднозначных символов (0/O, 1/I).
_RECOVERY_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_RECOVERY_COUNT = 10
RECOVERY_CODE_PATTERN_LEN = 10


def generate_secret() -> str:
    return pyotp.random_base32()


def provisioning_uri(secret: str, username: str, issuer: str) -> str:
    return pyotp.TOTP(secret).provisioning_uri(name=username, issuer_name=issuer)


def qr_data_uri(uri: str) -> str:
    img = qrcode.make(uri)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def normalize_code(code: str | None) -> str:
    return (code or "").strip().replace(" ", "")


def match_totp_step(secret: str, code: str | None, last_step: int | None = None,
                    valid_window: int = 1) -> int | None:
    """Вернуть совпавший временной шаг TOTP (шаги от 30 с) или None.

    `last_step` защищает от повторного использования одного и того же кода
    (replay): принимаются только шаги строго новее уже использованного.
    """
    code = normalize_code(code)
    if not (len(code) == 6 and code.isdigit()):
        return None
    now_step = int(time.time() // 30)
    totp = pyotp.TOTP(secret)
    # Порядок: текущий шаг, затем ±1 (рассинхрон часов устройства).
    offsets = [0] + [o for o in range(-valid_window, valid_window + 1) if o != 0]
    for offset in offsets:
        step = now_step + offset
        if step < 0 or (last_step is not None and step <= last_step):
            continue
        if hmac.compare_digest(totp.at(step * 30), code):
            return step
    return None


def generate_recovery_codes(count: int = _RECOVERY_COUNT) -> tuple[list[str], list[str]]:
    """Вернуть (открытые коды XXXXX-XXXXX, их SHA-256 хеши)."""
    plain, hashed = [], []
    for _ in range(count):
        raw = "".join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(RECOVERY_CODE_PATTERN_LEN))
        formatted = f"{raw[:5]}-{raw[5:]}"
        plain.append(formatted)
        hashed.append(_hash_recovery(formatted))
    return plain, hashed


def _hash_recovery(code: str) -> str:
    canon = code.strip().replace("-", "").replace(" ", "").upper()
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()


def consume_recovery_code(stored_json: str | None, code: str | None) -> str | None:
    """Проверить одноразовый резервный код и вернуть обновлённый JSON-хешей.

    Если код не найден среди неиспользованных — возвращает None.
    """
    canon_hash = _hash_recovery(code or "")
    if not stored_json or len(normalize_code(code).replace("-", "")) != RECOVERY_CODE_PATTERN_LEN:
        return None
    try:
        hashes = list(json.loads(stored_json))
    except (ValueError, TypeError):
        return None
    for i, h in enumerate(hashes):
        if hmac.compare_digest(h, canon_hash):
            remaining = hashes[:i] + hashes[i + 1:]
            return json.dumps(remaining)
    return None
