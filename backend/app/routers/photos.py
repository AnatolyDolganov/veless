"""Архив фотофиксации.

Фотофиксация ИСКЛЮЧЕНА из веб-приложения решением заказчика: таблица
photos_archive сохранена как архив, UI и отчёты фото не содержат. Контур API
оставлен для совместимости с офлайн-очередью прежних версий и для архивных
выгрузок: действуют прежние правила — размер ≤ 10 МБ и блокировка отправки
скрытых работ без фото.
"""
from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, File, HTTPException, Request, Response, UploadFile, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..audit import write_audit
from ..config import settings
from ..database import get_db
from ..deps import get_or_404
from ..services.xlsx import content_disposition
from ..models import Photo, WorkFact
from ..security import current_user
from ..storage import get_storage

# DEPRECATED: фотофиксация исключена из веб-контура решением заказчика
# (Задача 5 этапа 3 — фиксация только через Telegram-бота). Архивное API
# оставлено для чтения истории photos_archive; запланированное удаление — 01.07.2027.
router = APIRouter(prefix="/photos", tags=["photos"], deprecated=True)
DbDep = Annotated[Session, Depends(get_db)]

NOTICE = ("Фотофиксация исключена из веб-приложения решением заказчика: "
          "таблица photos_archive сохранена как архив, UI и отчёты фото не содержат")
ALLOWED = {"image/jpeg", "image/png", "image/webp", "image/heic", "image/heif"}


@router.get("")
def list_photos(db: DbDep, user=Depends(current_user), fact_id: int | None = None,
                report_id: int | None = None):
    q = select(Photo)
    if fact_id:
        q = q.where(Photo.fact_id == fact_id)
    if report_id:
        q = q.where(Photo.report_id == report_id)
    items = list(db.scalars(q.order_by(Photo.id.desc()).limit(500)).all())
    return {
        "notice": NOTICE,
        "enabled_in_ui": False,
        "items": [{
            "id": p.id, "fact_id": p.fact_id, "report_id": p.report_id,
            "filename": p.filename, "size_bytes": p.size_bytes, "mime": p.mime,
            "caption": p.caption, "is_hidden_work": p.is_hidden_work,
            "archived": p.archived,
            "created_at": p.created_at.isoformat() if p.created_at else None,
            "created_by": p.created_by.full_name if p.created_by else None,
        } for p in items],
        "total": db.scalar(select(func.count(Photo.id))) or 0,
        "max_upload_mb": settings.max_upload_mb,
    }


def _detect_image_signature(data: bytes) -> tuple[str, str] | None:
    """Проверка магических байтов: возвращает (MIME, безопасное расширение)."""
    if data[:3] == b"\xff\xd8\xff":
        return ("image/jpeg", ".jpg")
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ("image/png", ".png")
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ("image/webp", ".webp")
    if data[4:8] == b"ftyp" and data[8:12] in (b"heic", b"heix"):
        return ("image/heic", ".heic")
    return None


@router.post("", status_code=status.HTTP_201_CREATED)
async def upload_photo(request: Request, db: DbDep, user=Depends(current_user),
                       fact_id: int | None = None, report_id: int | None = None,
                       caption: str | None = None, is_hidden_work: bool = False,
                       file: UploadFile = File(...)):
    """Загрузка в архив (валидация размера ≤ 10 МБ сохранена)."""
    data = await file.read()
    if len(data) > settings.max_upload_mb * 1024 * 1024:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                            f"Файл больше {settings.max_upload_mb} МБ")
    if file.content_type and file.content_type not in ALLOWED:
        raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                            f"Недопустимый тип файла: {file.content_type}")
    sig = _detect_image_signature(data)
    if sig is None:
        raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                            "Файл не является изображением JPEG/PNG/WebP/HEIC")
    verified_mime, safe_ext = sig
    fact = get_or_404(db, WorkFact, fact_id, "Факт") if fact_id else None
    if fact and fact.is_hidden and not is_hidden_work:
        is_hidden_work = True
    storage = get_storage()
    key = storage.put(data, ext=safe_ext)
    p = Photo(fact_id=fact.id if fact else None, report_id=report_id,
              filename=file.filename or key, storage_key=key, size_bytes=len(data),
              mime=verified_mime, caption=caption, is_hidden_work=is_hidden_work,
              archived=True, created_by_id=user.id)
    db.add(p)
    db.commit()
    db.refresh(p)
    write_audit(db, action="photo_archive_upload", user=user, request=request,
                entity="photo", entity_id=p.id, detail={"size": len(data)})
    return {"id": p.id, "storage_key": key, "size_bytes": len(data), "notice": NOTICE}


@router.get("/{pid}")
def download_photo(pid: int, db: DbDep, user=Depends(current_user)):
    p = get_or_404(db, Photo, pid, "Фото")
    data = get_storage().get(p.storage_key)
    return Response(data, media_type=p.mime or "application/octet-stream",
                    headers=content_disposition(p.filename or f"photo_{p.id}.jpg"))


@router.get("/hidden-works/check")
def hidden_works_check(report_id: int, db: DbDep, user=Depends(current_user)):
    """Правило этапа 1: скрытые работы без фото не отправляются (для архивного контура)."""
    from ..models import ShiftWorkItem

    items = list(db.scalars(select(ShiftWorkItem).where(
        ShiftWorkItem.report_id == report_id, ShiftWorkItem.is_hidden.is_(True))).all())
    problems = []
    for it in items:
        if it.fact_id:
            photos = db.scalar(select(func.count(Photo.id)).where(Photo.fact_id == it.fact_id)) or 0
            if photos == 0:
                problems.append({"work_item_id": it.id,
                                 "work_type": it.work_type.name if it.work_type else None,
                                 "error": "скрытые работы без фотофиксации"})
    return {
        "report_id": report_id, "hidden_items": len(items), "problems": problems,
        "blocking": bool(problems),
        "notice": NOTICE + "; проверка сохранена для архивного контура",
    }
