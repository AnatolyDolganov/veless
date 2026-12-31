"""Вход, профиль, уведомления (модуль 3.1)."""
from __future__ import annotations

import json
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .. import totp as totp_util
from ..audit import write_audit
from ..config import settings
from ..database import get_db
from ..deps import full_user
from ..models import AccessRole, Notification, User, utcnow
from ..page_access import landing_for, role_work_mode
from ..schemas import (
    LoginIn,
    PasswordIn,
    ProfileIn,
    TwoFactorChallengeIn,
    TwoFactorDisableIn,
    TwoFactorEnableIn,
    TwoFactorSetupIn,
)
from ..security import (
    is_foreman,
    ROLE_TITLES,
    bearer,
    custom_role_access,
    create_token,
    current_user,
    decode_token,
    hash_password,
    revoke_user_tokens,
    verify_password,
)

router = APIRouter(tags=["auth"])
DbDep = Annotated[Session, Depends(get_db)]


def _login_payload(db: Session, user: User) -> dict:
    role = db.get(AccessRole, user.role)
    return {
        "access_token": create_token(user.id, user.username, user.role, user.token_version or 0),
        "token_type": "bearer",
        "expires_in": settings.access_token_ttl_minutes * 60,
        "user": {**full_user(user), "work_mode": role_work_mode(user.role, role)},
        "role_title": role.title if role else ROLE_TITLES.get(user.role, user.role),
        "landing": landing_for(db, user.role, role),
        "settings": {
            "languages": ["ru", "sr", "kk", "uz", "tg", "ky"],
            "day_shift_deadline": settings.day_shift_deadline,
            "night_shift_deadline": settings.night_shift_deadline,
            "photos_enabled": False,   # фотофиксация исключена решением заказчика
            "max_upload_mb": settings.max_upload_mb,
        },
    }


def _login_keys(payload: LoginIn, request: Request) -> tuple[str, str]:
    uname = (payload.username or "").strip()
    ip = request.client.host if request.client else "?"
    return f"login:user:{uname.lower()}", f"login:ip:{ip}"


@router.post("/login")
def login(payload: LoginIn, request: Request, response: Response, db: DbDep):
    from .. import rate_limit

    ukey, ikey = _login_keys(payload, request)
    # защита от перебора (этап B): блокировка после серии неудачных попыток
    if settings.login_rate_limit:
        window = settings.login_lockout_minutes * 60
        for key, limit in ((ukey, settings.login_max_attempts),
                           (ikey, settings.login_ip_max_attempts)):
            over, retry = rate_limit.blocked(key, limit, window)
            if over:
                write_audit(db, action="login_rate_limited", user=None, request=request,
                            detail={"username": payload.username,
                                    "scope": key.split(":")[1]})
                raise HTTPException(
                    status.HTTP_429_TOO_MANY_REQUESTS,
                    f"Слишком много неудачных попыток входа. "
                    f"Повторите через {max(retry // 60, 1)} мин.",
                    headers={"Retry-After": str(retry)})
    user = db.scalar(select(User).where(User.username == payload.username.strip().lower()))
    if user is None:
        user = db.scalar(select(User).where(User.username == payload.username.strip()))
    if user is None or not verify_password(payload.password, user.password_hash):
        if settings.login_rate_limit:
            rate_limit.register(ukey)
            rate_limit.register(ikey)
        write_audit(db, action="login_failed", user=user, request=request,
                    detail={"username": payload.username})
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Неверный логин или пароль")
    if not user.is_active:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Учётная запись отключена")
    rate_limit.reset(ukey)
    if payload.language is not None:
        user.language = payload.language

    # Шаг 2FA: при включённой у пользователя 2FA (или при обязательной для его роли,
    # если ещё не привязана) полный токен пока не выдаётся — только короткий challenge.
    if bool(user.totp_enabled):
        db.commit()
        return {
            "requires_2fa": True,
            "challenge_token": _create_challenge(user, "2fa"),
            "expires_in": settings.totp_challenge_ttl_minutes * 60,
        }
    required_roles = {r.strip() for r in (settings.require_2fa_roles or "").split(",") if r.strip()}
    if user.role in required_roles:
        db.commit()
        return {
            "requires_2fa_setup": True,
            "challenge_token": _create_challenge(user, "2fa_setup"),
            "expires_in": settings.totp_challenge_ttl_minutes * 60,
        }

    user.last_login_at = utcnow()
    db.commit()
    write_audit(db, action="login", user=user, request=request, entity="user", entity_id=user.id)
    data = _login_payload(db, user)
    response.set_cookie("veles_role", user.role, httponly=False, samesite="lax")
    return data


