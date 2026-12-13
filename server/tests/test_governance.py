"""What the operator decides on /admin: licence verdicts, sale decisions, the admin network, the audit log."""
import json

import pytest
from fastapi.testclient import TestClient

from dynamis_server import governance, licence, private
from dynamis_server.app import app

ADMIN = {"Authorization": "Bearer admin-password"}


@pytest.mark.parametrize("lic,verdict", [
    ({"id": "apache-2.0"}, "allowed"), ({"id": "mit"}, "allowed"), ({"id": "llama3.1"}, "allowed"),
    ({"id": "cc-by-nc-4.0"}, "not_allowed"), ({"id": "other", "name": "Mistral Research License"}, "not_allowed"),
    ({"id": "other", "name": "deepseek-something"}, "unclear"), ({"id": "unknown"}, "unclear")])
def test_the_rules_read_licence_ids(lic, verdict):
    assert licence.rules(lic)["verdict"] == verdict


@pytest.fixture
def relay(monkeypatch, tmp_path):
    monkeypatch.setenv("DYNAMIS_ADMIN_PASSWORD", "admin-password")
    monkeypatch.setenv("DYNAMIS_TRUST_FILE", str(tmp_path / "trusted.json"))
    cand = {"id": "cand-" + "c" * 12, "repo": "a/nc-model", "commit": "d" * 40,
            "license": {"id": "cc-by-nc-4.0"}, "licenseText": "Attribution-NonCommercial 4.0", "gated": False,
            "files": [{"path": "m.gguf", "size": 1000, "role": "weights"}]}
    calls = []

    def fake_store(method, path, body=None, admin=True, timeout=15):
        calls.append((method, path, body))
        if path.startswith("/store/v1/candidates/") and method == "GET":
            return cand
        if path.endswith("/approve"):
            return {"job": "pull-" + "e" * 12}
        if path == "/store/healthz":
            return {"ok": True}
        if path == "/store/v1/models":
            return {"models": [{"id": "old-model", "license": {"id": "apache-2.0"}}]}
        return {"candidates": []}

    monkeypatch.setattr(private, "_store_call", fake_store)
    with TestClient(app) as c:
        yield c, cand, calls


def test_a_non_commercial_model_is_approved_for_internal_use_only_and_logged(relay, monkeypatch):
    c, cand, calls = relay
    monkeypatch.setattr(licence, "analyse", lambda *a, **k: {
        "verdict": "not_allowed", "reasons": ["NonCommercial"], "quotes": ["You may not use the material for commercial purposes"],
        "conditions": [], "provider": "deepseek", "baseUrl": "https://api.deepseek.com/v1", "model": "deepseek-chat",
        "seconds": 1.0})
    review = c.post(f"/v1/operator/store/candidates/{cand['id']}/licence", headers=ADMIN).json()
    assert review["rules"]["verdict"] == "not_allowed" and review["analysis"]["model"] == "deepseek-chat"
    body = {"files": ["m.gguf"], "name": "nc-model", "accept_license": "cc-by-nc-4.0"}
    assert c.post(f"/v1/operator/store/candidates/{cand['id']}/approve", json=body, headers=ADMIN).status_code == 202
    assert ("POST", f"/store/v1/candidates/{cand['id']}/approve", body) in calls  # decision never reaches the store
    pol = governance.policy("nc-model")
    assert pol["decision"] == "blocked" and pol["verdict"] == "not_allowed" and pol["analyser"] == "deepseek-chat"
    assert not governance.placement_allowed("nc-model") and not governance.sale_allowed("nc-model")
    # The operator allows internal use: placeable, still not for sale.
    assert c.put("/v1/operator/store/models/nc-model/policy", json={"decision": "internal"}, headers=ADMIN).status_code == 200
    assert governance.placement_allowed("nc-model") and not governance.sale_allowed("nc-model")
    actions = [e["action"] for e in c.get("/v1/operator/audit", headers=ADMIN).json()["audit"]]
    assert actions[:3] == ["policy.set", "store.approve", "licence.review"]


