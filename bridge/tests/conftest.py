import shutil
import pytest

from bridge_service.config import BridgeConfig
from bridge_service.openclaw_runner import OpenClawRunner


@pytest.fixture
def cfg(tmp_path):
    return BridgeConfig(token="test-token", workdir=tmp_path / "jobs",
                        node_bin=shutil.which("node") or "node", max_concurrent_jobs=1)


@pytest.fixture
def client_factory(tmp_path):
    from fastapi.testclient import TestClient
    from bridge_service.main import create_app

    def make(*, token="test-token", runner=None, max_jobs=1):
        c = BridgeConfig(token=token, workdir=tmp_path / f"jobs_{len(list(tmp_path.glob('jobs_*')))}",
                         node_bin=shutil.which("node") or "node", max_concurrent_jobs=max_jobs)
        app = create_app(c, runner=runner)
        return TestClient(app)

    return make
