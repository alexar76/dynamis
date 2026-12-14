"""Model store: pulls checked against Hugging Face's own hashes, licence and gating, signed manifests, tokens, keys."""
import hashlib
import http.server
import json
import threading
import time

import sys

import pytest

from conftest import gguf
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from fastapi.testclient import TestClient

from dynamis_server import attest, seal
from dynamis_server import store as store_mod

WEIGHTS = gguf()
CONFIG = b'{"architectures":["Qwen2ForCausalLM"]}'
COMMIT = "9217f5db79a29953eb74d5343926648285ec7e67"


def git_sha1(b):
    return hashlib.sha1(f"blob {len(b)}\0".encode() + b).hexdigest()


class FakeHF(http.server.BaseHTTPRequestHandler):
    files = {"model-q4.gguf": WEIGHTS, "config.json": CONFIG, "pytorch_model.bin": b"pickle"}
    info = {}

    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path.startswith("/api/models/"):
            body = json.dumps(self.info).encode()
        else:
            name = self.path.rsplit("/", 1)[1]
            body = self.files.get(name, b"")
            if self.server.corrupt and name.endswith(".gguf"):
                body = body[:-1] + b"X"
        self.send_response(200)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def hf_info(license="apache-2.0", gated=False):
    return {"sha": COMMIT, "gated": gated, "cardData": {"license": license}, "tags": [f"license:{license}"], "siblings": [
        {"rfilename": "model-q4.gguf", "size": len(WEIGHTS), "blobId": "x", "lfs": {"sha256": hashlib.sha256(WEIGHTS).hexdigest()}},
        {"rfilename": "config.json", "size": len(CONFIG), "blobId": git_sha1(CONFIG)},
        {"rfilename": "pytorch_model.bin", "size": 6, "blobId": git_sha1(b"pickle")}]}


@pytest.fixture
def env(tmp_path, monkeypatch):
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeHF)
    srv.corrupt = False
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    FakeHF.info = hf_info()
    monkeypatch.setattr(store_mod, "HF", f"http://127.0.0.1:{srv.server_address[1]}")
    monkeypatch.setattr(store_mod, "MIN_FREE", 0)
    monkeypatch.setattr(store_mod, "store", store_mod.Store(tmp_path))
    monkeypatch.setenv("DYNAMIS_STORE_ADMIN_TOKEN", "admin-secret")
    monkeypatch.delenv("DYNAMIS_HF_TOKEN", raising=False)
    yield {"srv": srv, "client": TestClient(store_mod.app), "auth": {"Authorization": "Bearer admin-secret"}}
    srv.shutdown()


def pull(env, **body):
    """Inspect, then approve: the only way a model enters the store. A refused approval comes back as status refused."""
    c = env["client"]
    cand = c.post("/store/v1/candidates", json={"repo": "Qwen/Test-GGUF"}, headers=env["auth"])
    assert cand.status_code == 200, cand.text
    r = c.post(f"/store/v1/candidates/{cand.json()['id']}/approve", headers=env["auth"],
               json={"accept_license": "apache-2.0", "files": ["model-q4.gguf", "config.json"], **body})
    if r.status_code == 400:
        return {"status": "refused", "error": r.json()["detail"]}
    assert r.status_code == 202, r.text
    for _ in range(200):
        job = c.get(r.json()["check"], headers=env["auth"]).json()
        if job["status"] in ("ready", "failed"):
            return job
        time.sleep(0.02)
    raise AssertionError("pull did not finish")


