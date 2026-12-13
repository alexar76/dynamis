"""HPKE against the RFC 9180 test vector, and the DYNAMIS envelope's refusals."""
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from dynamis_server import seal

H = bytes.fromhex
# RFC 9180 A.1.1: DHKEM(X25519, HKDF-SHA256), HKDF-SHA256, AES-128-GCM, base mode.
INFO = H("4f6465206f6e2061204772656369616e2055726e")
SKE = H("52c4a758a802cd8b936eceea314432798d5baf2d7e9235dc084ab1b9cfa2f736")
SKR = H("4612c550263fc8ad58375df3f557aac531d26850903e55a9f23f21d8534e8ac8")
PKR = H("3948cfe0ad1ddb695d780e59077195da6c56506b027329794ab02bca80815c4d")
PT = H("4265617574792069732074727574682c20747275746820626561757479")


def test_hpke_matches_rfc_9180_a1():
    enc, ctx = seal.setup_sender(PKR, INFO, seal.AEAD_AES128GCM, X25519PrivateKey.from_private_bytes(SKE))
    assert enc == H("37fda3567bdbd628e88668c3c8d7e97d1d1253b6d4ea6d44c150f741f1bf4431")
    assert ctx.base_nonce == H("56d890e5accaaf011cff4b7d")
    assert ctx.exporter_secret == H("45ff1c2e220db587171952c0592d5f5ebe103f1561a2614e38f2ffd47e99e3f8")
    assert ctx.seal(H("436f756e742d30"), PT) == H("f938558b5d72f1a23810b4be2ab4f84331acc02fc97babc53a52ae8218a355a96d8770ac83d07bea87e13c512a")
    assert ctx.seal(H("436f756e742d31"), PT) == H("af2d7e9ac9ae7e270f46ba1f975be53c09f8d875bdc8535458c2494e8a6eab251c03d0c22a56b8ca42c2063b84")
    assert ctx.export(b"", 32) == H("3853fe2b4035195a573ffc53856e77058e15d9ea064de3e59f4961d0095250ee")
    assert ctx.export(H("54657374436f6e74657874"), 32) == H("e9e43065102c3836401bed8c3c3c75ae46be1639869391d62c61f1ec7af54931")
    rx = seal.setup_receiver(enc, X25519PrivateKey.from_private_bytes(SKR), INFO, seal.AEAD_AES128GCM)
    assert rx.open(H("436f756e742d30"), H("f938558b5d72f1a23810b4be2ab4f84331acc02fc97babc53a52ae8218a355a96d8770ac83d07bea87e13c512a")) == PT


def test_envelope_round_trip_and_refusals():
    sk = X25519PrivateKey.generate()
    pub = sk.public_key().public_bytes_raw()
    body = {"model": "m", "messages": [{"role": "user", "content": "secret"}]}
    env, rkey = seal.seal_request(pub, body, path="/v1/chat/completions", provider="p1")
    assert b"secret" not in seal.canonical(env)
    aad, opened, pkey = seal.open_request(sk, env, provider="p1")
    assert opened == body and pkey == rkey
    answer = seal.seal_response(pkey, aad, 200, b'{"ok":1}')
    assert seal.open_response(rkey, aad, answer) == (200, b'{"ok":1}')
    with pytest.raises(ValueError):
        seal.open_request(sk, env, provider="p2")  # routed to another provider
    for field, value in (("model", "other"), ("path", "/v1/embeddings")):
        bad = dict(env, aad=dict(env["aad"], **{field: value}))
        with pytest.raises(Exception):
            seal.open_request(sk, bad, provider="p1")  # the relay changed what it may read
    with pytest.raises(ValueError):
        seal.open_request(sk, env, provider="p1", now=env["aad"]["ts"] + 3600)
    with pytest.raises(ValueError):
        seal.open_request(X25519PrivateKey.generate(), env, provider="p1")
    with pytest.raises(Exception):
        seal.open_response(rkey, aad, dict(answer, status=500))  # status is authenticated


def test_the_client_copy_is_the_same_file():
    here = Path(seal.__file__)
    client = here.parents[2] / "clients" / "python" / "dynamis_seal.py"
    assert client.read_bytes() == here.read_bytes()
