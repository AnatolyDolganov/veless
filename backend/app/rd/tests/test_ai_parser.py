import asyncio
from base64 import b64encode, urlsafe_b64decode
from hashlib import sha256
import json
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pymupdf
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.rd import ai_ssh, repository as rd, worker
from app.rd.router import router
from app.rd.schemas import Document, Provenance, Sheet, Stamp
from app.security import current_user

AGENT = "/rd/ai-parser-settings"
HOST_KEY = "ssh-ed25519 " + b64encode(b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20" + bytes(32)).decode()
SETTINGS = {"address": "192.0.2.15", "port": 2222, "username": "rd_agent",
            "host_key": HOST_KEY, "timeout_seconds": 20, "enabled": True}


@pytest.fixture
def pdf_bytes():
    with pymupdf.open() as pdf:
        pdf.new_page(width=300, height=400)
        return pdf.tobytes()


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setenv("RD_DATA_DIR", str(tmp_path))
    app = FastAPI()
    app.include_router(router)
    user = SimpleNamespace(id=1, effective_role="admin")
    app.dependency_overrides[current_user] = lambda: user
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)

    def catalog():
        with Session(engine, autoflush=False) as db:
            yield db

    app.dependency_overrides[get_db] = catalog
    with TestClient(app) as client:
        yield client, user
    engine.dispose()


def enable(client):
    assert client.post(AGENT + "/key").is_success
    return client.put(AGENT, json=SETTINGS)


def upload(client, pdf_bytes):
    response = client.post("/rd/documents", files={"file": ("Альбом.pdf", pdf_bytes, "application/pdf")})
    assert response.status_code == 202, response.text
    return "/rd/revisions/" + str(response.json()["revision_id"])


def response_payload(pdf_bytes):
    return {
        "file_sha256": sha256(pdf_bytes).hexdigest(), "cipher_norm": "КЖ-9", "revision": "01",
        "sheets": [{
            "sheet_no": 1, "page_index": 0, "width_pt": 1, "height_pt": 1,
            "stamp": {"cipher": "КЖ-9", "cipher_norm": "КЖ-9", "sheet_no": 1, "revision": "01",
                      "title": "Первый лист", "prov": {"page": 0}},
            "tables": [{
                "kind": "spec_rebar", "title_raw": "Спецификация", "prov": {"page": 0},
                "rows": [{"pos": "1", "name": "Деталь ИИ", "qty": "2", "verified": True,
                          "prov": {"page": 0, "source": "manual", "bbox": [1, 1, 100, 50]}}],
            }],
        }],
    }


def test_settings_and_key_are_admin_only(api):
    client, user = api
    rd.initialize(rd.root())
    with rd.connection(write=True) as db:
        # An enabled HTTPS configuration from the previous version must not auto-enable SSH.
        db.execute("CREATE TABLE rd_ai_parser_settings(id INTEGER PRIMARY KEY, agent_url TEXT, timeout_seconds INTEGER)")
        db.execute("INSERT INTO rd_ai_parser_settings VALUES (1, ?, 45)", ("https://old.example.invalid",))
    initial = client.get(AGENT)
    assert initial.headers["cache-control"] == "no-store"
    assert initial.json() == {**ai_ssh.Settings().model_dump(), "public_key": None}
    user.effective_role = "engineer"
    assert client.get(AGENT).status_code == 403
    assert client.put(AGENT, json=SETTINGS).status_code == 403
    assert client.post(AGENT + "/key").status_code == 403
    assert client.post(AGENT + "/check", json=SETTINGS).status_code == 403
    user.effective_role = "admin"
    assert client.put(AGENT, json=SETTINGS).status_code == 422  # No client identity.
    for invalid in ({"address": "https://agent.example"}, {"address": "invalid.example"},
                    {"address": "fe80::1%eth0"}, {"port": 65536}, {"username": "rd;foo"},
                    {"host_key": "ssh-ed25519 invalid"}):
        assert client.put(AGENT, json={**SETTINGS, **invalid}).status_code == 422

    settings = enable(client).json()
    assert settings["enabled"] and settings["public_key"].startswith("ssh-ed25519 ")
    identity = ai_ssh.identity(rd.root())
    assert (identity.stat().st_mode & 0o777) == 0o600
    assert client.post(AGENT + "/key").json() == {"public_key": settings["public_key"]}
    assert client.get(AGENT).json() == settings
    assert "PRIVATE KEY" not in str(settings)


