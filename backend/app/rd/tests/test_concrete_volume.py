from decimal import Decimal
from io import BytesIO
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from app.rd import repository as rd
from app.rd.concrete_volume import candidates, reconciliation
from app.rd.router import edited, router
from app.rd.schemas import DetailSketch, Provenance, SpecRow, Stamp
from app.security import current_user
from app.services.rd_album_import import eligible_rows, source_rows, work_sources


def make_row(**values):
    return SpecRow(pos="Км3.2", name="Колонна", qty=5, unit="шт", volume_m3=Decimal("5.81"),
                   uncertain=True, volume_needs_basis=True, prov=Provenance(page=3), **values).model_dump(mode="json")


def test_confirmed_unit_volume_flows_to_classless_work():
    before = make_row()
    item = edited(before, {"volume_basis": "per_unit", "volume_basis_reason": "Лист 2", "uncertain": False}, before["prov"])
    assert item.volume_unit_m3 == Decimal("5.81")
    assert item.volume_total_m3 == Decimal("29.05")
    row = {**item.model_dump(mode="json"), "id": 1, "table_id": 2}
    source = [(2, "spec_concrete", row)]
    constructions, materials, excluded = source_rows(source)
    assert not materials and excluded["missing_material"] == 1
    specs = work_sources({"tables": [{"id": 2, "kind": "spec_concrete"}]}, source, materials, constructions)
    assert specs[2]["parts"] == [("км3.2", 1, Decimal("29.05"))]
    assert edited(item.model_dump(mode="json"), {"qty": "6"}, item.prov.model_dump()).volume_total_m3 == Decimal("34.86")
    cleared = edited(item.model_dump(mode="json"), {"volume_basis": None, "uncertain": False}, item.prov.model_dump())
    assert cleared.uncertain and cleared.volume_needs_basis and cleared.volume_total_m3 is None


def test_unconfirmed_or_invalid_values_do_not_enter_plan():
    before = {**make_row(), "id": 1, "table_id": 2, "verified": True, "uncertain": False}
    assert list(eligible_rows([(2, "spec_concrete", before)])) == []
    for changes in ({"volume_basis": "per_unit"},
                    {"volume_basis": "per_unit", "volume_basis_reason": "лист", "qty": "0"},
                    {"volume_basis": "per_unit", "volume_basis_reason": "лист", "qty": "2.5"}):
        with pytest.raises(HTTPException):
            edited(before, changes, before["prov"])
    total = edited(before, {"volume_basis": "total", "volume_basis_reason": "лист"}, before["prov"])
    assert total.volume_total_m3 == Decimal("5.81") and total.volume_unit_m3 is None


def test_reconciliation_distinguishes_incomplete_from_mismatch():
    row = {**make_row(), "id": 1, "sheet_id": 4, "table_id": 2, "verified": True}
    ref = {"pos": "Колонны<варианты>", "volume_m3": "25"}
    source = [(2, "spec_concrete", row), (1, "vrs", ref)]
    assert len(candidates(source)) == 1
    assert reconciliation(source)[0]["difference"] is None
    confirmed = edited(row, {"volume_basis": "per_unit", "volume_basis_reason": "лист", "uncertain": False}, row["prov"])
    source[0] = (2, "spec_concrete", confirmed.model_dump(mode="json"))
    assert Decimal(reconciliation(source)[0]["difference"]) == Decimal("4.05")


