"""Attestation: a real SEV-SNP report against AMD's root, synthetic enclaves end to end, NVIDIA tokens, certificates.

tests/data/snp-report-go-sev-guest.bin and snp-vcek-go-sev-guest.der are the real Milan report and VCEK from
google/go-sev-guest (verify/testdata, Apache-2.0). Its guest policy allows debugging, which our default policy refuses.
"""
import base64
import datetime
import hashlib
import json
import struct
import time
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from cryptography.x509.oid import NameOID

from dynamis_server import attest, seal

DATA = Path(__file__).parent / "data"
REPORT = (DATA / "snp-report-go-sev-guest.bin").read_bytes()
VCEK = (DATA / "snp-vcek-go-sev-guest.der").read_bytes()
MEASUREMENT = "b07af9620f3b839b47996422ddec6058338951d984e312115131ea82705eaf5b6bdf8a9ece31a5a608eb0cf2e4872b01"


@pytest.mark.filterwarnings("ignore::cryptography.utils.CryptographyDeprecationWarning")
def test_a_real_milan_report_verifies_to_amds_pinned_root_and_debug_is_refused():
    for product in attest.AMD_ARK_SHA256:
        attest.amd_chain(product)  # every bundled chain matches its pinned root
    expected = REPORT[0x50:0x90]
    ok = attest.verify_snp(REPORT, VCEK, expected=expected,
                           policy={"allowDebug": True, "measurements": {MEASUREMENT: "go-sev-guest vector"}})
    assert ok["product"] == "Milan" and ok["tcb"] == {"bootloader": 2, "tee": 0, "snp": 5, "microcode": 0x44}
    with pytest.raises(attest.Refused, match="debugging"):
        attest.verify_snp(REPORT, VCEK, expected=expected, policy={"measurements": {MEASUREMENT: "x"}})
    with pytest.raises(attest.Refused, match="published"):
        attest.verify_snp(REPORT, VCEK, expected=expected, policy={"allowDebug": True})
    with pytest.raises(attest.Refused, match="bound"):
        attest.verify_snp(REPORT, VCEK, expected=b"\1" * 64, policy={"allowDebug": True, "measurements": {MEASUREMENT: "x"}})
    tampered = bytearray(REPORT)
    tampered[0x90] ^= 1  # another measurement, same signature
    with pytest.raises(attest.Refused, match="does not verify"):
        attest.verify_snp(bytes(tampered), VCEK, expected=expected, policy={"allowDebug": True})
    with pytest.raises(attest.Refused, match="minimum"):
        attest.verify_snp(REPORT, VCEK, expected=expected, policy={"allowDebug": True, "measurements": {MEASUREMENT: "x"},
                                                                    "minTcb": {"snp": 8}})


# ── a synthetic AMD-like chain, so a whole enclave flow can run without the hardware ──

def _name(cn):
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])


def _cert(subject, issuer, pub, key, extensions=()):
    b = (x509.CertificateBuilder().subject_name(_name(subject)).issuer_name(_name(issuer)).public_key(pub)
         .serial_number(x509.random_serial_number()).not_valid_before(datetime.datetime(2026, 1, 1))
         .not_valid_after(datetime.datetime(2036, 1, 1)))
    for e in extensions:
        b = b.add_extension(e, critical=False)
    return b.sign(key, hashes.SHA384(), rsa_padding=padding.PSS(padding.MGF1(hashes.SHA384()), 48))


def make_fake_amd():
    ark_key = rsa.generate_private_key(65537, 2048)
    ask_key = rsa.generate_private_key(65537, 2048)
    vcek_key = ec.generate_private_key(ec.SECP384R1())
    ark = _cert("ARK-Milan", "ARK-Milan", ark_key.public_key(), ark_key)
    ask = _cert("SEV-Milan", "ARK-Milan", ask_key.public_key(), ark_key)
    chip = bytes(range(64))
    tcb = {"3.1": 3, "3.2": 0, "3.3": 22, "3.8": 0xD5}
    ext = [x509.UnrecognizedExtension(x509.ObjectIdentifier(attest.OID + k), bytes([2, 1, v])) for k, v in tcb.items()]
    ext.append(x509.UnrecognizedExtension(x509.ObjectIdentifier(attest.OID + "4"), chip))
    vcek = _cert("SEV-VCEK", "SEV-Milan", vcek_key.public_key(), ask_key, ext)
    return {"chains": lambda product: (ask, ark), "vcek": vcek, "key": vcek_key, "chip": chip,
            "tcb": bytes([3, 0, 0, 0, 0, 0, 22, 0xD5])}


