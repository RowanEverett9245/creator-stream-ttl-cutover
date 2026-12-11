import httpx
from fastapi.testclient import TestClient

from media_cutover import DnsControl, create_service


def rehearsal():
    clock = [1000]
    writes = []

    def api(request):
        assert request.headers["Authorization"].startswith("Bearer ")
        assert request.url.path.startswith("/v1/dns/")
        if request.url.path.endswith("/domain/get"):
            assert request.url.params["domain"] == "example.com"
            data = {"zone_id": "zone-demo"}
        elif request.url.path.endswith("/record/list"):
            assert request.url.params["zone_id"] == "zone-demo"
            data = {"records": [{"name": "stream", "record_type": "CNAME",
                                 "content": "old.example.net", "ttl": 3600}]}
        else:
            import json
            fields = json.loads(request.content)
            assert request.method == "PUT"
            assert fields["zone_id"] == "zone-demo"
            writes.append(fields)
            data = fields
        return httpx.Response(200, json={"ok": True, "data": data, "error": None, "metadata": {}})

    dns = DnsControl()
    dns.http = httpx.Client(base_url="https://api.infrai.cc", transport=httpx.MockTransport(api))
    return TestClient(create_service(dns, lambda: clock[0])), clock, writes


def test_cutover_waits_for_cache_and_processing_then_rolls_back(monkeypatch):
    monkeypatch.setenv("INFRAI_API_KEY", "local-test-credential")
    client, clock, writes = rehearsal()
    asset = {"asset_id": "clip-1", "creator_id": "creator-7", "source_uri": "local:clip.mov"}
    assert client.post("/assets", json=asset).json()["status"] == "processing"
    spec = {"migration_id": "move-1", "domain": "example.com", "name": "stream",
            "target": "new.example.net", "asset_ids": ["clip-1"], "short_ttl": 60}
    assert client.post("/cutovers", json=spec).json()["eligible_at"] == 4600
    assert client.post("/cutovers", json=spec).status_code == 200
    assert len(writes) == 1
    change = {"operation_id": "switch-1", "action": "cutover"}
    path = "/cutovers/move-1/transition"
    assert client.post(path, json=change).status_code == 409
    clock[0] = 4600
    assert client.post(path, json=change).status_code == 409
    client.put("/assets/clip-1/job", json={"status": "ready"})
    result = client.post(path, json=change).json()
    assert result["phase"] == "delivering"
    assert client.post(path, json=change).json() == result
    assert len(writes) == 2
    restored = client.post(path, json={"operation_id": "restore-1", "action": "rollback"}).json()
    assert restored["content"] == "old.example.net"
    assert writes[-1]["ttl"] == 3600
    assert writes[-1]["content"] == "old.example.net"


def test_enveloped_rejection_is_returned_to_caller(monkeypatch):
    monkeypatch.setenv("INFRAI_API_KEY", "local-test-credential")
    dns = DnsControl()
    dns.http = httpx.Client(base_url="https://api.infrai.cc", transport=httpx.MockTransport(
        lambda request: httpx.Response(400, json={"ok": False, "data": None,
                                                "error": {"message": "Check the domain"}, "metadata": {}})))
    client = TestClient(create_service(dns))
    response = client.post("/cutovers", json={"migration_id": "x", "domain": "example.com",
        "name": "stream", "target": "new.example.net", "asset_ids": ["clip-1"]})
    assert response.status_code == 400
    assert response.json()["error"]["message"] == "Check the domain"


def test_rate_limit_repeats_same_write_after_delay(monkeypatch):
    monkeypatch.setenv("INFRAI_API_KEY", "local-test-credential")
    delays, payloads = [], []
    monkeypatch.setattr("media_cutover.time.sleep", delays.append)

    def api(request):
        payloads.append(request.content)
        if len(payloads) == 1:
            return httpx.Response(429, headers={"Retry-After": "3"}, json={"ok": False, "error": {}})
        return httpx.Response(200, json={"ok": True, "data": {}, "error": None, "metadata": {}})

    dns = DnsControl()
    dns.http = httpx.Client(base_url="https://api.infrai.cc", transport=httpx.MockTransport(api))
    dns.point({"zone_id": "zone-demo", "name": "stream", "original": {}}, "new.example.net", 60)
    assert payloads[0] == payloads[1]
    assert delays == [3]
