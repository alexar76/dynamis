"""Attestation: decide what a provider can prove, and issue certificates for keys that live inside an enclave.

Two privacy tiers, and nothing in between is claimed:

- `provider-visible`: an ordinary GPU host (every consumer card, every Mac, any server without confidential computing).
  Whoever has root on it can read prompts and answers in memory, and the model weights on disk. Sealing a request to
  such a provider still hides it from the relay, never from the provider.
- `confidential`: the inference runs in a confidential VM (AMD SEV-SNP) with an NVIDIA GPU in confidential-computing
  mode (Hopper/Blackwell), and both prove it. The CPU report is signed by the chip's VCEK, which chains to AMD's root
  (pinned below); the GPU report is checked by NVIDIA's attestation service, whose token is signed by NVIDIA. Both carry
  our nonce bound to the enclave's own seal key and model list, the VM's launch measurement must be one we published,
  and debug must be off. Only then does the key broker (this relay) sign a certificate for that key. The provider's root
  account then cannot read prompts, answers or decrypted weights, within the limits of the hardware: physical attacks on
  memory and side channels are outside what SEV-SNP and NVIDIA CC defend against, and we trust AMD, NVIDIA and the
  measured image.

Intel TDX quotes are refused for now: verifying them needs Intel's TCB collateral, which is not implemented here.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import struct
import time
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Callable

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

from . import seal

PROVIDER_VISIBLE, CONFIDENTIAL = "provider-visible", "confidential"
ROOTS_DIR = Path(__file__).parent / "attest_roots"
# SHA-256 fingerprints of AMD's root keys (ARK), fetched from kdsintf.amd.com/vcek/v1/<product>/cert_chain on
# 2026-12-12. The bundled chains must match them; a chain that does not is never used.
AMD_ARK_SHA256 = {
    "Milan": "69d063b45344d26a2e94e1f4210de49ef555308287d4c174445c95639a540bcd",
    "Genoa": "4c6598d19c18719c5dfd4a7d335f674e5bfe1d8f800cea2cf270c10d103db2f1",
    "Turin": "1f084161a44bb6d93778a904877d4819cafa5d05ef4193b2ded9dd9c73dd3f6a",
}
NRAS_ISSUER = "https://nras.attestation.nvidia.com"
VCEK_GUID = uuid.UUID("63da758d-e664-4564-adc5-f4b93be8accd")
OID = "1.3.6.1.4.1.3704.1."
REPORT_SIZE, SIGNED_SIZE = 0x4A0, 0x2A0
POLICY_DEBUG = 1 << 19
MAX_GPUS = 64


class Refused(ValueError):
    pass


def binding(nonce: bytes, public_key: bytes, models: list[str]) -> bytes:
    """What the enclave puts in its CPU report_data (64 bytes): our nonce, its seal key and the models it holds."""
    return hashlib.sha512(b"dynamis-attest/1|" + nonce + public_key + seal.canonical(sorted(models))).digest()


def gpu_nonce(nonce: bytes, public_key: bytes, models: list[str]) -> str:
    """The 32-byte nonce for the GPU report, hex as NVIDIA's tools take it."""
    return hashlib.sha256(binding(nonce, public_key, models)).hexdigest()


# ── AMD SEV-SNP ──────────────────────────────────────────────────────────────

def amd_chain(product: str) -> tuple[x509.Certificate, x509.Certificate]:
    ask, ark = x509.load_pem_x509_certificates((ROOTS_DIR / f"amd-{product}.pem").read_bytes())
    if ark.fingerprint(hashes.SHA256()).hex() != AMD_ARK_SHA256[product]:
        raise Refused(f"bundled AMD root for {product} does not match the pinned fingerprint")
    return ask, ark


def _pss(parent: x509.Certificate, child: x509.Certificate) -> None:
    parent.public_key().verify(child.signature, child.tbs_certificate_bytes,
                               padding.PSS(padding.MGF1(hashes.SHA384()), 48), hashes.SHA384())


def _der_int(raw: bytes) -> int:
    if len(raw) < 3 or raw[0] != 0x02 or raw[1] != len(raw) - 2:
        raise Refused("malformed VCEK extension")
    return int.from_bytes(raw[2:], "big")


def parse_tcb(raw: int) -> dict[str, int]:
    b = raw.to_bytes(8, "little")
    return {"bootloader": b[0], "tee": b[1], "snp": b[6], "microcode": b[7]}