def test_published_revision_copy_preserves_original_and_edits(tmp_path, monkeypatch):
    monkeypatch.setenv("RD_DATA_DIR", str(tmp_path))
    rd.initialize(tmp_path)
    app = FastAPI()
    app.include_router(router, prefix="/api")
    app.dependency_overrides[current_user] = lambda: SimpleNamespace(id=42, effective_role="engineer")
    with rd.connection(tmp_path, write=True) as db:
        db.execute("INSERT INTO rd_document(id,cipher_norm,cipher_raw) VALUES(1,'КЖ-31','КЖ-31')")
        db.execute("INSERT INTO rd_revision(id,document_id,revision,filename,file_sha256,status) VALUES(1,1,'01','sample.pdf','test','committed')")
        stamp = Stamp(cipher="КЖ-31", cipher_norm="КЖ-31", sheet_no=2, title="", prov=Provenance(page=3)).model_dump_json()
        db.execute("INSERT INTO rd_sheet(id,revision_id,sheet_no,page_index,width_pt,height_pt,stamp_json,notes_json,accepted) VALUES(1,1,2,3,100,100,?,'[]',1)", (stamp,))
        db.execute("INSERT INTO rd_table(id,sheet_id,kind,title_raw,bbox,ord) VALUES(1,1,'spec_concrete','Таблица','null',0)")
        row = SpecRow.model_validate(make_row())
        row.verified = True
        # Older saved revisions can lack the new ambiguity flag entirely.
        row.volume_needs_basis = False
        row.uncertain = False
        row.note = 'Ранее проверенное примечание'
        rd.save_item(db, 1, 1, row)
        rd.audit(db, 1, 42, 'edit_item', 1, after={'note': row.note})
        detail = DetailSketch(pos='Д1', params={'A': '100'}, prov=Provenance(page=3, bbox=(1, 1, 5, 5)))
        did = db.execute("INSERT INTO rd_detail(id,sheet_id,table_id,pos,variant_idx,payload_json) VALUES(1,1,1,'Д1',0,?)",
                         (detail.model_dump_json(),)).lastrowid
        rd.link_sketch(db, 1, did, (1, 1, 5, 5), b'sketch')
    with TestClient(app) as api:
        inventory = api.get('/api/rd/concrete-volume-candidates').raise_for_status().json()
        assert inventory[0]['positions'][0]['pos'] == 'Км3.2'
        response = api.post('/api/rd/revisions/1/volume-draft')
        assert response.status_code == 201, response.text
        draft = response.json()['revision_id']
        assert api.post('/api/rd/revisions/1/volume-draft').status_code == 409
        sheet_id = api.get(f'/api/rd/revisions/{draft}/sheets').raise_for_status().json()[0]['id']
        item = api.get(f'/api/rd/sheets/{sheet_id}/items').raise_for_status().json()['tables'][0]['rows'][0]
        assert item['volume_needs_basis'] and item['uncertain']
        assert list(eligible_rows([(2, 'spec_concrete', item)])) == []
        changed = api.patch(f'/api/rd/items/{item["id"]}', json={'volume_basis': 'per_unit',
                            'volume_basis_reason': 'Лист 2', 'uncertain': False}).raise_for_status().json()
        assert Decimal(changed['volume_total_m3']) == Decimal('29.05')
        exported = api.get(f'/api/rd/revisions/{draft}/export.xlsx').raise_for_status().content
        sheet_data = load_workbook(BytesIO(exported), data_only=True)['Бетон']
        assert sheet_data['M2'].value == 29.05
        assert sheet_data['Z2'].value == 5.81
    with rd.connection(tmp_path) as db:
        original = rd.sheet_tables(db, 1)[0]['rows'][0]
        sheet = rd.sheets(db, draft)[0]
        copied = rd.sheet_tables(db, sheet['id'])[0]['rows'][0]
        assert original['volume_m3'] == copied['volume_m3'] == '5.81'
        assert not original['volume_needs_basis'] and not original['uncertain']
        assert original['note'] == copied['note'] == 'Ранее проверенное примечание'
        assert original.get('volume_basis') is None and copied['volume_basis'] == 'per_unit'
        assert original['verified'] and copied['verified'] and not sheet['accepted']
        assert db.execute("SELECT count(*) FROM rd_audit WHERE revision_id=? AND action='create_volume_draft'", (draft,)).fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM rd_audit WHERE revision_id=? AND action='edit_item'", (draft,)).fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM rd_audit WHERE revision_id=1 AND action='edit_item'").fetchone()[0] == 1
        assert db.execute("SELECT webp FROM rd_sketch_image WHERE sheet_id=?", (sheet['id'],)).fetchone()[0] == b'sketch'
        assert rd.sheet_tables(db, sheet['id'])[0]['details'][0]['has_image']


def test_editing_concrete_quantity_requires_basis(tmp_path, monkeypatch):
    monkeypatch.setenv('RD_DATA_DIR', str(tmp_path))
    rd.initialize(tmp_path)
    app = FastAPI()
    app.include_router(router, prefix='/api')
    app.dependency_overrides[current_user] = lambda: SimpleNamespace(id=42, effective_role='engineer')
    with rd.connection(tmp_path, write=True) as db:
        db.execute("INSERT INTO rd_document(id,cipher_norm,cipher_raw) VALUES(1,'КЖ-31','КЖ-31')")
        db.execute("INSERT INTO rd_revision(id,document_id,revision,filename,file_sha256,status) VALUES(1,1,'01','sample.pdf','test','review')")
        stamp = Stamp(cipher='КЖ-31', cipher_norm='КЖ-31', sheet_no=2, title='', prov=Provenance(page=3)).model_dump_json()
        db.execute("INSERT INTO rd_sheet(id,revision_id,sheet_no,page_index,width_pt,height_pt,stamp_json,notes_json) VALUES(1,1,2,3,100,100,?,'[]')", (stamp,))
        db.execute("INSERT INTO rd_table(id,sheet_id,kind,title_raw,bbox,ord) VALUES(1,1,'spec_concrete','Таблица','null',0)")
        rd.save_item(db, 1, 1, SpecRow(pos='Км3.2', name='Колонна', unit='шт', volume_m3=Decimal('5.81'), prov=Provenance(page=3)))
    with TestClient(app) as api:
        item = api.patch('/api/rd/items/1', json={'qty': '5', 'uncertain': False}).raise_for_status().json()
        assert item['verified'] and item['volume_needs_basis'] and item['uncertain']
        assert list(eligible_rows([(2, 'spec_concrete', item)])) == []
