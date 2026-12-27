"""Our models on providers' GPUs, and what a provider can see of the requests.

- Placement: an operator picks a model from our store (store.py) and a provider; the relay sends the provider the
  store's signed manifest and a download token. By default (DYNAMIS_PLACEMENT_SCOPE=ecosystem) placements go only to
  providers inside this hub's ecosystem: the ones its operator marked trusted on this relay. Strangers get none unless
  the operator sets DYNAMIS_PLACEMENT_SCOPE=open. Either way the provider's owner must have allowed placements. The agent downloads the files from our store, checks every SHA-256,
  hands them to its engine and reports progress. The model then serves through the market like any other, under its
  store id, and the catalogue shows its content digest.
- Privacy: every provider has a tier (attest.py). A provider's seal key is bound to its tunnel identity by a signature;
  only a key the key broker certified after attestation makes a provider `confidential`. A buyer can seal a request
  end to end (`POST /market/v1/sealed`), so the relay sees only routing facts; or ask the market for
  `"privacy": "confidential"`, in which case the relay seals the request to an attested enclave and refuses rather than
  fall back to a provider that could read it.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from . import attest, governance, licence, ownerkey, revocation, seal
from .operator import inference_policy
from .store import MODEL_ID, verify_document

STORE_URL = os.environ.get("DYNAMIS_STORE_URL", "http://store:8742").rstrip("/")
log = logging.getLogger("dynamis.private")
ATTEST_TTL = int(os.environ.get("DYNAMIS_ATTEST_TTL", "21600"))
SEALED_PATHS = {"/v1/chat/completions", "/v1/embeddings"}
PRIVACY_NOTE = {
    attest.PROVIDER_VISIBLE: "The provider's computer decrypts and runs the request: its owner can read prompts and answers.",
    attest.CONFIDENTIAL: "Runs in an attested confidential VM with a confidential-computing GPU: the provider's root "
                         "account cannot read prompts or answers (hardware limits: no defence against physical memory "
                         "attacks or side channels; trusts AMD, NVIDIA and the published image).",
}


def _secret(name: str) -> str:
    value = os.environ.get(name, "")
    path = os.environ.get(name + "_FILE")
    if path:
        try:
            value = Path(path).read_text().strip()
        except OSError:
            pass
    return value


_kbs: attest.KeyBroker | None = None


def kbs() -> attest.KeyBroker:
    global _kbs
    if _kbs is None:
        path = os.environ.get("DYNAMIS_KBS_KEY_FILE", "/app/operator/kbs.key")
        _kbs = attest.KeyBroker(Path(path) if path else None)
    return _kbs


# ── provider tiers ───────────────────────────────────────────────────────────

def checked_seal(pid: str, tunnel_public_key_b64: str, claim: dict[str, Any] | None) -> dict[str, Any] | None:
    """A seal key from a provider's state, kept only when its tunnel key signed it. The tier a provider states is not
    trusted: `confidential` comes from the key broker's certificate, never from the claim."""
    if not claim:
        return None
    try:
        pub = seal.b64d(claim["publicKey"], 32)
        if claim["kid"] != seal.key_id(pub):
            return None
        msg = seal.seal_key_proof_message(pid, claim["kid"], claim["publicKey"], claim.get("tier", attest.PROVIDER_VISIBLE))
        Ed25519PublicKey.from_public_bytes(seal.b64d(tunnel_public_key_b64, 32)).verify(seal.b64d(claim["proof"]), msg)
    except (KeyError, ValueError, TypeError, InvalidSignature):
        return None
    return {"kid": claim["kid"], "publicKey": claim["publicKey"], "proof": claim["proof"],
            "claimedTier": claim.get("tier", attest.PROVIDER_VISIBLE)}


def tier(p: Any) -> str:
    sk = p.state.get("seal") or {}
    cert = (p.cert or {}).get("certificate") or {}
    if cert and cert.get("publicKey") == sk.get("publicKey") and cert.get("expiresAt", 0) > time.time():
        return attest.CONFIDENTIAL
    return attest.PROVIDER_VISIBLE


