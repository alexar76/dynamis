"""The owner's revocations: a signed list that takes back owner model signatures (2026-12-14).

A placement needs the owner's offline signature (ownerkey.py). Revocation takes one back without the private key ever
reaching a server: the owner's command (dynamis-store revoke, clients/store-sign) signs a list of entries, each naming
either one model build (its contentDigest) or a whole owner key (its keyId). The relay keeps the latest list, refuses
placements it covers, takes down placements already made, and sends the list to every agent; agents from 0.2.12 check
the signature themselves, keep every entry they have ever seen, and drop the models it covers.

The list only grows: a new list must have a higher serial and keep every earlier entry, so a server cannot quietly take
a revocation back, and an agent keeps its own union anyway. Any pinned owner key may sign it, a revoked key included:
a revocation only removes trust.
"""
from __future__ import annotations

import base64
import binascii
import json
import re
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from . import governance, ownerkey

PREFIX = b"dynamis-owner-revocation/1\n"
SCHEMA = "dynamis-owner-revocations/1"
FILE = "owner-revocations.json"
MAX_ENTRIES = 10_000
DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
KEY_ID = re.compile(r"^owner-[0-9a-f]{16}$")
MODEL = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")


def entry_id(e: dict[str, Any]) -> str:
    return e.get("contentDigest") or e["keyId"]


def verify(doc: Any, keys: list[str] | None = None) -> dict[str, Any]:
    """The payload of a signed revocation list, or ValueError."""
    if not isinstance(doc, dict) or set(doc) != {"signed", "keyId", "signature"}:
        raise ValueError("a revocation list is {signed, keyId, signature}")
    try:
        signed = base64.b64decode(doc["signed"], validate=True)
        sig = base64.b64decode(doc["signature"], validate=True)
    except (binascii.Error, ValueError, TypeError):
        raise ValueError("signed and signature must be base64") from None
    pub = next((base64.b64decode(k) for k in (ownerkey.KEYS if keys is None else keys)
                if ownerkey.key_id(base64.b64decode(k)) == doc["keyId"]), None)
    if pub is None:
        raise ValueError("not signed with a pinned owner key")
    try:
        Ed25519PublicKey.from_public_bytes(pub).verify(sig, PREFIX + signed)
    except (InvalidSignature, ValueError):
        raise ValueError("the owner's signature does not verify") from None
    try:
        payload = json.loads(signed)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise ValueError("the signed part is not JSON") from None
    if not isinstance(payload, dict) or payload.get("schema") != SCHEMA:
        raise ValueError(f"schema must be {SCHEMA}")
    serial, entries = payload.get("serial"), payload.get("entries")
    if isinstance(serial, bool) or not isinstance(serial, int) or serial < 1:
        raise ValueError("serial must be a positive integer")
    if not isinstance(entries, list) or len(entries) > MAX_ENTRIES:
        raise ValueError("entries must be a list")
    seen = set()
    for e in entries:
        if not isinstance(e, dict):
            raise ValueError("an entry must be an object")
        digest, kid = e.get("contentDigest"), e.get("keyId")
        if (digest is None) == (kid is None):
            raise ValueError("an entry names either a contentDigest or a keyId")
        if digest is not None and not (isinstance(digest, str) and DIGEST.fullmatch(digest)):
            raise ValueError("contentDigest must be sha256:<64 hex>")
        if kid is not None and not (isinstance(kid, str) and KEY_ID.fullmatch(kid)):
            raise ValueError("keyId must be owner-<16 hex>")
        if "model" in e and not (isinstance(e["model"], str) and MODEL.fullmatch(e["model"])):
            raise ValueError("model must be a store model id")
        if not isinstance(e.get("reason", ""), str) or len(e.get("reason", "")) > 300:
            raise ValueError("reason must be a string of at most 300 characters")
        if set(e) - {"contentDigest", "keyId", "model", "reason", "at"}:
            raise ValueError("unknown field in an entry")
        if entry_id(e) in seen:
            raise ValueError("an entry is listed twice")
        seen.add(entry_id(e))
    return payload


def current() -> dict[str, Any] | None:
    doc = governance._read(FILE, None)
    return doc if isinstance(doc, dict) else None


def _payload() -> dict[str, Any]:
    doc = current()
    if doc is None:
        return {"serial": 0, "entries": []}
    try:
        return verify(doc)
    except ValueError:
        return {"serial": 0, "entries": []}


def accept(doc: Any) -> dict[str, Any]:
    """Store a new list: it verifies, has a higher serial and keeps every earlier entry. Returns its payload."""
    payload = verify(doc)
    old = _payload()
    if payload["serial"] <= old["serial"]:
        raise ValueError(f"serial must be higher than the current {old['serial']}")
    missing = {entry_id(e) for e in old["entries"]} - {entry_id(e) for e in payload["entries"]}
    if missing:
        raise ValueError("a revocation cannot be taken back; missing: " + ", ".join(sorted(missing)[:5]))
    governance._write(FILE, doc, 0o644)
    return payload


def revoked() -> tuple[set[str], set[str]]:
    """(revoked contentDigests, revoked owner keyIds)."""
    entries = _payload()["entries"]
    return ({e["contentDigest"] for e in entries if "contentDigest" in e},
            {e["keyId"] for e in entries if "keyId" in e})


def why(content_digest: str | None, key_id: str | None) -> str | None:
    """The reason a model build or the key that signed it is revoked, else None."""
    for e in _payload()["entries"]:
        if (content_digest and e.get("contentDigest") == content_digest) or (key_id and e.get("keyId") == key_id):
            return e.get("reason") or "revoked by the owner"
    return None
