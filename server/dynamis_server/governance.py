"""What the operator decides on this relay, kept beside its other operator files and logged.

- Admin network: the /admin page and the operator endpoints answer only from listed addresses when a list is set
  (empty: from anywhere, as before). The list is edited on /admin, which always keeps the editor's own address.
- Audit log: one JSON line per operator decision (approvals, sale decisions, settings), with time and address.
- Model policy: per store model, whether its inference may be sold on the open market, used only inside this hub, or
  not placed at all; the licence verdict it came from, and who decided.
- Licence analyser settings: an OpenAI-compatible endpoint (DeepSeek by default), on or off. Its API key lives in a
  file of its own (0600) and is shown back only masked.
"""
from __future__ import annotations

import ipaddress
import json
import os
import threading
import time
from pathlib import Path
from typing import Any

from fastapi import HTTPException, Request

_lock = threading.Lock()
DECISIONS = ("sell", "internal", "blocked")
PRESETS = {
    # deepseek-chat: DeepSeek's current model without thinking (its "deepseek-flash" name thinks first; see licence.py).
    "deepseek": {"baseUrl": "https://api.deepseek.com/v1", "model": "deepseek-chat"},
    "openrouter": {"baseUrl": "https://openrouter.ai/api/v1", "model": "deepseek/deepseek-chat"},
    "custom": {"baseUrl": "", "model": ""},
}


def operator_dir() -> Path:
    return Path(os.environ.get("DYNAMIS_OPERATOR_DIR", "/app/operator"))


def _path(name: str) -> Path:
    return operator_dir() / name


def _read(name: str, default: Any) -> Any:
    try:
        return json.loads(_path(name).read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def _write(name: str, data: Any, mode: int = 0o600) -> None:
    p = _path(name)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.chmod(tmp, mode)
    os.replace(tmp, p)


# ── who is calling ──

def client_ip(request: Request) -> str:
    """The caller's address: X-Forwarded-For's last hop only when the socket peer is one of our proxies."""
    peer = request.client.host if request.client else "-"
    nets = [n.strip() for n in os.environ.get("DYNAMIS_TRUSTED_PROXIES", "127.0.0.0/8,::1/128,172.16.0.0/12").split(",")
            if n.strip()]
    try:
        trusted = any(ipaddress.ip_address(peer) in ipaddress.ip_network(n, strict=False) for n in nets)
    except ValueError:
        trusted = False
    if not trusted:
        return peer
    hops = [h.strip() for h in request.headers.get("x-forwarded-for", "").split(",") if h.strip()]
    return hops[-1] if hops else peer


def admin_networks() -> list[str]:
    return list(_read("admin-networks.json", {}).get("networks", []))


def set_admin_networks(networks: list[str], request: Request) -> list[str]:
    clean = []
    for n in networks:
        net = ipaddress.ip_network(n.strip(), strict=False)  # ValueError for nonsense: the caller answers 400
        if str(net) not in clean:
            clean.append(str(net))
    me = client_ip(request)
    try:
        mine = str(ipaddress.ip_network(me))
    except ValueError:
        mine = None
    if clean and mine and not _allowed(me, clean):
        clean.append(mine)  # never lock out the person saving the list
    _write("admin-networks.json", {"networks": clean})
    return clean


def _allowed(ip: str, networks: list[str]) -> bool:
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return any(addr in ipaddress.ip_network(n, strict=False) for n in networks)


def require_admin_network(request: Request) -> None:
    networks = admin_networks()
    if networks and not _allowed(client_ip(request), networks):
        raise HTTPException(404, "not found")


# ── audit ──

def audit(request: Request | None, action: str, **details: Any) -> None:
    entry = {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "ip": client_ip(request) if request else "-",
             "action": action, **details}
    p = _path("audit.jsonl")
    p.parent.mkdir(parents=True, exist_ok=True)
    with _lock, p.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    os.chmod(p, 0o600)


def audit_tail(n: int = 100) -> list[dict[str, Any]]:
    try:
        lines = _path("audit.jsonl").read_text(encoding="utf-8").splitlines()[-n:]
    except FileNotFoundError:
        return []
    out = []
    for line in reversed(lines):
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


# ── model policy ──

def policies() -> dict[str, dict[str, Any]]:
    return dict(_read("model-policy.json", {}).get("models", {}))


def policy(model_id: str) -> dict[str, Any] | None:
    return policies().get(model_id)


def default_decision(verdict: str) -> str:
    """Sell only what the licence allows; anything else waits for the operator (blocked until they choose)."""
    return "sell" if verdict == "allowed" else "blocked"


def set_policy(model_id: str, **fields: Any) -> dict[str, Any]:
    with _lock:
        data = _read("model-policy.json", {"models": {}})
        entry = data.setdefault("models", {}).setdefault(model_id, {})
        entry.update(fields)
        _write("model-policy.json", data)
        return entry


def sale_allowed(model_id: str) -> bool:
    """May inference on this store model be sold on the open market (federation, public buyers)? A model approved
    before sale decisions existed has no entry until /admin first lists it (then the rules decide, logged)."""
    p = policy(model_id)
    return p is None or p.get("decision") == "sell"


def placement_allowed(model_id: str) -> bool:
    p = policy(model_id)
    return p is None or p.get("decision") in ("sell", "internal")


# ── licence analyser settings ──

def licence_settings() -> dict[str, Any]:
    s = {"enabled": True, "preset": "deepseek", **PRESETS["deepseek"], "keyFile": "licence-analyser.key"}
    s.update(_read("licence-analyser.json", {}))
    return s


def licence_key() -> str:
    name = Path(licence_settings().get("keyFile") or "licence-analyser.key").name
    try:
        return (operator_dir() / name).read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return ""


def public_licence_settings() -> dict[str, Any]:
    s = licence_settings()
    key = licence_key()
    return {k: s[k] for k in ("enabled", "preset", "baseUrl", "model")} | {
        "key": ("…" + key[-4:]) if len(key) >= 8 else ("set" if key else None), "presets": PRESETS}


def save_licence_settings(change: dict[str, Any]) -> dict[str, Any]:
    s = licence_settings()
    for k in ("enabled", "preset", "baseUrl", "model"):
        if k in change:
            s[k] = change[k]
    if change.get("apiKey"):
        operator_dir().mkdir(parents=True, exist_ok=True)
        p = operator_dir() / Path(s["keyFile"]).name
        p.write_text(str(change["apiKey"]).strip() + "\n", encoding="utf-8")
        os.chmod(p, 0o600)
    _write("licence-analyser.json", {k: s[k] for k in ("enabled", "preset", "baseUrl", "model", "keyFile")})
    return public_licence_settings()


def save_licence_review(candidate_id: str, review: dict[str, Any]) -> None:
    with _lock:
        data = _read("licence-reviews.json", {})
        data[candidate_id] = review
        if len(data) > 300:
            for k in sorted(data, key=lambda k: data[k].get("at", ""))[:len(data) - 300]:
                data.pop(k)
        _write("licence-reviews.json", data)


def licence_review(candidate_id: str) -> dict[str, Any] | None:
    return _read("licence-reviews.json", {}).get(candidate_id)
