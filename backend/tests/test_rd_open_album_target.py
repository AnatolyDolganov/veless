from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.database import Base
from app.models import (
    AlbumRdPublication, DrawingAlbum, Section, Site, WorkLocation,
)
from app.services import rd_album_import as imp

CIPHER = "ТСТ09-09999-001-КЖ-00-РД"


@pytest.fixture
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(Site(id=1, name="Объект"))
        session.add(Section(id=13, site_id=1, name="Подпорные стены"))
        session.add_all([
            DrawingAlbum(id=1, site_id=1, section_id=13, code="КЖ-00", kind="КЖ"),
            DrawingAlbum(id=2, site_id=1, section_id=13, code="ТСТ-09 09999-001-КЖ-00-РД", kind="КЖ"),
            DrawingAlbum(id=3, site_id=1, code="КЖ-99", kind="КЖ"),
            DrawingAlbum(id=4, site_id=1, section_id=13, code="АР-01", kind="АР"),
        ])
        session.add(WorkLocation(id=50, site_id=1, section_id=13, kind="area", name="Точка А"))
        session.add(WorkLocation(id=51, site_id=1, section_id=13, kind="area", name="Точка Б"))
        session.commit()
        yield session
    engine.dispose()


def _record():
    return {"cipher_norm": CIPHER, "revision": "00", "stamp_section": None}


def test_open_album_is_target_even_when_short_code_matches_neighbor(db):
    a1, a2 = db.get(DrawingAlbum, 1), db.get(DrawingAlbum, 2)
    assert len(imp.candidates(db, 1, CIPHER)) == 2  # ambiguous by search, explicit target wins
    imp.validate_target(db, a1, _record())
    imp.validate_target(db, a2, _record())


def test_unrelated_album_cipher_still_rejected(db):
    with pytest.raises(HTTPException) as err:
        imp.validate_target(db, db.get(DrawingAlbum, 3), _record())
    assert err.value.status_code == 409


def test_compilation_already_linked_to_other_album_is_blocked(db):
    db.add(AlbumRdPublication(album_id=1, cipher_norm=CIPHER, file_sha256="0" * 64,
                              revision="00", options={}, managed=[]))
    db.commit()
    with pytest.raises(HTTPException) as err:
        imp.validate_target(db, db.get(DrawingAlbum, 2), _record())
    assert err.value.status_code == 409


def test_kj_default_location_is_album_not_random_section_point(db):
    a_kj = db.get(DrawingAlbum, 1)
    opts = imp.ImportOptions()
    pub = SimpleNamespace(options={}, file_sha256="f" * 64, cipher_norm="ДРУГОЙ-ШИФР")
    # КЖ: без явного выбора место работ — сам альбом РД (location_id не подменяется точкой секции).
    assert imp.resolve_default_location(db, a_kj, opts, None, _record()) is None
    # Явно выбранное пользователем место из справочника сохраняется.
    assert imp.resolve_default_location(
        db, a_kj, imp.ImportOptions(default_location_id=51), pub, _record()) == 51
    # Не-КЖ альбомы сохраняют прежний fallback на место секции.
    a_ar = db.get(DrawingAlbum, 4)
    assert imp.resolve_default_location(db, a_ar, opts, None, _record()) == 50