# --------------------------------------------------------------------------- #
# Двухфакторная аутентификация (TOTP + резервные коды)
# --------------------------------------------------------------------------- #
def _create_challenge(user: User, scope: str) -> str:
    return create_token(user.id, user.username, user.role, user.token_version or 0,
                        ttl_minutes=settings.totp_challenge_ttl_minutes, scope=scope)


def _user_from_challenge(db: Session, token: str,
                         allowed_scopes: tuple[str, ...] = ("2fa",)) -> User:
    try:
        data = decode_token(token)
    except HTTPException:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED,
                            "Время на подтверждение кода истекло. Войдите заново.")
    if data.get("scope") not in allowed_scopes:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Недействительный токен подтверждения")
    try:
        uid = int(data.get("sub"))
    except (TypeError, ValueError):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Недействительный токен подтверждения")
    user = db.get(User, uid)
    if (user is None or not user.is_active
            or type(data.get("ver")) is not int or data["ver"] != (user.token_version or 0)):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Сессия подтверждения недействительна")
    return user


def _resolve_2fa_actor(request: Request, creds: HTTPAuthorizationCredentials | None,
                       db: Session, challenge_token: str | None) -> tuple[User, bool]:
    """Вернуть (пользователь, via_challenge): по challenge-токену или по обычной сессии."""
    if challenge_token:
        return _user_from_challenge(db, challenge_token, ("2fa", "2fa_setup")), True
    return current_user(request, creds, db), False


def _2fa_rate_key(user: User) -> str:
    return f"2fa:user:{user.id}"


def _check_2fa_not_blocked(user: User, request: Request, db: Session) -> None:
    from .. import rate_limit

    over, retry = rate_limit.blocked(_2fa_rate_key(user), settings.totp_max_attempts,
                                     settings.totp_rate_window_seconds)
    if over:
        write_audit(db, action="2fa_rate_limited", user=user, request=request,
                    detail={}, entity="user", entity_id=user.id)
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            f"Слишком много неверных кодов. Повторите через {max(retry // 60, 1)} мин.",
            headers={"Retry-After": str(retry)})


def _register_2fa_failure(user: User, request: Request, db: Session, reason: str) -> None:
    from .. import rate_limit

    rate_limit.register(_2fa_rate_key(user))
    write_audit(db, action="2fa_failed", user=user, request=request,
                detail={"reason": reason}, entity="user", entity_id=user.id)


@router.post("/2fa/verify")
@custom_role_access
def verify_2fa(payload: TwoFactorChallengeIn, request: Request, response: Response, db: DbDep):
    """Второй шаг входа: проверка TOTP или одноразового резервного кода."""
    from .. import rate_limit

    user = _user_from_challenge(db, payload.challenge_token, ("2fa",))
    if not bool(user.totp_enabled) or not user.totp_secret:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Двухфакторная аутентификация не включена")
    _check_2fa_not_blocked(user, request, db)

    method = None
    step = totp_util.match_totp_step(user.totp_secret, payload.code, user.totp_last_step)
    if step is not None:
        user.totp_last_step = step
        method = "totp"
    else:
        remaining = totp_util.consume_recovery_code(user.totp_recovery_codes, payload.code)
        if remaining is not None:
            user.totp_recovery_codes = remaining
            method = "recovery"
            write_audit(db, action="2fa_recovery_used", user=user, request=request,
                        entity="user", entity_id=user.id)

    if method is None:
        db.commit()
        _register_2fa_failure(user, request, db, "bad_code")
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Неверный код подтверждения")

    rate_limit.reset(_2fa_rate_key(user))
    user.last_login_at = utcnow()
    db.commit()
    write_audit(db, action="login", user=user, request=request, entity="user", entity_id=user.id,
                detail={"2fa": method})
    data = _login_payload(db, user)
    response.set_cookie("veles_role", user.role, httponly=False, samesite="lax")
    return data


