"""Hybrid (Ed25519 + ML-DSA-65) signatures on the hub <-> relay billing path."""
import base64
import json
import os
import secrets
import stat
import time

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from dilithium_py.ml_dsa import ML_DSA_65
from fastapi import HTTPException

from dynamis_server import billing, hybrid


def hub_keys():
    ed = Ed25519PrivateKey.generate()
    pk, sk = ML_DSA_65.keygen()
    return ed, pk, sk


def envelope(ed, pk, sk, *, pq=True):
    env = {"purpose": "dynamis-billing/v1", "audience": billing.AUDIENCE, "action": "quote",
           "issued_at": int(time.time()), "nonce": secrets.token_hex(16), "body": {"request": {}}}
    data = hybrid.canonical(env)
    sig = {"algorithm": "ed25519", "value": base64.b64encode(ed.sign(data)).decode()}
    if pq:
        sig |= {"pq_algorithm": "ml-dsa-65", "pq_public_key": base64.b64encode(pk).decode(),
                "pq_value": base64.b64encode(ML_DSA_65.sign(sk, data)).decode()}
    return {**env, "signature": sig}


def test_a_pinned_pq_key_requires_both_halves_of_the_hub_signature(monkeypatch):
    ed, pk, sk = hub_keys()
    monkeypatch.setenv("DYNAMIS_MODELMARKET_SIGNER_PUBKEY", base64.b64encode(ed.public_key().public_bytes_raw()).decode())
    assert billing.verified_body(envelope(ed, pk, sk, pq=False), "quote") == {"request": {}}  # PQ not pinned yet
    monkeypatch.setenv("DYNAMIS_MODELMARKET_SIGNER_PQ_PUBKEY", base64.b64encode(pk).decode())
    assert billing.verified_body(envelope(ed, pk, sk), "quote") == {"request": {}}
    with pytest.raises(HTTPException):
        billing.verified_body(envelope(ed, pk, sk, pq=False), "quote")
    other_pk, other_sk = ML_DSA_65.keygen()
    with pytest.raises(HTTPException):
        billing.verified_body(envelope(ed, other_pk, other_sk), "quote")
    forged = envelope(ed, pk, sk)
    forged["body"] = {"request": {"model": "x"}}
    with pytest.raises(HTTPException):
        billing.verified_body(forged, "quote")


def test_relay_signs_answers_with_a_kept_owner_only_hybrid_key(tmp_path):
    signed = hybrid.sign({"provider": "p1", "wallet": "0xabc"})
    sig = signed["relay_signature"]
    assert hybrid.verify(sig, hybrid.canonical(signed), sig["public_key"], sig["pq_public_key"])
    assert not hybrid.verify(sig, hybrid.canonical({**signed, "wallet": "0xdef"}), sig["public_key"], sig["pq_public_key"])
    path = tmp_path / "relay-key.json"
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    hybrid._keys = None
    assert hybrid.public()["public_key"] == sig["public_key"]  # the same key after a restart
    assert set(json.loads(path.read_text())) == {"ed25519", "mldsa_pk", "mldsa_sk"}