@pytest.fixture(scope="module")
def fake_amd():
    return make_fake_amd()


def make_report(amd, report_data, measurement=b"\x11" * 48, policy=0x30000):
    r = bytearray(attest.REPORT_SIZE)
    struct.pack_into("<IIQ", r, 0, 3, 1, policy)
    struct.pack_into("<II", r, 0x30, 0, 1)
    r[0x50:0x90] = report_data
    r[0x90:0xC0] = measurement
    r[0x180:0x188] = amd["tcb"]
    r[0x1A0:0x1E0] = amd["chip"]
    der = amd["key"].sign(bytes(r[:attest.SIGNED_SIZE]), ec.ECDSA(hashes.SHA384()))
    rr, ss = decode_dss_signature(der)
    r[0x2A0:0x2A0 + 72] = rr.to_bytes(72, "little")
    r[0x2A0 + 72:0x2A0 + 144] = ss.to_bytes(72, "little")
    return bytes(r)


def b64u(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def make_nvidia():
    key = ec.generate_private_key(ec.SECP384R1())
    nums = key.public_key().public_numbers()
    jwks = {"keys": [{"kty": "EC", "crv": "P-384", "kid": "nv1", "x": b64u(nums.x.to_bytes(48, "big")),
                      "y": b64u(nums.y.to_bytes(48, "big"))}]}

    def token(claims):
        head = b64u(json.dumps({"alg": "ES384", "kid": "nv1"}).encode())
        body = b64u(json.dumps({"iss": attest.NRAS_ISSUER, "nbf": time.time() - 5, "exp": time.time() + 600, **claims}).encode())
        r, s = decode_dss_signature(key.sign(f"{head}.{body}".encode(), ec.ECDSA(hashes.SHA384())))
        return f"{head}.{body}.{b64u(r.to_bytes(48, 'big') + s.to_bytes(48, 'big'))}"

    good_gpu = {"measres": "success", "x-nvidia-gpu-arch-check": True, "x-nvidia-gpu-attestation-report-nonce-match": True,
                "x-nvidia-gpu-attestation-report-signature-verified": True, "secboot": True, "dbgstat": "disabled",
                "hwmodel": "GH100 A01 GSP BROM", "x-nvidia-gpu-driver-version": "570.86.15"}

    def tokens(nonce, **gpu):  # the shape of NVIDIA's published example: see test_nvidias_own_example_binds_...
        one = token({"eat_nonce": nonce, **good_gpu, **gpu})
        listed = {"GPU-0": ["DIGEST", ["SHA-256", hashlib.sha256(one.encode()).hexdigest()]]}
        return [["JWT", token({"x-nvidia-overall-att-result": True, "eat_nonce": nonce, "submods": listed})], {"GPU-0": one}]

    return {"jwks": jwks, "tokens": tokens, "token": token}


@pytest.fixture(scope="module")
def nvidia():
    return make_nvidia()


POLICY = {"sev-snp": {"measurements": {"11" * 48: "dynamis-cvm test image"}}, "gpu": {"required": True}}


def evidence(amd, nv, nonce, pub, models, **gpu):
    rd = attest.binding(nonce, pub, models)
    return {"publicKey": seal.b64e(pub), "models": models,
            "cpu": {"type": "sev-snp", "report": seal.b64e(make_report(amd, rd)),
                    "vcek": seal.b64e(amd["vcek"].public_bytes(serialization_der()))},
            "gpu": {"type": "nvidia-nras-token", "tokens": nv["tokens"](attest.gpu_nonce(nonce, pub, models), **gpu)}}


def serialization_der():
    from cryptography.hazmat.primitives.serialization import Encoding
    return Encoding.DER


def test_an_attested_enclave_gets_a_certificate_and_its_key_opens_sealed_requests(fake_amd, nvidia):
    sk = X25519PrivateKey.generate()
    pub = sk.public_key().public_bytes_raw()
    nonce = b"n" * 32
    models = ["sha256:" + "ab" * 32]
    ev = evidence(fake_amd, nvidia, nonce, pub, models)
    claims = attest.verify_evidence(ev, nonce=nonce, policy=POLICY, jwks=lambda: nvidia["jwks"], chains=fake_amd["chains"])
    assert claims["cpu"]["image"] == "dynamis-cvm test image" and claims["gpu"]["gpus"][0]["arch"] == "HOPPER"
    kbs = attest.KeyBroker(None)
    doc = kbs.issue("p" + "1" * 20, claims, 3600)
    cert = attest.verify_certificate(doc, kbs.public_key)
    assert cert["tier"] == "confidential" and cert["kid"] == seal.key_id(pub)
    # The chip ID is checked, but the certificate (served to anyone) does not carry it.
    assert claims["cpu"]["chipId"] and "chipId" not in cert["cpu"] and "chipId" not in json.dumps(doc)
    assert cert["cpu"]["measurement"] == claims["cpu"]["measurement"]
    env, rkey = seal.seal_request(seal.b64d(cert["publicKey"]), {"model": "m", "messages": []}, path="/v1/chat/completions",
                                  provider=cert["provider"])
    assert seal.open_request(sk, env, provider=cert["provider"])[2] == rkey
    with pytest.raises(attest.Refused, match="expired"):
        attest.verify_certificate(doc, kbs.public_key, now=time.time() + 7200)
    with pytest.raises(attest.Refused, match="signed"):
        attest.verify_certificate(doc, attest.KeyBroker(None).public_key)


def test_every_missing_or_wrong_proof_is_refused(fake_amd, nvidia):
    sk = X25519PrivateKey.generate()
    pub = sk.public_key().public_bytes_raw()
    nonce, models = b"n" * 32, []
    kw = {"nonce": nonce, "policy": POLICY, "jwks": lambda: nvidia["jwks"], "chains": fake_amd["chains"]}
    ev = evidence(fake_amd, nvidia, nonce, pub, models)
    with pytest.raises(attest.Refused, match="bound"):
        attest.verify_evidence(ev, **{**kw, "nonce": b"m" * 32})  # replay with another nonce
    with pytest.raises(attest.Refused, match="bound"):
        attest.verify_evidence(dict(ev, publicKey=seal.b64e(b"\2" * 32)), **kw)  # swap in the host's own key
    with pytest.raises(attest.Refused, match="GPU attestation"):
        attest.verify_evidence(dict(ev, gpu=None), **kw)
    with pytest.raises(attest.Refused, match="dbgstat"):
        attest.verify_evidence(evidence(fake_amd, nvidia, nonce, pub, models, dbgstat="enabled"), **kw)
    with pytest.raises(attest.Refused, match="not accepted"):
        attest.verify_evidence(evidence(fake_amd, nvidia, nonce, pub, models, hwmodel="AD102"), **kw)
    with pytest.raises(attest.Refused, match="TDX"):
        attest.verify_evidence(dict(ev, cpu={"type": "tdx", "quote": ""}), **kw)
    with pytest.raises(attest.Refused, match="provider-visible"):
        attest.verify_evidence(dict(ev, cpu={}), **kw)
    with pytest.raises(attest.Refused, match="published"):
        attest.verify_evidence(ev, **{**kw, "policy": {}})  # no policy file: nobody is confidential
    gpu_bad = dict(ev, gpu=dict(ev["gpu"], tokens=nvidia["tokens"]("00" * 32)))
    with pytest.raises(attest.Refused, match="nonce"):
        attest.verify_evidence(gpu_bad, **kw)


def test_every_gpu_token_is_the_one_the_overall_result_covers(fake_amd, nvidia):
    """NVIDIA signs a token for whoever asks. A good GPU token from another attestation (its own nonce, its own overall
    result) used to pass beside our overall token: only its flags were read. Same class as Veraison GHSA-86rg-3pxr-6h8c."""
    pub = X25519PrivateKey.generate().public_key().public_bytes_raw()
    nonce, models = b"n" * 32, []
    kw = {"nonce": nonce, "policy": POLICY, "jwks": lambda: nvidia["jwks"], "chains": fake_amd["chains"]}
    ev = evidence(fake_amd, nvidia, nonce, pub, models)
    mine, other = ev["gpu"]["tokens"], nvidia["tokens"]("ab" * 32)
    assert attest.verify_evidence(ev, **kw)["gpu"]["gpus"]

    def with_tokens(tokens):
        return dict(ev, gpu=dict(ev["gpu"], tokens=tokens))

    with pytest.raises(attest.Refused, match="not the one"):
        attest.verify_evidence(with_tokens([mine[0], other[1]]), **kw)
    with pytest.raises(attest.Refused, match="other GPUs"):  # a second GPU nobody vouched for
        attest.verify_evidence(with_tokens([mine[0], {**mine[1], "GPU-1": other[1]["GPU-0"]}]), **kw)
    with pytest.raises(attest.Refused, match="other GPUs"):  # a GPU left out of what is shown
        attest.verify_evidence(with_tokens([mine[0], {"GPU-7": mine[1]["GPU-0"]}]), **kw)
    want = attest.gpu_nonce(nonce, pub, models)
    bare = nvidia["token"]({"x-nvidia-overall-att-result": True, "eat_nonce": want})
    with pytest.raises(attest.Refused, match="other GPUs"):  # an overall token that lists nothing
        attest.verify_evidence(with_tokens([["JWT", bare], mine[1]]), **kw)
    # listed and digested, but made for another nonce
    listed = {"GPU-0": ["DIGEST", ["SHA-256", hashlib.sha256(other[1]["GPU-0"].encode()).hexdigest()]]}
    lies = nvidia["token"]({"x-nvidia-overall-att-result": True, "eat_nonce": want, "submods": listed})
    with pytest.raises(attest.Refused, match="GPU-0: the token is not bound"):
        attest.verify_evidence(with_tokens([["JWT", lies], other[1]]), **kw)


def test_nvidias_own_example_binds_the_gpu_token_by_digest_and_nonce():
    """data/nvidia-nras-example.json: the token list printed in NVIDIA's attestation guide (Hopper, one GPU; issued by
    their staging service in October 2025). It fixes what `submods` holds: the SHA-256 of the GPU token's text."""
    overall, per_gpu = json.loads((DATA / "nvidia-nras-example.json").read_text())["tokens"]
    claims = [json.loads(attest._b64url(t.split(".")[1])) for t in (overall[1], per_gpu["GPU-0"])]
    assert claims[0]["submods"] == {"GPU-0": ["DIGEST", ["SHA-256", hashlib.sha256(per_gpu["GPU-0"].encode()).hexdigest()]]}
    assert claims[0]["eat_nonce"] == claims[1]["eat_nonce"] and len(claims[0]["eat_nonce"]) == 64


def _places(value, path=()):
    yield path
    items = value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, list) else ()
    for key, inner in items:
        yield from _places(inner, path + (key,))


