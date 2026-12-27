"""Relay: provider tiers, end-to-end sealed requests, attestation over the tunnel, confidential routing, placements."""
import asyncio
import base64
import functools
import json
import threading
import time
from contextlib import ExitStack
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from fastapi.testclient import TestClient

from dynamis_server import app as server
from dynamis_server import attest, governance, ownerkey, private, revocation, seal
from dynamis_server import store as store_mod
from dynamis_server.app import app, tunnel_message

import test_attest as ta

GPU = {"name": "H100", "vramTotalGb": 80, "vramFreeGb": 70, "bandwidthGbs": 3000}
MODEL = {"id": "tiny-q4", "kind": "chat", "loaded": True, "engine": "ollama"}


@pytest.fixture(autouse=True)
def clean(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "OPEN_ENROLLMENT", True)
    monkeypatch.setenv("DYNAMIS_KBS_KEY_FILE", str(tmp_path / "kbs.key"))
    monkeypatch.setattr(private, "_kbs", None)
    server.hub.providers.clear()
    private.placements.clear()
    yield
    server.hub.providers.clear()


class Agent:
    def __init__(self, client, stack, *, tier="provider-visible", models=(MODEL,), placements=None, revocations=False):
        self.key = Ed25519PrivateKey.generate()
        self.seal_key = X25519PrivateKey.generate()
        self.pub = base64.b64encode(self.key.public_key().public_bytes_raw()).decode()
        self.ws = stack.enter_context(client.websocket_connect("/v1/tunnel"))
        challenge = self.ws.receive_json()["challenge"]
        self.ws.send_json({"publicKey": self.pub, "signature": base64.b64encode(self.key.sign(tunnel_message(challenge, self.pub))).decode()})
        welcome = self.ws.receive_json()
        self.id, self.nonce = welcome["provider"], seal.b64d(welcome["attestNonce"], 32)
        if revocations:  # the owner's list follows the welcome
            self.revocations = self.ws.receive_json()
            assert self.revocations["type"] == "revocations"
        spub = seal.b64e(self.seal_key.public_key().public_bytes_raw())
        kid = seal.key_id(self.seal_key.public_key().public_bytes_raw())
        proof = seal.b64e(self.key.sign(seal.seal_key_proof_message(self.id, kid, spub, tier)))
        state = {"gpu": GPU, "models": list(models), "seal": {"kid": kid, "publicKey": spub, "tier": tier, "proof": proof}}
        if placements:
            state["placements"] = placements
        self.state(state)

    def state(self, state):
        self.ws.send_json({"type": "state", **state})
        self.ws.send_json({"type": "ping"})
        assert self.ws.receive_json()["type"] == "pong"

    def answer_sealed(self, reply=b'{"choices":[{"message":{"content":"hi"}}]}'):
        req = self.ws.receive_json()
        assert req["type"] == "request" and req["path"] == "/dynamis/sealed"
        env = json.loads(base64.b64decode(req["body"]))
        aad, body, rkey = seal.open_request(self.seal_key, env, provider=self.id)
        out = seal.seal_response(rkey, aad, 200, reply)
        self.ws.send_json({"type": "response", "rid": req["rid"], "status": 200, "headers": {"content-type": "application/json"},
                           "body": base64.b64encode(json.dumps(out).encode()).decode()})
        return req, body


def in_thread(fn):
    out = {}
    t = threading.Thread(target=lambda: out.setdefault("r", fn()))
    t.start()
    return t, out


def test_a_signed_seal_key_is_listed_but_a_claimed_confidential_tier_is_not_believed():
    with TestClient(app) as c, ExitStack() as stack:
        a = Agent(c, stack, tier="confidential")
        keys = c.get("/v1/seal/keys").json()["keys"]
        assert keys[0]["provider"] == a.id and keys[0]["tier"] == "provider-visible"
        assert c.get(f"/v1/providers/{a.id}").json()["privacy"]["tier"] == "provider-visible"
        a.state({"gpu": GPU, "models": [MODEL], "seal": dict(keys[0]["sealKey"], tier="provider-visible",
                                                             proof=seal.b64e(b"\0" * 64))})
        assert c.get("/v1/seal/keys").json()["keys"] == []  # a forged proof drops the key


