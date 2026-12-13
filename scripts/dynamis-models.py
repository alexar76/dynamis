#!/usr/bin/env python3
"""Our models on DYNAMIS providers, end to end, from one command.

    export DYNAMIS_PLACEMENT_TOKEN=...     # the relay operator: store inspections, approvals, placements
    export DYNAMIS_TRUSTED_INFERENCE_TOKEN=...  # optional: sealed calls while paid inference is on

    dynamis-models.py pull Qwen/Qwen2.5-0.5B-Instruct-GGUF --file qwen2.5-0.5b-instruct-q4_k_m.gguf \
        --name qwen2.5-0.5b-instruct --accept-license apache-2.0
    dynamis-models.py list
    dynamis-models.py place qwen2.5-0.5b-instruct [--provider p…] [--privacy confidential]
    dynamis-models.py placements
    dynamis-models.py call qwen2.5-0.5b-instruct "Say hi" --via hub|market|sealed [--privacy confidential]
    dynamis-models.py privacy

Standard library plus `cryptography` (for --via sealed). Base URLs: DYNAMIS_BASE (https://dynamis.modelmarket.dev),
DYNAMIS_HUB (https://modelmarket.dev). Tokens are read from the environment and never printed.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE = os.environ.get("DYNAMIS_BASE", "https://dynamis.modelmarket.dev").rstrip("/")
HUB = os.environ.get("DYNAMIS_HUB", "https://modelmarket.dev").rstrip("/")


def call(method: str, url: str, body: dict | None = None, token_env: str | None = None, timeout: float = 120) -> tuple[int, dict]:
    req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"content-type": "application/json", "user-agent": "dynamis-models/1"})
    if token_env:
        token = os.environ.get(token_env)
        if not token:
            sys.exit(f"set {token_env}")
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, {"error": raw.decode(errors="replace")[:500]}


def show(obj) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False))


def cmd_pull(a) -> int:
    """Inspect the repository, then approve the named files: the only way a model enters the store."""
    import fnmatch

    status, cand = call("POST", f"{BASE}/v1/operator/store/inspect", {"repo": a.repo, "revision": a.revision},
                        "DYNAMIS_PLACEMENT_TOKEN")
    if status != 200:
        show(cand)
        return 1
    names = [f["path"] for f in cand["files"]]
    files = list(a.file) + [n for pat in a.include for n in names if fnmatch.fnmatch(n, pat) and n not in a.file]
    print(f"  {cand['repo']} at {cand['commit'][:12]}, licence {cand['license']['id']}, gated: {cand['gated']}",
          file=sys.stderr)
    status, job = call("POST", f"{BASE}/v1/operator/store/candidates/{cand['id']}/approve",
                       {"files": files, "name": a.name, "kind": a.kind, "accept_license": a.accept_license,
                        "encrypt": a.encrypt}, "DYNAMIS_PLACEMENT_TOKEN")
    if status != 202:
        show(job)
        return 1
    while True:
        _, job = call("GET", f"{BASE}/v1/operator/store/pulls/{job.get('job') or job['id']}",
                      token_env="DYNAMIS_PLACEMENT_TOKEN")
        if job.get("status") in ("ready", "failed"):
            show(job)
            return 0 if job["status"] == "ready" else 1
        print(f"  {job.get('status')}: {job.get('done', 0) / 1e6:.0f} / {job.get('total', 0) / 1e6:.0f} MB", file=sys.stderr)
        time.sleep(3)


def cmd_list(a) -> int:
    show(call("GET", f"{BASE}/v1/operator/store", token_env="DYNAMIS_PLACEMENT_TOKEN")[1].get("models"))
    return 0


def cmd_place(a) -> int:
    status, rec = call("POST", f"{BASE}/v1/placements", {"model": a.model, "provider": a.provider, "privacy": a.privacy},
                       "DYNAMIS_PLACEMENT_TOKEN")
    if status != 202:
        show(rec)
        return 1
    pid = rec["id"]
    print(f"placement {pid} on {rec['provider']} ({rec['privacy']})", file=sys.stderr)
    deadline = time.time() + a.wait
    while time.time() < deadline:
        _, lst = call("GET", f"{BASE}/v1/placements", token_env="DYNAMIS_PLACEMENT_TOKEN")
        rec = next((p for p in lst.get("placements", []) if p["id"] == pid), rec)
        if rec["status"] in ("ready", "failed"):
            break
        print(f"  {rec['status']} {rec.get('progress', '')}", file=sys.stderr)
        time.sleep(3)
    show(rec)
    return 0 if rec["status"] == "ready" else 1


def cmd_placements(a) -> int:
    show(call("GET", f"{BASE}/v1/placements", token_env="DYNAMIS_PLACEMENT_TOKEN")[1])
    return 0


def cmd_privacy(a) -> int:
    show(call("GET", f"{BASE}/v1/privacy")[1])
    return 0


def sealed(model: str, messages: list, max_tokens: int, require_confidential: bool) -> dict:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "clients" / "python"))
    import dynamis_seal as seal  # the same file the relay serves at /client/dynamis_seal.py

    keys = call("GET", f"{BASE}/v1/seal/keys?model={urllib.request.quote(model)}")[1].get("keys", [])
    if require_confidential:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
        from dynamis_server.attest import verify_certificate

        kbs = call("GET", f"{BASE}/v1/privacy")[1]["keyBroker"]
        pinned = os.environ.get("DYNAMIS_KBS_PUBLIC_KEY", kbs["publicKey"])  # pin it once you have checked it
        good = []
        for k in keys:
            try:
                cert = verify_certificate(k.get("certificate") or {}, seal.b64d(pinned, 32))
                if cert["publicKey"] == k["sealKey"]["publicKey"] and cert["provider"] == k["provider"]:
                    good.append(k)
            except ValueError:
                pass
        keys = good
    if not keys:
        sys.exit("no provider with a seal key for this model" + (" and a valid confidential certificate" if require_confidential else ""))
    k = keys[0]
    body = {"model": model, "messages": messages, "max_tokens": max_tokens}
    env, rkey = seal.seal_request(seal.b64d(k["sealKey"]["publicKey"], 32), body, path="/v1/chat/completions", provider=k["provider"])
    # With paid inference on, end-to-end sealed calls are open to the operator's trusted-inference credential only.
    owner = "DYNAMIS_TRUSTED_INFERENCE_TOKEN" if os.environ.get("DYNAMIS_TRUSTED_INFERENCE_TOKEN") else None
    status, answer = call("POST", f"{BASE}/market/v1/sealed", env, owner)
    if status != 200 or "ct" not in answer:
        return {"status": status, "error": answer}
    inner_status, plain = seal.open_response(rkey, env["aad"], answer)
    return {"status": inner_status, "provider": k["provider"], "tier": k["tier"], "answer": json.loads(plain)}


def cmd_call(a) -> int:
    messages = [{"role": "user", "content": a.prompt}]
    body = {"model": a.model, "messages": messages, "max_tokens": a.max_tokens}
    if a.privacy == "confidential":
        body["privacy"] = "confidential"
    t = time.time()
    if a.via == "sealed":
        out = sealed(a.model, messages, a.max_tokens, a.privacy == "confidential")
    elif a.via == "hub":
        status, out = call("POST", f"{HUB}/ai-market/v2/invoke", {"product_id": "dynamis-models",
                                                                   "capability_id": "dynamis.chat@v1", "input": body})
        out = {"status": status, **out}
    else:
        status, out = call("POST", f"{BASE}/v1/market/chat", body)
        out = {"status": status, **out}
    out["seconds"] = round(time.time() - t, 2)
    show(out)
    return 0 if out.get("status") == 200 else 1


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pull", help="pull a model from Hugging Face into our store")
    p.add_argument("repo")
    p.add_argument("--revision", default="main")
    p.add_argument("--file", action="append", default=[])
    p.add_argument("--include", action="append", default=[])
    p.add_argument("--name")
    p.add_argument("--kind", default="chat", choices=["chat", "embed"])
    p.add_argument("--accept-license", required=True, help="the licence id on the model card, after you read it")
    p.add_argument("--encrypt", action="store_true", help="keep only ciphertext; the key goes to attested enclaves only")
    p.set_defaults(fn=cmd_pull)
    sub.add_parser("list", help="models in the store").set_defaults(fn=cmd_list)
    p = sub.add_parser("place", help="place a store model on a provider's GPU")
    p.add_argument("model")
    p.add_argument("--provider")
    p.add_argument("--privacy", default="any", choices=["any", "confidential"])
    p.add_argument("--wait", type=float, default=900)
    p.set_defaults(fn=cmd_place)
    sub.add_parser("placements", help="placements and their status").set_defaults(fn=cmd_placements)
    sub.add_parser("privacy", help="tiers, key broker, providers").set_defaults(fn=cmd_privacy)
    p = sub.add_parser("call", help="call a model")
    p.add_argument("model")
    p.add_argument("prompt")
    p.add_argument("--via", default="market", choices=["market", "hub", "sealed"])
    p.add_argument("--privacy", default="any", choices=["any", "confidential"])
    p.add_argument("--max-tokens", type=int, default=128)
    p.set_defaults(fn=cmd_call)
    a = ap.parse_args()
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
