"""DYNAMIS server: tunnel handshake, relay (whole and streamed), offline/busy answers, catalogue and match."""
import base64
import json
import secrets
import time
import threading
from contextlib import ExitStack

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

from dynamis_server import app as server
from dynamis_server.app import app, provider_id, tunnel_message
from dynamis_server.fit import ModelSpec, best_fit, combined

LAPTOP = {"name": "RTX 4060 Laptop GPU", "vramTotalGb": 8, "vramFreeGb": 7.5, "bandwidthGbs": 256}


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    monkeypatch.setattr(server, "OPEN_ENROLLMENT", True)
    server.hub.providers.clear()
    yield
    server.hub.providers.clear()


def connect(client, stack, key=None, state=None):
    key = key or Ed25519PrivateKey.generate()
    pub = base64.b64encode(key.public_key().public_bytes_raw()).decode()
    ws = stack.enter_context(client.websocket_connect("/v1/tunnel"))
    challenge = ws.receive_json()["challenge"]
    ws.send_json({"publicKey": pub, "signature": base64.b64encode(key.sign(tunnel_message(challenge, pub))).decode()})
    welcome = ws.receive_json()
    assert welcome["type"] == "welcome"
    if state is not None:
        ws.send_json({"type": "state", **state})
        ws.send_json({"type": "ping"})
        assert ws.receive_json()["type"] == "pong"  # state is stored before the pong
    return ws, welcome["provider"], pub


def test_the_provider_id_comes_from_its_key_and_a_wrong_signature_is_refused():
    with TestClient(app) as c, ExitStack() as stack:
        ws, pid, pub = connect(c, stack)
        assert pid == provider_id(pub) and pid.startswith("p") and len(pid) == 21
        bad = stack.enter_context(c.websocket_connect("/v1/tunnel"))
        challenge = bad.receive_json()["challenge"]
        other = Ed25519PrivateKey.generate()
        pub2 = base64.b64encode(other.public_key().public_bytes_raw()).decode()
        # Signed over another challenge: a replayed hello does not open a tunnel.
        bad.send_json({"publicKey": pub2, "signature": base64.b64encode(other.sign(tunnel_message("x" + challenge, pub2))).decode()})
        with pytest.raises(Exception):
            bad.receive_json()


def test_a_buyer_request_goes_down_the_tunnel_and_back():
    with TestClient(app) as c, ExitStack() as stack:
        ws, pid, _ = connect(c, stack, state={"name": "laptop", "gpu": LAPTOP, "models": []})
        result = {}

        def buyer():
            result["r"] = c.post(f"/p/{pid}/v1/chat/completions?x=1", json={"model": "llama-3.1-8b-instruct"}, headers={"X-PAYMENT": "abc", "Authorization": "Bearer local-secret", "Cookie": "example=local"})

        t = threading.Thread(target=buyer)
        t.start()
        req = ws.receive_json()
        assert req["type"] == "request" and req["method"] == "POST" and req["path"] == "/v1/chat/completions?x=1"
        assert req["headers"]["x-payment"] == "abc"  # payment headers pass through untouched
        assert not {"host", "authorization", "cookie", "x-forwarded-for"} & req["headers"].keys()
        ws.send_json({"type": "response", "rid": req["rid"], "status": 402, "headers": {"x-payment-required": "1", "Set-Cookie": "example=provider", "Content-Type": "application/json"},
                      "body": base64.b64encode(b'{"error":"payment required"}').decode()})
        t.join(5)
        assert result["r"].status_code == 402
        assert "set-cookie" not in result["r"].headers
        assert "sandbox" in result["r"].headers["Content-Security-Policy"]
        assert result["r"].headers["x-payment-required"] == "1"
        assert result["r"].json() == {"error": "payment required"}


def test_a_streamed_answer_arrives_in_order():
    with TestClient(app) as c, ExitStack() as stack:
        ws, pid, _ = connect(c, stack, state={"gpu": LAPTOP})
        result = {}
        t = threading.Thread(target=lambda: result.setdefault("r", c.get(f"/p/{pid}/stream")))
        t.start()
        req = ws.receive_json()
        ws.send_json({"type": "head", "rid": req["rid"], "status": 200, "headers": {"content-type": "text/event-stream"}})
        for part in (b"data: a\n\n", b"data: b\n\n"):
            ws.send_json({"type": "chunk", "rid": req["rid"], "data": base64.b64encode(part).decode()})
        ws.send_json({"type": "end", "rid": req["rid"]})
        t.join(5)
        assert result["r"].status_code == 200
        assert result["r"].text == "data: a\n\ndata: b\n\n"


def test_offline_and_unknown_providers_answer_503():
    with TestClient(app) as c, ExitStack() as stack:
        r = c.get("/p/pdeadbeef/anything")
        assert r.status_code == 503 and r.json()["error"] == "provider_offline"


def test_operator_trust_requires_password_and_reader_is_read_only(monkeypatch, tmp_path):
    monkeypatch.setenv("DYNAMIS_ADMIN_PASSWORD", "test-admin")
    monkeypatch.setenv("DYNAMIS_TRUST_READER_TOKEN", "test-reader")
    monkeypatch.setenv("DYNAMIS_TRUST_FILE", str(tmp_path / "trusted.json"))
    admin = {"Authorization": "Bearer test-admin"}
    reader = {"Authorization": "Bearer test-reader"}
    with TestClient(app) as c, ExitStack() as stack:
        _, pid, _ = connect(c, stack, state={"gpu": LAPTOP})
        path = f"/v1/operator/providers/{pid}/trust"
        assert c.get("/admin").status_code == 200
        assert c.get("/v1/operator/providers").status_code == 401
        assert c.put(path, headers=reader, json={"trusted": True}).status_code == 401
        assert c.get("/v1/operator/trusted", headers=admin).status_code == 401
        initial = c.get("/v1/operator/providers", headers=admin).json()["providers"]
        assert initial[0]["id"] == pid and initial[0]["trusted"] is False
        assert c.put(path, headers=admin, json={"trusted": True}).json()["trusted"] is True
        assert c.get("/v1/operator/trusted", headers=reader).json()["providers"] == [pid]
        assert c.put("/v1/operator/routing", headers=reader, json={"mode": "manual"}).status_code == 401
        assert c.put("/v1/operator/routing", headers=admin, json={"mode": "manual"}).json()["mode"] == "manual"
        priority = f"/v1/operator/providers/{pid}/priority"
        assert c.put(priority, headers=admin, json={"priority": 0}).status_code == 422
        assert c.put(priority, headers=admin, json={"priority": 1}).json()["priority"] == 1
        assert c.get("/v1/operator/trusted", headers=reader).json() == {
            "providers": [pid], "mode": "manual", "priorities": {pid: 1},
        }
        assert c.put(path, headers=admin, json={"trusted": False}).json()["trusted"] is False
        assert c.get("/v1/operator/trusted", headers=reader).json() == {
            "providers": [], "mode": "manual", "priorities": {},
        }