def test_an_end_to_end_sealed_request_passes_the_relay_unread():
    with TestClient(app) as c, ExitStack() as stack:
        a = Agent(c, stack)
        k = c.get("/v1/seal/keys", params={"model": "tiny-q4"}).json()["keys"][0]
        body = {"model": "tiny-q4", "messages": [{"role": "user", "content": "the secret plan"}]}
        env, rkey = seal.seal_request(seal.b64d(k["sealKey"]["publicKey"]), body, path="/v1/chat/completions", provider=a.id)
        t, out = in_thread(lambda: c.post("/market/v1/sealed", json=env))
        req, opened = a.answer_sealed()
        t.join(5)
        assert b"secret plan" not in base64.b64decode(req["body"]) and opened == body
        r = out["r"]
        assert r.status_code == 200 and r.headers["x-dynamis-privacy"] == "provider-visible"
        assert seal.open_response(rkey, env["aad"], r.json()) == (200, b'{"choices":[{"message":{"content":"hi"}}]}')
        assert c.post("/market/v1/sealed", json=dict(env, kid="0" * 16)).status_code == 409


def test_confidential_requests_are_refused_rather_than_sent_to_a_readable_provider():
    with TestClient(app) as c, ExitStack() as stack:
        Agent(c, stack)
        r = c.post("/v1/market/chat", json={"model": "tiny-q4", "messages": [], "privacy": "confidential"})
        assert r.status_code == 503 and r.json()["error"] == "no_confidential_provider"
        assert c.post("/v1/market/chat", json={"messages": [], "privacy": "secret"}).status_code == 400


def test_an_attested_enclave_becomes_confidential_and_the_market_seals_to_it(monkeypatch, tmp_path):
    amd, nv = ta.make_fake_amd(), ta.make_nvidia()
    policy = tmp_path / "policy.json"
    policy.write_text(json.dumps(ta.POLICY))
    monkeypatch.setenv("DYNAMIS_ATTEST_POLICY_FILE", str(policy))
    monkeypatch.setattr(private.attest, "verify_evidence", functools.partial(attest.verify_evidence, chains=amd["chains"]))
    monkeypatch.setattr(private.attest, "nras_jwks", lambda: nv["jwks"])
    monkeypatch.setenv("DYNAMIS_NRAS", "1")
    with TestClient(app) as c, ExitStack() as stack:
        a = Agent(c, stack)
        pub = a.seal_key.public_key().public_bytes_raw()
        a.ws.send_json({"type": "attest", "evidence": ta.evidence(amd, nv, a.nonce, pub, [])})
        result = a.ws.receive_json()
        assert result["type"] == "attested" and "certificate" in result, result
        kbs = c.get("/v1/privacy").json()["keyBroker"]
        cert = attest.verify_certificate(result["certificate"], seal.b64d(kbs["publicKey"]))
        assert cert["provider"] == a.id and c.get("/v1/privacy").json()["providers"][a.id] == "confidential"
        # Nothing an unauthenticated caller sees names the physical CPU; the operator's audit log does.
        chip = attest.parse_snp(seal.b64d(ta.evidence(amd, nv, a.nonce, pub, [])["cpu"]["report"]))["chipId"]
        public = json.dumps([result, c.get(f"/p/{a.id}/").json(), c.get("/v1/privacy").json()])
        assert "chipId" not in public and chip.hex()[:16] not in public
        logged = [e for e in governance.audit_tail() if e["action"] == "attested"]
        assert logged and logged[-1]["provider"] == a.id and logged[-1]["chipId"] == chip.hex()[:16]
        a.ws.send_json({"type": "attest", "evidence": ta.evidence(amd, nv, a.nonce, pub, [])})  # the same nonce again
        refused = a.ws.receive_json()
        assert "error" in refused
        assert c.get("/v1/privacy").json()["providers"][a.id] == "provider-visible"
        nonce = seal.b64d(refused["nonce"])  # each answer carries the next nonce
        a.ws.send_json({"type": "attest", "evidence": ta.evidence(amd, nv, nonce, pub, [])})
        assert "certificate" in a.ws.receive_json()
        t, out = in_thread(lambda: c.post("/v1/market/chat", json={"model": "tiny-q4", "privacy": "confidential",
                                                                   "messages": [{"role": "user", "content": "ssh key"}]}))
        req, body = a.answer_sealed()
        t.join(5)
        assert b"ssh key" not in base64.b64decode(req["body"]) and body["messages"][0]["content"] == "ssh key"
        assert out["r"].status_code == 200 and out["r"].headers["x-dynamis-privacy"] == "confidential"
        assert out["r"].json()["choices"][0]["message"]["content"] == "hi"


