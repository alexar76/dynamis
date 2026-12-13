"""Sealed requests: HPKE (RFC 9180) base mode, DHKEM(X25519, HKDF-SHA256), HKDF-SHA256, AES-256-GCM.

One file with no dependency beyond `cryptography`, shared by the relay and the buyer client
(`clients/python/dynamis_seal.py` is a byte-for-byte copy; a test keeps them equal).

A buyer (or the relay, for hub calls) encrypts a request to a provider's seal key. The routing facts the relay needs
(path, model, provider, time, request id) travel in clear as `aad` and are authenticated: a relay that changes them makes
the provider refuse the request. The answer is encrypted with a key exported from the same HPKE context, so only the
sender of that request can read it.

What this does NOT do by itself: hide anything from the computer that holds the private seal key. On an ordinary GPU
host that is the provider's own agent, so the provider can read sealed requests. Only a key that lives inside an
attested confidential VM (see attest.py) keeps the provider out.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import struct
import time
from typing import Any

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

VERSION = "dynamis-seal/1"
SUITE = "x25519-hkdf-sha256-aes256gcm"
KEM_ID, KDF_ID = 0x0020, 0x0001
AEAD_AES128GCM, AEAD_AES256GCM = 0x0001, 0x0002
REQUEST_INFO = b"dynamis-seal/1 request"
RESPONSE_LABEL = b"dynamis-seal/1 response"
MAX_SKEW = 600  # seconds a sealed request may be old or early


def _hmac(key: bytes, data: bytes) -> bytes:
    return hmac.new(key, data, hashlib.sha256).digest()


def _expand(prk: bytes, info: bytes, length: int) -> bytes:
    out, block, i = b"", b"", 1
    while len(out) < length:
        block = _hmac(prk, block + info + bytes([i]))
        out += block
        i += 1
    return out[:length]


def _labeled_extract(suite: bytes, salt: bytes, label: bytes, ikm: bytes) -> bytes:
    return _hmac(salt or b"\0" * 32, b"HPKE-v1" + suite + label + ikm)


def _labeled_expand(suite: bytes, prk: bytes, label: bytes, info: bytes, length: int) -> bytes:
    return _expand(prk, struct.pack(">H", length) + b"HPKE-v1" + suite + label + info, length)


class Context:
    """An HPKE context: seal/open with sequence numbers, export secrets."""

    def __init__(self, key: bytes, base_nonce: bytes, exporter_secret: bytes, suite: bytes):
        self.aead = AESGCM(key)
        self.base_nonce = base_nonce
        self.exporter_secret = exporter_secret
        self.suite = suite
        self.seq = 0

    def _nonce(self) -> bytes:
        n = int.from_bytes(self.base_nonce, "big") ^ self.seq
        self.seq += 1
        return n.to_bytes(12, "big")

    def seal(self, aad: bytes, pt: bytes) -> bytes:
        return self.aead.encrypt(self._nonce(), pt, aad)

    def open(self, aad: bytes, ct: bytes) -> bytes:
        return self.aead.decrypt(self._nonce(), ct, aad)

    def export(self, context: bytes, length: int) -> bytes:
        return _labeled_expand(self.suite, self.exporter_secret, b"sec", context, length)


def _key_schedule(shared_secret: bytes, info: bytes, aead_id: int) -> Context:
    suite = b"HPKE" + struct.pack(">HHH", KEM_ID, KDF_ID, aead_id)
    nk = {AEAD_AES128GCM: 16, AEAD_AES256GCM: 32}[aead_id]
    psk_id_hash = _labeled_extract(suite, b"", b"psk_id_hash", b"")
    info_hash = _labeled_extract(suite, b"", b"info_hash", info)
    ctx = b"\x00" + psk_id_hash + info_hash
    secret = _labeled_extract(suite, shared_secret, b"secret", b"")
    return Context(_labeled_expand(suite, secret, b"key", ctx, nk), _labeled_expand(suite, secret, b"base_nonce", ctx, 12),
                   _labeled_expand(suite, secret, b"exp", ctx, 32), suite)


def _kem_shared(dh: bytes, enc: bytes, pk_r: bytes) -> bytes:
    suite = b"KEM" + struct.pack(">H", KEM_ID)
    prk = _labeled_extract(suite, b"", b"eae_prk", dh)
    return _labeled_expand(suite, prk, b"shared_secret", enc + pk_r, 32)


def _raw(pub: X25519PublicKey) -> bytes:
    return pub.public_bytes_raw()


def setup_sender(pk_r: bytes, info: bytes, aead_id: int = AEAD_AES256GCM,
                 sk_e: X25519PrivateKey | None = None) -> tuple[bytes, Context]:
    sk_e = sk_e or X25519PrivateKey.generate()
    enc = _raw(sk_e.public_key())
    dh = sk_e.exchange(X25519PublicKey.from_public_bytes(pk_r))
    return enc, _key_schedule(_kem_shared(dh, enc, pk_r), info, aead_id)


def setup_receiver(enc: bytes, sk_r: X25519PrivateKey, info: bytes, aead_id: int = AEAD_AES256GCM) -> Context:
    dh = sk_r.exchange(X25519PublicKey.from_public_bytes(enc))
    return _key_schedule(_kem_shared(dh, enc, _raw(sk_r.public_key())), info, aead_id)


# ── the DYNAMIS envelope ─────────────────────────────────────────────────────

def b64e(b: bytes) -> str:
    return base64.b64encode(b).decode()


def b64d(s: Any, size: int | None = None) -> bytes:
    if not isinstance(s, str):
        raise ValueError("expected base64 text")
    out = base64.b64decode(s, validate=True)
    if size is not None and len(out) != size:
        raise ValueError("wrong length")
    return out


def canonical(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def key_id(public_key: bytes) -> str:
    return hashlib.sha256(public_key).hexdigest()[:16]


def seal_request(public_key: bytes, body: dict[str, Any], *, path: str, provider: str,
                 now: float | None = None) -> tuple[dict[str, Any], bytes]:
    """The envelope to send, and the response key the sender keeps to open the answer."""
    aad = {"path": path, "model": body.get("model"), "provider": provider, "ts": int(now or time.time()),
           "rid": os.urandom(12).hex()}
    enc, ctx = setup_sender(public_key, REQUEST_INFO)
    ct = ctx.seal(canonical(aad), canonical(body))
    env = {"v": VERSION, "suite": SUITE, "kid": key_id(public_key), "enc": b64e(enc), "aad": aad, "ct": b64e(ct)}
    return env, ctx.export(RESPONSE_LABEL, 32)


def open_request(private_key: X25519PrivateKey, env: dict[str, Any], *, provider: str,
                 now: float | None = None) -> tuple[dict[str, Any], dict[str, Any], bytes]:
    """(aad, body, response key). Refuses another provider's, stale or tampered envelopes."""
    if env.get("v") != VERSION or env.get("suite") != SUITE:
        raise ValueError("unsupported envelope")
    if env.get("kid") != key_id(_raw(private_key.public_key())):
        raise ValueError("sealed to another key")
    aad = env.get("aad")
    if not isinstance(aad, dict) or aad.get("provider") != provider:
        raise ValueError("sealed for another provider")
    ts = aad.get("ts")
    if type(ts) is not int or abs((now or time.time()) - ts) > MAX_SKEW:
        raise ValueError("sealed request is stale")
    ctx = setup_receiver(b64d(env.get("enc"), 32), private_key, REQUEST_INFO)
    body = json.loads(ctx.open(canonical(aad), b64d(env.get("ct"))))
    if not isinstance(body, dict) or body.get("model") != aad.get("model"):
        raise ValueError("the model in clear does not match the sealed body")
    return aad, body, ctx.export(RESPONSE_LABEL, 32)


