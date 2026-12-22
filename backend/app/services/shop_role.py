"""Explicit workshop assignment with compatibility for older accounts."""
from sqlalchemy import and_, or_

from ..models import User


def is_shop_foreman(user: User) -> bool:
    if user.is_shop_foreman is not None:
        return bool(user.is_shop_foreman)
    return str(user.code or "").startswith("ЦЕХ")


def shop_foreman_filter():
    return or_(User.is_shop_foreman.is_(True),
               and_(User.is_shop_foreman.is_(None), User.code.like("ЦЕХ%")))