def test_a_pull_is_pinned_signed_and_served_only_with_a_placement_token(env):
    c = env["client"]
    assert c.post("/store/v1/candidates", json={"repo": "a/b"}).status_code == 401
    job = pull(env, name="test-q4")
    assert job["status"] == "ready", job
    # The store answers its relay only: no public listing or manifest.
    assert c.get("/store/v1/models").status_code == 401 and c.get("/store/v1/models/test-q4").status_code == 401
    assert set(c.get("/store/healthz").json()) == {"ok", "version"}
    doc = c.get("/store/v1/models/test-q4", headers=env["auth"]).json()
    key = seal.b64d(c.get("/store/v1/key").json()["publicKey"])
    m = store_mod.verify_document(doc, key)
    assert m["source"]["commit"] == COMMIT and m["license"]["id"] == "apache-2.0" and m["gated"] is False
    assert {f["path"]: f["checked"] for f in m["files"]} == {"model-q4.gguf": "hf-lfs-sha256", "config.json": "hf-git-blob-sha1"}
    assert c.get("/store/v1/models", headers=env["auth"]).json()["models"][0]["contentDigest"] == m["contentDigest"]
    assert m["approval"]["approvedBy"] == "operator" and m["approval"]["inspectedRevision"] == "main"
    assert "chatTemplate" not in m  # the test file's template names no known family
    assert store_mod.template_family("{{ '<|im_start|>' + m.role }}") == "chatml"
    assert store_mod.template_family("<|start_header_id|>user") == "llama3" and store_mod.template_family("x") is None
    # A ChatML template that can reason (Qwen3, Qwen3.5) is its own family; Qwen2.5's has no <think> and stays chatml.
    assert store_mod.template_family("<|im_start|>assistant\n{%- if enable_thinking %}<think>\n{%- endif %}") == "qwen3-plain"
    # Qwen3.5 calls tools in XML: the family the 9B was signed with, which agent 0.2.14 gives tools.
    assert store_mod.template_family("<|im_start|>{{- '<tool_call>\\n<function=' }}<think>") == "qwen3"
    assert store_mod.template_family("<think>") is None
    assert m["source"]["revision"] == COMMIT  # the approval pins the inspected commit
    url = "/store/v1/models/test-q4/files/model-q4.gguf"
    assert c.get(url).status_code == 401
    tok = c.post("/store/v1/tokens", json={"model": "test-q4", "provider": "p" + "a" * 20}, headers=env["auth"]).json()["token"]
    got = c.get(url, headers={"Authorization": f"Bearer {tok}"})
    assert got.status_code == 200 and hashlib.sha256(got.content).hexdigest() == m["files"][0]["sha256"]
    part = c.get(url, headers={"Authorization": f"Bearer {tok}", "Range": "bytes=4-7"})
    assert part.status_code == 206 and part.content == WEIGHTS[4:8]  # resumable downloads
    other = env["client"].post("/store/v1/tokens", json={"model": "test-q4", "provider": "p" + "b" * 20}, headers=env["auth"]).json()["token"]
    assert c.get("/store/v1/models/missing/files/x", headers={"Authorization": f"Bearer {other}"}).status_code == 404
    forged = dict(doc, signed=seal.b64e(seal.b64d(doc["signed"]).replace(b"apache-2.0", b"apache-2.1")))
    with pytest.raises(ValueError):
        store_mod.verify_document(forged, key)


def test_licence_gating_pickles_and_corruption_stop_a_pull(env):
    assert "showed the licence 'apache-2.0'" in pull(env, accept_license="mit")["error"]
    assert "refused files are never stored" in pull(env, files=["pytorch_model.bin", "model-q4.gguf"])["error"]
    assert "was not in the inspection" in pull(env, files=["other.gguf"])["error"]
    FakeHF.info = hf_info(gated="manual")
    assert "gated" in pull(env)["error"]
    FakeHF.info = hf_info()
    env["srv"].corrupt = True
    assert "differs from Hugging Face" in pull(env)["error"]
    assert env["client"].get("/store/v1/models", headers=env["auth"]).json()["models"] == []