def seal_response(response_key: bytes, aad: dict[str, Any], status: int, body: bytes) -> dict[str, Any]:
    nonce = os.urandom(12)
    ct = AESGCM(response_key).encrypt(nonce, body, canonical({"status": status, **aad}))
    return {"v": VERSION, "status": status, "nonce": b64e(nonce), "ct": b64e(ct)}


def open_response(response_key: bytes, aad: dict[str, Any], env: dict[str, Any]) -> tuple[int, bytes]:
    if env.get("v") != VERSION or type(env.get("status")) is not int:
        raise ValueError("unsupported sealed answer")
    status = env["status"]
    return status, AESGCM(response_key).decrypt(b64d(env.get("nonce"), 12), b64d(env.get("ct")),
                                                canonical({"status": status, **aad}))


def seal_key_proof_message(provider: str, kid: str, public_key_b64: str, tier: str) -> bytes:
    """What a provider signs with its tunnel key to bind a seal key to its identity."""
    return f"dynamis-seal-key/1|{provider}|{kid}|{public_key_b64}|{tier}".encode()


def seal_to(public_key: bytes, info: bytes, plaintext: bytes) -> dict[str, str]:
    """One-shot HPKE to a key (model keys released by the store to an attested enclave)."""
    enc, ctx = setup_sender(public_key, info)
    return {"enc": b64e(enc), "ct": b64e(ctx.seal(b"", plaintext))}


def open_from(private_key: X25519PrivateKey, info: bytes, sealed: dict[str, Any]) -> bytes:
    return setup_receiver(b64d(sealed.get("enc"), 32), private_key, info).open(b"", b64d(sealed.get("ct")))
