from hashlib import sha256

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.models import AccessRole, AlbumRdPublication, DrawingAlbum, Site, User
from app.rd.repository import pdf_path
from app.routers.work_places import router
from app.security import create_token


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv('RD_DATA_DIR', str(tmp_path))
    engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    content = b'%PDF-1.4\nfirst approved revision\n%%EOF'
    digest = sha256(content).hexdigest()
    path = pdf_path(digest)
    path.parent.mkdir(parents=True)
    path.write_bytes(content)
    with Session(engine) as db:
        db.add(Site(id=1, name='Площадка'))
        db.add_all([DrawingAlbum(id=1, site_id=1, code='КЖ-1'), DrawingAlbum(id=2, site_id=1, code='КЖ-2')])
        db.add(AlbumRdPublication(album_id=1, cipher_norm='КЖ-1', file_sha256=digest,
                                  revision='01', options={}, managed=[]))
        for i, role in enumerate(('foreman', 'engineer', 'admin', 'observer'), 1):
            db.add(AccessRole(code=role, title=role, permissions=[], page_modes={}, base_role=None))
            db.add(User(id=i, username=role, full_name=role, password_hash='unused', role=role))
        db.commit()
    app = FastAPI()
    app.include_router(router, prefix='/api')
    def local_db():
        with Session(engine) as db:
            yield db
    app.dependency_overrides[get_db] = local_db
    with TestClient(app) as client:
        yield client, engine, content, path
    engine.dispose()


def headers(role):
    user_id = {'foreman': 1, 'engineer': 2, 'admin': 3, 'observer': 4}[role]
    return {'Authorization': 'Bearer ' + create_token(user_id, role, role, 0)}


def test_download_tracks_applied_publication_and_enforces_access(env):
    client, engine, content, path = env
    url = '/api/work-places/albums/1/rd-pdf'
    assert client.get(url).status_code == 401
    for role in ('foreman', 'engineer', 'admin'):
        response = client.get(url, headers=headers(role))
        assert response.status_code == 200
        assert response.content == content
        assert response.headers['content-type'] == 'application/pdf'
        assert response.headers['content-disposition'].startswith('attachment;')
        assert response.headers['cache-control'] == 'private, no-store'
    assert client.get(url, headers=headers('observer')).status_code == 403
    assert client.get('/api/work-places/albums/2/rd-pdf', headers=headers('foreman')).status_code == 404
    assert client.get('/api/work-places/albums/99/rd-pdf', headers=headers('foreman')).status_code == 404
    assert client.patch('/api/work-places/albums/1', headers=headers('foreman'),
                        json={'code': 'CHANGED'}).status_code == 403
    with Session(engine) as db:
        db.get(AccessRole, 'foreman').page_modes = {'/structure': 'closed'}
        db.commit()
    assert client.get(url, headers=headers('foreman')).status_code == 403
    assert client.get('/api/object-tree?with_stats=false&include_rd_pdf=true',
                      headers=headers('foreman')).status_code == 403
    with Session(engine) as db:
        db.get(AccessRole, 'observer').page_modes = {'/structure': 'menu'}
        db.commit()
    assert client.get(url, headers=headers('observer')).content == content
    path.unlink()
    assert client.get(url, headers=headers('admin')).status_code == 404


def test_tree_identifies_applied_revision_without_work_statistics(env):
    client, engine, content, path = env
    response = client.get('/api/object-tree', params={'with_stats': 'false', 'include_rd_pdf': 'true'},
                          headers=headers('foreman'))
    assert response.status_code == 200
    nodes = {node['id']: node for node in response.json()['unattached']}
    assert nodes[1]['has_rd_pdf'] and nodes[1]['rd_pdf_revision'] == '01'
    assert not nodes[2]['has_rd_pdf']
    assert 'boq_lines' not in nodes[1]
    replacement = b'%PDF-1.4\nreplacement\n%%EOF'
    digest = sha256(replacement).hexdigest()
    other = pdf_path(digest)
    other.parent.mkdir(parents=True, exist_ok=True)
    other.write_bytes(replacement)
    with Session(engine) as db:
        publication = db.get(AlbumRdPublication, 1)
        publication.file_sha256 = digest
        publication.revision = '02'
        db.commit()
    assert client.get('/api/work-places/albums/1/rd-pdf', headers=headers('foreman')).content == replacement