def test_agent_receives_pdf_after_health_and_result_requires_review(api, monkeypatch, pdf_bytes):
    client, _ = api
    assert enable(client).is_success
    calls = []

    async def ssh(args, *, stdin, limit, timeout):
        assert args[-2] == SETTINGS["address"]
        assert args[args.index("-p") + 1] == "2222"
        assert args[args.index("-l") + 1] == "rd_agent"
        assert "StrictHostKeyChecking=yes" in args
        known_hosts = next(opt.split("=", 1)[1] for opt in args if opt.startswith("UserKnownHostsFile="))
        with open(known_hosts, encoding="ascii") as known:
            assert known.read() == f"rd-ai-agent {HOST_KEY}\n"
        if args[-1] == "rd-ai-v1 health":
            calls.append("health")
            assert stdin == asyncio.subprocess.DEVNULL
            return b"ready\n"
        calls.append("parse")
        version, command, digest, filename = args[-1].split()
        assert (version, command, digest) == ("rd-ai-v1", "parse", sha256(pdf_bytes).hexdigest())
        assert urlsafe_b64decode(filename).decode() == "Альбом.pdf"
        assert stdin.read() == pdf_bytes
        return json.dumps(response_payload(pdf_bytes)).encode()

    monkeypatch.setattr(ai_ssh, "run_ssh", ssh)
    assert client.post(AGENT + "/check", json={**SETTINGS, "enabled": False}).json() == {"ready": True}
    assert calls == ["health"]
    calls.clear()
    revision = upload(client, pdf_bytes)
    assert not calls  # The upload API only queues work.
    assert worker.run_next()
    assert calls == ["health", "parse"]
    assert client.get(revision).json()["status"] == "review"
    assert client.post(revision + "/commit").status_code == 409
    sheet, = client.get(revision + "/sheets").json()
    assert (sheet["width_pt"], sheet["height_pt"], sheet["accepted"]) == (300, 400, 0)
    with rd.connection() as db:
        table, = rd.sheet_tables(db, sheet["id"])
    item, = table["rows"]
    assert item["name"] == "Деталь ИИ"
    assert item["prov"]["source"] == "llm" and not item["verified"]
    assert rd.preview_path(sha256(pdf_bytes).hexdigest(), 0).is_file()
    accept = f"/rd/sheets/{sheet['id']}/accept"
    assert client.post(accept).status_code == 409
    assert client.post(f"/rd/items/{item['id']}/verify").is_success
    assert client.post(accept).is_success
    assert client.post(revision + "/commit").json()["status"] == "committed"


@pytest.mark.parametrize(("case", "expected"), [
    ("disabled", []), ("missing_key", []),
    ("unavailable", ["health"]), ("wrong_host_key", ["health"]),
    ("not_ready", ["health"]), ("timeout", ["health", "parse"]),
    ("wrong_digest", ["health", "parse"]), ("missing_sheet", ["health", "parse"]),
])
def test_fallback_to_standard_parser(api, monkeypatch, pdf_bytes, case, expected):
    client, _ = api
    if case != "disabled":
        assert enable(client).is_success
    if case == "missing_key":
        ai_ssh.identity(rd.root()).unlink()

    calls = []
    result = response_payload(pdf_bytes)

    async def ssh(args, *, stdin, limit, timeout):
        command = args[-1].split()[1]
        calls.append(command)
        if command == "health":
            assert stdin == asyncio.subprocess.DEVNULL
            if case in ("unavailable", "wrong_host_key"):
                raise OSError("SSH failed")
            if case == "not_ready":
                return b"busy\n"
            return b"ready\n"
        if case == "timeout":
            raise TimeoutError
        if case == "wrong_digest":
            result["file_sha256"] = "1" * 64
        if case == "missing_sheet":
            result["sheets"][0]["page_index"] = 1
        return json.dumps(result).encode()

    monkeypatch.setattr(ai_ssh, "run_ssh", ssh)
    fallback = []

    def standard_parser(path, *, filename, file_sha256, progress, render, **_):
        fallback.append(path.read_bytes())
        stamp = Stamp(cipher="КЖ-9", cipher_norm="КЖ-9", sheet_no=1, title="Стандартный",
                      prov=Provenance(page=0))
        progress(1, 1)
        return Document(file_sha256=file_sha256, filename=filename, cipher_norm="КЖ-9", revision="00",
                        sheets=[Sheet(sheet_no=1, page_index=0, width_pt=300, height_pt=400, stamp=stamp)])

    monkeypatch.setattr(worker, "parse_document", standard_parser)
    revision = upload(client, pdf_bytes)
    assert worker.run_next()
    assert calls == expected
    assert fallback == [pdf_bytes]
    assert client.get(revision).json()["status"] == "review"
    sheet, = client.get(revision + "/sheets").json()
    assert sheet["title"] == "Стандартный"


def test_ssh_process_limits_stdout_and_time():
    import sys

    async def check():
        with pytest.raises(ValueError, match="exceeds size limit"):
            await ai_ssh.run_ssh(
                [sys.executable, "-c", "import os; os.write(1, b'X' * 1000000)"],
                stdin=asyncio.subprocess.DEVNULL, limit=20, timeout=2,
            )
        with pytest.raises(TimeoutError):
            await ai_ssh.run_ssh(
                [sys.executable, "-c", "import time; time.sleep(30)"],
                stdin=asyncio.subprocess.DEVNULL, limit=20, timeout=0.1,
            )

    asyncio.run(check())
