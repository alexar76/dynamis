"""The paid chat API uses the ModelMarket account service and its receipt ledger."""

import asyncio
import base64
import binascii
import json
import os
import re
import secrets
import time
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request as UpstreamRequest, build_opener

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from fastapi import HTTPException, Request
from fastapi.responses import Response

HUB_URL = "https://modelmarket.dev/ai-market/v2/dynamis/chat/completions"
AUDIENCE = "https://dynamis.modelmarket.dev/v1/internal/billing/chat"
MAX_REPLY = 2 * 1024 * 1024
SIGNATURE_WINDOW = 60
MAX_NONCES = 4096
_seen: dict[str, int] = {}


def hub_key() -> Ed25519PublicKey | None:
    try:
        return Ed25519PublicKey.from_public_bytes(base64.b64decode(
            os.environ.get("DYNAMIS_MODELMARKET_SIGNER_PUBKEY", ""), validate=True))
    except (ValueError, binascii.Error):
        return None


def verified_body(envelope: dict, action: str) -> dict:
    key = hub_key()
    body, signature = envelope.get("body"), envelope.get("signature")
    now = int(time.time())
    issued, nonce = envelope.get("issued_at"), envelope.get("nonce")
    if (key is None or envelope.get("purpose") != "dynamis-billing/v1"
            or envelope.get("audience") != AUDIENCE or envelope.get("action") != action
            or not isinstance(body, dict) or not isinstance(signature, dict)
            or type(issued) is not int or abs(now - issued) > SIGNATURE_WINDOW
            or not isinstance(nonce, str) or not re.fullmatch(r"[a-f0-9]{32}", nonce)):
        raise HTTPException(404, "unknown endpoint")
    try:
        canonical = json.dumps({k: v for k, v in envelope.items() if k != "signature"},
                               sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
        key.verify(base64.b64decode(signature["value"], validate=True), canonical)
    except (KeyError, TypeError, ValueError, InvalidSignature):
        raise HTTPException(404, "unknown endpoint") from None
    for spent in [spent for spent, expiry in _seen.items() if expiry < now]:
        del _seen[spent]
    if nonce in _seen:
        raise HTTPException(409, "signed request already used")
    if len(_seen) >= MAX_NONCES:
        raise HTTPException(503, "billing replay guard is full")
    _seen[nonce] = issued + SIGNATURE_WINDOW
    return body


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _call_account(body: dict, key: str, idem: str, cap: str) -> Response:
    headers = {"Content-Type": "application/json", "X-API-Key": key, "Idempotency-Key": idem}
    if cap:
        headers["X-Max-Charge-Usd"] = cap
    call = UpstreamRequest(HUB_URL, json.dumps(body).encode(), headers=headers, method="POST")
    try:
        reply = build_opener(NoRedirect()).open(call, timeout=360)
    except HTTPError as exc:
        reply = exc
    except (TimeoutError, URLError) as exc:
        raise HTTPException(502, "ModelMarket did not respond; retry with the same Idempotency-Key") from exc
    with reply:
        raw = reply.read(MAX_REPLY + 1)
        if len(raw) > MAX_REPLY or not (200 <= reply.status < 300 or 400 <= reply.status < 600):
            raise HTTPException(502, "ModelMarket returned an invalid response")
        allowed = {"x-modelmarket-receipt-id", "x-modelmarket-balance-usd", "x-aimarket-idempotency", "retry-after"}
        forwarded = {name: value for name, value in reply.headers.items() if name.lower() in allowed}
        return Response(raw, status_code=reply.status, media_type="application/json",
                        headers={**forwarded, "Cache-Control": "no-store", "Idempotency-Key": idem})


async def paid_chat(request: Request, body: dict) -> Response:
    key = request.headers.get("x-api-key", "")
    if not key:
        scheme, _, value = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() == "bearer":
            key = value
    if not key.startswith("aimk_") or len(key) > 160:
        raise HTTPException(401, "a ModelMarket API key is required")
    if body.get("stream") is True:
        raise HTTPException(400, "paid chat requires stream=false so usage is finalized before delivery")
    idem = request.headers.get("idempotency-key", "") or secrets.token_urlsafe(24)
    cap = request.headers.get("x-max-charge-usd", "")
    return await asyncio.to_thread(_call_account, body, key, idem, cap)