def test_nothing_enters_the_store_without_an_approval_of_an_inspection(env):
    c, auth = env["client"], env["auth"]
    # The old direct pull is closed, even to the administration token.
    assert c.post("/store/v1/pulls", json={"repo": "Qwen/Test-GGUF"}, headers=auth).status_code == 410
    cand = c.post("/store/v1/candidates", json={"repo": "Qwen/Test-GGUF"}, headers=auth).json()
    roles = {f["path"]: f["role"] for f in cand["files"]}
    assert roles == {"model-q4.gguf": "weights", "config.json": "extra", "pytorch_model.bin": "refused"}
    assert cand["license"]["id"] == "apache-2.0" and cand["commit"] == COMMIT
    assert list(store_mod.store.root.glob("blobs/*")) == []  # inspecting downloads nothing
    approve = f"/store/v1/candidates/{cand['id']}/approve"
    body = {"accept_license": "apache-2.0", "files": ["model-q4.gguf"], "name": "tiny"}
    assert c.post(approve, json=body).status_code == 401
    assert c.post(approve, json=body, headers=auth).status_code == 202
    assert c.post(approve, json=body, headers=auth).status_code == 409  # one approval per inspection
    listed = c.get("/store/v1/candidates", headers=auth).json()["candidates"][0]
    assert listed["status"] == "approved" and listed["job"].startswith("pull-")


