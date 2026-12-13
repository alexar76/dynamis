"""Provider earnings: the page and four fixed calls it makes, passed on to ModelMarket unchanged.

A provider's earnings are credited by ModelMarket (hub `/dynamis/chat/completions`) to a publisher account tied to the
wallet its agent announces. The page lets the wallet's owner sign for that account's key and withdraw USDC on Base.
The browser may only talk to this origin (`connect-src 'self'`), so the relay forwards exactly these calls and keeps
nothing: no key, no signature and no balance is stored here.
"""

import asyncio
import json
import os
import re
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request as Outbound, build_opener

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, Response

from .site import PAGE_HEADERS

WEB = Path(__file__).parent / "web"
MAX_REPLY = 64 * 1024
WALLET = re.compile(r"0x[0-9a-fA-F]{40}")
router = APIRouter()
_totals: tuple[float, bytes] = (0.0, b"")


def api_base() -> str:
    return os.environ.get("DYNAMIS_MODELMARKET_API", "https://modelmarket.dev/ai-market/v2").rstrip("/")


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _call(method: str, path: str, body: dict | None = None, key: str = "") -> tuple[int, bytes]:
    headers = {"Accept": "application/json", "User-Agent": "dynamis-relay/earnings"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    if key:
        headers["X-API-Key"] = key
    data = json.dumps(body).encode() if body is not None else None
    try:
        reply = build_opener(_NoRedirect()).open(Outbound(api_base() + path, data, headers=headers, method=method),
                                                 timeout=15)
    except HTTPError as exc:
        reply = exc
    except (TimeoutError, URLError) as exc:
        raise HTTPException(502, "ModelMarket did not respond") from exc
    with reply:
        raw = reply.read(MAX_REPLY + 1)
    if len(raw) > MAX_REPLY:
        raise HTTPException(502, "ModelMarket returned an oversized answer")
    return reply.status, raw


async def _pass(method: str, path: str, body: dict | None = None, key: str = "") -> Response:
    status, raw = await asyncio.to_thread(_call, method, path, body, key)
    try:
        json.loads(raw)
    except ValueError:
        raise HTTPException(502, "ModelMarket returned an invalid answer") from None
    return Response(raw, status_code=status, media_type="application/json", headers={"Cache-Control": "no-store"})


async def _object(request: Request) -> dict:
    raw = await request.body()
    if len(raw) > 4096:
        raise HTTPException(413, "request too large")
    try:
        doc = json.loads(raw)
    except ValueError:
        raise HTTPException(400, "send a JSON object") from None
    if not isinstance(doc, dict):
        raise HTTPException(400, "send a JSON object")
    return doc


def _key(request: Request) -> str:
    key = request.headers.get("x-api-key", "")
    if not key.startswith("aimk_") or len(key) > 160:
        raise HTTPException(401, "the account key from the signature step is required")
    return key


@router.get("/earnings", include_in_schema=False)
async def page():
    return HTMLResponse((WEB / "earnings.html").read_text(encoding="utf-8"), headers=PAGE_HEADERS)


@router.get("/earnings.js", include_in_schema=False)
async def script():
    return Response((WEB / "earnings.js").read_bytes(), media_type="text/javascript", headers=PAGE_HEADERS)


@router.get("/v1/earnings/message")
async def message(wallet: str = ""):
    if not WALLET.fullmatch(wallet):
        raise HTTPException(400, "wallet must be a 0x address")
    return await _pass("GET", "/dynamis/provider/key/message?" + urlencode({"wallet": wallet}))


@router.post("/v1/earnings/key")
async def account_key(request: Request):
    doc = await _object(request)
    return await _pass("POST", "/dynamis/provider/key",
                       {k: doc.get(k) for k in ("wallet", "issued_at", "signature")})


@router.get("/v1/earnings/account")
async def account(request: Request):
    return await _pass("GET", "/account/withdrawals?limit=20", key=_key(request))


@router.post("/v1/earnings/withdraw/quote")
async def withdraw_quote(request: Request):
    doc = await _object(request)
    return await _pass("POST", "/account/withdrawals/quote",
                       {k: doc.get(k) for k in ("request_id", "amount_usdc", "recipient")}, key=_key(request))


@router.post("/v1/earnings/withdraw")
async def withdraw(request: Request):
    doc = await _object(request)
    fields = ("request_id", "amount_usdc", "recipient", "issued_at", "signature")
    return await _pass("POST", "/account/withdrawals", {k: doc.get(k) for k in fields}, key=_key(request))


@router.get("/v1/market/totals")
async def totals():
    """What buyers paid on DYNAMIS and what providers were credited, from ModelMarket's ledger (cached 60 s)."""
    global _totals
    at, raw = _totals
    if time.time() - at > 60 or not raw:
        status, raw = await asyncio.to_thread(_call, "GET", "/dynamis/stats")
        if status != 200:
            raise HTTPException(502, "ModelMarket totals are unavailable")
        _totals = (time.time(), raw)
    return Response(raw, media_type="application/json", headers={"Cache-Control": "public, max-age=60"})