@pytest.mark.parametrize("failure", [OSError("connect to http://10.0.0.5:8742/keys failed"), IndexError("10.0.0.5"),
                                     AttributeError("10.0.0.5")])
def test_an_unforeseen_failure_ends_the_old_certificate_and_is_not_quoted_to_the_provider(monkeypatch, failure):
    """AttributeError and IndexError used to pass by: the agent got no answer and no next nonce, and kept its certificate."""
    def fails(*_a, **_k):
        raise failure

    p = SimpleNamespace(id="p" + "1" * 20, attest_nonce=b"n" * 32, state={}, cert={"certificate": {"publicKey": "old"}})
    monkeypatch.setattr(private.attest, "verify_evidence", fails)
    answer = asyncio.run(private.on_attest(p, {"evidence": {}}))
    assert p.cert is None and answer["error"] == "the evidence could not be checked" and "10.0.0.5" not in json.dumps(answer)
    assert seal.b64d(answer["nonce"]) == p.attest_nonce != b"n" * 32


def test_placement_sends_the_signed_manifest_and_a_token_and_tracks_progress(monkeypatch, tmp_path):
    st = store_mod.Store(tmp_path / "store")
    files = [{"path": "tiny-q4.gguf", "size": 400_000_000, "sha256": "ab" * 32, "checked": "hf-lfs-sha256"}]
    manifest = {"schema": "dynamis-model/1", "id": "tiny-q4", "kind": "chat", "format": "gguf", "files": files,
                "size": 400_000_000, "contentDigest": store_mod.content_digest(files), "license": {"id": "apache-2.0"},
                "source": {"type": "huggingface", "repo": "a/b", "commit": "c" * 40}, "encrypted": None}
    owner = Ed25519PrivateKey.generate()
    owner_pub = owner.public_key().public_bytes_raw()
    monkeypatch.setattr(ownerkey, "KEYS", [seal.b64e(owner_pub)])

    def owner_signed(d):
        return dict(d, owner={"keyId": ownerkey.key_id(owner_pub),
                              "signature": seal.b64e(owner.sign(ownerkey.PREFIX + seal.b64d(d["signed"])))})

    doc = owner_signed(st.sign(manifest))
    secret_doc = owner_signed(st.sign(dict(manifest, id="secret-q4", encrypted={"alg": store_mod.ENC_ALG})))
    unsigned = st.sign(dict(manifest, id="fresh-q4"))  # approved and checked, not yet signed by the owner
    forged = dict(unsigned, owner={"keyId": ownerkey.key_id(owner_pub), "signature": doc["owner"]["signature"]})
    calls = []

    def fake_store(method, path, body=None, admin=True, timeout=15):
        calls.append((method, path, admin))
        if path.endswith("/tokens"):
            return {"token": "dst1.x.y"}
        if "fresh" in path:
            return unsigned
        if "forged" in path:
            return forged
        return secret_doc if "secret" in path else doc

    monkeypatch.setattr(private, "_store_call", fake_store)
    monkeypatch.setenv("DYNAMIS_STORE_PUBLIC_KEY", seal.b64e(st.public_key))
    monkeypatch.setenv("DYNAMIS_PLACEMENT_TOKEN", "place-secret")
    monkeypatch.setenv("DYNAMIS_ADMIN_PASSWORD", "admin-password")
    registry = tmp_path / "trusted.json"
    monkeypatch.setenv("DYNAMIS_TRUST_FILE", str(registry))
    monkeypatch.delenv("DYNAMIS_PLACEMENT_SCOPE", raising=False)
    auth = {"Authorization": "Bearer place-secret"}

    def trust(*agents):
        # Trusted (inside the ecosystem) and still listed in the public market, as a sharing provider would be.
        registry.write_text(json.dumps({"providers": [a.id for a in agents], "access": {a.id: "public" for a in agents}}))

    with TestClient(app) as c, ExitStack() as stack:
        stranger = Agent(c, stack, models=(), placements={"accept": True, "engine": "ollama", "diskFreeGb": 30,
                                                          "isolation": "vm"})
        # Outside this hub's ecosystem by default: no placement, whatever the provider allows.
        r = c.post("/v1/placements", json={"model": "tiny-q4"}, headers=auth)
        assert r.status_code == 409 and "ecosystem" in r.json()["detail"]["reasons"][stranger.id]
        stranger.ws.close()
        no = Agent(c, stack, models=())
        trust(no)
        assert c.post("/v1/placements", json={"model": "tiny-q4"}).status_code == 401
        # The /admin page's password works as well as the placement token.
        r = c.post("/v1/placements", json={"model": "tiny-q4"}, headers={"Authorization": "Bearer admin-password"})
        assert r.status_code == 409 and "not allowed" in r.json()["detail"]["reasons"][no.id]
        old = Agent(c, stack, models=(), placements={"accept": True, "engine": "ollama", "diskFreeGb": 30})
        trust(no, old)
        r = c.post("/v1/placements", json={"model": "tiny-q4"}, headers=auth)
        assert r.status_code == 409 and "isolated engine" in r.json()["detail"]["reasons"][old.id]
        old.ws.close()
        yes = Agent(c, stack, models=(), placements={"accept": True, "engine": "ollama", "diskFreeGb": 30,
                                                     "isolation": "vm"})
        trust(no, yes)
        assert c.post("/v1/placements", json={"model": "secret-q4"}, headers=auth).status_code == 409  # encrypted: enclave only
        for awaiting in ("fresh-q4", "forged-q4"):  # no owner signature, or one made over another manifest
            r = c.post("/v1/placements", json={"model": awaiting}, headers=auth)
            assert r.status_code == 409 and "awaiting the owner's signature" in r.json()["detail"], r.text
        r = c.post("/v1/placements", json={"model": "tiny-q4"}, headers=auth)
        assert r.status_code == 202 and r.json()["provider"] == yes.id and r.json()["privacy"] == "provider-visible"
        assert (r.json()["isolation"], r.json()["isolationVerified"]) == ("vm", False)
        frame = yes.ws.receive_json()
        assert frame["type"] == "place" and frame["token"] == "dst1.x.y" and frame["storeBase"].endswith("/store")
        assert store_mod.verify_document(frame["document"], st.public_key)["contentDigest"] == manifest["contentDigest"]
        for status in ("downloading", "verifying", "ready"):
            yes.ws.send_json({"type": "placement", "placement": frame["placement"], "status": status, "servedAs": "tiny-q4"})
        yes.state({"gpu": GPU, "models": [dict(MODEL, storeModel="tiny-q4", contentDigest=manifest["contentDigest"])]})
        listed = c.get("/v1/placements", headers=auth).json()["placements"][0]
        assert listed["status"] == "ready" and listed["servedAs"] == "tiny-q4"
        m = c.get("/v1/market/models").json()["models"][0]
        assert m["id"] == "tiny-q4" and m["contentDigest"] == manifest["contentDigest"]
        assert c.delete(f"/v1/placements/{frame['placement']}", headers=auth).json()["status"] == "removed"
        assert yes.ws.receive_json()["type"] == "unplace"