def test_pilot_can_be_disabled_without_claiming_payments_are_on(monkeypatch):
    monkeypatch.setattr(server, "PILOT", False)
    with TestClient(app) as c, ExitStack() as stack:
        _, pid, _ = connect(c, stack, state={"pilot": True, "models": [
            {"id": "qwen2.5:7b", "loaded": True, "contextLength": 32768, "activeContextLength": 4096},
        ]})
        terms = c.get("/v1/terms").json()
        assert terms["pilot"] is False and terms["payments"] == "off"
        provider = c.get(f"/v1/providers/{pid}").json()
        assert provider["pilot"] is False
        assert provider["models"][0]["activeContextLength"] == 4096
        assert c.get(f"/p/{pid}/").json()["pilot"] is False
        assert c.post(f"/p/{pid}/v1/chat/completions", json={}).status_code == 503
        assert c.post("/market/v1/chat/completions", json={}).status_code == 503


def test_trusted_inference_has_a_separate_credential_and_revocation_is_immediate(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "PILOT", False)
    monkeypatch.setenv("DYNAMIS_ADMIN_PASSWORD", "test-admin")
    monkeypatch.setenv("DYNAMIS_TRUST_READER_TOKEN", "test-reader")
    monkeypatch.setenv("DYNAMIS_TRUSTED_INFERENCE_TOKEN", "test-inference")
    monkeypatch.setenv("DYNAMIS_TRUST_FILE", str(tmp_path / "trusted.json"))
    attempts = []

    async def forward(provider, method, path, headers, body, request, *, audience):
        assert audience == "owner"
        attempts.append((provider.id, method, path))
        return server.JSONResponse({"answer": "local"})

    monkeypatch.setattr(server, "_forward", forward)
    admin = {"Authorization": "Bearer test-admin"}
    inference = {"Authorization": "Bearer test-inference"}
    with TestClient(app) as c, ExitStack() as stack:
        _, pid, _ = connect(c, stack, state={"gpu": LAPTOP})
        _, other, _ = connect(c, stack, state={"gpu": LAPTOP})
        change = f"/v1/operator/providers/{pid}/trust"
        route = f"/p/{pid}/v1/chat/completions"
        assert c.put(change, headers=admin, json={"trusted": True}).is_success
        for headers in ({}, admin, {"Authorization": "Bearer test-reader"}):
            assert c.post(route, headers=headers, json={}).status_code == 503
        assert c.post(f"/p/{other}/v1/chat/completions", headers=inference, json={}).status_code == 503
        assert c.post(f"/p/{pid}/api/generate", headers=inference, json={}).status_code == 503
        assert c.get("/v1/operator/trusted", headers=inference).status_code == 401
        monkeypatch.setenv("DYNAMIS_TRUSTED_INFERENCE_TOKEN", "test-reader")
        assert c.post(route, headers={"Authorization": "Bearer test-reader"}, json={}).status_code == 503
        monkeypatch.setenv("DYNAMIS_TRUSTED_INFERENCE_TOKEN", "test-inference")
        assert c.post(route, headers=inference, json={}).json() == {"answer": "local"}
        assert c.put(change, headers=admin, json={"trusted": False}).is_success
        assert c.post(route, headers=inference, json={}).status_code == 503
        assert attempts == [(pid, "POST", "/v1/chat/completions")]