@router.post("/2fa/setup")
@custom_role_access
def setup_2fa(request: Request, db: DbDep, payload: TwoFactorSetupIn | None = None,
              creds: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)] = None):
    """Сгенерировать секрет и QR для привязки (пока 2FA не включена)."""
    challenge_token = payload.challenge_token if payload else None
    user, _ = _resolve_2fa_actor(request, creds, db, challenge_token)
    if bool(user.totp_enabled):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Двухфакторная аутентификация уже включена")
    secret = totp_util.generate_secret()
    user.totp_secret = secret
    user.totp_last_step = None
    db.commit()
    uri = totp_util.provisioning_uri(secret, user.username, settings.totp_issuer)
    return {"secret": secret, "otpauth_uri": uri, "qr_code": totp_util.qr_data_uri(uri)}


@router.post("/2fa/enable")
@custom_role_access
def enable_2fa(payload: TwoFactorEnableIn, request: Request, response: Response, db: DbDep,
               creds: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)] = None):
    """Подтвердить привязку кодом из приложения, включить 2FA и выдать резервные коды."""
    user, via_challenge = _resolve_2fa_actor(request, creds, db, payload.challenge_token)
    if bool(user.totp_enabled):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Двухфакторная аутентификация уже включена")
    if not user.totp_secret:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Сначала запросите QR-код для привязки")
    _check_2fa_not_blocked(user, request, db)

    step = totp_util.match_totp_step(user.totp_secret, payload.code, last_step=None)
    if step is None:
        _register_2fa_failure(user, request, db, "enable_bad_code")
        db.commit()
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Неверный код из приложения")

    user.totp_enabled = True
    user.totp_last_step = step
    plain_codes, hashed_codes = totp_util.generate_recovery_codes()
    user.totp_recovery_codes = json.dumps(hashed_codes)
    db.commit()
    write_audit(db, action="2fa_enabled", user=user, request=request, entity="user", entity_id=user.id)

    if via_challenge:
        # Сценарий принудительной настройки при входе: гасим challenge и старые сессии,
        # сразу выдаём полноценную сессию с обновлённым token_version.
        revoke_user_tokens(db, user.id)
        db.commit()
        session = _login_payload(db, user)
        response.set_cookie("veles_role", user.role, httponly=False, samesite="lax")
        return {"ok": True, "recovery_codes": plain_codes, "session": session}

    return {"ok": True, "recovery_codes": plain_codes, "two_factor_enabled": True}


@router.post("/2fa/disable")
@custom_role_access
def disable_2fa(payload: TwoFactorDisableIn, request: Request, db: DbDep,
                user: User = Depends(current_user)):
    """Отключить 2FA: требуются текущий пароль и код из приложения (или резервный)."""
    if not bool(user.totp_enabled) or not user.totp_secret:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Двухфакторная аутентификация не включена")
    if not verify_password(payload.password, user.password_hash):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Текущий пароль указан неверно")
    _check_2fa_not_blocked(user, request, db)

    ok = totp_util.match_totp_step(user.totp_secret, payload.code, last_step=None) is not None
    if not ok:
        remaining = totp_util.consume_recovery_code(user.totp_recovery_codes, payload.code)
        if remaining is not None:
            ok = True
    if not ok:
        _register_2fa_failure(user, request, db, "disable_bad_code")
        db.commit()
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Неверный код подтверждения")

    user.totp_secret = None
    user.totp_enabled = False
    user.totp_recovery_codes = None
    user.totp_last_step = None
    db.commit()
    write_audit(db, action="2fa_disabled", user=user, request=request, entity="user", entity_id=user.id)
    return {"ok": True, "two_factor_enabled": False}