def test_paid_mode_keeps_confidential_strict_and_sealed_calls_for_the_operator(monkeypatch):
    monkeypatch.setattr(server, "PILOT", False)
    with TestClient(app) as c, ExitStack() as stack:
        a = Agent(c, stack)
        with pytest.raises(Exception) as e:
            server._paid_quote({"model": "tiny-q4", "max_tokens": 8, "privacy": "confidential"})
        assert "confidential" in str(e.value.detail)
        k = c.get("/v1/seal/keys").json()["keys"][0]
        env, _ = seal.seal_request(seal.b64d(k["sealKey"]["publicKey"]), {"model": "tiny-q4", "messages": []},
                                   path="/v1/chat/completions", provider=a.id)
        assert c.post("/market/v1/sealed", json=env).status_code == 503  # not metered: operator only


def test_the_admin_page_inspects_approves_and_lists_through_the_relay(monkeypatch, tmp_path):
    calls = []
    cand = {"id": "cand-" + "a" * 12, "repo": "a/b", "commit": "c" * 40, "license": {"id": "apache-2.0"},
            "gated": False, "files": [{"path": "m-q4.gguf", "size": 4_000_000_000, "role": "weights"},
                                      {"path": "LICENSE", "size": 10_000, "role": "extra"}]}

    def fake_store(method, path, body=None, admin=True, timeout=15):
        calls.append((method, path, body, admin))
        if path == "/store/healthz":
            return {"ok": True, "usedGb": 0, "quotaGb": 6}
        if path == "/store/v1/models":
            return {"models": []}
        if path == "/store/v1/candidates" and method == "GET":
            return {"candidates": []}
        if path == f"/store/v1/candidates/{cand['id']}" and method == "GET":
            return dict(cand, licenseText="Apache License 2.0")
        if path == "/store/v1/candidates":
            return dict(cand, files=[dict(f) for f in cand["files"]])
        if path.endswith("/approve"):
            return {"job": "pull-" + "b" * 12, "status": "queued"}
        return {"status": "downloading", "done": 1, "total": 2}

    monkeypatch.setattr(private, "_store_call", fake_store)
    monkeypatch.setenv("DYNAMIS_ADMIN_PASSWORD", "admin-password")
    monkeypatch.setenv("DYNAMIS_TRUST_FILE", str(tmp_path / "trusted.json"))
    monkeypatch.delenv("DYNAMIS_PLACEMENT_SCOPE", raising=False)
    admin = {"Authorization": "Bearer admin-password"}
    with TestClient(app) as c:
        assert c.get("/v1/operator/store").status_code == 401
        overview = c.get("/v1/operator/store", headers=admin).json()
        assert overview["scope"] == "ecosystem" and overview["models"] == [] and overview["providers"] == []
        r = c.post("/v1/operator/store/inspect", json={"repo": "a/b"}, headers=admin)
        assert r.status_code == 200, r.text
        weights = next(f for f in r.json()["files"] if f["role"] == "weights")
        assert weights["needGb"] == round(4 * 1.15 + 0.7, 1)
        body = {"files": ["m-q4.gguf", "LICENSE"], "name": "m", "kind": "chat", "accept_license": "apache-2.0"}
        assert c.post(f"/v1/operator/store/candidates/{cand['id']}/approve", json=body, headers=admin).status_code == 202
        assert c.get("/v1/operator/store/pulls/pull-" + "b" * 12, headers=admin).json()["status"] == "downloading"
        assert c.get("/admin-models.js").status_code == 200
    # Every store call carried the store's administration token: the store answers its relay only.
    assert calls and all(admin_flag for *_, admin_flag in calls)
    assert ("POST", f"/store/v1/candidates/{cand['id']}/approve", body, True) in calls