def test_paid_chat_quotes_a_rated_provider_and_keeps_hub_auth_out_of_the_tunnel(monkeypatch):
    monkeypatch.setattr(server, "PILOT", False)
    key = Ed25519PrivateKey.generate()
    monkeypatch.setenv("DYNAMIS_MODELMARKET_SIGNER_PUBKEY",
                      base64.b64encode(key.public_key().public_bytes_raw()).decode())
    wallet = "0x" + "ab" * 20
    provider = {"gpu": LAPTOP, "wallet": wallet, "models": [{"id": "chat", "kind": "chat", "loaded": True}],
                "tariffs": [{"capability": "gpu.chat@v1", "unit": "per_m_out", "price": 0.10}]}
    body = {"model": "chat", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 80}
    path = "/v1/internal/billing/chat"

    def signed(action, request):
        envelope = {"purpose": "dynamis-billing/v1", "audience": server.billing.AUDIENCE,
                    "action": action, "issued_at": int(time.time()), "nonce": secrets.token_hex(16),
                    "body": request}
        canonical = json.dumps(envelope, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
        envelope["signature"] = {"value": base64.b64encode(key.sign(canonical)).decode()}
        return envelope

    async def forward(p, method, endpoint, sent, body_bytes, request, *, audience):
        assert audience == "public"
        assert method == "POST" and endpoint == "/v1/chat/completions"
        assert sent == {"content-type": "application/json"}
        assert json.loads(body_bytes) == {**body, "stream": False}
        return server.JSONResponse({"choices": [{"message": {"content": "hi"}}]})

    monkeypatch.setattr(server, "_forward", forward)
    with TestClient(app) as c, ExitStack() as stack:
        _, pid, _ = connect(c, stack, state=provider)
        assert c.get("/v1/terms").json()["payments"] == "modelmarket_credits"
        assert c.post("/market/v1/chat/completions", json=body).status_code == 401
        assert c.post(path + "/quote", json=body).status_code == 404
        envelope = signed("quote", {"request": body, "provider": pid})
        assert c.post(path + "/complete", json=envelope).status_code == 404
        quote = c.post(path + "/quote", json=envelope).json()
        assert quote["provider"] == pid and quote["max_tokens"] == 80 and quote["rate_micro_usd"] > 0
        assert quote["wallet"] == wallet and quote["provider_rate_micro_usd"] == 100_000
        assert quote["provider_rate_micro_usd"] <= quote["rate_micro_usd"]
        assert c.post(path + "/quote", json=envelope).status_code == 409
        envelope = signed("complete", {"quote": quote, "request": body})
        assert c.post(path + "/complete", json=envelope).is_success
        envelope["body"]["request"] = {**body, "max_tokens": 81}
        assert c.post(path + "/complete", json=envelope).status_code == 404
        quote["rate_micro_usd"] += 1
        assert c.post(path + "/complete", json=signed("complete", {"quote": quote, "request": body})).status_code == 503


def test_the_catalogue_lists_online_providers_only():
    with TestClient(app) as c, ExitStack() as stack:
        ws, pid, _ = connect(c, stack, state={"name": "laptop", "gpu": LAPTOP, "wallet": "0x" + "ab" * 20})
        listed = c.get("/v1/providers").json()["providers"]
        assert [p["id"] for p in listed] == [pid] and listed[0]["url"].endswith(f"/p/{pid}/")
        server.hub.providers[pid].seen_at -= 1000
        assert c.get("/v1/providers").json()["providers"] == []


def test_hestia_helpers_keep_the_paid_relay_closed(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "PILOT", False)
    monkeypatch.setattr(server, "_hestia_calls", server.deque())
    token_file = tmp_path / "hestia.token"
    token_file.write_text("a" * 64)
    monkeypatch.setenv("DYNAMIS_HESTIA_TOKEN_FILE", str(token_file))
    sent = []

    async def forward(provider, method, path, headers, raw, request, *, audience):
        assert audience == "hub"
        body = json.loads(raw)
        assert headers == {"content-type": "application/json"}
        sent.append((provider.id, path, body))
        if path.endswith("embeddings"):
            return server.JSONResponse({"data": [{"embedding": [0.1, 0.2]}]})
        return server.JSONResponse({"choices": [{"message": {"content": "Привет"}, "finish_reason": "stop"}]})

    monkeypatch.setattr(server, "_forward", forward)
    with TestClient(app) as c, ExitStack() as stack:
        _, pid, _ = connect(c, stack, state={"gpu": LAPTOP, "models": [
            {"id": "chat", "kind": "chat", "engine": "ollama", "loaded": False},
            {"id": "embed", "kind": "embed", "engine": "ollama", "loaded": False},
        ]})
        monkeypatch.setenv("DYNAMIS_HESTIA_PROVIDER_IDS", pid)
        auth = {"X-Dynamis-Hestia-Token": "a" * 64}
        translate = "/v1/internal/hestia/translate"
        check = "/v1/internal/hestia/check"
        assert c.post(translate, json={"text": "Hi", "to": "ru"}).status_code == 404
        assert c.post(f"/p/{pid}/v1/chat/completions", headers=auth, json={}).status_code == 503
        assert c.post(translate, headers=auth, json={"text": "x" * 601}).status_code == 422
        assert c.post(check, headers=auth, json={"provider": "p-other"}).status_code == 503
        assert c.post(check, headers=auth, json={"provider": pid}).json()["dimensions"] == 2
        result = c.post(translate, headers=auth, json={"text": "Hi", "to": "ru"}).json()
        assert result["translation"] == "Привет" and result["served_by"]["provider"] == pid
        assert sent[1][2]["messages"][-1] == {"role": "user", "content": "Hi"}
        assert sent[1][2]["max_tokens"] <= 400
        monkeypatch.setattr(server, "HESTIA_CALLS_PER_MINUTE", 2)
        assert c.post(check, headers=auth, json={}).status_code == 429
        assert len(sent) == 2


def test_public_provider_names_come_from_the_key_and_survive_reconnection():
    key = Ed25519PrivateKey.generate()
    with TestClient(app) as c:
        with ExitStack() as stack:
            _, pid, _ = connect(c, stack, key, state={"name": "same hostname"})
            _, other, _ = connect(c, stack, state={"name": "same hostname"})
            names = {p["id"]: p["name"] for p in c.get("/v1/providers").json()["providers"]}
            assert names == {pid: f"dynamis-{pid[1:]}", other: f"dynamis-{other[1:]}"}
        with ExitStack() as stack:
            _, reconnected, _ = connect(c, stack, key, state={"name": "different name", "agent": "0.1.2"})
            assert reconnected == pid
            assert c.get(f"/v1/providers/{pid}").json()["name"] == names[pid]
            for path in (f"/p/{pid}/", f"/p/{pid}/.well-known/ai-market.json"):
                discovery = c.get(path)
                assert discovery.headers["x-dynamis-provider"] == pid
                assert discovery.json()["name"] == names[pid]


def test_match_model_to_cards_and_card_to_models():
    with TestClient(app) as c, ExitStack() as stack:
        ws1, p1, _ = connect(c, stack, state={"gpu": LAPTOP, "models": [{"id": "llama-3.1-8b-instruct", "loaded": True}], "measuredTokPerSec": 33.8})
        ws2, p2, _ = connect(c, stack, state={"gpu": {"name": "RTX 3060", "vramTotalGb": 12, "vramFreeGb": 11.7, "bandwidthGbs": 360}})
        m = c.get("/v1/match", params={"model": "qwen2.5-14b-instruct"}).json()
        assert [r["provider"] for r in m["full"]] == [p2]
        assert [r["provider"] for r in m["partial"]] == [p1]
        m8 = c.get("/v1/match", params={"model": "llama-3.1-8b-instruct"}).json()
        assert m8["full"][0]["provider"] == p1 and m8["full"][0]["loaded"] and m8["full"][0]["measuredTokPerSec"] == 33.8
        none = c.get("/v1/match", params={"model": "llama-3.1-70b-instruct"}).json()
        assert none["full"] == none["partial"] == [] and none["hint"]
        card = c.get("/v1/match", params={"provider": p1}).json()["models"]
        ids = [r["model"] for r in card]
        assert "llama-3.1-8b-instruct" in ids and "llama-3.1-70b-instruct" not in ids
        assert c.get("/v1/match").status_code == 400


def test_two_cards_of_one_site_hold_a_model_neither_holds_alone():
    with TestClient(app) as c, ExitStack() as stack:
        card = {"name": "RTX 3060", "vramTotalGb": 12, "vramFreeGb": 11.7, "bandwidthGbs": 360}
        ws1, p1, _ = connect(c, stack, state={"gpu": card, "site": "office"})
        ws2, p2, _ = connect(c, stack, state={"gpu": card, "site": "office"})
        m = c.get("/v1/match", params={"model": "qwen2.5-32b-instruct"}).json()
        assert m["full"] == [] and m["sets"] and sorted(m["sets"][0]["providers"]) == sorted([p1, p2])


def test_an_own_model_kept_on_its_owners_gpu_matches_only_that_provider():
    own = {"id": "my-abc", "mine": True, "shareMode": "onlyMyGpu", "paramsB": 8, "layers": 32, "kvHeads": 8, "headDim": 128, "fileGb": 5.3, "loaded": True}
    with TestClient(app) as c, ExitStack() as stack:
        ws1, owner, _ = connect(c, stack, state={"gpu": LAPTOP, "models": [own]})
        ws2, other, _ = connect(c, stack, state={"gpu": {"name": "RTX 3090", "vramTotalGb": 24, "vramFreeGb": 23.7, "bandwidthGbs": 936}})
        m = c.get("/v1/match", params={"model": "my-abc"}).json()
        assert [r["provider"] for r in m["full"]] == [owner]
        # Shared with a royalty: any card that fits may run it.
        ws1.send_json({"type": "state", "gpu": LAPTOP, "models": [{**own, "shareMode": "anyProvider", "royaltyPerM": 0.2}]})
        ws1.send_json({"type": "ping"})
        ws1.receive_json()
        m = c.get("/v1/match", params={"model": "my-abc"}).json()
        assert sorted(r["provider"] for r in m["full"]) == sorted([owner, other])


def test_fit_equals_the_reference_table():
    llama8 = ModelSpec("l8", 8.0, 32, 8, 128)
    f = best_fit(llama8, 7.5, 256)
    assert f.mode == "full" and f.quant == "Q5_K_M"
    q14 = ModelSpec("q14", 14.8, 48, 8, 128)
    assert best_fit(q14, 7.5, 256).mode == "partial"
    assert combined(ModelSpec("q32", 32.8, 64, 8, 128), [(11.7, 360), (11.7, 360)]) is not None


def test_dashboard_installers_and_downloads(tmp_path, monkeypatch):
    (tmp_path / "SHA256SUMS").write_text("abc  dynamis-agent-linux-amd64\n")
    (tmp_path / "dynamis-agent-linux-amd64").write_bytes(b"\x7fELF")
    monkeypatch.setattr(server, "DOWNLOADS", tmp_path)
    with TestClient(app) as c:
        assert "DYNAMIS" in c.get("/").text
        assert "Register-ScheduledTask" in c.get("/install.ps1").text
        assert "sandbox-exec" in c.get("/install.sh").text
        assert c.get("/download/SHA256SUMS").text.startswith("abc")
        assert c.get("/download/dynamis-agent-linux-amd64").content == b"\x7fELF"
        assert c.get("/download/..%2Fapp.py").status_code == 404
        assert c.get("/download/agent.sb").status_code == 404


def _answer_once(ws, body=b'{"ok":true}', status=200):
    req = ws.receive_json()
    ws.send_json({"type": "response", "rid": req["rid"], "status": status, "headers": {"content-type": "application/json"},
                  "body": base64.b64encode(body).decode()})
    return req


def test_market_chat_goes_to_a_provider_with_the_model_loaded():
    with TestClient(app) as c, ExitStack() as stack:
        ws_a, a, _ = connect(c, stack, state={"gpu": LAPTOP, "models": [{"id": "qwen", "kind": "chat", "loaded": False}]})
        ws_b, b, _ = connect(c, stack, state={"gpu": LAPTOP, "models": [{"id": "qwen", "kind": "chat", "loaded": True}, {"id": "nomic-embed", "kind": "embed"}]})
        result = {}
        t = threading.Thread(target=lambda: result.setdefault("r", c.post("/v1/market/chat", json={"model": "qwen", "messages": [{"role": "user", "content": "hi"}], "stream": True})))
        t.start()
        req = _answer_once(ws_b)
        t.join(5)
        assert req["path"] == "/v1/chat/completions" and json.loads(base64.b64decode(req["body"]))["stream"] is False
        assert result["r"].status_code == 200 and result["r"].headers["x-dynamis-provider"] == b
        assert c.get("/v1/market/models").json()["models"][0]["id"] in ("qwen", "nomic-embed")
        assert {m["id"] for m in c.get("/market/v1/models").json()["data"]} == {"qwen", "nomic-embed"}
        assert c.post("/v1/market/chat", json={"model": "nope", "messages": []}).status_code == 404  # nobody has it


def test_a_gpu_session_rents_one_card_exclusively(monkeypatch):
    monkeypatch.setattr(server, "SESSION_API_KEY", "local-test-operator")
    auth = {"Authorization": "Bearer local-test-operator"}
    with TestClient(app) as c, ExitStack() as stack:
        ws, pid, _ = connect(c, stack, state={"gpu": LAPTOP, "models": [{"id": "qwen", "kind": "chat", "loaded": True}]})
        assert c.post("/v1/market/session", json={"minutes": 500}, headers=auth).status_code == 400
        assert c.post("/v1/market/session", json={"minutes": 5, "minVramGb": 48}, headers=auth).status_code == 503
        s = c.post("/v1/market/session", json={"minutes": 5}, headers=auth).json()
        assert s["provider"] == pid and s["url"].endswith("/session/v1/") and s["session"] not in s["url"]
        assert c.post("/v1/market/session", json={"minutes": 5}, headers=auth).status_code == 503  # one open offer per card
        # an issued session that nobody uses locks nothing (catalogue probes call every free capability)
        t0 = threading.Thread(target=lambda: c.get(f"/p/{pid}/v1/models"))
        t0.start(); _answer_once(ws); t0.join(5)
        result = {}
        t = threading.Thread(target=lambda: result.setdefault("r", c.get("/session/v1/models", headers={"Authorization": "Bearer " + s["session"]})))
        t.start()
        req = _answer_once(ws)
        t.join(5)
        assert req["path"] == "/v1/models" and result["r"].status_code == 200
        assert c.get(f"/p/{pid}/v1/models").status_code == 423                      # claimed: others wait
        assert c.post("/v1/market/chat", json={"model": "qwen", "messages": []}).status_code == 503
        assert c.get("/session/v1/models", headers={"Authorization": "Bearer wrong-token"}).status_code == 404


def test_the_fee_is_a_share_of_the_buyer_price(monkeypatch):
    import dynamis_server.app as m
    monkeypatch.setattr(m, "FEE_BPS", 1000)
    assert m.buyer_price(0.09) == 0.1 and m.buyer_price(0) == 0
    with TestClient(app) as c:
        t = c.get("/v1/terms").json()
        assert t["feeBps"] == 1000 and t["providerShare"] == 0.9 and t["payments"] == "off"
    monkeypatch.setattr(m, "FEE_BPS", 0)
    assert m.buyer_price(0.1) == 0.1


def test_a_request_nobody_waits_for_is_cancelled_at_the_agent(monkeypatch):
    import dynamis_server.app as m
    monkeypatch.setattr(m, "REQUEST_TIMEOUT", 0.5)
    with TestClient(app) as c, ExitStack() as stack:
        ws, pid, _ = connect(c, stack, state={"name": "ready provider"})
        result = {}
        t = threading.Thread(target=lambda: result.setdefault("r", c.get(f"/p/{pid}/v1/models")))
        t.start()
        req = ws.receive_json()
        assert req["type"] == "request"
        cancel = ws.receive_json()          # the agent never answered: the server tells it to stop
        t.join(5)
        assert cancel == {"type": "cancel", "rid": req["rid"]} and result["r"].status_code == 504


def test_a_request_with_tools_skips_models_without_function_calling():
    with TestClient(app) as c, ExitStack() as stack:
        ws_a, a, _ = connect(c, stack, state={"gpu": LAPTOP, "models": [{"id": "old", "kind": "chat", "loaded": True, "tools": False}]})
        ws_b, b, _ = connect(c, stack, state={"gpu": LAPTOP, "models": [{"id": "qwen", "kind": "chat", "tools": True, "contextLength": 32768}]})
        result = {}
        t = threading.Thread(target=lambda: result.setdefault("r", c.post("/market/v1/chat/completions", json={
            "messages": [{"role": "user", "content": "hi"}], "tools": [{"type": "function", "function": {"name": "f"}}]})))
        t.start()
        req = _answer_once(ws_b)
        t.join(5)
        assert json.loads(base64.b64decode(req["body"]))["model"] == "qwen" and result["r"].status_code == 200
        listed = {m["id"]: m for m in c.get("/market/v1/models").json()["data"]}
        assert listed["qwen"]["tools"] is True and listed["qwen"]["contextLength"] == 32768 and listed["old"]["tools"] is False


def test_the_market_skips_a_model_lm_studio_has_not_loaded():
    with TestClient(app) as c, ExitStack() as stack:
        ws, pid, _ = connect(c, stack, state={"gpu": LAPTOP, "models": [{"id": "big", "kind": "chat", "engine": "lmstudio", "loaded": False}]})
        assert c.post("/market/v1/chat/completions", json={"model": "big", "messages": [{"role": "user", "content": "x"}]}).status_code == 503


def _load(ws, **load):
    ws.send_json({"type": "load", "load": {"slots": 2, "running": 0, "heavyRunning": 0, "freeInSec": 0, "heavyFreeInSec": 0, "drainSec": 0, **load}})


def test_the_market_routes_around_a_busy_provider():
    with TestClient(app) as c, ExitStack() as stack:
        ws_a, a, _ = connect(c, stack, state={"gpu": LAPTOP, "models": [{"id": "qwen", "kind": "chat", "loaded": True}]})
        ws_b, b, _ = connect(c, stack, state={"gpu": LAPTOP, "models": [{"id": "qwen", "kind": "chat", "loaded": True}]})
        _load(ws_a, running=2, freeInSec=90, heavyFreeInSec=90, drainSec=120)
        _load(ws_b)
        time.sleep(0.2)
        result = {}
        t = threading.Thread(target=lambda: result.setdefault("r", c.post("/market/v1/chat/completions", json={"messages": [{"role": "user", "content": "hi"}]})))
        t.start()
        _answer_once(ws_b)
        t.join(5)
        assert result["r"].headers["x-dynamis-provider"] == b
        status = {m["id"]: m for m in c.get("/v1/market/status").json()["models"]}
        assert status["qwen"]["providers"] == 2 and status["qwen"]["freeNow"] == 1
        listed = {p["id"]: p for p in c.get("/v1/providers").json()["providers"]}
        assert 85 <= listed[a]["load"]["freeInSec"] <= 90


def test_when_everyone_is_busy_the_answer_says_when_a_slot_frees():
    with TestClient(app) as c, ExitStack() as stack:
        ws, pid, _ = connect(c, stack, state={"gpu": LAPTOP, "models": [{"id": "qwen", "kind": "chat", "loaded": True}]})
        _load(ws, running=2, freeInSec=40, heavyFreeInSec=40, drainSec=60)
        time.sleep(0.2)
        r = c.post("/market/v1/chat/completions", json={"messages": [{"role": "user", "content": "hi"}]})
        assert r.status_code == 503 and r.json()["error"] == "busy"
        assert 35 <= r.json()["freeInSec"] <= 40 and 35 <= int(r.headers["retry-after"]) <= 40
        assert c.post("/market/v1/chat/completions", json={"max_wait_sec": "soon", "messages": []}).status_code == 400


def test_a_buyer_who_may_wait_is_served_when_a_slot_frees():
    with TestClient(app) as c, ExitStack() as stack:
        ws, pid, _ = connect(c, stack, state={"gpu": LAPTOP, "models": [{"id": "qwen", "kind": "chat", "loaded": True}]})
        _load(ws, running=2, freeInSec=1, heavyFreeInSec=1, drainSec=1)
        time.sleep(0.2)
        result = {}
        t = threading.Thread(target=lambda: result.setdefault("r", c.post("/market/v1/chat/completions", json={"max_wait_sec": 30, "messages": [{"role": "user", "content": "hi"}]})))
        t.start()
        time.sleep(0.5)
        _load(ws)                                   # a slot freed
        req = _answer_once(ws)
        t.join(10)
        assert result["r"].status_code == 200 and "max_wait_sec" not in json.loads(base64.b64decode(req["body"]))


def test_a_stale_report_does_not_strand_the_buyer():
    with TestClient(app) as c, ExitStack() as stack:
        ws_a, a, _ = connect(c, stack, state={"gpu": LAPTOP, "models": [{"id": "qwen", "kind": "chat", "loaded": True}]})
        ws_b, b, _ = connect(c, stack, state={"gpu": LAPTOP, "models": [{"id": "qwen", "kind": "chat", "loaded": True}]})
        _load(ws_a)
        _load(ws_b)
        time.sleep(0.2)
        result = {}
        t = threading.Thread(target=lambda: result.setdefault("r", c.post("/market/v1/chat/completions", json={"messages": [{"role": "user", "content": "hi"}]})))
        t.start()
        first = None
        for ws in (ws_a, ws_b):                     # whichever was asked first says it is busy after all
            try:
                req = ws.receive_json()
            except Exception:
                continue
            ws.send_json({"type": "response", "rid": req["rid"], "status": 429, "headers": {"content-type": "application/json"},
                          "body": base64.b64encode(b'{"error":"busy","freeInSec":30}').decode()})
            first = ws
            break
        other = ws_b if first is ws_a else ws_a
        _answer_once(other)
        t.join(10)
        assert result["r"].status_code == 200


def test_public_pilot_and_provider_enrollment_are_closed_by_default(monkeypatch):
    monkeypatch.setattr(server, "SESSION_API_KEY", "")
    monkeypatch.setattr(server, "OPEN_ENROLLMENT", False)
    monkeypatch.delenv("DYNAMIS_PROVIDER_IDS", raising=False)
    monkeypatch.delenv("DYNAMIS_PROVIDER_IDS_FILE", raising=False)
    key = Ed25519PrivateKey.generate()
    pub = base64.b64encode(key.public_key().public_bytes_raw()).decode()
    pid = provider_id(pub)
    with TestClient(app) as c:
        assert c.post("/v1/market/session", json={"minutes": 5}).status_code == 404
        with c.websocket_connect("/v1/tunnel") as ws:
            challenge = ws.receive_json()["challenge"]
            ws.send_json({"publicKey": pub, "signature": base64.b64encode(key.sign(tunnel_message(challenge, pub))).decode()})
            assert ws.receive()["code"] == 4403
        monkeypatch.setenv("DYNAMIS_PROVIDER_IDS", pid)
        with ExitStack() as stack:
            _, approved, _ = connect(c, stack, key, state={"name": "approved"})
            assert approved == pid and c.get("/v1/providers").json()["providers"][0]["id"] == pid


def test_request_validation_and_provider_content_policy(monkeypatch):
    with TestClient(app) as c, ExitStack() as stack:
        ws, pid, _ = connect(c, stack, state={"models": [{"id": "test", "kind": "chat"}]})
        assert c.post("/v1/market/chat", json={"max_tokens": "soon"}).status_code == 400
        assert c.post("/v1/market/chat", json={"max_wait_sec": "nan"}).status_code == 400
        result = {}
        thread = threading.Thread(target=lambda: result.setdefault("r", c.get(f"/p/{pid}/v1/models")))
        thread.start()
        req = ws.receive_json()
        ws.send_json({"type": "response", "rid": req["rid"], "status": 200,
                      "body": base64.b64encode(b"<p>Example</p>").decode(),
                      "headers": {"content-type": "text/html"}})
        assert ws.receive_json()["type"] == "cancel"
        thread.join(5)
        assert result["r"].status_code == 502
        monkeypatch.setattr(server, "MAX_BODY", 32)
        assert c.post("/v1/market/chat", content=b"x" * 33).status_code == 413


def test_onboarding_pages_and_search_metadata(monkeypatch):
    from xml.etree import ElementTree

    monkeypatch.setenv("DYNAMIS_PUBLIC_BASE", "https://dynamis.example")
    with TestClient(app) as c:
        home = c.get("/")
        assert 'href="/use"' in home.text and 'href="/share"' in home.text
        assert 'rel="canonical" href="https://dynamis.example/"' in home.text
        assert "script-src 'self'" in home.headers["Content-Security-Policy"]
        pages = ["/use", "/share"] + [f"/{lang}/{a}" for lang in ("ru", "es", "fr", "zh") for a in ("use", "share")]
        for path in pages:
            page = c.get(path)
            lang = path.split("/")[1] if path.count("/") == 2 else "en"
            assert page.status_code == 200 and f'<link rel="canonical" href="https://dynamis.example{path}">' in page.text
            for other in ("en", "ru", "es", "fr", "zh"):
                assert f'hreflang="{other}"' in page.text, (path, other)
            assert f'<html lang="{lang}">' in page.text
            assert "__" not in page.text.replace("__init__", ""), path      # every marker filled
            assert 'aria-current="page"' in page.text
            if path.endswith("/use"):
                assert 'id="api-key" type="password"' in page.text
                assert 'href="https://modelmarket.dev/start"' in page.text
                assert "dynamis.chat.pack@v1" in page.text
        assert "qwezzy721@gmail.com" in c.get("/zh/share").text and "Invoke-WebRequest" in c.get("/es/share").text
        assert 'id="try-example"' in c.get("/fr/use").text
        assert " /v1/tunnel" not in c.get("/use").text
        assert "Invoke-WebRequest" in c.get("/share").text
        assert "sitemap.xml" in c.get("/robots.txt").text
        sitemap = ElementTree.fromstring(c.get("/sitemap.xml").content)
        assert sorted(c.text for node in sitemap for c in node) == sorted("https://dynamis.example"+p for p in ["/", *pages, "/earnings"])


def test_public_read_only_facts_are_readable_from_other_origins_and_nothing_else():
    with TestClient(app) as c:
        for path in ("/v1/providers", "/v1/market/status", "/v1/terms", "/healthz"):
            assert c.get(path, headers={"Origin": "https://alexar76.github.io"}).headers.get("access-control-allow-origin") == "*", path
        r = c.post("/market/v1/chat/completions", json={"messages": []}, headers={"Origin": "https://evil.example"})
        assert "access-control-allow-origin" not in r.headers


def test_the_openai_base_streams_when_asked_and_the_node_route_stays_whole():
    with TestClient(app) as c, ExitStack() as stack:
        ws, pid, _ = connect(c, stack, state={"gpu": LAPTOP, "models": [{"id": "qwen", "kind": "chat", "loaded": True}]})
        result = {}
        t = threading.Thread(target=lambda: result.setdefault("r", c.post("/market/v1/chat/completions", json={
            "model": "qwen", "stream": True, "messages": [{"role": "user", "content": "hi"}]})))
        t.start()
        req = ws.receive_json()
        assert json.loads(base64.b64decode(req["body"]))["stream"] is True
        ws.send_json({"type": "head", "rid": req["rid"], "status": 200, "headers": {"content-type": "text/event-stream"}})
        for part in (b'data: {"choices":[{"delta":{"content":"Hel"}}]}\n\n', b'data: {"choices":[{"delta":{"content":"lo"}}]}\n\n', b"data: [DONE]\n\n"):
            ws.send_json({"type": "chunk", "rid": req["rid"], "data": base64.b64encode(part).decode()})
        ws.send_json({"type": "end", "rid": req["rid"]})
        t.join(10)
        assert result["r"].headers["content-type"].startswith("text/event-stream")
        assert "Hel" in result["r"].text and "[DONE]" in result["r"].text
        result = {}
        t = threading.Thread(target=lambda: result.setdefault("r", c.post("/v1/market/chat", json={
            "model": "qwen", "stream": True, "messages": [{"role": "user", "content": "hi"}]})))
        t.start()
        req = _answer_once(ws)
        t.join(10)
        assert json.loads(base64.b64decode(req["body"]))["stream"] is False


def test_an_unknown_model_is_404_and_the_list_holds_only_servable_models():
    with TestClient(app) as c, ExitStack() as stack:
        ws, pid, _ = connect(c, stack, state={"gpu": LAPTOP, "models": [
            {"id": "qwen", "kind": "chat", "engine": "lmstudio", "loaded": True},
            {"id": "big-27b", "kind": "chat", "engine": "lmstudio", "loaded": False}]})
        r = c.post("/market/v1/chat/completions", json={"model": "gpt-4o", "messages": [{"role": "user", "content": "x"}]})
        assert r.status_code == 404 and r.json()["error"]["code"] == "model_not_found"
        assert {m["id"] for m in c.get("/market/v1/models").json()["data"]} == {"qwen"}
        assert c.post("/market/v1/chat/completions", json={"model": "big-27b", "messages": [{"role": "user", "content": "x"}]}).status_code == 503


def test_per_gpu_access_controls_hub_and_public_routing(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "PILOT", True)
    monkeypatch.setenv("DYNAMIS_ADMIN_PASSWORD", "test-admin")
    monkeypatch.setenv("DYNAMIS_TRUST_READER_TOKEN", "test-reader")
    monkeypatch.setenv("DYNAMIS_TRUST_FILE", str(tmp_path / "trusted.json"))
    monkeypatch.setenv("DYNAMIS_TRUSTED_INFERENCE_TOKEN", "test-owner")
    monkeypatch.setattr(server, "SESSION_API_KEY", "session-operator")
    token_file = tmp_path / "hestia.token"
    token_file.write_text("a" * 64)
    monkeypatch.setenv("DYNAMIS_HESTIA_TOKEN_FILE", str(token_file))
    monkeypatch.setattr(server, "_hestia_calls", server.deque())
    admin = {"Authorization": "Bearer test-admin"}
    owner = {"Authorization": "Bearer test-owner"}
    hestia = {"X-Dynamis-Hestia-Token": "a" * 64}
    attempts = []

    async def record(p, method, path, headers, body, request, *, audience):
        attempts.append(audience)
        return server.JSONResponse({"data": [{"embedding": [0.1, 0.2]}]})

    monkeypatch.setattr(server, "_forward", record)
    with TestClient(app) as c, ExitStack() as stack:
        _, pid, _ = connect(c, stack, state={"gpu": LAPTOP, "wallet": "0x" + "ab" * 20,
            "models": [{"id": "test-embed", "kind": "embed", "engine": "ollama", "loaded": True},
                       {"id": "test-chat", "kind": "chat", "engine": "ollama", "loaded": True}],
            "tariffs": [{"capability": "gpu.chat@v1", "unit": "per_m_out", "price": 0.1}]})
        monkeypatch.setenv("DYNAMIS_HESTIA_PROVIDER_IDS", pid)
        access = f"/v1/operator/providers/{pid}/access"
        trust = f"/v1/operator/providers/{pid}/trust"
        direct = f"/p/{pid}/v1/embeddings"
        helper = "/v1/internal/hestia/check"
        assert c.put(access, json={"access": "hub"}).status_code == 401
        assert c.put(access, headers=admin, json={"access": "everyone"}).status_code == 422
        assert c.put(trust, headers=admin, json={"trusted": True}).is_success
        assert c.put(access, headers=admin, json={"access": "owner"}).is_success
        assert c.post(helper, headers=hestia, json={"provider": pid}).status_code == 503
        assert c.post(direct, headers=owner, json={}).is_success
        assert c.put(access, headers=admin, json={"access": "hub"}).is_success
        assert c.post(helper, headers=hestia, json={"provider": pid}).is_success
        assert c.post(direct, json={}).status_code == 403
        assert c.post("/market/v1/chat/completions", json={"model": "test-chat"}).status_code == 404
        assert c.post("/v1/market/session", headers={"Authorization": "Bearer session-operator"},
                      json={"model": "test-chat", "minutes": 5}).status_code == 503
        assert c.get("/market/v1/models").json()["data"] == []
        assert c.get("/v1/market/status").json()["models"] == []
        with pytest.raises(server.HTTPException, match="no ready paid provider"):
            server._paid_quote({"model": "test-chat"}, provider_id=pid)
        assert c.put(access, headers=admin, json={"access": "public"}).is_success
        assert [x["id"] for x in c.get("/market/v1/models").json()["data"]] == ["test-chat", "test-embed"]
        assert server._paid_quote({"model": "test-chat"}, provider_id=pid)["provider"] == pid
        assert c.post(direct, json={}).is_success
        assert c.put(access, headers=admin, json={"access": "hub"}).is_success
        server.hub.providers[pid].seen_at -= 1000
        row = c.get("/v1/operator/providers", headers=admin).json()["providers"][0]
        assert row["access"] == "hub" and row["status"] == "offline"
        assert attempts == ["owner", "hub", "public"]


@pytest.mark.parametrize("slots", [1, 2])
def test_owner_can_take_the_next_slot_while_hub_work_is_active(monkeypatch, tmp_path, slots):
    monkeypatch.setattr(server, "PILOT", False)
    monkeypatch.setenv("DYNAMIS_ADMIN_PASSWORD", "test-admin")
    monkeypatch.setenv("DYNAMIS_TRUSTED_INFERENCE_TOKEN", "test-owner")
    monkeypatch.setenv("DYNAMIS_TRUST_FILE", str(tmp_path / "trusted.json"))
    monkeypatch.setattr(server, "_hestia_calls", server.deque())
    token_file = tmp_path / "hestia.token"
    token_file.write_text("a" * 64)
    monkeypatch.setenv("DYNAMIS_HESTIA_TOKEN_FILE", str(token_file))
    admin = {"Authorization": "Bearer test-admin"}
    owner = {"Authorization": "Bearer test-owner"}
    hestia = {"X-Dynamis-Hestia-Token": "a" * 64}
    body = b'{"data":[{"embedding":[0.1,0.2]}]}'

    from concurrent.futures import ThreadPoolExecutor

    with TestClient(app) as c, ExitStack() as stack, ThreadPoolExecutor(max_workers=2) as workers:
        ws, pid, _ = connect(c, stack, state={"gpu": LAPTOP, "models": [
            {"id": "test-embed", "kind": "embed", "engine": "ollama", "loaded": True},
        ]})
        _load(ws, slots=slots, running=0, freeInSec=0, heavyFreeInSec=0)
        monkeypatch.setenv("DYNAMIS_HESTIA_PROVIDER_IDS", pid)
        assert c.put(f"/v1/operator/providers/{pid}/trust", headers=admin, json={"trusted": True}).is_success
        assert c.put(f"/v1/operator/providers/{pid}/access", headers=admin, json={"access": "hub"}).is_success
        helper = "/v1/internal/hestia/check"
        background = workers.submit(c.post, helper, headers=hestia, json={"provider": pid, "text": "hub"})
        first = ws.receive_json()
        assert json.loads(base64.b64decode(first["body"]))["input"] == "hub"
        foreground = workers.submit(c.post, f"/p/{pid}/v1/embeddings", headers=owner, json={"input": "owner"})
        if slots == 1:
            deadline = time.monotonic() + 2
            while not server.hub.providers[pid].owner_waiting and time.monotonic() < deadline:
                time.sleep(0.01)
            assert server.hub.providers[pid].owner_waiting == 1
            assert not foreground.done()
        assert c.post(helper, headers=hestia, json={"provider": pid}).status_code == 429

        def respond(message):
            ws.send_json({"type": "response", "rid": message["rid"], "status": 200,
                          "headers": {"content-type": "application/json"},
                          "body": base64.b64encode(body).decode()})
        if slots == 1:
            respond(first)
        second = ws.receive_json()
        assert json.loads(base64.b64decode(second["body"]))["input"] == "owner"
        respond(second)
        if slots == 2:
            respond(first)
        assert foreground.result(timeout=3).status_code == 200 and background.result(timeout=3).status_code == 200
        assert not server.hub.providers[pid].background_requests