@router.get("/me")
@custom_role_access
def me(db: DbDep, user=Depends(current_user)):
    role = db.get(AccessRole, user.role)
    d = full_user(user)
    d["role_title"] = role.title if role else ROLE_TITLES.get(user.role, user.role)
    d["work_mode"] = role_work_mode(user.role, role)
    d["landing"] = landing_for(db, user.role, role)
    return d


@router.patch("/me")
@custom_role_access
def patch_me(payload: ProfileIn, request: Request, db: DbDep, user=Depends(current_user)):
    data = payload.model_dump(exclude_unset=True, exclude_none=True)
    if is_foreman(user):
        data["ui_mode"] = "simple"
    for k, v in data.items():
        setattr(user, k, v)
    db.commit()
    write_audit(db, action="profile_update", user=user, request=request,
                entity="user", entity_id=user.id, detail=data)
    return {**full_user(user), "work_mode": user.work_mode}


@router.post("/change-password")
@custom_role_access
def change_password(payload: PasswordIn, request: Request, db: DbDep, user=Depends(current_user)):
    if not payload.current_password or not verify_password(payload.current_password, user.password_hash):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Текущий пароль указан неверно")
    user.password_hash = hash_password(payload.new_password)
    user.must_change_password = False
    revoke_user_tokens(db, user.id)
    db.commit()
    write_audit(db, action="password_change", user=user, request=request,
                entity="user", entity_id=user.id)
    return {"ok": True}


@router.post("/logout")
@custom_role_access
def logout(request: Request, db: DbDep, user=Depends(current_user)):
    revoke_user_tokens(db, user.id)
    db.commit()
    write_audit(db, action="logout", user=user, request=request, entity="user", entity_id=user.id)
    return {"ok": True}


# --------------------------------------------------------------------------- #
# центр уведомлений
# --------------------------------------------------------------------------- #
def _notif(n: Notification) -> dict:
    return {
        "id": n.id, "kind": n.kind, "title": n.title, "body": n.body, "link": n.link,
        "is_read": n.is_read, "created_at": n.created_at.isoformat() if n.created_at else None,
    }


@router.get("/notifications")
def list_notifications(db: DbDep, user=Depends(current_user), unread_only: bool = False,
                       limit: int = 100):
    q = select(Notification).where(Notification.user_id == user.id)
    if unread_only:
        q = q.where(Notification.is_read.is_(False))
    items = list(db.scalars(q.order_by(Notification.created_at.desc()).limit(min(limit, 500))).all())
    return {
        "items": [_notif(n) for n in items],
        "unread": len(db.scalars(select(Notification.id).where(
            Notification.user_id == user.id, Notification.is_read.is_(False))).all()),
    }


@router.post("/notifications/{nid}/read")
def read_notification(nid: int, db: DbDep, user=Depends(current_user)):
    n = db.get(Notification, nid)
    if not n or n.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Уведомление не найдено")
    n.is_read = True
    db.commit()
    return _notif(n)


@router.post("/notifications/read-all")
def read_all(db: DbDep, user=Depends(current_user)):
    db.execute(update(Notification)
               .where(Notification.user_id == user.id, Notification.is_read.is_(False))
               .values(is_read=True))
    db.commit()
    return {"ok": True, "unread": 0}


@router.delete("/notifications/{nid}")
def delete_notification(nid: int, db: DbDep, user=Depends(current_user)):
    n = db.get(Notification, nid)
    if not n or n.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Уведомление не найдено")
    db.delete(n)
    db.commit()
    return {"ok": True}
