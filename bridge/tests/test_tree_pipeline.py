from fastapi.testclient import TestClient
import pytest

from bridge_service.main import create_app
from bridge_service.openclaw_runner import BridgeTimeoutError
from bridge_service.tree_pipeline import sanitize_options


PAYLOAD = {
    "album": {"id": 1, "code": "КЖ-05", "name": "Тест"},
    "revision_id": 5,
    "sources": [{"id": 101, "work_ids": [11, 12]}, {"id": 102, "work_ids": [12]}],
    "works": [{"id": 11, "name": "Бетон", "unit": "м3"}, {"id": 12, "name": "Арматура", "unit": "т"}],
    "current_options": {},
    "locations": [{"id": 7, "name": "Ось 1", "code": "A"}],
}


def test_sanitize_options_filters_invalid_ids():
    answer = {
        "summary": "Проверка",
        "suggested_options": {
            "concrete_work_id": 999, "rebar_work_id": 12, "default_location_id": 777,
            "work_bindings": {"101": [11, 888, 11], "999": [12], "102": [11]},
        },
        "notes": ["п1", 5],
    }
    out = sanitize_options(answer, PAYLOAD["sources"], PAYLOAD["works"], PAYLOAD["locations"])
    s = out["suggested_options"]
    assert s["concrete_work_id"] is None and s["rebar_work_id"] == 12
    assert s["default_location_id"] is None
    # у источника 102 в work_ids только 12, значит 11 вырезается и пустой список допустим
    assert s["work_bindings"]["101"] == [11]
    assert "999" not in s["work_bindings"] and "102" not in s["work_bindings"]
    assert out["notes"] == ["п1"]


def test_tree_import_endpoint_and_errors(cfg):
    class FakeRunner:
        def __init__(self, fail=False): self.fail = fail
        def run_agent(self, job_dir, prompt, *, timeout=None, session_key=""):
            if self.fail:
                raise BridgeTimeoutError("timeout")
            return {"summary": "ok", "suggested_options": {
                "concrete_work_id": 11, "rebar_work_id": 999, "default_location_id": 7,
                "work_bindings": {"101": [11, 404]}}, "notes": []}

    class SlotRunner(FakeRunner):
        def cleanup_old_jobs(self): return 0
        def try_acquire_slot(self): return True
        def release_slot(self): pass

    app = create_app(cfg, runner=SlotRunner())
    with TestClient(app) as client:
        h = {"X-Bridge-Token": "test-token"}
        r = client.post("/v1/tree-import", json=PAYLOAD, headers=h)
        assert r.status_code == 200, r.text
        body = r.json()
        assert set(body) == {"summary", "suggested_options", "notes"}
        assert body["suggested_options"]["concrete_work_id"] == 11
        assert body["suggested_options"]["rebar_work_id"] is None
        assert body["suggested_options"]["default_location_id"] == 7
        assert body["suggested_options"]["work_bindings"] == {"101": [11]}

        assert client.post("/v1/tree-import", json={"album": {}}, headers=h).status_code == 422

    app2 = create_app(cfg, runner=SlotRunner(fail=True))
    with TestClient(app2) as client:
        r = client.post("/v1/tree-import", json=PAYLOAD, headers={"X-Bridge-Token": "test-token"})
        assert r.status_code == 504


def test_429_when_runner_busy(client_factory):
    class BusyRunner:
        def cleanup_old_jobs(self): return 0
        def get_active_jobs_count(self): return 1
        def openclaw_available(self): return True
        def try_acquire_slot(self): return False
        def release_slot(self): pass

    from bridge_service.config import BridgeConfig
    from bridge_service.main import create_app
    import tempfile
    cfg = BridgeConfig(token="test-token", workdir=tempfile.mkdtemp())
    client = TestClient(create_app(cfg, runner=BusyRunner()))
    h = {"X-Bridge-Token": "test-token"}
    r = client.post("/v1/tree-import", json=PAYLOAD, headers=h)
    assert r.status_code == 429 and r.headers.get("retry-after") == "60"