def _put(value, path, new):
    if not path:
        return new
    out = value.copy()
    out[path[0]] = _put(out[path[0]], path[1:], new)
    return out


def test_malformed_evidence_is_refused_and_never_raises_anything_else(fake_amd, nvidia):
    pub = X25519PrivateKey.generate().public_key().public_bytes_raw()
    nonce = b"n" * 32
    ev = evidence(fake_amd, nvidia, nonce, pub, ["sha256:aa"])
    kw = {"nonce": nonce, "policy": POLICY, "jwks": lambda: nvidia["jwks"], "chains": fake_amd["chains"]}
    for path in _places(ev):
        if not path:
            continue
        for new in (None, 1, -1, 1.5, True, "", "x", "AAAA", "a.b.c", "e30.e30.AAAA", "W10.W10.AAAA", [], [1], {}, {"a": 1}, "A" * 5000):
            with pytest.raises(ValueError):  # Refused is one
                attest.verify_evidence(_put(ev, path, new), **kw)


def test_the_vcek_can_come_from_the_extended_report_table(fake_amd):
    der = fake_amd["vcek"].public_bytes(serialization_der())
    table = attest.VCEK_GUID.bytes_le + struct.pack("<II", 48, len(der)) + b"\0" * 24 + der
    assert attest.vcek_from_auxblob(table) == der
    assert attest.vcek_from_auxblob(b"\0" * 24) is None
