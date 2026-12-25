"""Public display names and administrator-only editing."""
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, field_validator
from sqlalchemy.orm import Session

from ..audit import write_audit
from ..database import get_db
from ..models import DisplayBranding, User
from ..page_access import lock_access
from ..security import ADMIN, require_roles

router = APIRouter(tags=['branding'])
DEFAULT_TITLE = 'Аэровокзальный комплекс «Аэропорт Горно-Алтайск»'
DEFAULT_SHORT_TITLE = 'ОП Горно-Алтайск · Аэропорт'


class BrandingIn(BaseModel):
    title: str
    short_title: str
    revision: int

    @field_validator('title', 'short_title')
    @classmethod
    def valid_name(cls, value):
        value = value.strip()
        if not value or len(value) > 255 or any(ord(c) < 32 or ord(c) == 127 for c in value):
            raise ValueError('Введите название от 1 до 255 символов без управляющих символов')
        return value


def branding_data(row):
    return {'title': row.title if row else DEFAULT_TITLE,
            'short_title': row.short_title if row else DEFAULT_SHORT_TITLE,
            'revision': row.revision if row else 0, 'custom': row is not None}


@router.get('/branding')
def get_branding(response: Response, db: Annotated[Session, Depends(get_db)]):
    response.headers['Cache-Control'] = 'no-cache'
    return branding_data(db.get(DisplayBranding, 1))


@router.put('/admin/branding')
def update_branding(payload: BrandingIn, request: Request, db: Annotated[Session, Depends(get_db)],
                    admin: Annotated[User, Depends(require_roles(ADMIN))]):
    lock_access(db, admin)
    row = db.get(DisplayBranding, 1)
    before = branding_data(row)
    if payload.revision != before['revision']:
        raise HTTPException(409, 'Названия уже изменены другим администратором. Обновите страницу.')
    if row is None:
        row = DisplayBranding(id=1, revision=0)
        db.add(row)
    row.title, row.short_title = payload.title, payload.short_title
    row.revision += 1
    after = branding_data(row)
    write_audit(db, action='branding_update', user=admin, request=request, entity='branding',
                entity_id=1, detail={'before': before, 'after': after}, commit=False)
    db.commit()
    return after