def test_the_owner_lists_models_awaiting_signature_and_uploads_a_signature(monkeypatch, tmp_path):
    calls = []
    doc = {"manifest": {"id": "m-q4", "contentDigest": "sha256:" + "a" * 64}, "signed": "e30=", "signature": "x"}

    def fake_store(method, path, body=None, admin=True, timeout=15):
        calls.append((method, path, body))
        if path == "/store/v1/models":
            return {"models": [{"id": "m-q4", "status": "awaiting-signature"}, {"id": "s-q4", "status": "signed"}]}
        if path.startswith("/store/v1/models/") and method == "GET":
            return doc
        return {"model": "m-q4", "status": "signed"}

    monkeypatch.setattr(private, "_store_call", fake_store)
    monkeypatch.setenv("DYNAMIS_ADMIN_PASSWORD", "admin-password")
    admin = {"Authorization": "Bearer admin-password"}
    with TestClient(app) as c:
        assert c.get("/v1/operator/store/signatures").status_code == 401
        out = c.get("/v1/operator/store/signatures", headers=admin).json()
        assert [m["id"] for m in out["models"]] == ["m-q4"] and out["models"][0]["document"] == doc
        assert len(c.get("/v1/operator/store/signatures?all=true", headers=admin).json()["models"]) == 2
        body = {"keyId": "owner-" + "b" * 16, "signature": "c2ln", "contentDigest": "sha256:" + "a" * 64}
        assert c.post("/v1/operator/store/models/m-q4/owner-signature", json=dict(body, extra=1),
                      headers=admin).status_code == 422
        r = c.post("/v1/operator/store/models/m-q4/owner-signature", json=body, headers=admin)
        assert r.status_code == 200 and r.json()["status"] == "signed"
        assert calls[-1] == ("POST", "/store/v1/models/m-q4/owner-signature", body)
        log = c.get("/v1/operator/audit", headers=admin).json()
        assert any(e["action"] == "store.owner-sign" and e["model"] == "m-q4" for e in log["audit"])