def parse_snp(report: bytes) -> dict[str, Any]:
    if len(report) != REPORT_SIZE:
        raise Refused("an SEV-SNP report is 1184 bytes")
    u32 = lambda o: struct.unpack_from("<I", report, o)[0]  # noqa: E731
    u64 = lambda o: struct.unpack_from("<Q", report, o)[0]  # noqa: E731
    return {"version": u32(0), "guestSvn": u32(4), "policy": u64(8), "vmpl": u32(0x30), "signatureAlgo": u32(0x34),
            "reportData": report[0x50:0x90], "measurement": report[0x90:0xC0].hex(), "hostData": report[0xC0:0xE0].hex(),
            "reportedTcb": u64(0x180), "chipId": report[0x1A0:0x1E0],
            "r": int.from_bytes(report[0x2A0:0x2A0 + 72], "little"), "s": int.from_bytes(report[0x2A0 + 72:0x2A0 + 144], "little")}


def vcek_from_auxblob(aux: bytes) -> bytes | None:
    """The VCEK from an extended report's certificate table (configfs-tsm auxblob), when the host supplies it."""
    for off in range(0, len(aux) - 24 + 1, 24):
        guid, start, length = aux[off:off + 16], *struct.unpack_from("<II", aux, off + 16)
        if guid == b"\0" * 16:
            break
        if guid in (VCEK_GUID.bytes_le, VCEK_GUID.bytes) and start + length <= len(aux):
            return aux[start:start + length]
    return None


def verify_snp(report: bytes, vcek_der: bytes, *, expected: bytes, policy: dict[str, Any],
               chains: Callable[[str], tuple[x509.Certificate, x509.Certificate]] = amd_chain) -> dict[str, Any]:
    r = parse_snp(report)
    if r["version"] < 2 or r["signatureAlgo"] != 1:
        raise Refused("unsupported SEV-SNP report version or signature algorithm")
    vcek = x509.load_der_x509_certificate(vcek_der)
    product = vcek.issuer.get_attributes_for_oid(x509.NameOID.COMMON_NAME)[0].value.removeprefix("SEV-")
    if product not in AMD_ARK_SHA256:
        raise Refused(f"unknown AMD product {product!r}")
    ask, ark = chains(product)
    try:
        _pss(ark, ark)
        _pss(ark, ask)
        _pss(ask, vcek)
        vcek.public_key().verify(encode_dss_signature(r["r"], r["s"]), report[:SIGNED_SIZE], ec.ECDSA(hashes.SHA384()))
    except InvalidSignature:
        raise Refused("the SEV-SNP report or its certificate chain does not verify against AMD's root") from None
    ext = {e.oid.dotted_string: e.value.value for e in vcek.extensions if isinstance(e.value, x509.UnrecognizedExtension)}
    tcb = parse_tcb(r["reportedTcb"])
    for name, oid in (("bootloader", "3.1"), ("tee", "3.2"), ("snp", "3.3"), ("microcode", "3.8")):
        if _der_int(ext.get(OID + oid, b"")) != tcb[name]:
            raise Refused("the VCEK was issued for another TCB than the report names")
    hwid = ext.get(OID + "4", b"")
    if hwid.startswith(b"\x04") and len(hwid) == 66:
        hwid = hwid[2:]
    if r["chipId"] == b"\0" * 64 or hwid != r["chipId"]:
        raise Refused("the VCEK belongs to another chip")
    if r["reportData"] != expected:
        raise Refused("the report is not bound to this nonce, key and model list")
    if r["policy"] & POLICY_DEBUG and not policy.get("allowDebug"):
        raise Refused("the guest policy allows debugging: the host could read its memory")
    if r["vmpl"] not in policy.get("vmpl", [0]):
        raise Refused(f"report from VMPL {r['vmpl']}, policy allows {policy.get('vmpl', [0])}")
    label = (policy.get("measurements") or {}).get(r["measurement"])
    if not label:
        raise Refused(f"launch measurement {r['measurement'][:16]}… is not a published DYNAMIS image")
    low = {k: v for k, v in (policy.get("minTcb") or {}).items() if tcb.get(k, 0) < v}
    if low:
        raise Refused(f"TCB below the minimum: {low}")
    return {"type": "sev-snp", "product": product, "measurement": r["measurement"], "image": label, "tcb": tcb,
            "chipId": r["chipId"].hex()[:16], "policy": hex(r["policy"]), "vmpl": r["vmpl"]}


