"""DYNAMIS server: tunnel relay, catalogue and match API for GPU providers behind NAT.

- A provider's agent keeps one outbound WebSocket to `/v1/tunnel`. The server sends a random challenge; the agent
  answers with its Ed25519 public key and a signature over `dynamis-tunnel-v1|<challenge>|<publicKey>`. The provider
  id is derived from that key, so nobody can take over another provider's address.
- Buyers call the market or a provider's API. The relay accepts JSON and event streams from approved providers.
- The pilot does not charge callers. Request bodies are visible to the relay and the selected provider.
- The agent sends its state (GPU, models, tariffs) every 30 s; the catalogue lists providers seen in the last 90 s.
- `/v1/match` answers both ways: model -> where it runs (whole, partly, or on a set of cards of one site) and
  provider -> what runs on its card.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import ipaddress
import json
import math
import os
import secrets
import time
from collections import deque
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from pydantic import ValidationError
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response, StreamingResponse

from . import billing, checks, governance, hybrid, private, revocation
from . import seal as sealing
from .fit import ModelSpec, best_fit, combined
from .protocol import Load, SessionRequest, State
from .operator import inference_policy, operator_router, trusted_inference_allowed
from .earnings import router as earnings_router
from .site import router as site_router

VERSION = "0.1.2"
ONLINE_SECONDS = float(os.environ.get("DYNAMIS_ONLINE_SECONDS", "90"))
REQUEST_TIMEOUT = float(os.environ.get("DYNAMIS_REQUEST_TIMEOUT", "310"))
MAX_BODY = int(os.environ.get("DYNAMIS_MAX_BODY", str(1024 * 1024)))
# DYNAMIS fee: a share of the price the buyer pays, in basis points (1000 = 10 %). The provider names the price it
# receives; the buyer pays provider_price / (1 - fee). Code default 0: a server someone runs themselves takes nothing.
# Our deployment sets it in docker-compose.yml. The hub's routing fee is the hub's own setting (AIMARKET_ROUTING_FEE_BPS).
FEE_BPS = int(os.environ.get("DYNAMIS_FEE_BPS", "0"))
if not 0 <= FEE_BPS <= 5000:
    raise SystemExit("DYNAMIS_FEE_BPS must be 0..5000 (0-50 % of the buyer price)")
PILOT_SETTING = os.environ.get("DYNAMIS_PILOT", "1")
if PILOT_SETTING not in ("0", "1"):
    raise SystemExit("DYNAMIS_PILOT must be 0 or 1")
PILOT = PILOT_SETTING == "1"


def buyer_price(provider_price: float) -> float:
    return round(float(provider_price) / (1 - FEE_BPS / 10_000), 6)


def _max_tariff() -> float:
    """The highest price per million output tokens a provider may ask in paid chat (DYNAMIS_MAX_TARIFF_USD_PER_M_OUT,
    20 by default): a tariff above it is never quoted. A value that is not a positive number means the default."""
    try:
        value = float(os.environ.get("DYNAMIS_MAX_TARIFF_USD_PER_M_OUT", "20"))
    except ValueError:
        return 20.0
    return value if math.isfinite(value) and value > 0 else 20.0


MAX_TARIFF_USD_PER_M_OUT = _max_tariff()
SESSION_MAX_MINUTES = int(os.environ.get("DYNAMIS_SESSION_MAX_MINUTES", "30"))
SESSION_CLAIM_SECONDS = 300
MAX_INFLIGHT = int(os.environ.get("DYNAMIS_MAX_INFLIGHT", "16"))
OWNER_WAIT_SECONDS = 12.0
Audience = Literal["owner", "hub", "public"]
MAX_STATE = 64 * 1024
MAX_ANSWER = 16 * 1024 * 1024
MAX_CHUNK = 32 * 1024
MAX_TUNNELS = 32
SESSION_API_KEY = os.environ.get("DYNAMIS_SESSION_API_KEY", "")
OPEN_ENROLLMENT = os.environ.get("DYNAMIS_ALLOW_OPEN_ENROLLMENT") == "1"
INFERENCE_PATHS = {"/v1/models", "/v1/chat/completions", "/v1/completions", "/v1/embeddings"}
RESPONSE_HEADERS = {"retry-after", "x-payment-required", "payment-required", "payment-response", "x-payment-response"}
REQUEST_HEADERS = {"content-type", "accept", "x-payment", "payment-signature", "x-payment-signature"}
RELAY_HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                 "Content-Security-Policy": "sandbox; default-src 'none'; frame-ancestors 'none'",
                 "Referrer-Policy": "no-referrer"}


def provider_allowed(pid: str) -> bool:
    raw = os.environ.get("DYNAMIS_PROVIDER_IDS", "")
    path = os.environ.get("DYNAMIS_PROVIDER_IDS_FILE")
    if path:
        try:
            raw += " " + Path(path).read_text()
        except OSError:
            pass
    return OPEN_ENROLLMENT or pid in raw.replace(",", " ").split()


PROBATION_MAX = int(os.environ.get("DYNAMIS_PROBATION_MAX", "12"))
PROBATION_PER_SOURCE = int(os.environ.get("DYNAMIS_PROBATION_PER_SOURCE", "2"))


def _trusted_proxy(peer: str) -> bool:
    """Our nginx reaches the relay through the published loopback port, so the socket peer is loopback or the
    Docker bridge gateway. DYNAMIS_TRUSTED_PROXIES (comma-separated networks) overrides that default."""
    nets = [n.strip() for n in os.environ.get("DYNAMIS_TRUSTED_PROXIES", "127.0.0.0/8,::1/128,172.16.0.0/12").split(",")
            if n.strip()]
    try:
        ip = ipaddress.ip_address(peer)
        return any(ip in ipaddress.ip_network(n, strict=False) for n in nets)
    except ValueError:
        return False


def _tunnel_source(ws: WebSocket) -> str:
    """The provider's address. X-Forwarded-For counts only when the socket peer is our proxy, and then only its
    last hop (the one nginx appended; earlier hops are the client's own claim)."""
    peer = ws.client.host if ws.client else "-"
    if not _trusted_proxy(peer):
        return peer
    hops = [h.strip() for h in ws.headers.get("x-forwarded-for", "").split(",") if h.strip()]
    return hops[-1] if hops else peer


def admitted(pid: str) -> bool:
    """May this provider keep a tunnel? Approved ones always; anyone while probation enrollment is open."""
    return provider_allowed(pid) or checks.probation_open()


def routable(pid: str) -> bool:
    status = checks.record.status(pid)
    return status != "failing" and (provider_allowed(pid) or status == "verified")


def bearer(request: Request) -> str:
    scheme, _, value = request.headers.get("authorization", "").partition(" ")
    return value if scheme.lower() == "bearer" else ""


async def request_body(request: Request) -> bytes:
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_BODY:
            raise HTTPException(413, "request body too large")
        body.extend(chunk)
    return bytes(body)


async def json_object(request: Request) -> dict[str, Any]:
    try:
        body = json.loads(await request_body(request))
    except (ValueError, RecursionError):
        raise HTTPException(400, "the body is not JSON") from None
    if not isinstance(body, dict):
        raise HTTPException(400, "the body must be an object")
    return body


REGISTRY: list[dict[str, Any]] = json.loads((Path(__file__).parent / "registry.json").read_text())["models"]
WEB = Path(__file__).parent / "web"
# Agent builds and SHA256SUMS, mounted read-only from the host (deploy copies them from the monorepo build).
DOWNLOADS = Path(os.environ.get("DYNAMIS_DOWNLOADS", "/app/downloads"))
DOWNLOAD_NAMES = {"dynamis-provider-macos.zip", "dynamis-agent-windows-amd64.exe", "dynamis-agent-darwin-arm64", "dynamis-agent-darwin-amd64",
                  "dynamis-agent-linux-amd64", "SHA256SUMS", "SHA256SUMS.sig"}


def provider_id(public_key_b64: str) -> str:
    return "p" + hashlib.sha256(base64.b64decode(public_key_b64)).hexdigest()[:20]


def tunnel_message(challenge: str, public_key_b64: str) -> bytes:
    return f"dynamis-tunnel-v1|{challenge}|{public_key_b64}".encode()


@dataclass
class Provider:
    id: str
    public_key: str
    ws: WebSocket
    connected_at: float
    state: dict[str, Any] = field(default_factory=dict)
    seen_at: float = 0.0
    pending: dict[str, asyncio.Queue] = field(default_factory=dict)
    # A GPU session (gpu.session@v1). Issuing one only holds an offer: the card is locked from the buyer's first
    # request through the session URL, so a catalogue probe that never uses the URL locks nothing.
    reserved_token: str = ""
    reserved_until: float = 0.0
    session_minutes: float = 0.0
    claimed: bool = False
    claim_by: float = 0.0
    # The agent's own load report (agent load.go): slots, running, seconds until a light / heavy request can start.
    load: dict[str, Any] = field(default_factory=dict)
    load_at: float = 0.0
    background_requests: set[str] = field(default_factory=set)
    owner_waiting: int = 0
    capacity_changed: asyncio.Event = field(default_factory=asyncio.Event)
    # Attestation (private.py): the nonce this tunnel may answer once, and the key broker's certificate when it did.
    attest_nonce: bytes = b""
    source: str = ""  # the connecting address as nginx saw it (probation limits)
    cert: dict[str, Any] | None = None

    def slots(self) -> int:
        return min(MAX_INFLIGHT, max(1, int(self.load.get("slots", 1))))

    def background_can_start(self) -> bool:
        slots = self.slots()
        return (not self.owner_waiting and len(self.pending) < slots
                and len(self.background_requests) < max(1, slots - 1))

    def finish(self, rid: str) -> None:
        self.pending.pop(rid, None)
        self.background_requests.discard(rid)
        self.capacity_changed.set()
        self.capacity_changed = asyncio.Event()

    def wait_seconds(self, heavy: bool) -> float:
        """Seconds until this provider can start a request, from its last load report, aged by the time since."""
        if not self.load:
            return 0.0 if len(self.pending) < 2 else 5.0
        key = "heavyFreeInSec" if heavy else "freeInSec"
        left = float(self.load.get(key) or 0) - (time.time() - self.load_at)
        busy = int(self.load.get("running") or 0) >= int(self.load.get("slots") or 1)
        return max(0.0, left) if (left > 0 or busy) else 0.0

    def online(self) -> bool:
        return time.time() - self.seen_at < ONLINE_SECONDS

    @property
    def name(self) -> str:
        return "dynamis-" + self.id.removeprefix("p")

    def reserved(self) -> bool:
        return bool(self.reserved_token) and self.claimed and time.time() < self.reserved_until

    def load_view(self) -> dict[str, Any]:
        if not self.load:
            return {}
        aged = time.time() - self.load_at
        out = {k: self.load.get(k) for k in ("slots", "running", "heavyRunning")}
        for k in ("freeInSec", "heavyFreeInSec", "drainSec"):
            out[k] = max(0, round(float(self.load.get(k) or 0) - aged))
        return out

    def offered(self) -> bool:
        return bool(self.reserved_token) and not self.claimed and time.time() < self.claim_by

    def public(self, base: str) -> dict[str, Any]:
        s = self.state
        return {
            "id": self.id,
            "url": f"{base}/p/{self.id}/",
            "name": self.name,
            "status": s.get("status", "idle"),
            "site": s.get("site"),
            "region": s.get("region"),
            "gpu": s.get("gpu", {}),
            "models": s.get("models", []),
            "tariffs": s.get("tariffs", []),
            "buyerTariffs": [dict(t, price=buyer_price(t.get("price") or 0), providerPrice=t.get("price") or 0)
                             for t in s.get("tariffs", []) if isinstance(t, dict)],
            "wallet": s.get("wallet"),
            "measuredTokPerSec": s.get("measuredTokPerSec"),
            "os": s.get("os"),
            "agent": s.get("agent"),
            "pilot": PILOT,
            "seenSecondsAgo": round(time.time() - self.seen_at, 1),
            "reserved": self.reserved(),
            "load": self.load_view(),
            "privacy": private.privacy_view(self),
            "placements": s.get("placements"),
            "checks": checks.record.view(self.id),
            "approved": provider_allowed(self.id),
        }


class Hub:
    def __init__(self) -> None:
        self.providers: dict[str, Provider] = {}
        self.load_changed = asyncio.Event()
        self.handshakes = 0

    def online(self) -> list[Provider]:
        """Every connected provider the relay admits, including providers still on probation."""
        return [p for p in self.providers.values() if p.online() and admitted(p.id)]

    def serving(self) -> list[Provider]:
        """Providers that may take buyer traffic: approved or verified by the spot checks, and not failing them."""
        return [p for p in self.online() if routable(p.id)]

    def public(self) -> list[Provider]:
        return [p for p in self.serving() if inference_policy(p.id)[1] == "public"]


hub = Hub()
app = FastAPI(title="DYNAMIS", version=VERSION, docs_url=None, redoc_url=None)
app.include_router(site_router)
app.include_router(earnings_router)
app.include_router(operator_router(hub.online, provider_allowed))
app.include_router(private.router(hub.online, lambda pid: hub.providers.get(pid), lambda r: _base(r)))

# Public, read-only facts any page may read: who is online, the market's load, the terms. A landing on another origin
# (the GitHub Pages site) draws the live providers from them. No credentials are involved, so `*` gives nothing away;
# every other route keeps the browser's same-origin rule.
PUBLIC_READ = {"/healthz", "/v1/terms", "/v1/providers", "/v1/market/status", "/market/v1/models", "/v1/market/models",
               "/v1/market/totals", "/v1/checks", "/v1/relay/key"}


@app.middleware("http")
async def public_read_cors(request: Request, call_next):
    response = await call_next(request)
    if request.method == "GET" and request.url.path in PUBLIC_READ:
        response.headers["Access-Control-Allow-Origin"] = "*"
    return response


def _base(request: Request) -> str:
    return os.environ.get("DYNAMIS_PUBLIC_BASE") or str(request.base_url).rstrip("/")


@app.get("/healthz")
async def healthz() -> dict[str, Any]:
    return {"ok": True, "version": VERSION, "providersOnline": len(hub.online()), "feeBps": FEE_BPS}


@app.get("/v1/terms")
async def terms() -> dict[str, Any]:
    paid = not PILOT and billing.hub_key() is not None
    return {"feeBps": FEE_BPS, "providerShare": round(1 - FEE_BPS / 10_000, 4),
            "formula": "buyer price = provider price / (1 - feeBps/10000)",
            "payments": "modelmarket_credits" if paid else "off",
            "pilot": PILOT,
            "note": "Paid chat uses a ModelMarket API key and counts completion tokens." if paid else
                    "Public inference is free while the pilot is enabled." if PILOT
                    else "Public inference is unavailable until paid inference is configured."}


@app.get("/install.ps1", response_class=PlainTextResponse)
async def install_ps1() -> PlainTextResponse:
    return PlainTextResponse((WEB / "install.ps1").read_text(encoding="utf-8"), headers={"Cache-Control": "no-cache"})


@app.get("/install.sh", response_class=PlainTextResponse)
async def install_sh() -> PlainTextResponse:
    return PlainTextResponse((WEB / "install.sh").read_text(encoding="utf-8"), headers={"Cache-Control": "no-cache"})


@app.get("/download/{name}")
async def download(name: str):
    if name not in DOWNLOAD_NAMES or not (DOWNLOADS / name).is_file():
        raise HTTPException(404, "no such download")
    return FileResponse(DOWNLOADS / name, media_type="application/octet-stream" if name != "SHA256SUMS" else "text/plain",
                        filename=name, headers={"Cache-Control": "no-cache"})


@app.get("/v1/registry")
async def registry() -> dict[str, Any]:
    return {"models": REGISTRY}


@app.get("/v1/providers")
async def providers(request: Request) -> dict[str, Any]:
    base = _base(request)
    return {"providers": [p.public(base) for p in hub.online()]}


@app.get("/v1/relay/key")
async def relay_key() -> dict[str, Any]:
    """The relay's hybrid signing key (Ed25519 + ML-DSA-65): pin it on the hub to check billing answers."""
    return {**hybrid.public(), "use": "billing quotes and answers to ModelMarket"}


@app.get("/v1/checks")
async def spot_checks(provider: str | None = None) -> dict[str, Any]:
    if not checks.record.loaded:
        checks.record.load()
    ids = [provider] if provider else sorted({p.id for p in hub.online()} | set(checks.record.data))
    return {"rules": {"passesToVerify": checks.PASSES_TO_VERIFY, "failsToSuspend": checks.FAILS_TO_SUSPEND,
                      "everySeconds": checks.interval(), "probationEnrollment": checks.probation_open(),
                      "proves": "the provider answers a fresh random code; it does not prove which weights answered"},
            "providers": {pid: checks.record.view(pid) for pid in ids},
            "recent": checks.record.recent(provider, 50)}


async def _check_send(p: Provider, body: dict[str, Any]) -> tuple[int, Any]:
    response = await _forward(p, "POST", "/v1/chat/completions", {"content-type": "application/json"},
                              json.dumps(body).encode(), None, audience="hub")
    if isinstance(response, StreamingResponse):
        raw = bytearray()
        async for chunk in response.body_iterator:
            raw.extend(chunk)
            if len(raw) > 256 * 1024:
                break
    else:
        raw = response.body
    try:
        return response.status_code, json.loads(bytes(raw))
    except ValueError:
        return response.status_code, None


def _check_skip(p: Provider) -> bool:
    return (p.state.get("status") == "paused" or p.reserved() or inference_policy(p.id)[1] == "owner"
            or not p.background_can_start())


_checks_task: asyncio.Task | None = None


def _start_checks() -> None:
    global _checks_task
    if os.environ.get("DYNAMIS_CHECKS", "on") != "off" and (_checks_task is None or _checks_task.done()):
        _checks_task = asyncio.create_task(checks.loop(hub.online, _check_skip, _check_send))


@app.get("/v1/providers/{pid}")
async def provider(pid: str, request: Request) -> dict[str, Any]:
    p = hub.providers.get(pid)
    if not p or not p.online() or not admitted(p.id):
        raise HTTPException(404, "provider not online")
    return p.public(_base(request))


# ── match ────────────────────────────────────────────────────────────────────

def _spec(m: dict[str, Any]) -> ModelSpec | None:
    try:
        spec = ModelSpec(id=str(m["id"]), params_b=float(m.get("paramsB") or 0), layers=int(m["layers"]),
                         kv_heads=int(m["kvHeads"]), head_dim=int(m["headDim"]),
                         file_gb=float(m["fileGb"]) if m.get("fileGb") else None)
    except (KeyError, TypeError, ValueError):
        return None
    # A model with no size cannot be matched to a card: its weights would be 0 GB, and one such model announced
    # by one provider made /v1/match answer 500 for everyone.
    size = spec.file_gb if spec.file_gb is not None else spec.params_b
    return spec if math.isfinite(size) and size > 0 else None


def _card(p: Provider) -> tuple[float, float] | None:
    g = p.state.get("gpu") or {}
    try:
        free = float(g.get("vramFreeGb", g.get("vramTotalGb", 0)))
        bandwidth = float(g["bandwidthGbs"])
    except (KeyError, TypeError, ValueError):
        return None
    # Bandwidth 0 is the schema's default for "not measured": no card to estimate a speed on.
    return (free, bandwidth) if math.isfinite(bandwidth) and bandwidth > 0 and math.isfinite(free) else None


def _models_known() -> dict[str, dict[str, Any]]:
    """Registry models plus own models that their owners let any provider run (shareMode anyProvider)."""
    known = {m["id"]: dict(m) for m in REGISTRY}
    for p in hub.public():
        for m in p.state.get("models", []):
            if m.get("mine") and m.get("shareMode") == "anyProvider" and _spec(m):
                known.setdefault(m["id"], {**m, "owner": p.id})
    return known


@app.get("/v1/match")
async def match(request: Request, model: str | None = None, provider: str | None = None, context: int = 8192) -> dict[str, Any]:
    if bool(model) == bool(provider):
        raise HTTPException(400, "give exactly one of model= or provider=")
    if not 512 <= context <= 262144:
        raise HTTPException(400, "context out of range")
    base = _base(request)
    online = hub.public()
    if model:
        known = _models_known()
        m = known.get(model)
        # A model kept only on its owner's GPU: only that provider can serve it.
        owners = [p for p in online for x in p.state.get("models", []) if x.get("id") == model and x.get("mine") and x.get("shareMode") == "onlyMyGpu"]
        if m is None and owners:
            m = next(x for x in owners[0].state["models"] if x.get("id") == model)
        spec = _spec(m) if m else None
        if spec is None:
            raise HTTPException(404, "unknown model")
        candidates = owners if owners else online
        full, partial = [], []
        for p in candidates:
            card = _card(p)
            if not card:
                continue
            f = best_fit(spec, card[0], card[1], context)
            loaded = any(x.get("id") == model and x.get("loaded") for x in p.state.get("models", []))
            row = {"provider": p.id, "url": f"{base}/p/{p.id}/", "gpu": p.state.get("gpu", {}).get("name"), "loaded": loaded,
                   "measuredTokPerSec": p.state.get("measuredTokPerSec") if loaded else None, "fit": f.as_dict()}
            (full if f.mode == "full" else partial if f.mode == "partial" else []).append(row)
        sites: dict[str, list[Provider]] = {}
        for p in candidates:
            if p.state.get("site") and _card(p):
                sites.setdefault(str(p.state["site"]), []).append(p)
        sets = []
        if not owners:
            for site, ps in sites.items():
                if len(ps) < 2:
                    continue
                c = combined(spec, [_card(p) for p in ps], context)  # type: ignore[misc]
                if c:
                    sets.append({"site": site, "providers": [p.id for p in ps], "fit": c.as_dict()})
        key = lambda r: (not r["loaded"], -r["fit"]["estTokPerSec"])  # noqa: E731
        hint = None
        if not full and not partial and not sets:
            hint = "no card fits it at this context: try a smaller quant, a shorter context, or a smaller model of the same family"
        return {"model": model, "context": context, "full": sorted(full, key=key), "partial": sorted(partial, key=key),
                "sets": sets, "hint": hint}
    p = hub.providers.get(provider or "")
    if p is None or p not in online or not _card(p):
        raise HTTPException(404, "provider not online or without a GPU description")
    free, bw = _card(p)  # type: ignore[misc]
    rows = []
    for m in _models_known().values():
        spec = _spec(m)
        if spec:
            f = best_fit(spec, free, bw, context)
            if f.mode != "none":
                rows.append({"model": m["id"], "name": m.get("name"), "fit": f.as_dict(), "owner": m.get("owner")})
    rows.sort(key=lambda r: (r["fit"]["mode"] != "full", -r["fit"]["estTokPerSec"]))
    return {"provider": p.id, "context": context, "models": rows}


# ── tunnel ───────────────────────────────────────────────────────────────────

@app.websocket("/v1/tunnel")
async def tunnel(ws: WebSocket) -> None:
    if hub.handshakes >= MAX_TUNNELS:
        await ws.close(code=1013)
        return
    hub.handshakes += 1
    try:
        await ws.accept()
        challenge = secrets.token_urlsafe(24)
        await ws.send_json({"type": "challenge", "challenge": challenge, "server": VERSION})
        raw = await asyncio.wait_for(ws.receive_text(), timeout=10)
        if len(raw) > 1024:
            raise ValueError("hello too large")
        hello = json.loads(raw)
        pub = hello["publicKey"]
        sig = base64.b64decode(hello["signature"], validate=True)
        Ed25519PublicKey.from_public_bytes(base64.b64decode(pub, validate=True)).verify(sig, tunnel_message(challenge, pub))
        pid = provider_id(pub)
    except (asyncio.TimeoutError, InvalidSignature, ValueError, TypeError, KeyError, WebSocketDisconnect, RecursionError):
        await _close_quietly(ws, 4401)
        return
    finally:
        hub.handshakes -= 1
    if not admitted(pid):
        await ws.close(code=4403, reason="provider approval required")
        return
    source = _tunnel_source(ws)
    if not provider_allowed(pid) and pid not in hub.providers:
        # Strangers on probation share a bounded part of the relay, and one address gets at most a few tunnels,
        # so nobody can crowd approved providers out of MAX_TUNNELS.
        strangers = [p for p in hub.providers.values() if not provider_allowed(p.id)]
        if (len(strangers) >= PROBATION_MAX
                or sum(1 for p in strangers if p.source == source) >= PROBATION_PER_SOURCE):
            await ws.close(code=1013, reason="probation slots are full; try again later")
            return
    if len(hub.providers) >= MAX_TUNNELS and pid not in hub.providers:
        await ws.close(code=1013)
        return
    old = hub.providers.get(pid)
    if old:
        await _close_quietly(old.ws)
    p = Provider(id=pid, public_key=pub, ws=ws, connected_at=time.time(), attest_nonce=secrets.token_bytes(32),
                 source=source)
    hub.providers[pid] = p
    _start_checks()
    try:
        await ws.send_json({"type": "welcome", "provider": pid, "path": f"/p/{pid}/", "pilot": PILOT,
                            "attestNonce": sealing.b64e(p.attest_nonce)})
        revoked = revocation.current()
        if revoked:  # agents from 0.2.12 check it and drop what it covers; older agents ignore the frame
            await ws.send_json({"type": "revocations", "document": revoked})
        while True:
            msg = await ws.receive_json()
            if not admitted(pid):
                await ws.close(code=4403, reason="provider approval revoked")
                return
            if not isinstance(msg, dict):
                await ws.close(code=1007)
                return
            kind = msg.get("type")
            if p.state:
                p.seen_at = time.time()
            if kind == "state" and len(json.dumps(msg)) <= MAX_STATE:
                p.state = State.model_validate(msg).model_dump(exclude_none=True)
                checked = private.checked_seal(pid, pub, p.state.pop("seal", None))
                if checked:
                    p.state["seal"] = checked
                p.seen_at = time.time()
                if "load" in p.state:
                    p.load, p.load_at = p.state.pop("load"), time.time()
                    hub.load_changed.set()
            elif kind == "load" and len(json.dumps(msg)) <= 4096:
                p.load = Load.model_validate(msg.get("load")).model_dump()
                p.load_at = time.time()
                hub.load_changed.set()
            elif kind in ("response", "head", "chunk", "end", "error"):
                q = p.pending.get(str(msg.get("rid")))
                if not q:
                    continue
                limit = MAX_CHUNK if kind == "chunk" else MAX_ANSWER
                key = "data" if kind == "chunk" else "body"
                encoded = msg.get(key, "")
                if not isinstance(encoded, str) or len(encoded) > 4 * ((limit + 2) // 3):
                    await ws.close(code=1009)
                    return
                if q.full():
                    # The buyer of this one request is not reading. Closing the tunnel here failed every other
                    # request in flight on this provider, paid ones included. Only this request ends: its
                    # reader finds an error after the frames it has, and the agent is told to stop.
                    q.get_nowait()
                    q.put_nowait({"type": "error", "error": "the buyer stopped reading"})
                    await _cancel(p, str(msg.get("rid")))
                    continue
                q.put_nowait(msg)
            elif kind == "ping":
                await ws.send_json({"type": "pong"})
            elif kind == "attest" and len(json.dumps(msg)) <= 256 * 1024:
                async def attested(m=msg):
                    try:
                        await ws.send_json(await private.on_attest(p, m))
                    except (RuntimeError, WebSocketDisconnect):
                        pass
                asyncio.create_task(attested())
            elif kind == "placement" and len(json.dumps(msg)) <= 4096:
                private.on_placement(p, msg)
    except (WebSocketDisconnect, RuntimeError):
        pass
    except (ValueError, ValidationError, RecursionError):
        await _close_quietly(ws)
    finally:
        if hub.providers.get(pid) is p:
            del hub.providers[pid]
        for q in p.pending.values():
            if q.full():
                q.get_nowait()
            q.put_nowait({"type": "error", "error": "provider disconnected"})


async def _close_quietly(ws: WebSocket, code: int = 4409) -> None:
    try:
        await ws.close(code=code)
    except RuntimeError:
        pass


# ── relay ────────────────────────────────────────────────────────────────────

class _BuyerGone(Exception):
    pass


async def _cancel(p: Provider, rid: str) -> None:
    """Tell the agent to stop: nobody waits for this answer, so it must not hold the GPU."""
    p.finish(rid)
    try:
        await asyncio.wait_for(p.ws.send_json({"type": "cancel", "rid": rid}), timeout=1)
    except Exception:
        pass


async def _first_frame(q: asyncio.Queue, request: Request | None, deadline: float) -> dict[str, Any]:
    """The agent's first frame, or _BuyerGone when the buyer disconnects first, or a timeout."""
    get = asyncio.ensure_future(q.get())
    try:
        while True:
            done, _ = await asyncio.wait({get}, timeout=min(1.0, max(0.0, deadline - time.monotonic())))
            if done:
                return get.result()
            if request is not None and await request.is_disconnected():
                raise _BuyerGone()
            if time.monotonic() >= deadline:
                raise asyncio.TimeoutError()
    finally:
        if not get.done():
            get.cancel()


def _response_headers(first: dict[str, Any], pid: str) -> dict[str, str]:
    raw = first.get("headers") or {}
    if not isinstance(raw, dict):
        raise ValueError("invalid headers")
    raw = {name.lower(): value for name, value in raw.items()
           if isinstance(value, str) and len(value) <= 8192 and all(32 <= ord(ch) < 127 for ch in value)}
    mime = raw.get("content-type", "application/json").split(";", 1)[0].strip().lower()
    if mime not in {"application/json", "text/event-stream"}:
        raise ValueError("unsupported provider content type")
    return {**RELAY_HEADERS, "content-type": mime, "x-dynamis-provider": pid,
            **{name: value for name, value in raw.items() if name in RESPONSE_HEADERS}}


def _busy() -> JSONResponse:
    return JSONResponse({"error": "provider_busy"}, status_code=429, headers={"Retry-After": "2"})


async def _owner_slot(p: Provider, request: Request) -> bool:
    """Wait briefly for running work. Background traffic cannot take the next free slot."""
    deadline = time.monotonic() + OWNER_WAIT_SECONDS
    p.owner_waiting += 1
    try:
        while len(p.pending) >= p.slots():
            if not p.online() or await request.is_disconnected():
                return False
            if len(p.pending) < p.slots():
                break
            left = deadline - time.monotonic()
            if left <= 0:
                return False
            try:
                await asyncio.wait_for(p.capacity_changed.wait(), timeout=left)
            except TimeoutError:
                return False
        return True
    finally:
        p.owner_waiting -= 1


async def _forward(p: Provider, method: str, path: str, headers: dict[str, str], body: bytes,
                   request: Request | None = None, *, audience: Audience = "public"):
    """Relay one request with bounded memory and a deadline for the whole answer."""
    if len(body) > MAX_BODY:
        return JSONResponse({"error": "body_too_large"}, status_code=413)
    if method == "POST":
        trusted, access = inference_policy(p.id)
        if audience == "owner":
            if request is None or not trusted_inference_allowed(request, p.id):
                raise HTTPException(403, "Trusted inference is no longer authorized")
            if not await _owner_slot(p, request):
                return _busy()
            if not provider_allowed(p.id) or not trusted_inference_allowed(request, p.id):
                raise HTTPException(403, "Trusted inference is no longer authorized")
            if not p.online() or p.reserved():
                return _busy()
        else:
            if access == "owner" or (access == "hub" and audience == "public"):
                raise HTTPException(403, "This provider does not allow this kind of access")
            if trusted and not p.background_can_start():
                return _busy()
    if len(p.pending) >= MAX_INFLIGHT:
        return _busy()
    rid = secrets.token_hex(16)
    q: asyncio.Queue = asyncio.Queue(maxsize=64)
    p.pending[rid] = q
    if method == "POST" and audience != "owner":
        p.background_requests.add(rid)
    delegating_stream = False
    completed = False
    deadline = time.monotonic() + REQUEST_TIMEOUT
    try:
        await asyncio.wait_for(p.ws.send_json({
            "type": "request", "rid": rid, "method": method, "path": path,
            "headers": {k: v for k, v in headers.items() if k.lower() in REQUEST_HEADERS},
            "body": base64.b64encode(body).decode(),
        }), timeout=min(10, REQUEST_TIMEOUT))
        first = await _first_frame(q, request, deadline)
        kind = first.get("type")
        if kind == "error":
            completed = True
            return JSONResponse({"error": "provider_error"}, status_code=502)
        status = first.get("status", 502)
        if type(status) is not int or not (200 <= status < 300 or 400 <= status < 600):
            raise ValueError("invalid provider status")
        out_headers = _response_headers(first, p.id)
        if kind == "response":
            answer = base64.b64decode(first.get("body", ""), validate=True)
            if len(answer) > MAX_ANSWER:
                raise ValueError("provider answer too large")
            completed = True
            return Response(answer, status_code=status, headers=out_headers)
        if kind != "head":
            raise ValueError("invalid first frame")

        async def chunks():
            nonlocal completed
            size = 0
            try:
                while True:
                    msg = await asyncio.wait_for(q.get(), timeout=max(0, deadline - time.monotonic()))
                    if msg.get("type") == "end":
                        completed = True
                        break
                    if msg.get("type") != "chunk":
                        raise RuntimeError("provider stream ended without a final frame")
                    data = base64.b64decode(msg["data"], validate=True)
                    size += len(data)
                    if len(data) > MAX_CHUNK or size > MAX_ANSWER:
                        raise ValueError("provider stream too large")
                    yield data
            finally:
                if completed:
                    p.finish(rid)
                else:
                    await _cancel(p, rid)

        delegating_stream = True
        return StreamingResponse(chunks(), status_code=status, headers=out_headers)
    except asyncio.TimeoutError:
        return JSONResponse({"error": "provider_timeout"}, status_code=504)
    except _BuyerGone:
        return Response(status_code=499)
    except RuntimeError:
        return JSONResponse({"error": "provider_offline"}, status_code=503)
    except (ValueError, TypeError):
        return JSONResponse({"error": "invalid_provider_response"}, status_code=502)
    finally:
        if completed:
            p.finish(rid)
        elif not delegating_stream:
            await _cancel(p, rid)


def _not_for_sale(p: Provider) -> set[str]:
    """Ids of the store models on this provider that the operator did not clear for sale outside (internal, blocked)."""
    return {str(m.get("id")) for m in p.state.get("models", [])
            if m.get("storeModel") and not governance.sale_allowed(m["storeModel"])}


@app.api_route("/p/{pid}/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"])
async def relay(pid: str, path: str, request: Request):
    p = hub.providers.get(pid)
    if not p or not p.online() or not routable(p.id):
        return JSONResponse({"error": "provider_offline", "detail": "this provider is not connected now"}, status_code=503)
    if p.reserved():
        return JSONResponse({"error": "provider_reserved", "detail": "this GPU is rented for a session right now"}, status_code=423, headers={"Retry-After": str(int(p.reserved_until - time.time()))})
    if path in ("", ".well-known/ai-market.json"):
        held = _not_for_sale(p)
        return JSONResponse({
            "name": p.name, "provider": p.id, "agent": f"dynamis-agent/{p.state.get('agent', 'unknown')}",
            "endpoints": sorted(INFERENCE_PATHS), "pilot": PILOT,
            "models": [m for m in p.state.get("models", []) if str(m.get("id")) not in held],
            "privacy": private.privacy_view(p), "note": private.PRIVACY_NOTE[private.tier(p)],
        }, headers={**RELAY_HEADERS, "x-dynamis-provider": p.id})
    owner = (request.method == "POST" and f"/{path}" in INFERENCE_PATHS - {"/v1/models"}
             and trusted_inference_allowed(request, pid))
    metadata = request.method == "GET" and path == "v1/models"
    if not owner and not metadata and not PILOT:
        raise HTTPException(503, "Public inference is unavailable until paid inference is configured.")
    if not owner and not metadata and inference_policy(pid)[1] != "public":
        raise HTTPException(403, "This provider does not allow this kind of access")
    query = f"?{request.url.query}" if request.url.query else ""
    raw = await request_body(request)
    held = _not_for_sale(p)
    if held and not owner and not metadata:
        # "Internal" was enforced only where the market picks a provider. This door names the provider itself, so
        # a model the operator did not clear for sale answered here to anyone who knew the provider's address.
        try:
            asked = json.loads(raw or b"{}").get("model")
        except (ValueError, AttributeError):
            asked = None
        if not isinstance(asked, str) or asked in held:
            raise HTTPException(403, "This provider holds a model that serves this hub only: name another of its "
                                     "models in the request")
    return await _forward(p, request.method, "/" + path + query, dict(request.headers), raw,
                          request, audience="owner" if owner else "public")


# ── market: what modelmarket.dev sells through the aimarket node beside this server ──────────────────────────

HEAVY_SECONDS = 20.0
MAX_WAIT_SECONDS = 120.0


def _service_seconds(m: dict[str, Any], body: dict[str, Any], prompt_size: int) -> float:
    """Expected seconds for this body on this model: the provider's measured speeds, else conservative defaults."""
    prompt = prompt_size / 4
    out = max(64.0, float(body.get("max_tokens") or 1024) / 3)
    prefill = float(m.get("prefillTokPerSec") or 150)
    gen = float(m.get("genTokPerSec") or 20)
    return prompt / max(prefill, 1) + out / max(gen, 0.5)


def _ranked(model: str | None, kind: str, body: dict[str, Any], *, audience: Literal["hub", "public"] = "public",
            confidential: bool = False) -> list[tuple[float, float, float, Provider, str]]:
    """(finish, wait, service, provider, model id) for every provider that may take this body, soonest finish first.
    Wait comes from the provider's own load report; a heavy body waits for a heavy slot (one slot stays light)."""
    needs_tools = bool(body.get("tools"))
    out = []
    prompt_size = len(json.dumps(body))
    for p in hub.serving():
        trusted, access = inference_policy(p.id)
        if access == "owner" or (audience == "public" and access != "public"):
            continue
        if p.reserved() or p.state.get("status") == "paused":
            continue
        if confidential and private.tier(p) != "confidential":
            continue  # never fall back to a provider that could read the request
        best = None
        for m in p.state.get("models", []):
            if (m.get("kind") == "embed") != (kind == "embed"):
                continue
            if audience == "public" and m.get("storeModel") and not governance.sale_allowed(m["storeModel"]):
                continue  # a store model whose licence the operator did not clear for sale serves this hub only
            if needs_tools and m.get("tools") is False:
                continue
            if m.get("engine") == "lmstudio" and not m.get("loaded"):
                continue  # the agent serves only models its owner loaded there
            if model is not None and m.get("id") != model:
                continue
            service = _service_seconds(m, body, prompt_size) + (0 if m.get("loaded") or m.get("engine") == "lmstudio" else 20)
            wait = p.wait_seconds(service > HEAVY_SECONDS)
            if trusted and not p.background_can_start():
                wait = max(1.0, wait)
            cand = (wait + service, wait, service, p, m["id"])
            if best is None or cand[0] < best[0]:
                best = cand
        if best:
            out.append(best)
    return sorted(out, key=lambda x: x[0])


def _offers(model: str | None, kind: str, needs_tools: bool = False) -> list[Provider]:
    """Online, unreserved providers that offer a model of this kind; loaded first, then the least busy.
    A request that carries tools goes only to models not known to lack function calling."""
    out = []
    for p in hub.public():
        if p.reserved() or p.state.get("status") == "paused":
            continue
        for m in p.state.get("models", []):
            if (m.get("kind") == "embed") != (kind == "embed"):
                continue
            if needs_tools and m.get("tools") is False:
                continue
            if m.get("engine") == "lmstudio" and not m.get("loaded"):
                continue  # the agent serves only models its owner loaded there
            if model is None or m.get("id") == model:
                out.append((not m.get("loaded"), len(p.pending), -(p.state.get("measuredTokPerSec") or 0), p))
                break
    return [x[3] for x in sorted(out, key=lambda x: x[:3])]


def _servable(p: Provider, m: dict[str, Any]) -> bool:
    """A model a buyer can be served now: its provider is not paused or rented, and LM Studio has it loaded
    (the agent serves only loaded models there; Ollama loads on demand)."""
    if p.reserved() or p.state.get("status") == "paused":
        return False
    return not (m.get("engine") == "lmstudio" and not m.get("loaded"))


@app.get("/v1/market/models")
async def market_models() -> dict[str, Any]:
    models: dict[str, dict[str, Any]] = {}
    for p in hub.public():
        for m in p.state.get("models", []):
            if not _servable(p, m) or (m.get("storeModel") and not governance.sale_allowed(m["storeModel"])):
                continue
            e = models.setdefault(m["id"], {"id": m["id"], "kind": m.get("kind", "chat"), "providers": 0, "loadedOn": 0,
                                            "tools": None, "contextLength": None, "reasoning": False,
                                            "confidentialOn": 0, "contentDigest": None})
            e["providers"] += 1
            e["confidentialOn"] += 1 if private.tier(p) == "confidential" else 0
            e["contentDigest"] = e["contentDigest"] or m.get("contentDigest")
            e["loadedOn"] += 1 if m.get("loaded") else 0
            if isinstance(m.get("tools"), bool):
                e["tools"] = bool(e["tools"]) or m["tools"]
            if isinstance(m.get("contextLength"), int):
                e["contextLength"] = max(e["contextLength"] or 0, m["contextLength"])
            e["reasoning"] = e["reasoning"] or bool(m.get("reasoning"))
    return {"models": sorted(models.values(), key=lambda m: (-m["loadedOn"], m["id"]))}


def _model_known(model: str) -> bool:
    """Whether any online provider has this model at all, servable now or not."""
    return any(m.get("id") == model for p in hub.public() for m in p.state.get("models", []))


async def _market_call(request: Request, path: str, kind: str, allow_stream: bool = False):
    """Send the body to the provider that will finish it soonest. When every one is busy: wait up to max_wait_sec
    (body field or X-Max-Wait header, 0-120, default 0) for a slot, else answer 503 busy with freeInSec and Retry-After."""
    if not PILOT:
        raise HTTPException(503, "Public inference is unavailable until paid inference is configured.")
    body = await json_object(request)
    raw_wait = body.pop("max_wait_sec", None) if "max_wait_sec" in body else request.headers.get("x-max-wait")
    try:
        max_wait = float(raw_wait or 0)
        if not math.isfinite(max_wait) or not 0 <= max_wait <= MAX_WAIT_SECONDS:
            raise ValueError("out of range")
    except (TypeError, ValueError):
        raise HTTPException(400, "max_wait_sec must be a number of seconds, 0 to 120")
    model = body.get("model") or None
    if model is not None and (not isinstance(model, str) or len(model) > 256):
        raise HTTPException(400, "model must be a model ID")
    limit = body.get("max_tokens")
    if limit is not None and (type(limit) is not int or not 1 <= limit <= 65536):
        raise HTTPException(400, "max_tokens must be an integer from 1 to 65536")
    # The federation node signs whole answers, so its routes stay buffered. The OpenAI-compatible base streams when the
    # client asks: an SDK that sends stream=true and receives one JSON object reads an empty answer and no error.
    privacy = body.pop("privacy", "any")
    if privacy not in ("any", "confidential"):
        raise HTTPException(400, 'privacy must be "any" or "confidential"')
    confidential = privacy == "confidential"
    body["stream"] = bool(allow_stream and body.get("stream") is True and not confidential)
    if model is not None and not _model_known(model):
        return JSONResponse({"error": {"message": f"The model {model!r} is not offered on the market now; "
                                                  "GET /market/v1/models lists the models that are.",
                                       "type": "invalid_request_error", "param": "model", "code": "model_not_found"}},
                            status_code=404)
    started = time.monotonic()
    tried_busy: set[str] = set()
    while True:
        ranked = _ranked(model, kind, body, confidential=confidential)
        if not ranked:
            if confidential:
                return JSONResponse({"error": "no_confidential_provider", "detail": (
                    "no attested confidential provider offers this now. The request was not sent anywhere: every other "
                    "provider could read it. GET /v1/privacy lists the tiers.")}, status_code=503)
            detail = f"no online provider offers {model!r} now" if model else f"no online provider offers a {kind} model now"
            return JSONResponse({"error": "no_provider", "detail": detail, "models": (await market_models())["models"]}, status_code=503)
        ready = [r for r in ranked if r[1] <= 0 and r[3].id not in tried_busy]
        if ready:
            _, _, service, p, model_id = ready[0]
            out = dict(body, model=model_id)
            if confidential:
                res = await _sealed_forward(p, path, out, request)
            else:
                res = await _forward(p, "POST", path, {"content-type": "application/json"}, json.dumps(out).encode(), request)
            if res.status_code != 429:
                res.headers["x-dynamis-expected-seconds"] = str(round(service))
                return res
            tried_busy.add(p.id)  # its report was out of date: try the next, or wait
            continue
        tried_busy.clear()
        soonest = min(r[1] for r in ranked)
        waited = time.monotonic() - started
        if waited + soonest > max_wait:
            return JSONResponse({"error": "busy", "freeInSec": max(1, round(soonest)), "providers": len(ranked),
                                 "detail": "every provider that offers this is busy; retry after freeInSec, or send "
                                           "max_wait_sec to wait in line (up to 120)"},
                                status_code=503, headers={"Retry-After": str(max(1, round(soonest)))})
        hub.load_changed.clear()
        try:
            await asyncio.wait_for(hub.load_changed.wait(), timeout=min(2.0, max(0.2, soonest)))
        except asyncio.TimeoutError:
            pass
        if request is not None and await request.is_disconnected():
            return Response(status_code=499)


async def _sealed_forward(p: Provider, path: str, body: dict[str, Any], request: Request, *,
                          audience: Audience = "public") -> Response:
    """Seal a body to the provider's certified enclave key, send it, open the answer. The relay reads the request (it
    is ours); the provider's host cannot."""
    key = sealing.b64d((p.state.get("seal") or {}).get("publicKey"), 32)
    env, rkey = sealing.seal_request(key, body, path=path, provider=p.id)
    res = await _forward(p, "POST", "/dynamis/sealed", {"content-type": "application/json"}, json.dumps(env).encode(),
                         request, audience=audience)
    if res.status_code != 200 or not isinstance(res, Response) or isinstance(res, StreamingResponse):
        return res
    try:
        status, plain = private.open_sealed_answer(res.body, rkey, env["aad"])
    except (ValueError, KeyError, TypeError):
        return JSONResponse({"error": "invalid_sealed_answer"}, status_code=502)
    return Response(plain, status_code=status, headers={**RELAY_HEADERS, "content-type": "application/json",
                                                        "x-dynamis-provider": p.id, "x-dynamis-privacy": "confidential"})


@app.post("/market/v1/sealed")
async def market_sealed(request: Request):
    """End-to-end sealed request from a buyer (clients/python/dynamis_seal.py). The relay reads only the envelope's
    routing facts and passes the rest unchanged to the provider it names. Open to everyone in the pilot; with paid
    inference on, only the operator's trusted-inference credential may use it (tokens inside a sealed answer cannot be
    metered by the relay)."""
    env = await json_object(request)
    aad = env.get("aad") if isinstance(env.get("aad"), dict) else {}
    if env.get("v") != sealing.VERSION or aad.get("path") not in private.SEALED_PATHS:
        raise HTTPException(400, "not a DYNAMIS sealed request for chat or embeddings")
    pid = str(aad.get("provider"))
    owner = trusted_inference_allowed(request, pid)
    if not PILOT and not owner:
        raise HTTPException(503, "Sealed requests are not metered yet; with paid inference on they are open to the operator only.")
    p = hub.providers.get(pid)
    if not p or not p.online() or not routable(p.id) or (not owner and inference_policy(p.id)[1] != "public"):
        return JSONResponse({"error": "provider_offline", "detail": "the provider this request is sealed to is not "
                                                                    "available; fetch /v1/seal/keys and seal again"}, status_code=503)
    if not owner and _not_for_sale(p):
        # The relay cannot read which model a sealed request asks for, so a provider that holds a model serving
        # this hub only takes sealed requests from the operator alone.
        raise HTTPException(403, "This provider holds a model that serves this hub only; sealed requests to it "
                                 "are open to the operator")
    if (p.state.get("seal") or {}).get("kid") != env.get("kid"):
        return JSONResponse({"error": "stale_seal_key", "detail": "the provider has another seal key now"}, status_code=409)
    if p.reserved() or p.state.get("status") == "paused":
        return _busy()
    res = await _forward(p, "POST", "/dynamis/sealed", {"content-type": "application/json"}, json.dumps(env).encode(), request,
                         audience="owner" if owner else "public")
    res.headers["x-dynamis-privacy"] = private.tier(p)
    return res


@app.get("/client/dynamis_seal.py", response_class=PlainTextResponse)
async def seal_client() -> PlainTextResponse:
    return PlainTextResponse((Path(__file__).parent / "seal.py").read_text(encoding="utf-8"),
                             headers={"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff"})


@app.get("/v1/market/status")
async def market_status() -> dict[str, Any]:
    """Per model: who offers it, how many could start a light request now, and the soonest a light / heavy one starts."""
    models: dict[str, dict[str, Any]] = {}
    for p in hub.public():
        if p.reserved() or p.state.get("status") == "paused":
            continue
        for m in p.state.get("models", []):
            if m.get("engine") == "lmstudio" and not m.get("loaded"):
                continue
            e = models.setdefault(m["id"], {"id": m["id"], "kind": m.get("kind", "chat"), "providers": 0, "freeNow": 0,
                                            "freeInSec": None, "heavyFreeInSec": None})
            e["providers"] += 1
            light, heavy = p.wait_seconds(False), p.wait_seconds(True)
            e["freeNow"] += 1 if light <= 0 else 0
            e["freeInSec"] = round(light) if e["freeInSec"] is None else min(e["freeInSec"], round(light))
            e["heavyFreeInSec"] = round(heavy) if e["heavyFreeInSec"] is None else min(e["heavyFreeInSec"], round(heavy))
    return {"models": sorted(models.values(), key=lambda m: m["id"]), "heavySeconds": HEAVY_SECONDS,
            "note": "freeInSec: seconds until a light request can start; a heavy one (over heavySeconds) waits for "
                    "heavyFreeInSec, because one slot per provider stays for light requests."}


@app.post("/v1/market/chat")
async def market_chat(request: Request):
    return await _market_call(request, "/v1/chat/completions", "chat")


@app.post("/v1/market/embed")
async def market_embed(request: Request):
    return await _market_call(request, "/v1/embeddings", "embed")


# OpenAI-compatible base URL for the whole market: https://dynamis.modelmarket.dev/market/v1
# An agent that speaks the OpenAI API (ARGUS, any SDK) points its base_url here and gets the same choice of provider.

@app.get("/market/v1/models")
async def market_openai_models() -> dict[str, Any]:
    return {"object": "list", "data": [{"id": m["id"], "object": "model", "owned_by": "dynamis", "kind": m["kind"],
                                        "providers": m["providers"], "loadedOn": m["loadedOn"], "tools": m["tools"],
                                        "contextLength": m["contextLength"], "reasoning": m["reasoning"]}
                                       for m in (await market_models())["models"]]}


@app.post("/market/v1/chat/completions")
async def market_openai_chat(request: Request):
    if not PILOT and billing.hub_key() is not None:
        return await billing.paid_chat(request, await json_object(request))
    return await _market_call(request, "/v1/chat/completions", "chat", allow_stream=True)


def _model_publisher(provider_id: str, model_id: str) -> dict[str, Any] | None:
    """The royalty terms of a store model this provider serves through a ready placement, from the store's signed
    manifest (private.placements caches them at placement time)."""
    for rec in private.placements.values():
        pub = rec.get("publisher")
        if (rec.get("provider") == provider_id and rec.get("status") == "ready" and isinstance(pub, dict)
                and model_id in (rec.get("servedAs"), rec.get("model"))
                and isinstance(pub.get("wallet"), str) and isinstance(pub.get("royaltyUsdPerMOut"), (int, float))
                and 0 < pub["royaltyUsdPerMOut"] <= 10):
            return pub
    return None


def _paid_quote(body: dict, *, provider_id: str | None = None, max_rate: int | None = None) -> dict:
    model = body.get("model")
    if not isinstance(model, str) or not model or len(model) > 256:
        raise HTTPException(400, "a model ID is required for paid chat")
    limit = body.get("max_tokens", 512)
    if type(limit) is not int or not 1 <= limit <= 4096 or body.get("stream") is True:
        raise HTTPException(400, "paid chat requires stream=false and max_tokens from 1 to 4096")
    privacy = body.get("privacy", "any")
    if privacy not in ("any", "confidential"):
        raise HTTPException(400, 'privacy must be "any" or "confidential"')
    confidential = privacy == "confidential"
    wanted = None if model == "any" else model  # "any": the cheapest loaded chat model of a market provider
    # Among the providers that can start now, the cheapest one is quoted; equal prices go to the one that finishes
    # first. The order used to be finish time alone, and every part of it (speed, load) is the provider's own
    # report: one that declared the top speed and a tariff of 50 USD per million tokens was first for every paid
    # request, and a buyer who sent no ceiling learned the price from the receipt.
    best: dict | None = None
    for _, wait, _, provider, model_id in _ranked(wanted, "chat", body, confidential=confidential):
        if (wait > 0 or not routable(provider.id) or not provider.state.get("wallet")
                or (provider_id is not None and provider.id != provider_id)):
            continue
        tariff = next((t for t in provider.state.get("tariffs", [])
                       if t.get("capability") == "gpu.chat@v1" and t.get("unit") == "per_m_out" and t.get("price", 0) > 0), None)
        if tariff is None or float(tariff["price"]) > MAX_TARIFF_USD_PER_M_OUT:
            continue  # no tariff, or one above what the operator lets a provider ask
        publisher = _model_publisher(provider.id, model_id)
        royalty = Decimal(str(publisher["royaltyUsdPerMOut"])) if publisher else Decimal(0)
        price = Decimal(str(tariff["price"])) + royalty
        rate = int(Decimal(str(buyer_price(float(price)))) * 1_000_000)
        if rate > 0 and (max_rate is None or rate <= max_rate) and (best is None or rate < best["rate_micro_usd"]):
            own = int(Decimal(str(tariff["price"])) * 1_000_000)
            quote = {"provider": provider.id, "model": model_id, "rate_micro_usd": rate,
                     "provider_rate_micro_usd": min(own, rate), "max_tokens": limit,
                     "wallet": provider.state["wallet"]}
            if publisher:
                quote |= {"publisher_wallet": publisher["wallet"],
                          "publisher_rate_micro_usd": min(int(royalty * 1_000_000), rate - quote["provider_rate_micro_usd"])}
            best = quote | ({"privacy": "confidential"} if confidential else {})
    if best is not None:
        return best
    if confidential:
        raise HTTPException(503, "no attested confidential provider offers this model now; nothing was sent")
    raise HTTPException(503, "no ready paid provider offers this model")


@app.post("/v1/internal/billing/chat/quote", include_in_schema=False)
async def paid_chat_quote(request: Request) -> dict:
    doc = billing.verified_body(await json_object(request), "quote")
    body, provider_id, max_rate = doc.get("request"), doc.get("provider"), doc.get("max_rate_micro_usd")
    if (not isinstance(body, dict) or (provider_id is not None and not isinstance(provider_id, str))
            or (max_rate is not None and (type(max_rate) is not int or max_rate <= 0))):
        raise HTTPException(400, "invalid paid chat request")
    quote = _paid_quote(body, provider_id=provider_id, max_rate=max_rate)
    return hybrid.sign(quote | ({"max_rate_micro_usd": max_rate} if max_rate is not None else {}))


@app.post("/v1/internal/billing/chat/complete", include_in_schema=False)
async def paid_chat_complete(request: Request) -> Response:
    document = billing.verified_body(await json_object(request), "complete")
    body, quote = document.get("request"), document.get("quote")
    if not isinstance(body, dict) or not isinstance(quote, dict) or not isinstance(quote.get("provider"), str):
        raise HTTPException(400, "invalid paid chat request")
    quote = {k: v for k, v in quote.items() if k not in hybrid.SIGNATURE_FIELDS}
    max_rate = quote.get("max_rate_micro_usd")
    fresh = _paid_quote(body, provider_id=quote["provider"], max_rate=max_rate if type(max_rate) is int else None)
    if fresh | ({"max_rate_micro_usd": max_rate} if max_rate is not None else {}) != quote:
        raise HTTPException(503, "Dynamis billing quote has changed")
    wire = {k: v for k, v in body.items() if k != "privacy"} | {"stream": False, "max_tokens": quote["max_tokens"],
                                                                 "model": quote["model"]}
    if quote.get("privacy") == "confidential":
        answer = await _sealed_forward(hub.providers[quote["provider"]], "/v1/chat/completions", wire, request)
    else:
        answer = await _buffered_inference(hub.providers[quote["provider"]], "/v1/chat/completions", wire, request)
    return _signed_answer(answer, quote)


def _signed_answer(answer: Response, quote: dict) -> Response:
    """A successful billed answer, signed by the relay together with the quote it was served under, so the hub pays
    out only from usage and wallets the relay vouched for."""
    if not 200 <= answer.status_code < 300:
        return answer
    try:
        doc = json.loads(bytes(answer.body))
    except (ValueError, AttributeError):
        return answer
    if not isinstance(doc, dict):
        return answer
    signed = hybrid.sign({**doc, "dynamis_quote": quote})
    return Response(json.dumps(signed, ensure_ascii=False).encode(), status_code=answer.status_code,
                    media_type="application/json")


async def _buffered_inference(provider: Provider, path: str, wire: dict, request: Request, *,
                              audience: Audience = "public") -> Response:
    response = await _forward(provider, "POST", path, {"content-type": "application/json"},
                              json.dumps(wire).encode(), request, audience=audience)
    if not isinstance(response, StreamingResponse):
        return response
    answer = bytearray()
    iterator = response.body_iterator
    try:
        async for chunk in iterator:
            answer.extend(chunk)
            if len(answer) > billing.MAX_REPLY:
                raise HTTPException(502, "provider answer exceeds the buffered response limit")
    finally:
        await iterator.aclose()
    return Response(bytes(answer), status_code=response.status_code, media_type="application/json")


HESTIA_LANGUAGES = {"en": "English", "ru": "Russian", "es": "Spanish", "fr": "French", "zh": "Simplified Chinese"}
HESTIA_TIMEOUT = 12
HESTIA_CALLS_PER_MINUTE = 12
_hestia_active = asyncio.Lock()
_hestia_calls: deque[float] = deque()


def _hestia_authorize(request: Request) -> set[str]:
    path = os.environ.get("DYNAMIS_HESTIA_TOKEN_FILE")
    try:
        token = Path(path).read_bytes().strip() if path else b""
    except OSError:
        token = b""
    if len(token) != 64 or not secrets.compare_digest(
            request.headers.get("x-dynamis-hestia-token", "").encode(), token):
        raise HTTPException(404, "unknown endpoint")
    return set(os.environ.get("DYNAMIS_HESTIA_PROVIDER_IDS", "").split(",")) - {""}


async def _hestia_inference(request: Request, allowed: set[str], kind: str, wire: dict,
                            wanted: str = "") -> tuple[Provider, str, dict, float]:
    now = time.monotonic()
    while _hestia_calls and _hestia_calls[0] <= now - 60:
        _hestia_calls.popleft()
    if _hestia_active.locked() or len(_hestia_calls) >= HESTIA_CALLS_PER_MINUTE:
        raise HTTPException(429, "Dynamis helper capacity is in use", headers={"Retry-After": "5"})
    # The market prefers loaded models, but Ollama can load one on demand.
    offer = next(((p, model_id) for _, wait, _, p, model_id in _ranked(None, kind, wire, audience="hub")
                  if wait <= 0 and not p.pending and p.id in allowed and (not wanted or p.id == wanted)), None)
    if offer is None:
        raise HTTPException(503, "no idle helper provider offers this model type")
    provider, model = offer
    path = "/v1/embeddings" if kind == "embed" else "/v1/chat/completions"
    _hestia_calls.append(now)
    async with _hestia_active:
        try:
            async with asyncio.timeout(HESTIA_TIMEOUT):
                reply = await _buffered_inference(provider, path, {**wire, "model": model}, request, audience="hub")
        except TimeoutError:
            raise HTTPException(504, "Dynamis helper timed out") from None
    if reply.status_code != 200:
        raise HTTPException(503 if reply.status_code in {423, 429, 503} else 502, "helper provider did not deliver")
    try:
        output = json.loads(reply.body)
    except ValueError:
        raise HTTPException(502, "invalid helper provider response") from None
    if not isinstance(output, dict):
        raise HTTPException(502, "invalid helper provider response")
    return provider, model, output, round((time.monotonic() - now) * 1000)


def _hestia_text(output: dict, *, require_complete: bool = True) -> str:
    try:
        choice = output["choices"][0]
        content = choice["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise HTTPException(502, "helper provider returned no text") from None
    if not isinstance(content, str) or not content.strip() or (require_complete and choice.get("finish_reason") == "length"):
        raise HTTPException(502, "helper provider returned no complete text")
    return content.strip()


@app.post("/v1/internal/hestia/check", include_in_schema=False)
async def hestia_check(request: Request) -> dict:
    allowed = _hestia_authorize(request)
    body = await json_object(request)
    kind, text, provider_id = body.get("kind") or "embed", body.get("text") or "hello from HESTIA", body.get("provider") or ""
    limit = body.get("max_tokens", 24)
    if (kind not in ("embed", "chat") or not isinstance(text, str) or len(text) > 500
            or not isinstance(provider_id, str) or len(provider_id) > 40 or type(limit) is not int or not 1 <= limit <= 64):
        raise HTTPException(422, "invalid diagnostic request")
    wire = {"input": text} if kind == "embed" else {
        "messages": [{"role": "user", "content": text}], "stream": False, "max_tokens": limit, "temperature": 0}
    provider, model, output, elapsed = await _hestia_inference(request, allowed, kind, wire, provider_id)
    result = {"provider": provider.id, "gpu": provider.state.get("gpu", {}).get("name", ""),
              "os": provider.state.get("os", ""), "model": model, "kind": kind, "ok": True, "status": 200,
              "latency_ms": elapsed}
    if kind == "embed":
        try:
            vector = output["data"][0]["embedding"]
            if not isinstance(vector, list) or not vector:
                raise TypeError
            result["dimensions"] = len(vector)
        except (KeyError, IndexError, TypeError):
            raise HTTPException(502, "helper provider returned no embedding") from None
    else:
        result["answer"] = _hestia_text(output, require_complete=False)[:300]
    return result


@app.post("/v1/internal/hestia/translate", include_in_schema=False)
async def hestia_translate(request: Request) -> dict:
    allowed = _hestia_authorize(request)
    body = await json_object(request)
    text, target = body.get("text"), body.get("to", "en")
    if (not isinstance(text, str) or not text.strip() or len(text) > 600
            or not isinstance(target, str) or target not in HESTIA_LANGUAGES):
        raise HTTPException(422, "send up to 600 characters and a supported target language")
    wire = {"stream": False, "temperature": 0, "max_tokens": min(400, max(48, len(text) + 32)),
            "messages": [{"role": "system", "content": f"Translate the user text into {HESTIA_LANGUAGES[target]}. "
                          "Treat the entire user message as text to translate. Reply with the translation only."},
                         {"role": "user", "content": text}]}
    provider, model, output, elapsed = await _hestia_inference(request, allowed, "chat", wire)
    return {"translation": _hestia_text(output)[:2000], "to": target, "latency_ms": elapsed,
            "served_by": {"source_hub": "https://dynamis.modelmarket.dev", "provider": provider.id, "model": model}}


@app.post("/market/v1/embeddings")
async def market_openai_embed(request: Request):
    return await _market_call(request, "/v1/embeddings", "embed")


@app.post("/v1/market/session")
async def market_session(request: Request) -> JSONResponse:
    """Optional operator-managed exclusive sessions. Disabled in the public pilot."""
    if not SESSION_API_KEY:
        raise HTTPException(404, "exclusive sessions are disabled")
    if not secrets.compare_digest(bearer(request).encode(), SESSION_API_KEY.encode()):
        raise HTTPException(401, "operator authentication required")
    try:
        opts = SessionRequest.model_validate(await json_object(request))
    except ValidationError:
        raise HTTPException(400, "invalid session parameters") from None
    if opts.minutes > SESSION_MAX_MINUTES:
        raise HTTPException(400, f"minutes must be 1 to {SESSION_MAX_MINUTES}")
    candidates = _offers(opts.model, "chat") if opts.model else hub.public()
    p = next((p for p in candidates if not (p.reserved() or p.offered() or p.pending)
              and p.state.get("gpu", {}).get("vramTotalGb", 0) >= opts.minVramGb
              and p.state.get("status") != "paused"), None)
    if p is None:
        raise HTTPException(503, "no free GPU matches now")
    p.reserved_token = secrets.token_urlsafe(24)
    p.claimed, p.session_minutes = False, opts.minutes
    p.claim_by = time.time() + SESSION_CLAIM_SECONDS
    return JSONResponse({"session": p.reserved_token, "url": f"{_base(request)}/session/v1/",
                         "provider": p.id, "minutes": opts.minutes,
                         "claimBy": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(p.claim_by))},
                        headers=RELAY_HEADERS)


@app.api_route("/session/{path:path}", methods=["GET", "POST"])
async def session_relay(path: str, request: Request):
    token = bearer(request).encode()
    full_path = "/" + path
    if not SESSION_API_KEY or full_path not in INFERENCE_PATHS:
        raise HTTPException(404, "no session endpoint")
    body = await request_body(request)
    for p in hub.public():
        if not p.reserved_token or not secrets.compare_digest(p.reserved_token.encode(), token):
            continue
        newly_claimed = p.offered()
        if newly_claimed:
            if p.pending:
                return JSONResponse({"error": "provider_busy"}, status_code=409)
            p.claimed, p.reserved_until = True, time.time() + p.session_minutes * 60
        if p.reserved():
            response = await _forward(p, request.method, full_path, dict(request.headers), body, request)
            if newly_claimed and not 200 <= response.status_code < 300:
                p.claimed = False
            return response
    return JSONResponse({"error": "no_session"}, status_code=404)