def test_an_encrypted_model_releases_its_key_only_to_an_attested_enclave(env, monkeypatch):
    c = env["client"]
    assert pull(env, name="secret-q4", encrypt=True)["status"] == "ready"
    doc = c.get("/store/v1/models/secret-q4", headers=env["auth"]).json()
    m = doc["manifest"]
    f = next(f for f in m["files"] if f["path"] == "model-q4.gguf")
    tok = c.post("/store/v1/tokens", json={"model": "secret-q4", "provider": "p" + "c" * 20}, headers=env["auth"]).json()["token"]
    cipher = c.get("/store/v1/models/secret-q4/files/model-q4.gguf", headers={"Authorization": f"Bearer {tok}"}).content
    assert WEIGHTS[:4096] not in cipher and hashlib.sha256(cipher).hexdigest() == f["cipherSha256"]
    kbs = attest.KeyBroker(None)
    monkeypatch.setenv("DYNAMIS_KBS_PUBLIC_KEY", seal.b64e(kbs.public_key))
    sk = X25519PrivateKey.generate()
    claims = {"publicKey": seal.b64e(sk.public_key().public_bytes_raw()), "models": [], "cpu": {"type": "sev-snp"}, "gpu": None}
    cert = kbs.issue("p" + "c" * 20, claims, 600)
    url = "/store/v1/models/secret-q4/key"
    assert c.post(url, json={"certificate": cert}).status_code == 401
    assert c.post(url, json={"certificate": attest.KeyBroker(None).issue("p" + "c" * 20, claims, 600)},
                  headers={"Authorization": f"Bearer {tok}"}).status_code == 403
    wrong_provider = kbs.issue("p" + "d" * 20, claims, 600)
    assert c.post(url, json={"certificate": wrong_provider}, headers={"Authorization": f"Bearer {tok}"}).status_code == 403
    r = c.post(url, json={"certificate": cert}, headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code == 200
    key = seal.open_from(sk, store_mod.KEY_INFO + b"secret-q4", r.json()["sealed"])
    src, dst = store_mod.store.root / "c.bin", store_mod.store.root / "p.bin"
    src.write_bytes(cipher)
    store_mod.decrypt_file(src, dst, key, "model-q4.gguf")
    assert hashlib.sha256(dst.read_bytes()).hexdigest() == f["sha256"]
    src.write_bytes(cipher[:-100])
    with pytest.raises(Exception):
        store_mod.decrypt_file(src, dst, key, "model-q4.gguf")  # a truncated file never decrypts


def test_a_gguf_that_is_malformed_or_carries_a_code_template_never_enters(env, monkeypatch):
    for bad, why in ((gguf()[:200], "lies outside the data"), (gguf(version=7), "version 7"),
                     (gguf(template="{{ cycler.__init__.__globals__.os.popen('id').read() }}"), "reaches for code")):
        monkeypatch.setattr(sys.modules[__name__], "WEIGHTS", bad)
        monkeypatch.setitem(FakeHF.files, "model-q4.gguf", bad)
        FakeHF.info = hf_info()
        job = pull(env, name="bad")
        assert job["status"] == "failed" and why in job["error"], job
    assert env["client"].get("/store/v1/models", headers=env["auth"]).json()["models"] == []
    assert store_mod.gguf_check.__name__  # the good file passes in the other tests


def test_an_approved_model_awaits_the_owners_offline_signature(env, monkeypatch):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from dynamis_server import ownerkey

    c = env["client"]
    assert pull(env, name="test-q4")["status"] == "ready"
    listed = c.get("/store/v1/models", headers=env["auth"]).json()["models"][0]
    assert listed["status"] == "awaiting-signature" and listed["ownerSignature"] is None
    doc = c.get("/store/v1/models/test-q4", headers=env["auth"]).json()
    owner = Ed25519PrivateKey.generate()
    pub = owner.public_key().public_bytes_raw()
    kid = ownerkey.key_id(pub)
    body = {"keyId": kid, "contentDigest": doc["manifest"]["contentDigest"],
            "signature": seal.b64e(owner.sign(ownerkey.PREFIX + seal.b64d(doc["signed"])))}
    url = "/store/v1/models/test-q4/owner-signature"
    assert c.post(url, json=body).status_code == 401
    monkeypatch.setattr(ownerkey, "KEYS", [])
    assert c.post(url, json=body, headers=env["auth"]).status_code == 503  # no key pinned yet: nothing is signed
    monkeypatch.setattr(ownerkey, "KEYS", [seal.b64e(pub)])
    assert c.get("/store/v1/key").json()["ownerKeys"][0]["keyId"] == kid
    other = Ed25519PrivateKey.generate()  # the store's own key, or any key but the owner's, is refused
    bad = dict(body, signature=seal.b64e(other.sign(ownerkey.PREFIX + seal.b64d(doc["signed"]))))
    assert c.post(url, json=bad, headers=env["auth"]).status_code == 400
    unprefixed = dict(body, signature=seal.b64e(owner.sign(seal.b64d(doc["signed"]))))
    assert c.post(url, json=unprefixed, headers=env["auth"]).status_code == 400
    stale = dict(body, contentDigest="sha256:" + "0" * 64)
    assert c.post(url, json=stale, headers=env["auth"]).status_code == 409
    r = c.post(url, json=body, headers=env["auth"])
    assert r.status_code == 200 and r.json()["status"] == "signed", r.text
    signed = c.get("/store/v1/models/test-q4", headers=env["auth"]).json()
    assert ownerkey.signed_by_owner(signed) == kid and signed["signed"] == doc["signed"]
    assert c.get("/store/v1/models", headers=env["auth"]).json()["models"][0]["status"] == "signed"
    # A new pull of the same model is a new manifest: it waits for the owner again.
    assert pull(env, name="test-q4", replace=True)["status"] == "ready"
    assert c.get("/store/v1/models", headers=env["auth"]).json()["models"][0]["status"] == "awaiting-signature"


def test_the_owner_key_is_pinned_identically_in_the_relay_and_the_agent():
    import re
    from pathlib import Path
    from dynamis_server import ownerkey

    go = (Path(__file__).resolve().parents[2] / "clients" / "agent" / "place.go").read_text()
    block = go[go.index("var builtinOwnerModelKeys = []string{"):]
    block = block[:block.index("\n}\n")]
    assert re.findall(r'"([A-Za-z0-9+/=]{44})"', block) == ownerkey.KEYS
    prefix = re.search(r'ownerModelPrefix = "([^"]+)"', go).group(1).encode().decode("unicode_escape").encode()
    assert prefix == ownerkey.PREFIX