def privacy_view(p: Any) -> dict[str, Any]:
    t = tier(p)
    sk = p.state.get("seal")
    out: dict[str, Any] = {"tier": t, "note": PRIVACY_NOTE[t], "sealKey": None}
    if sk:
        out["sealKey"] = {"kid": sk["kid"], "publicKey": sk["publicKey"], "proof": sk["proof"]}
    if t == attest.CONFIDENTIAL:
        out["certificate"] = p.cert
    return out


async def on_attest(p: Any, msg: dict[str, Any]) -> dict[str, Any]:
    """Check an enclave's evidence against the nonce this tunnel was given, and certify its key."""
    nonce, p.attest_nonce = p.attest_nonce, secrets.token_bytes(32)  # one use per nonce
    evidence = msg.get("evidence") if isinstance(msg.get("evidence"), dict) else {}
    sk = p.state.get("seal") or {}
    try:
        if not nonce:
            raise attest.Refused("no attestation nonce was issued")
        if evidence.get("publicKey") != sk.get("publicKey"):
            raise attest.Refused("the attested key is not the seal key this provider announced")
        claims = await asyncio.to_thread(
            attest.verify_evidence, evidence, nonce=nonce, policy=attest.load_policy(),
            vcek_fetch=attest.kds_vcek if os.environ.get("DYNAMIS_AMD_KDS") == "1" else None,
            jwks=attest.nras_jwks if os.environ.get("DYNAMIS_NRAS") == "1" else None,
            nras=attest.nras_attest if os.environ.get("DYNAMIS_NRAS") == "1" else None)
        p.cert = kbs().issue(p.id, claims, ATTEST_TTL)
        cpu = claims.get("cpu") or {}
        governance.audit(None, "attested", provider=p.id, chipId=cpu.get("chipId"), product=cpu.get("product"),
                         measurement=cpu.get("measurement"), kid=p.cert["certificate"]["kid"])  # operator only
        return {"type": "attested", "certificate": p.cert, "nonce": seal.b64e(p.attest_nonce)}
    except Exception as e:  # any failure, foreseen or not, ends the old certificate: this provider is provider-visible
        p.cert = None
        if isinstance(e, ValueError):  # Refused, or a value in the provider's own evidence
            reason = str(e)[:300]
        else:  # library and network errors can name internal addresses and paths; they stay in our log
            log.warning("attestation of %s could not be checked: %s: %s", p.id, type(e).__name__, e)
            reason = "the evidence could not be checked"
        return {"type": "attested", "error": reason, "tier": attest.PROVIDER_VISIBLE, "nonce": seal.b64e(p.attest_nonce)}


# ── placements ───────────────────────────────────────────────────────────────

placements: dict[str, dict[str, Any]] = {}
MAX_PLACEMENTS = 256
PLACEMENT_STATUS = {"sent", "downloading", "verifying", "loading", "ready", "failed", "removed"}


PLACEMENTS_FILE = "placements.json"


def save_placements() -> None:
    """Placement records survive a relay restart (before 2026-12-14 a roll lost them: the agents went on serving, but
    /admin no longer listed the placements and could not withdraw them). Written when a status changes, not on every
    progress report."""
    try:
        governance._write(PLACEMENTS_FILE, [public_placement(r) for r in placements.values()])
    except OSError:
        pass


def load_placements() -> None:
    for r in governance._read(PLACEMENTS_FILE, []) or []:
        if isinstance(r, dict) and isinstance(r.get("id"), str) and isinstance(r.get("createdAt"), int):
            for k in ("bytesPerSec", "etaSec"):
                r.pop(k, None)
            placements.setdefault(r["id"], r)


def on_placement(p: Any, msg: dict[str, Any]) -> None:
    rec = placements.get(str(msg.get("placement")))
    if not rec or rec["provider"] != p.id or msg.get("status") not in PLACEMENT_STATUS:
        return
    changed = rec["status"] != msg["status"]
    rec["status"] = msg["status"]
    rec["updatedAt"] = int(time.time())
    for k in ("progress", "error", "servedAs"):
        v = msg.get(k)
        if isinstance(v, (int, float, str)) and len(str(v)) <= 300:
            rec[k] = v
    _download_rate(rec, msg, time.monotonic())
    if changed:
        save_placements()


