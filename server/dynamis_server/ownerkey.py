"""The owner's model-signing key: the second signature a placed model needs (stage 3, 2026-12-12).

The store signs every manifest with its own key, which lives on the server. From agent 0.2.4 that is not enough: a
placement also needs the owner's signature over the same signed bytes, made offline on the owner's Mac with a key that
never reaches a server (dynamis/clients/store-sign). The owner's command re-checks every file hash against Hugging
Face before signing, so a compromised server can neither invent a model nor swap a file of an approved one.

KEYS pins the owner's public keys here and in the agent (clients/agent/place.go, builtinOwnerModelKeys); a test keeps
the two lists equal. Empty means no key has been generated yet: nothing counts as owner-signed and the relay places
nothing.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

# Signed message = PREFIX + the store document's exact signed bytes (domain separation from every other signature).
PREFIX = b"dynamis-owner-model/1\n"

KEYS: list[str] = [
    "4v/UyszLCGCdBstgBoBs/kejrmZGwOko0wT7AeHxDak=",  # owner-774a1abb62d8589e, made on the owner's Mac 2026-12-13
]


def key_id(public_key: bytes) -> str:
    return "owner-" + hashlib.sha256(public_key).hexdigest()[:16]


def verify_signature(signed: bytes, key_id_: str, signature_b64: str, keys: list[str] | None = None) -> bool:
    try:
        sig = base64.b64decode(signature_b64, validate=True)
    except (binascii.Error, ValueError, TypeError):
        return False
    for k in KEYS if keys is None else keys:
        pub = base64.b64decode(k)
        if key_id(pub) != key_id_:
            continue
        try:
            Ed25519PublicKey.from_public_bytes(pub).verify(sig, PREFIX + signed)
            return True
        except (InvalidSignature, ValueError):
            return False
    return False


def signed_by_owner(doc: dict[str, Any] | None) -> str | None:
    """The key id of the owner's key that signed this store document, or None."""
    owner = (doc or {}).get("owner")
    if not isinstance(owner, dict) or not isinstance(doc.get("signed"), str):
        return None
    try:
        signed = base64.b64decode(doc["signed"], validate=True)
    except (binascii.Error, ValueError):
        return None
    kid, sig = owner.get("keyId"), owner.get("signature")
    if isinstance(kid, str) and isinstance(sig, str) and verify_signature(signed, kid, sig):
        return kid
    return None


def pinned() -> list[dict[str, str]]:
    return [{"keyId": key_id(base64.b64decode(k)), "publicKey": k, "alg": "ed25519"} for k in KEYS]
