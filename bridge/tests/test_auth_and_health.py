def test_health_requires_token(client_factory):
    client = client_factory()
    assert client.get("/health").status_code == 401
    assert client.get("/health", headers={"X-Bridge-Token": "wrong"}).status_code == 401
    r = client.get("/health", headers={"X-Bridge-Token": "test-token"})
    assert r.status_code == 200
    data = r.json()
    assert data["status"] == "ready" and data["service"] == "veles-openclaw-bridge"
    assert data["active_jobs"] == 0 and isinstance(data["openclaw_available"], bool)


def test_auth_required_on_post_endpoints(client_factory):
    client = client_factory()
    assert client.post("/v1/parse", files={"file": ("a.pdf", b"x")}).status_code == 401
    assert client.post("/v1/tree-import", json={}).status_code == 401
    headers = {"X-Bridge-Token": "wrong"}
    assert client.post("/v1/tree-import", json={}, headers=headers).status_code == 401