def kds_vcek(report: bytes, products: tuple[str, ...] = ("Milan", "Genoa", "Turin")) -> bytes:
    """Fetch the chip's VCEK from AMD's key distribution service (DYNAMIS_AMD_KDS=1)."""
    r = parse_snp(report)
    t = parse_tcb(r["reportedTcb"])
    for product in products:
        hwid = r["chipId"].hex() if product != "Turin" else r["chipId"][:8].hex()
        url = (f"https://kdsintf.amd.com/vcek/v1/{product}/{hwid}?blSPL={t['bootloader']}&teeSPL={t['tee']}"
               f"&snpSPL={t['snp']}&ucodeSPL={t['microcode']}")
        try:
            with urllib.request.urlopen(url, timeout=20) as resp:
                return resp.read(1 << 16)
        except OSError:
            continue
    raise Refused("AMD's key service has no VCEK for this chip and TCB")


# ── NVIDIA GPU (NRAS tokens) ─────────────────────────────────────────────────

def _b64url(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def jwt_claims(token: str, jwks: dict[str, Any], now: float) -> dict[str, Any]:
    try:
        head_b64, body_b64, sig_b64 = token.split(".")
        head, claims = json.loads(_b64url(head_b64)), json.loads(_b64url(body_b64))  # nothing in them is trusted yet
        sig = _b64url(sig_b64)
        if not isinstance(head, dict) or not isinstance(claims, dict) or len(sig) != 96:
            raise ValueError
    except (ValueError, AttributeError, TypeError, RecursionError):
        raise Refused("malformed NVIDIA token") from None
    if head.get("alg") != "ES384":
        raise Refused("NVIDIA tokens are ES384")
    jwk = next((k for k in jwks.get("keys", []) if k.get("kid") == head.get("kid")), None)
    if not jwk or jwk.get("crv") != "P-384":
        raise Refused("the NVIDIA token is signed by an unknown key")
    pub = ec.EllipticCurvePublicNumbers(int.from_bytes(_b64url(jwk["x"]), "big"), int.from_bytes(_b64url(jwk["y"]), "big"),
                                        ec.SECP384R1()).public_key()
    try:
        pub.verify(encode_dss_signature(int.from_bytes(sig[:48], "big"), int.from_bytes(sig[48:], "big")),
                   f"{head_b64}.{body_b64}".encode(), ec.ECDSA(hashes.SHA384()))
    except (InvalidSignature, ValueError):
        raise Refused("the NVIDIA token signature does not verify") from None
    if claims.get("iss") != NRAS_ISSUER:
        raise Refused("the GPU token was not issued by NVIDIA's attestation service")
    if not (claims.get("nbf", 0) - 60 <= now <= claims.get("exp", 0) + 60):
        raise Refused("the NVIDIA token has expired")
    return claims


def gpu_arch(hwmodel: str) -> str:
    m = hwmodel.upper()
    return "BLACKWELL" if m.startswith(("GB", "B100", "B200")) else "HOPPER" if m.startswith("GH") else "UNKNOWN"


def verify_nvidia(tokens: Any, jwks: dict[str, Any], *, expected_nonce: str, policy: dict[str, Any],
                  now: float | None = None) -> dict[str, Any]:
    """NRAS answers [["JWT", overall], {"GPU-0": token, ...}].

    The overall token names every GPU it covers and the SHA-256 of that GPU's token (`submods`), and both kinds carry the
    nonce (`eat_nonce`). All three are checked. NVIDIA signs tokens for everybody, so without this a provider could put a
    good GPU token from any other attestation beside an overall token of its own."""
    now = now or time.time()
    try:
        overall_token, per_gpu = tokens[0][1], tokens[1]
        shaped = tokens[0][0] == "JWT" and isinstance(per_gpu, dict) and 0 < len(per_gpu) <= MAX_GPUS
    except (IndexError, KeyError, TypeError):
        shaped = False
    if not shaped:
        raise Refused("GPU evidence must be NRAS's token list")
    overall = jwt_claims(overall_token, jwks, now)
    if overall.get("x-nvidia-overall-att-result") is not True:
        raise Refused("NVIDIA's overall attestation result is not true")
    if overall.get("eat_nonce") != expected_nonce:
        raise Refused("the GPU attestation is not bound to this nonce, key and model list")
    listed = overall.get("submods")
    if not isinstance(listed, dict) or set(listed) != set(per_gpu):
        raise Refused("NVIDIA's overall result covers other GPUs than the evidence shows")
    gpus = []
    for name, token in sorted(per_gpu.items()):
        c = jwt_claims(token, jwks, now)
        if listed[name] != ["DIGEST", ["SHA-256", hashlib.sha256(token.encode()).hexdigest()]]:
            raise Refused(f"{name}: this token is not the one NVIDIA's overall result covers")
        if c.get("eat_nonce") != expected_nonce:
            raise Refused(f"{name}: the token is not bound to this nonce, key and model list")
        need = {"measres": "success", "x-nvidia-gpu-arch-check": True, "x-nvidia-gpu-attestation-report-nonce-match": True,
                "x-nvidia-gpu-attestation-report-signature-verified": True, "secboot": True, "dbgstat": "disabled"}
        bad = [k for k, v in need.items() if c.get(k) != v]
        if bad:
            raise Refused(f"{name}: NVIDIA reports {', '.join(bad)} not as required")
        arch = gpu_arch(str(c.get("hwmodel", "")))
        if arch not in policy.get("archs", ["HOPPER", "BLACKWELL"]):
            raise Refused(f"{name}: {arch} GPUs are not accepted for confidential inference")
        gpus.append({"name": name, "arch": arch, "hwmodel": c.get("hwmodel"), "driver": c.get("x-nvidia-gpu-driver-version"),
                     "vbios": c.get("x-nvidia-gpu-vbios-version")})
    return {"type": "nvidia-cc", "gpus": gpus}


def nras_attest(evidence: dict[str, Any], nonce_hex: str) -> Any:
    """Ask NVIDIA's attestation service to check raw GPU evidence (DYNAMIS_NRAS=1)."""
    url = os.environ.get("DYNAMIS_NRAS_URL", NRAS_ISSUER + "/v4/attest/gpu")
    body = json.dumps({"nonce": nonce_hex, "arch": evidence.get("arch", "HOPPER"),
                       "evidence_list": evidence.get("evidence_list", [])}).encode()
    req = urllib.request.Request(url, body, {"content-type": "application/json", "accept": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read(1 << 20))


_jwks_cache: dict[str, Any] = {}


def nras_jwks() -> dict[str, Any]:
    if not _jwks_cache or time.time() - _jwks_cache.get("_at", 0) > 3600:
        with urllib.request.urlopen(NRAS_ISSUER + "/.well-known/jwks.json", timeout=20) as r:
            _jwks_cache.clear()
            _jwks_cache.update(json.loads(r.read(1 << 20)), _at=time.time())
    return _jwks_cache


# ── the evidence bundle and the key broker's certificate ─────────────────────

def load_policy() -> dict[str, Any]:
    """Fail closed: with no policy file no measurement is published, so no provider is confidential."""
    path = os.environ.get("DYNAMIS_ATTEST_POLICY_FILE")
    try:
        return json.loads(Path(path).read_text()) if path else {}
    except (OSError, ValueError):
        return {}


def verify_evidence(evidence: dict[str, Any], *, nonce: bytes, policy: dict[str, Any],
                    vcek_fetch: Callable[[bytes], bytes] | None = None,
                    jwks: Callable[[], dict[str, Any]] | None = None,
                    nras: Callable[[dict[str, Any], str], Any] | None = None,
                    chains: Callable[[str], tuple[x509.Certificate, x509.Certificate]] = amd_chain) -> dict[str, Any]:
    pub = seal.b64d(evidence.get("publicKey"), 32)
    models = evidence.get("models") or []
    if not isinstance(models, list) or len(models) > 64 or not all(isinstance(m, str) and len(m) < 100 for m in models):
        raise Refused("models must be a short list of content digests")
    cpu, gpu = evidence.get("cpu") or {}, evidence.get("gpu")
    if not isinstance(cpu, dict) or not isinstance(gpu, (dict, type(None))):
        raise Refused("malformed evidence: cpu and gpu must be objects")
    if cpu.get("type") == "tdx":
        raise Refused("Intel TDX quotes are not verified by DYNAMIS yet")
    if cpu.get("type") != "sev-snp":
        raise Refused("no confidential-VM evidence: this host is provider-visible")
    report = seal.b64d(cpu.get("report"))
    vcek = seal.b64d(cpu["vcek"]) if cpu.get("vcek") else vcek_from_auxblob(seal.b64d(cpu.get("auxblob") or ""))
    if vcek is None:
        if vcek_fetch is None:
            raise Refused("the evidence carries no VCEK and AMD's key service is not enabled here")
        vcek = vcek_fetch(report)
    claims = {"cpu": verify_snp(report, vcek, expected=binding(nonce, pub, models),
                                  policy=policy.get("sev-snp", {}), chains=chains)}
    gpu_policy = policy.get("gpu", {})
    if gpu is None:
        if gpu_policy.get("required", True):
            raise Refused("no GPU attestation: prompts would leave the enclave for an unattested GPU")
        claims["gpu"] = None
    else:
        expected_nonce = gpu_nonce(nonce, pub, models)
        tokens = gpu.get("tokens")
        if gpu.get("type") == "nvidia-evidence":
            if nras is None:
                raise Refused("raw GPU evidence needs NVIDIA's attestation service, which is not enabled here")
            tokens = nras(gpu, expected_nonce)
        elif gpu.get("type") != "nvidia-nras-token":
            raise Refused("unsupported GPU evidence")
        if jwks is None:
            raise Refused("NVIDIA's token keys are not available here")
        claims["gpu"] = verify_nvidia(tokens, jwks(), expected_nonce=expected_nonce, policy=gpu_policy)
    return {"publicKey": seal.b64e(pub), "models": sorted(models), **claims}


def public_claims(claims: dict[str, Any]) -> dict[str, Any]:
    """The claims a certificate carries. A certificate is served to anyone (/p/<id>/, /v1/privacy), so it carries no
    hardware identity: the SEV-SNP chip ID names one physical CPU for good (for Turin its first 8 bytes are the whole
    ID AMD's key service uses), and would let anyone follow a provider's machine across keys and names. The relay
    checks it against the VCEK and keeps it in the operator's audit log only. Reported in the AAIF security WG on
    2026-12-14 as a class (GHSA-fg4x-3qwj-v2w5: hardware identity sent to unauthenticated clients)."""
    out = dict(claims)
    if isinstance(out.get("cpu"), dict):
        out["cpu"] = {k: v for k, v in out["cpu"].items() if k != "chipId"}
    return out


class KeyBroker:
    """Signs certificates for enclave keys that passed verify_evidence. Its public key is pinned by clients and the store."""

    def __init__(self, key_path: Path | None):
        if key_path is None:
            self.key = Ed25519PrivateKey.generate()
        else:
            if not key_path.exists():
                key_path.parent.mkdir(parents=True, exist_ok=True)
                key_path.write_bytes(base64.b64encode(Ed25519PrivateKey.generate().private_bytes_raw()))
                os.chmod(key_path, 0o600)
            self.key = Ed25519PrivateKey.from_private_bytes(base64.b64decode(key_path.read_bytes()))
        self.public_key = self.key.public_key().public_bytes_raw()
        self.key_id = "kbs-" + hashlib.sha256(self.public_key).hexdigest()[:16]

    def issue(self, provider: str, claims: dict[str, Any], ttl: int) -> dict[str, Any]:
        now = int(time.time())
        cert = {"v": "dynamis-attestation-cert/1", "tier": CONFIDENTIAL, "provider": provider,
                "kid": seal.key_id(seal.b64d(claims["publicKey"])), **public_claims(claims), "issuedAt": now,
                "expiresAt": now + ttl, "kbs": self.key_id}
        signed = seal.canonical(cert)
        return {"certificate": cert, "signed": seal.b64e(signed), "signature": seal.b64e(self.key.sign(signed))}


def verify_certificate(doc: dict[str, Any], kbs_public_key: bytes, now: float | None = None) -> dict[str, Any]:
    try:
        signed = seal.b64d(doc.get("signed"))
        Ed25519PublicKey.from_public_bytes(kbs_public_key).verify(seal.b64d(doc.get("signature")), signed)
    except (InvalidSignature, ValueError, TypeError):
        raise Refused("the certificate is not signed by this key broker") from None
    cert = json.loads(signed)
    if cert.get("v") != "dynamis-attestation-cert/1" or cert.get("tier") != CONFIDENTIAL:
        raise Refused("not a DYNAMIS attestation certificate")
    if not cert.get("issuedAt", 0) - 60 <= (now or time.time()) <= cert.get("expiresAt", 0):
        raise Refused("the certificate has expired")
    return cert
