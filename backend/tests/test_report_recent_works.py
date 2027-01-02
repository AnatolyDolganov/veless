"""Недавние виды работ прораба для мобильного подбора из каталога."""
from datetime import date

from test_report_place_construction import _report, _setup


def test_report_catalog_returns_foreman_recent_work_types_in_recency_order():
    engine, client, _current = _setup()
    try:
        older = _report(engine, date(2026, 12, 1))
        newer = _report(engine, date(2026, 12, 2))
        for rid, wt in ((older, 1), (newer, 3), (newer, 2)):
            response = client.post(f"/api/reports/{rid}/work-items", json={
                "work_type_id": wt, "volume": 2, "status": "done",
            })
            assert response.status_code == 201, response.text

        response = client.get(f"/api/reports/{newer}/catalog")
        assert response.status_code == 200, response.text
        assert response.json()["recent_work_type_ids"][:3] == [2, 3, 1]
    finally:
        engine.dispose()