RATE_WINDOW_S = 60.0


def _download_rate(rec: dict[str, Any], msg: dict[str, Any], now: float) -> None:
    """Speed and time left of a download, from the byte counts the agent reports every 2 s (every agent since 0.2.1).
    The speed is measured over about the last minute, so a stall shows within a minute and an old fast start does not
    hide it. Kept out of the record's JSON: the samples live in a private key."""
    done = msg.get("progress")
    if rec["status"] != "downloading" or isinstance(done, bool) or not isinstance(done, (int, float)):
        if rec["status"] != "downloading":
            for k in ("bytesPerSec", "etaSec", "_samples"):
                rec.pop(k, None)
        return
    samples = rec.setdefault("_samples", [])
    if samples and done < samples[-1][1]:
        samples.clear()  # the agent started over (a new attempt): measure afresh
    samples.append((now, float(done)))
    while len(samples) > 2 and now - samples[1][0] >= RATE_WINDOW_S:
        samples.pop(0)
    t0, d0 = samples[0]
    if now - t0 >= 4 and len(samples) >= 2:
        rate = (done - d0) / (now - t0)
        rec["bytesPerSec"] = round(rate)
        size = rec.get("size")
        if isinstance(size, int) and size > 0 and rate > 0:
            rec["etaSec"] = max(0, round((size - done) / rate))
        else:
            rec.pop("etaSec", None)


def public_placement(rec: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in rec.items() if not k.startswith("_")}


def placement_scope() -> str:
    return "open" if os.environ.get("DYNAMIS_PLACEMENT_SCOPE", "ecosystem") == "open" else "ecosystem"


def in_ecosystem(pid: str) -> bool:
    """A provider inside this hub's ecosystem: one the operator marked trusted on this relay."""
    try:
        return inference_policy(pid)[0]
    except (OSError, ValueError):
        return False


def _store_call(method: str, path: str, body: dict[str, Any] | None = None, admin: bool = True,
                timeout: float = 15) -> dict[str, Any]:
    # The store answers its own relay only: every call carries the store's administration token.
    req = urllib.request.Request(STORE_URL + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"content-type": "application/json"})
    if admin:
        req.add_header("Authorization", "Bearer " + _secret("DYNAMIS_STORE_ADMIN_TOKEN"))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read(4 << 20))
    except urllib.error.HTTPError as e:
        detail = e.read(2000).decode(errors="replace")
        raise HTTPException(502 if e.code >= 500 else e.code, f"store: {detail}") from None
    except OSError as e:
        raise HTTPException(502, f"the model store is unreachable: {e}") from None


def _fit_gb(manifest: dict[str, Any]) -> float:
    weights = sum(f["size"] for f in manifest["files"] if f["path"].lower().endswith((".gguf", ".safetensors")))
    return weights / 1e9 * 1.15 + 0.7  # weights + KV cache at a modest context + engine overhead


class OwnerSignatureIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    keyId: str = Field(pattern=r"^owner-[0-9a-f]{16}$")
    signature: str = Field(max_length=200)
    contentDigest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")


class InspectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    repo: str = Field(max_length=200)
    revision: str = Field(default="main", max_length=128)


class PlaceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str = Field(max_length=64)
    provider: str | None = Field(default=None, pattern=r"^p[0-9a-f]{20}$")
    privacy: str = Field(default="any", pattern="^(any|confidential)$")


