"""Hybrid signatures between ModelMarket and this relay: Ed25519 and ML-DSA-65 (FIPS 204) over the same bytes.

The money path between the hub and the relay is signed in both directions:

- The hub signs every billing request (quote, complete) with its hybrid key. The relay pins both public keys
  (DYNAMIS_MODELMARKET_SIGNER_PUBKEY and DYNAMIS_MODELMARKET_SIGNER_PQ_PUBKEY) and, once the PQ key is pinned,
  refuses a request unless BOTH halves verify.
- The relay signs every billing answer the hub pays out from (provider, wallets, rates, usage) with its own hybrid
  key, kept in DYNAMIS_RELAY_KEY_FILE. The hub pins the relay's keys (AIMARKET_DYNAMIS_RELAY_PUBKEY,
  AIMARKET_DYNAMIS_RELAY_PQ_PUBKEY) and refuses an answer that does not verify, so an attacker between the two
  cannot redirect a provider's earnings to another wallet even with a forged TLS certificate.

The signature object has the hub's shape (aimarket_hub.signing.Signer.sign_object): `algorithm`, `public_key`, `value`
(base64 Ed25519) and `pq_algorithm`, `pq_public_key`, `pq_value` (base64 ML-DSA-65, empty context), over the JSON
canonical of the object without its signature fields (sorted keys, no spaces, UTF-8).
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import threading
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

try:
    from dilithium_py.ml_dsa import ML_DSA_65 as MLDSA
except Exception:  # pragma: no cover - reported by pq_available()
    MLDSA = None

SIGNATURE_FIELDS = ("signature", "relay_signature")
_lock = threading.Lock()
_keys: tuple[Ed25519PrivateKey, bytes, bytes] | None = None


def pq_available() -> bool:
    return MLDSA is not None


def canonical(obj: dict[str, Any]) -> bytes:
    body = {k: v for k, v in obj.items() if k not in SIGNATURE_FIELDS}
    return json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


def _b64(value: Any) -> bytes | None:
    try:
        return base64.b64decode(value, validate=True) if isinstance(value, str) else None
    except (ValueError, binascii.Error):
        return None


def verify(sig: Any, data: bytes, ed_key_b64: str, pq_key_b64: str = "") -> bool:
    """Both halves when a PQ key is pinned, the Ed25519 half otherwise. Fail closed on anything odd."""
    if not isinstance(sig, dict):
        return False
    ed_key, value = _b64(ed_key_b64), _b64(sig.get("value"))
    if ed_key is None or len(ed_key) != 32 or value is None:
        return False
    try:
        Ed25519PublicKey.from_public_bytes(ed_key).verify(value, data)
    except (InvalidSignature, ValueError):
        return False
    if not pq_key_b64:  # vx-ok: the Ed25519 half was verified above against a pinned key; PQ is added once pinned
        return True
    pq_key, pq_value = _b64(pq_key_b64), _b64(sig.get("pq_value"))
    if (MLDSA is None or pq_key is None or pq_value is None or sig.get("pq_algorithm") != "ml-dsa-65"
            or sig.get("pq_public_key") != pq_key_b64):
        return False
    try:
        return bool(MLDSA.verify(pq_key, data, pq_value))
    except Exception:  # noqa: BLE001 - a malformed key or signature is simply not valid
        return False


def _key_file() -> Path:
    return Path(os.environ.get("DYNAMIS_RELAY_KEY_FILE", "/app/operator/relay-signing-key.json"))


def keys() -> tuple[Ed25519PrivateKey, bytes, bytes]:
    """(Ed25519 key, ML-DSA-65 public key, ML-DSA-65 secret key), made once and kept owner-only."""
    global _keys
    with _lock:
        if _keys is not None:
            return _keys
        path = _key_file()
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
            ed = Ed25519PrivateKey.from_private_bytes(base64.b64decode(doc["ed25519"]))
            pk, sk = base64.b64decode(doc["mldsa_pk"]), base64.b64decode(doc["mldsa_sk"])
        except FileNotFoundError:
            if MLDSA is None:
                raise RuntimeError("dilithium-py is required to make the relay's hybrid key") from None
            ed = Ed25519PrivateKey.generate()
            pk, sk = MLDSA.keygen()
            raw = json.dumps({"ed25519": base64.b64encode(ed.private_bytes_raw()).decode(),
                              "mldsa_pk": base64.b64encode(pk).decode(), "mldsa_sk": base64.b64encode(sk).decode()})
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(raw)
        _keys = (ed, pk, sk)
        return _keys


def public() -> dict[str, str]:
    ed, pk, _ = keys()
    return {"algorithm": "ed25519", "public_key": base64.b64encode(ed.public_key().public_bytes_raw()).decode(),
            "pq_algorithm": "ml-dsa-65", "pq_public_key": base64.b64encode(pk).decode()}


def sign(obj: dict[str, Any]) -> dict[str, Any]:
    """The object with `relay_signature` over its canonical."""
    ed, pk, sk = keys()
    data = canonical(obj)
    sig = {**public(), "value": base64.b64encode(ed.sign(data)).decode(),
           "pq_value": base64.b64encode(MLDSA.sign(sk, data)).decode()}
    return {**obj, "relay_signature": sig}