def test_a_placement_download_shows_its_size_speed_and_time_left():
    rec = {"id": "pl-x", "provider": "p1", "status": "sent", "size": 6_000_000}
    for t, done in ((0.0, 0), (2.0, 200_000), (4.0, 400_000), (6.0, 600_000)):
        rec["status"] = "downloading"
        private._download_rate(rec, {"progress": done}, t)
    assert rec["bytesPerSec"] == 100_000 and rec["etaSec"] == 54
    shown = private.public_placement(rec)
    assert "_samples" not in shown and shown["size"] == 6_000_000
    # A stall shows within the window: the old fast start drops out.
    for t in range(8, 130, 2):
        private._download_rate(rec, {"progress": 600_000}, float(t))
    assert rec["bytesPerSec"] == 0 and "etaSec" not in rec
    # The agent starts over (a new attempt): measured afresh, never negative.
    private._download_rate(rec, {"progress": 1000}, 130.0)
    private._download_rate(rec, {"progress": 501_000}, 135.0)
    assert rec["bytesPerSec"] == 100_000
    rec["status"] = "loading"
    private._download_rate(rec, {}, 140.0)
    assert not {"bytesPerSec", "etaSec", "_samples"} & set(rec)


def test_the_owners_revocation_list_refuses_takes_down_and_only_grows(monkeypatch, tmp_path):
    st = store_mod.Store(tmp_path / "store")
    files = [{"path": "tiny-q4.gguf", "size": 400_000_000, "sha256": "ab" * 32, "checked": "hf-lfs-sha256"}]
    manifest = {"schema": "dynamis-model/1", "id": "tiny-q4", "kind": "chat", "format": "gguf", "files": files,
                "size": 400_000_000, "contentDigest": store_mod.content_digest(files), "license": {"id": "apache-2.0"},
                "source": {"type": "huggingface", "repo": "a/b", "commit": "c" * 40}, "encrypted": None}
    owner, stranger = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    owner_pub = owner.public_key().public_bytes_raw()
    kid = ownerkey.key_id(owner_pub)
    monkeypatch.setattr(ownerkey, "KEYS", [seal.b64e(owner_pub)])
    doc = st.sign(manifest)
    doc["owner"] = {"keyId": kid, "signature": seal.b64e(owner.sign(ownerkey.PREFIX + seal.b64d(doc["signed"])))}
    monkeypatch.setattr(private, "_store_call", lambda m, p, b=None, admin=True, timeout=15:
                        {"token": "dst1.x.y"} if p.endswith("/tokens") else doc)
    monkeypatch.setenv("DYNAMIS_STORE_PUBLIC_KEY", seal.b64e(st.public_key))
    monkeypatch.setenv("DYNAMIS_ADMIN_PASSWORD", "admin-password")
    monkeypatch.setenv("DYNAMIS_PLACEMENT_SCOPE", "open")
    auth = {"Authorization": "Bearer admin-password"}

    def revocations(serial, entries, key=owner, key_id=kid):
        signed = json.dumps({"schema": revocation.SCHEMA, "serial": serial, "issuedAt": 1, "entries": entries}).encode()
        return {"signed": seal.b64e(signed), "keyId": key_id, "signature": seal.b64e(key.sign(revocation.PREFIX + signed))}

    caps = {"accept": True, "engine": "ollama", "diskFreeGb": 30, "isolation": "vm"}
    with TestClient(app) as c, ExitStack() as stack:
        assert c.get("/v1/owner/revocations").json()["document"] is None
        a = Agent(c, stack, models=(), placements=caps)
        r = c.post("/v1/placements", json={"model": "tiny-q4"}, headers=auth)
        assert r.status_code == 202 and r.json()["ownerKeyId"] == kid
        pl = a.ws.receive_json()["placement"]
        entry = {"contentDigest": manifest["contentDigest"], "model": "tiny-q4", "reason": "a bad build", "at": 2}
        # Only the owner's key signs a list, and only the operator may hand it in.
        assert c.post("/v1/operator/revocations", json=revocations(1, [entry])).status_code == 401
        bad = revocations(1, [entry], key=stranger)
        assert c.post("/v1/operator/revocations", json=bad, headers=auth).status_code == 400
        out = c.post("/v1/operator/revocations", json=revocations(1, [entry]), headers=auth).json()
        assert out == {"serial": 1, "entries": 1, "removedPlacements": [pl], "sentToProviders": 1}
        assert a.ws.receive_json() == {"type": "unplace", "placement": pl, "model": "tiny-q4"}
        assert a.ws.receive_json()["type"] == "revocations"
        listed = c.get("/v1/placements", headers=auth).json()["placements"][0]
        assert listed["status"] == "removed" and "revoked" in listed["error"]
        r = c.post("/v1/placements", json={"model": "tiny-q4"}, headers=auth)
        assert r.status_code == 409 and "a bad build" in r.json()["detail"]
        # The list only grows: an older serial, or a newer list without the entry, is refused.
        assert c.post("/v1/operator/revocations", json=revocations(1, [entry]), headers=auth).status_code == 400
        r = c.post("/v1/operator/revocations", json=revocations(2, []), headers=auth)
        assert r.status_code == 400 and "cannot be taken back" in r.json()["detail"]
        # A new agent hears the list at once; the public copy verifies against the pinned keys.
        b = Agent(c, stack, models=(), placements=caps, revocations=True)
        assert revocation.verify(b.revocations["document"])["entries"] == [entry]
        assert revocation.verify(c.get("/v1/owner/revocations").json()["document"])["serial"] == 1
        # Revoking the key itself takes every placement it signed.
        r = c.post("/v1/operator/revocations", json=revocations(2, [entry, {"keyId": kid, "reason": "key lost"}]),
                   headers=auth)
        assert r.status_code == 200 and r.json()["entries"] == 2
        assert revocation.revoked() == ({manifest["contentDigest"]}, {kid})


def test_placement_records_survive_a_relay_restart():
    private.placements["pl-a"] = {"id": "pl-a", "model": "m", "provider": "p1", "status": "ready", "createdAt": 5,
                                  "_samples": [(1.0, 2.0)], "bytesPerSec": 9}
    private.save_placements()
    private.placements.clear()
    private.load_placements()
    assert private.placements == {"pl-a": {"id": "pl-a", "model": "m", "provider": "p1", "status": "ready", "createdAt": 5}}
    private.placements["pl-a"]["provider"] = "p2"
    private.load_placements()  # a loaded record never overwrites the live one
    assert private.placements["pl-a"]["provider"] == "p2"