def router(online: Callable[[], list[Any]], get: Callable[[str], Any], public_base: Callable[[Request], str]) -> APIRouter:
    r = APIRouter()
    load_placements()

    def operator(request: Request) -> None:
        # The placement token (scripts) or the operator's admin password (the /admin page), from an allowed address.
        governance.require_admin_network(request)
        secrets_ = [s for s in (_secret("DYNAMIS_PLACEMENT_TOKEN"), _secret("DYNAMIS_ADMIN_PASSWORD")) if s]
        scheme, _, given = request.headers.get("authorization", "").partition(" ")
        if not secrets_:
            raise HTTPException(404, "placement is not configured on this relay")
        if scheme.lower() != "bearer" or not any(secrets.compare_digest(given.encode(), s.encode()) for s in secrets_):
            raise HTTPException(401, "access denied")

    def provider_rows() -> list[dict[str, Any]]:
        rows = []
        for p in online():
            caps = p.state.get("placements") or {}
            gpu = p.state.get("gpu") or {}
            rows.append({"id": p.id, "name": getattr(p, "name", p.id), "gpu": gpu.get("name"),
                         "vramFreeGb": gpu.get("vramFreeGb") or 0, "inEcosystem": in_ecosystem(p.id),
                         "acceptsPlacements": bool(caps.get("accept")), "isolation": caps.get("isolation"),
                         "engine": caps.get("engine"), "diskFreeGb": caps.get("diskFreeGb") or 0, "tier": tier(p)})
        return rows

    @r.get("/v1/operator/store")
    async def store_overview(request: Request) -> dict[str, Any]:
        operator(request)
        health, listing, cands = await asyncio.gather(
            asyncio.to_thread(_store_call, "GET", "/store/healthz"),
            asyncio.to_thread(_store_call, "GET", "/store/v1/models"),
            asyncio.to_thread(_store_call, "GET", "/store/v1/candidates"))
        known = governance.policies()
        for m in listing["models"]:
            if m["id"] not in known:  # approved before sale decisions existed: decide from the licence id, logged
                verdict = licence.rules(m.get("license") or {})["verdict"]
                known[m["id"]] = governance.set_policy(m["id"], verdict=verdict, verdictSource="rules",
                                                       decision=governance.default_decision(verdict),
                                                       decidedBy="rules (model approved before sale decisions)",
                                                       decidedAt=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
                governance.audit(request, "policy.migrate", model=m["id"], decision=known[m["id"]]["decision"])
            m["policy"] = known[m["id"]]
        return {"store": health, "models": listing["models"], "candidates": cands["candidates"],
                "placements": [public_placement(v) for v in sorted(placements.values(), key=lambda v: -v["createdAt"])],
                "providers": provider_rows(), "scope": placement_scope()}

    @r.get("/v1/operator/governance")
    async def governance_view(request: Request) -> dict[str, Any]:
        operator(request)
        return {"licenceAnalyser": governance.public_licence_settings(), "adminNetworks": governance.admin_networks(),
                "yourAddress": governance.client_ip(request), "audit": governance.audit_tail(100)}

    @r.put("/v1/operator/settings/licence")
    async def licence_settings(request: Request) -> dict[str, Any]:
        operator(request)
        change = await request.json()
        if not isinstance(change, dict) or set(change) - {"enabled", "preset", "baseUrl", "model", "apiKey"}:
            raise HTTPException(400, "invalid settings")
        if "preset" in change and change["preset"] not in governance.PRESETS:
            raise HTTPException(400, "unknown preset")
        if "baseUrl" in change and not str(change["baseUrl"]).startswith("https://"):
            raise HTTPException(400, "the base URL must be https")
        if "enabled" in change and not isinstance(change["enabled"], bool):
            raise HTTPException(400, "enabled is true or false")
        saved = governance.save_licence_settings(change)
        governance.audit(request, "settings.licence", **{k: v for k, v in change.items() if k != "apiKey"},
                         keyChanged=bool(change.get("apiKey")))
        return saved

    @r.post("/v1/operator/settings/licence/test")
    async def licence_test(request: Request) -> dict[str, Any]:
        """A dry call with the given (or saved) endpoint on a short public licence; nothing is saved."""
        operator(request)
        change = await request.json()
        s = governance.licence_settings() | {k: v for k, v in (change or {}).items() if k in ("baseUrl", "model", "preset")}
        key = (change or {}).get("apiKey") or governance.licence_key()
        sample = ("MIT License. Permission is hereby granted, free of charge, to any person obtaining a copy of this "
                  "software, to deal in the Software without restriction, including without limitation the rights to "
                  "use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software.")
        try:
            out = await asyncio.to_thread(licence.analyse, {"id": "mit"}, sample, s, key, 45)
        except RuntimeError as e:
            raise HTTPException(502, str(e)) from None
        governance.audit(request, "settings.licence.test", baseUrl=out["baseUrl"], model=out["model"], verdict=out["verdict"])
        return out

    @r.put("/v1/operator/settings/admin-networks")
    async def admin_networks(request: Request) -> dict[str, Any]:
        operator(request)
        body = await request.json()
        nets = body.get("networks") if isinstance(body, dict) else None
        if not isinstance(nets, list) or len(nets) > 64 or not all(isinstance(n, str) for n in nets):
            raise HTTPException(400, "networks is a list of addresses or CIDR ranges")
        try:
            saved = governance.set_admin_networks(nets, request)
        except ValueError as e:
            raise HTTPException(400, f"not an address or range: {e}") from None
        governance.audit(request, "settings.admin-networks", networks=saved)
        return {"adminNetworks": saved, "yourAddress": governance.client_ip(request)}

    @r.post("/v1/operator/store/candidates/{cid}/licence")
    async def candidate_licence(cid: str, request: Request) -> dict[str, Any]:
        operator(request)
        if len(cid) > 32:
            raise HTTPException(404, "no such inspection")
        cand = await asyncio.to_thread(_store_call, "GET", f"/store/v1/candidates/{cid}")
        out = await asyncio.to_thread(licence.review, cand["license"], cand.get("licenseText") or "")
        out["licenseFile"] = cand.get("licenseFile")
        governance.save_licence_review(cid, out)
        governance.audit(request, "licence.review", candidate=cid, repo=cand["repo"], verdict=out["verdict"],
                         analyser=(out.get("analysis") or {}).get("model"))
        return out

    @r.put("/v1/operator/store/models/{model_id}/policy")
    async def model_policy(model_id: str, request: Request) -> dict[str, Any]:
        operator(request)
        body = await request.json()
        decision = body.get("decision") if isinstance(body, dict) else None
        if not MODEL_ID.fullmatch(model_id) or decision not in governance.DECISIONS:
            raise HTTPException(400, "decision is sell, internal or blocked")
        entry = governance.set_policy(model_id, decision=decision, decidedBy="operator (admin override)",
                                      decidedAt=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
        governance.audit(request, "policy.set", model=model_id, decision=decision)
        return entry

    @r.get("/v1/operator/audit")
    async def audit_log(request: Request) -> dict[str, Any]:
        operator(request)
        return {"audit": governance.audit_tail(200)}

    @r.post("/v1/operator/store/inspect")
    async def store_inspect(req: InspectRequest, request: Request) -> dict[str, Any]:
        operator(request)
        cand = await asyncio.to_thread(_store_call, "POST", "/store/v1/candidates", req.model_dump(), True, 60)
        # Whether each weights file would fit the GPUs online now (the same estimate placement uses).
        for f in cand["files"]:
            if f["role"] == "weights":
                f["needGb"] = round(_fit_gb({"files": [f]}), 1)
        return cand | {"providers": provider_rows(), "scope": placement_scope()}

    @r.post("/v1/operator/store/candidates/{cid}/approve", status_code=202)
    async def store_approve(cid: str, request: Request) -> dict[str, Any]:
        operator(request)
        body = await request.json()
        if not isinstance(body, dict) or len(cid) > 32:
            raise HTTPException(400, "invalid approval")
        decision = body.pop("decision", None)
        if decision is not None and decision not in governance.DECISIONS:
            raise HTTPException(400, "decision is sell, internal or blocked")
        cand = await asyncio.to_thread(_store_call, "GET", f"/store/v1/candidates/{cid}")
        job = await asyncio.to_thread(_store_call, "POST", f"/store/v1/candidates/{cid}/approve", body)
        # The model id the store will give it (store.py: the name, else the weights file's stem).
        weights = next((f for f in body.get("files", []) if str(f).lower().endswith((".gguf", ".safetensors"))), "")
        model_id = str(body.get("name") or Path(weights).stem).lower()
        review = governance.licence_review(cid) or {"verdict": licence.rules(cand["license"])["verdict"]}
        source = "analysis" if review.get("analysis") else "rules"
        governance.set_policy(model_id, verdict=review["verdict"], verdictSource=source,
                              analyser=(review.get("analysis") or {}).get("model"),
                              decision=decision or governance.default_decision(review["verdict"]),
                              decidedBy="operator (at approval)" if decision else "licence verdict (at approval)",
                              decidedAt=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
        governance.audit(request, "store.approve", candidate=cid, repo=cand["repo"], commit=cand["commit"],
                         files=body.get("files"), model=model_id, licence=cand["license"].get("id"),
                         verdict=review["verdict"], decision=decision or governance.default_decision(review["verdict"]))
        return job

    @r.get("/v1/operator/store/pulls/{job}")
    async def store_pull(job: str, request: Request) -> dict[str, Any]:
        operator(request)
        if len(job) > 32 or not job.startswith("pull-"):
            raise HTTPException(404, "no such pull")
        return await asyncio.to_thread(_store_call, "GET", f"/store/v1/pulls/{job}")

    @r.get("/v1/operator/store/signatures")
    async def store_signatures(request: Request, all: bool = False) -> dict[str, Any]:
        """For the owner's signing command: each model's exact store document (it re-derives everything from the
        signed bytes and re-checks the files against Hugging Face itself), plus the relay's licence and sale notes."""
        operator(request)
        listing = await asyncio.to_thread(_store_call, "GET", "/store/v1/models")
        policies = governance.policies()
        out = []
        for m in listing["models"]:
            if m.get("status") == "signed" and not all:
                continue
            doc = await asyncio.to_thread(_store_call, "GET", f"/store/v1/models/{m['id']}")
            out.append({"id": m["id"], "status": m.get("status"), "document": doc, "policy": policies.get(m["id"])})
        return {"ownerKeys": ownerkey.pinned(), "models": out}

    @r.post("/v1/operator/store/models/{model_id}/owner-signature")
    async def store_owner_signature(model_id: str, body: OwnerSignatureIn, request: Request) -> dict[str, Any]:
        operator(request)
        if not MODEL_ID.fullmatch(model_id):
            raise HTTPException(404, "no such model")
        out = await asyncio.to_thread(_store_call, "POST", f"/store/v1/models/{model_id}/owner-signature",
                                      body.model_dump())
        governance.audit(request, "store.owner-sign", model=model_id, keyId=body.keyId,
                         contentDigest=body.contentDigest)
        return out

    @r.delete("/v1/operator/store/models/{model_id}")
    async def store_delete(model_id: str, request: Request) -> dict[str, Any]:
        operator(request)
        if not MODEL_ID.fullmatch(model_id):
            raise HTTPException(404, "no such model")
        out = await asyncio.to_thread(_store_call, "DELETE", f"/store/v1/models/{model_id}")
        governance.audit(request, "store.delete", model=model_id)
        return out

    @r.get("/v1/privacy")
    async def privacy() -> dict[str, Any]:
        policy = attest.load_policy()
        return {"tiers": PRIVACY_NOTE, "keyBroker": {"keyId": kbs().key_id, "publicKey": seal.b64e(kbs().public_key)},
                "publishedImages": sorted(set((policy.get("sev-snp", {}).get("measurements") or {}).values())),
                "gpuArchs": policy.get("gpu", {}).get("archs", ["HOPPER", "BLACKWELL"]),
                "providers": {p.id: tier(p) for p in online()},
                "sealing": {"suite": seal.SUITE, "envelope": seal.VERSION, "endpoint": "/market/v1/sealed",
                            "client": public_base_static() + "/client/dynamis_seal.py"}}

    @r.get("/v1/seal/keys")
    async def seal_keys(model: str | None = None) -> dict[str, Any]:
        out = []
        for p in online():
            view = privacy_view(p)
            if not view["sealKey"]:
                continue
            models = [m["id"] for m in p.state.get("models", [])]
            if model and model not in models:
                continue
            out.append({"provider": p.id, "tier": view["tier"], "sealKey": view["sealKey"], "models": models,
                        "certificate": view.get("certificate")})
        out.sort(key=lambda x: x["tier"] != attest.CONFIDENTIAL)
        return {"keys": out, "note": "Check the certificate with the key broker's key (GET /v1/privacy) before trusting a "
                                     "confidential tier; a provider-visible provider can read what you seal to it."}

    @r.post("/v1/placements", status_code=202)
    async def place(req: PlaceRequest, request: Request) -> dict[str, Any]:
        operator(request)
        if not MODEL_ID.fullmatch(req.model):
            raise HTTPException(400, "invalid model id")
        if not governance.placement_allowed(req.model):
            raise HTTPException(409, "the operator decided this model is not to be placed (see /admin, Models)")
        store_key = _secret("DYNAMIS_STORE_PUBLIC_KEY")
        if not store_key:
            raise HTTPException(503, "the store's public key is not configured on this relay")
        doc = await asyncio.to_thread(_store_call, "GET", f"/store/v1/models/{req.model}")
        try:
            manifest = verify_document(doc, seal.b64d(store_key, 32))
        except ValueError as e:
            raise HTTPException(502, f"store manifest refused: {e}") from None
        owner_kid = ownerkey.signed_by_owner(doc)
        if not owner_kid:
            raise HTTPException(409, "this model is awaiting the owner's signature (dynamis-store sign on the owner's "
                                     "computer); approved and checked models are placed only once signed")
        reason = revocation.why(manifest.get("contentDigest"), owner_kid)
        if reason:
            raise HTTPException(409, f"the owner revoked the signature on this model: {reason}")
        need_confidential = req.privacy == "confidential" or bool(manifest.get("encrypted"))
        if manifest["format"] != "gguf":
            raise HTTPException(400, "placement serves GGUF models (Ollama, LM Studio, llama.cpp); this one is "
                                     f"{manifest['format']}")
        need = _fit_gb(manifest)
        reasons: dict[str, str] = {}
        chosen = None
        scope = placement_scope()
        for p in online():
            if req.provider and p.id != req.provider:
                continue
            caps = p.state.get("placements") or {}
            free = (p.state.get("gpu") or {}).get("vramFreeGb") or 0
            if scope == "ecosystem" and not in_ecosystem(p.id):
                reasons[p.id] = "not in this hub's ecosystem: the operator has not marked it trusted on this relay"
            elif not caps.get("accept"):
                reasons[p.id] = "its owner has not allowed placements"
            elif not caps.get("isolation"):
                # Agents before 0.2.1 accept placements without saying how the engine is kept from the owner's files.
                reasons[p.id] = ("its owner has not declared an isolated engine (a computer of its own, a VM without "
                                 "shared folders or a separate account)")
            elif need_confidential and tier(p) != attest.CONFIDENTIAL:
                reasons[p.id] = "not an attested confidential host"
            elif free < need:
                reasons[p.id] = f"needs ~{need:.1f} GB of GPU memory, {free:.1f} GB free"
            elif (caps.get("diskFreeGb") or 0) < manifest["size"] / 1e9 + 1:
                reasons[p.id] = "not enough disk the owner gave to models"
            else:
                chosen = p
                break
        if chosen is None:
            raise HTTPException(409, {"error": "no_provider", "reasons": reasons or {"-": "no provider online"}})
        if len(placements) >= MAX_PLACEMENTS:
            for k in [k for k, v in placements.items() if v["status"] in ("failed", "removed")][:64]:
                placements.pop(k)
        tok = await asyncio.to_thread(_store_call, "POST", "/store/v1/tokens",
                                      {"model": req.model, "provider": chosen.id, "ttl": 6 * 3600}, True)
        pid = "pl-" + secrets.token_hex(6)
        publisher = manifest.get("publisher")
        placements[pid] = {"id": pid, "model": req.model, "provider": chosen.id, "contentDigest": manifest["contentDigest"],
                           **({"publisher": publisher} if isinstance(publisher, dict) else {}),
                           "license": manifest["license"].get("id"), "privacy": attest.CONFIDENTIAL if need_confidential
                           else tier(chosen), "isolation": (chosen.state.get("placements") or {}).get("isolation"),
                           "isolationVerified": False, "status": "sent", "size": int(manifest["size"]), "ownerKeyId": owner_kid,
                           "createdAt": int(time.time())}
        await chosen.ws.send_json({"type": "place", "placement": pid, "document": doc, "token": tok["token"],
                                   "storeBase": os.environ.get("DYNAMIS_STORE_PUBLIC_BASE", public_base(request) + "/store")})
        governance.audit(request, "placement.create", placement=pid, model=req.model, provider=chosen.id)
        save_placements()
        return public_placement(placements[pid])

    @r.get("/v1/owner/revocations")
    async def owner_revocations() -> dict[str, Any]:
        """The owner's signed revocation list (public: agents and anyone can check it against the pinned keys)."""
        return {"document": revocation.current(), "ownerKeys": ownerkey.pinned()}

    @r.post("/v1/operator/revocations")
    async def post_revocations(body: dict[str, Any], request: Request) -> dict[str, Any]:
        operator(request)
        try:
            payload = revocation.accept(body)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        digests, keys = revocation.revoked()
        removed = []
        for rec in placements.values():
            if rec["status"] in ("removed", "failed"):
                continue
            # A placement made before the relay recorded its owner key (2026-12-14) was signed by one of the pinned
            # keys: when any key is revoked, such a placement is taken down too.
            kid = rec.get("ownerKeyId")
            if rec.get("contentDigest") in digests or (keys and (kid is None or kid in keys)):
                p = get(rec["provider"])
                if p is not None:
                    try:
                        await p.ws.send_json({"type": "unplace", "placement": rec["id"], "model": rec["model"]})
                    except Exception:  # noqa: BLE001 - a dropped tunnel; the agent's own list covers it on reconnect
                        pass
                rec["status"], rec["updatedAt"] = "removed", int(time.time())
                rec["error"] = "the owner revoked its signature"
                rec.pop("_samples", None)
                removed.append(rec["id"])
        sent = 0
        for p in online():
            try:
                await p.ws.send_json({"type": "revocations", "document": body})
                sent += 1
            except Exception:  # noqa: BLE001
                pass
        if removed:
            save_placements()
        governance.audit(request, "owner.revocations", serial=payload["serial"], entries=len(payload["entries"]),
                         removed=len(removed))
        return {"serial": payload["serial"], "entries": len(payload["entries"]), "removedPlacements": removed,
                "sentToProviders": sent}

    @r.get("/v1/placements")
    async def list_placements(request: Request) -> dict[str, Any]:
        operator(request)
        return {"placements": [public_placement(x) for x in sorted(placements.values(), key=lambda x: -x["createdAt"])]}

    @r.delete("/v1/placements/{pid}")
    async def unplace(pid: str, request: Request) -> dict[str, Any]:
        operator(request)
        rec = placements.get(pid)
        if not rec:
            raise HTTPException(404, "no such placement")
        p = get(rec["provider"])
        governance.audit(request, "placement.remove", placement=pid, model=rec["model"], provider=rec["provider"])
        if p is not None:
            await p.ws.send_json({"type": "unplace", "placement": pid, "model": rec["model"]})
        rec["status"], rec["updatedAt"] = "removed", int(time.time())
        rec.pop("_samples", None)
        save_placements()
        return public_placement(rec)

    return r


def open_sealed_answer(raw: bytes, rkey: bytes, aad: dict[str, Any]) -> tuple[int, bytes]:
    env = json.loads(raw)
    if not isinstance(env, dict):
        raise ValueError("not a sealed answer")
    return seal.open_response(rkey, aad, env)


def public_base_static() -> str:
    return os.environ.get("DYNAMIS_PUBLIC_BASE", "https://dynamis.modelmarket.dev")