def test_a_model_approved_before_decisions_is_decided_by_the_rules_when_listed(relay):
    c, *_ = relay
    assert governance.policy("old-model") is None and governance.sale_allowed("old-model")
    listed = c.get("/v1/operator/store", headers=ADMIN).json()["models"][0]
    assert listed["policy"]["decision"] == "sell" and listed["policy"]["verdict"] == "allowed"


def test_not_for_sale_store_models_stay_off_the_open_market(relay):
    from dynamis_server import app as server
    c, *_ = relay
    governance.set_policy("nc-model", decision="internal", verdict="not_allowed")

    class P:  # a provider serving the placed model
        id = "p" + "f" * 20
        cert = None
        state = {"models": [{"id": "nc-model", "kind": "chat", "storeModel": "nc-model", "loaded": True}]}

        def reserved(self):
            return False

    monkeypatch_targets = (server.hub, "public")
    original = server.hub.public
    server.hub.public = lambda: [P()]
    try:
        assert c.get("/v1/market/models").json()["models"] == []
        governance.set_policy("nc-model", decision="sell")
        assert [m["id"] for m in c.get("/v1/market/models").json()["models"]] == ["nc-model"]
    finally:
        server.hub.public = original
    del monkeypatch_targets


def test_the_admin_answers_only_from_listed_networks_and_never_shows_the_key(relay):
    c, *_ = relay
    saved = c.put("/v1/operator/settings/licence", json={"apiKey": "sk-test-1234567890", "enabled": False},
                  headers=ADMIN).json()
    assert saved["key"] == "…7890" and "sk-test" not in json.dumps(saved) and saved["enabled"] is False
    entry = c.get("/v1/operator/audit", headers=ADMIN).json()["audit"][0]
    assert entry["action"] == "settings.licence" and entry["keyChanged"] is True and "sk-test" not in json.dumps(entry)
    assert c.put("/v1/operator/settings/licence", json={"baseUrl": "http://plain"}, headers=ADMIN).status_code == 400
    assert c.put("/v1/operator/settings/admin-networks", json={"networks": ["203.0.113.0/24"]}, headers=ADMIN).status_code == 200
    # The test client's address is not in the list: the admin page and every operator call now answer 404.
    assert c.get("/admin").status_code == 404 and c.get("/v1/operator/governance", headers=ADMIN).status_code == 404
    assert c.get("/v1/operator/providers", headers=ADMIN).status_code == 404
    assert c.get("/v1/market/models").status_code == 200  # inference stays public


def test_a_non_commercial_id_is_not_cleared_by_an_analyser_that_saw_no_text(monkeypatch):
    # Found on prod 2026-12-12: bartowski/aya-23-8B-GGUF (cc-by-nc-4.0, no licence file) came out "unclear".
    monkeypatch.setattr(licence, "analyse", lambda *a, **k: {"verdict": "unclear", "reasons": ["no text"], "quotes": [],
                                                            "conditions": [], "model": "m", "baseUrl": "https://x"})
    assert licence.review({"id": "cc-by-nc-4.0"}, "")["verdict"] == "not_allowed"
    monkeypatch.setattr(licence, "analyse", lambda *a, **k: {"verdict": "allowed", "reasons": [], "quotes": [],
                                                            "conditions": [], "model": "m", "baseUrl": "https://x"})
    assert licence.review({"id": "other", "name": "Acme Model Licence"}, "commercial use permitted")["verdict"] == "allowed"
    assert licence.review({"id": "cc-by-nc-4.0"}, "...")["verdict"] == "not_allowed"


def test_a_reasoning_model_that_never_answers_is_named_as_such(monkeypatch):
    import io

    class R(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    reply = {"model": "deepseek-flash", "choices": [{"finish_reason": "length",
                                                     "message": {"content": "", "reasoning_content": "thinking..."}}]}
    monkeypatch.setattr(licence.urllib.request, "urlopen", lambda req, timeout: R(json.dumps(reply).encode()))
    with pytest.raises(RuntimeError, match="spent its whole answer on reasoning"):
        licence.analyse({"id": "mit"}, "text", {"baseUrl": "https://api.deepseek.com/v1", "model": "deepseek-flash"}, "k")
