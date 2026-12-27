"""DYNAMIS model store: models we keep ourselves, pulled from Hugging Face and pinned by content hash.

Run beside the relay: `uvicorn dynamis_server.store:app --port 8742` (compose service `store`).

- An operator pulls a model by repository id, revision and file names. The store resolves the revision to its commit,
  downloads each file over HTTPS from huggingface.co only, and checks it against Hugging Face's own record: the LFS
  SHA-256 for large files, the git blob SHA-1 for small ones. Pickle formats (.bin, .pt, .pth, .ckpt, .pkl) are refused:
  they run code when loaded.
- The licence and gating are read from the model card. A pull names the licence it accepts (`accept_license`); when it
  differs from the card's, nothing is downloaded. Gated models need a Hugging Face token whose account accepted the terms.
- Every model gets a manifest: files with size and SHA-256, the content digest over them, source commit, licence,
  gating. The store signs it with its Ed25519 key (`GET /store/v1/key`); providers check the signature and every file's
  hash before an engine sees the weights.
- Nothing enters the store without an operator's approval. The operator first inspects a repository
  (`POST /store/v1/candidates`): the store reads its card and file list from Hugging Face and downloads nothing. The
  operator then approves named files of that inspection (`POST /store/v1/candidates/{id}/approve`), and only then does
  the store download exactly those files at the inspected commit. Nobody else can start a download: not a provider,
  not a buyer, not the relay on its own.
- The store serves its own relay only. Listing models and reading manifests need the store's administration token,
  which only the relay and the operator hold. Files are served only with a placement token the relay obtains for one
  model and one provider. Encrypted models (`encrypt: true`) are kept as ciphertext only; their key goes, sealed, to an
  enclave that presents a valid DYNAMIS attestation certificate (attest.py) and nobody else.
"""
from __future__ import annotations

import asyncio
import base64
import fnmatch
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import struct
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from . import ownerkey, seal

VERSION = "0.1.0"
DATA = Path(os.environ.get("DYNAMIS_STORE_DIR", "/data"))
HF = os.environ.get("DYNAMIS_HF_ENDPOINT", "https://huggingface.co").rstrip("/")
QUOTA = float(os.environ.get("DYNAMIS_STORE_QUOTA_GB", "20")) * 1e9
MIN_FREE = float(os.environ.get("DYNAMIS_STORE_MIN_FREE_GB", "8")) * 1e9
PUBLIC_BASE = os.environ.get("DYNAMIS_STORE_PUBLIC_BASE", "https://dynamis.modelmarket.dev/store").rstrip("/")
MAX_TOKEN_TTL = 86400
CHUNK = 1 << 20
REFUSED = (".bin", ".pt", ".pth", ".ckpt", ".pkl", ".pickle", ".joblib", ".npy", ".npz", ".h5", ".keras", ".onnx_data")
ALLOWED = (".gguf", ".safetensors", ".json", ".txt", ".model", ".tiktoken", ".md", ".jinja")
WEIGHTS = (".gguf", ".safetensors")
REPO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,95}/[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$")
REVISION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
MODEL_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
FILE = re.compile(r"^[A-Za-z0-9_.-][A-Za-z0-9_./-]{0,254}$")
REDIRECT_HOSTS = ("huggingface.co", ".huggingface.co", ".hf.co")
ENC_ALG = "aes-256-gcm-chunked/1"
KEY_INFO = b"dynamis-model-key/1 "


def _secret(name: str) -> str:
    value = os.environ.get(name, "")
    path = os.environ.get(name + "_FILE")
    if path:
        try:
            value = Path(path).read_text().strip()
        except OSError:
            pass
    return value


def _atomic_write(path: Path, data: bytes, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}")
    tmp.write_bytes(data)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


class Store:
    def __init__(self, root: Path):
        self.root = root
        self.lock = threading.Lock()
        self.pull_lock = threading.Lock()
        (root / "blobs").mkdir(parents=True, exist_ok=True)
        (root / "models").mkdir(exist_ok=True)
        (root / "pulls").mkdir(exist_ok=True)
        (root / "candidates").mkdir(exist_ok=True)
        (root / "keys" / "models").mkdir(parents=True, exist_ok=True)
        os.chmod(root / "keys", 0o700)  # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions -- owner-only
        self.key = self._signing_key()
        self.public_key = self.key.public_key().public_bytes_raw()
        self.key_id = "store-" + hashlib.sha256(self.public_key).hexdigest()[:16]
        token = root / "keys" / "token-secret"
        if not token.exists():
            _atomic_write(token, secrets.token_bytes(32), 0o600)
        self.token_secret = token.read_bytes()

    def _signing_key(self) -> Ed25519PrivateKey:
        p = self.root / "keys" / "store-signing.key"
        if not p.exists():
            _atomic_write(p, base64.b64encode(Ed25519PrivateKey.generate().private_bytes_raw()), 0o600)
        return Ed25519PrivateKey.from_private_bytes(base64.b64decode(p.read_bytes()))

    # ── blobs and manifests ──
    def blob(self, sha256: str) -> Path:
        return self.root / "blobs" / sha256

    def usage(self) -> int:
        return sum(p.stat().st_size for p in (self.root / "blobs").iterdir() if p.is_file() and not p.name.startswith("."))

    def manifest(self, model_id: str) -> dict[str, Any] | None:
        p = self.root / "models" / f"{model_id}.json"
        return json.loads(p.read_text()) if p.exists() else None

    def models(self) -> list[dict[str, Any]]:
        out = []
        for p in sorted((self.root / "models").glob("*.json")):
            out.append(json.loads(p.read_text()))
        return out

    def sign(self, manifest: dict[str, Any]) -> dict[str, Any]:
        signed = seal.canonical(manifest)
        return {"manifest": manifest, "signed": seal.b64e(signed), "keyId": self.key_id,
                "signature": seal.b64e(self.key.sign(signed))}

    def save(self, doc: dict[str, Any]) -> None:
        _atomic_write(self.root / "models" / f"{doc['manifest']['id']}.json", json.dumps(doc, indent=1).encode())

    def delete(self, model_id: str) -> None:
        with self.lock:
            (self.root / "models" / f"{model_id}.json").unlink(missing_ok=True)
            (self.root / "keys" / "models" / f"{model_id}.key").unlink(missing_ok=True)
            # A pull saves its manifest only at the end, so while one runs its finished blobs and the file being
            # written belong to no saved model: collecting "unused" blobs then removed them, and the download
            # failed after the whole transfer. The collection waits for the next delete after the pull.
            if not self.pull_lock.acquire(blocking=False):
                return
            try:
                used = {f.get("cipherSha256") or f["sha256"] for d in self.models() for f in d["manifest"]["files"]}
                for b in (self.root / "blobs").iterdir():
                    if b.is_file() and not b.name.startswith(".") and b.name not in used:
                        b.unlink()
            finally:
                self.pull_lock.release()

    # ── tokens ──
    def token(self, model_id: str, provider: str, ttl: int) -> str:
        payload = base64.urlsafe_b64encode(seal.canonical({"m": model_id, "p": provider, "exp": int(time.time()) + ttl})).rstrip(b"=")
        mac = base64.urlsafe_b64encode(hmac.new(self.token_secret, payload, hashlib.sha256).digest()).rstrip(b"=")
        return f"dst1.{payload.decode()}.{mac.decode()}"

    def check_token(self, token: str, model_id: str) -> dict[str, Any] | None:
        try:
            tag, payload, mac = token.split(".")
            good = base64.urlsafe_b64encode(hmac.new(self.token_secret, payload.encode(), hashlib.sha256).digest()).rstrip(b"=")
            if tag != "dst1" or not hmac.compare_digest(good, mac.encode()):
                return None
            claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        except (ValueError, TypeError):
            return None
        if claims.get("m") != model_id or claims.get("exp", 0) < time.time():
            return None
        return claims


# ── Hugging Face ──

class _Redirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        host = urllib.parse.urlsplit(newurl).hostname or ""
        if not newurl.startswith("https://") or not (host == "huggingface.co" or host.endswith(REDIRECT_HOSTS[1:])):
            raise urllib.error.HTTPError(newurl, code, f"redirect to {host} refused", headers, fp)
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and host not in ("huggingface.co",) and not host.endswith(".huggingface.co"):
            new.remove_header("Authorization")  # the CDN gets a signed URL, never our token
        return new


_opener = urllib.request.build_opener(_Redirects)


def _hf_request(url: str) -> urllib.request.Request:
    req = urllib.request.Request(url, headers={"User-Agent": f"dynamis-store/{VERSION}"})
    token = _secret("DYNAMIS_HF_TOKEN")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    return req


def hf_info(repo: str, revision: str) -> dict[str, Any]:
    url = f"{HF}/api/models/{repo}/revision/{urllib.parse.quote(revision, safe='')}?blobs=true"
    try:
        with _opener.open(_hf_request(url), timeout=30) as r:
            return json.loads(r.read(16 << 20))
    except urllib.error.HTTPError as e:
        raise PullError(f"Hugging Face answered {e.code} for {repo}@{revision}") from None


def licence_of(info: dict[str, Any]) -> dict[str, Any]:
    card = info.get("cardData") or {}
    lic = card.get("license")
    if not lic:
        lic = next((t.split(":", 1)[1] for t in info.get("tags", []) if t.startswith("license:")), None)
    if isinstance(lic, list):
        lic = lic[0] if lic else None
    out = {"id": lic or "unknown"}
    for k in ("license_name", "license_link"):
        if card.get(k):
            out[k.split("_")[1]] = str(card[k])[:256]
    return out


class PullError(Exception):
    pass


def _git_blob_sha1(path: Path) -> str:
    # Git's own blob id is SHA-1: comparing with Hugging Face's record needs it. Every file also gets a SHA-256 (the pin).
    h = hashlib.sha1(f"blob {path.stat().st_size}\0".encode())  # nosemgrep: python.lang.security.insecure-hash-algorithms.insecure-hash-algorithm-sha1
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


def _encrypt_file(src: Path, dst: Path, key: bytes, path_label: str) -> None:
    """DYNAMIS chunked AES-256-GCM: 'DSEAL1\\0\\0' | chunk size | 8-byte nonce prefix | chunks. Each chunk's nonce is
    prefix || counter; its AAD names the file and says whether it is the last chunk, so truncation is detected."""
    prefix = os.urandom(8)
    aead = AESGCM(key)
    size = src.stat().st_size
    with src.open("rb") as fi, dst.open("wb") as fo:
        fo.write(b"DSEAL1\0\0" + struct.pack(">I", CHUNK) + prefix)
        n = 0
        done = 0
        while True:
            chunk = fi.read(CHUNK)
            done += len(chunk)
            last = done >= size
            fo.write(aead.encrypt(prefix + struct.pack(">I", n), chunk, f"{path_label}|{n}|{int(last)}".encode()))
            n += 1
            if last:
                break


def decrypt_file(src: Path, dst: Path, key: bytes, path_label: str) -> None:
    aead = AESGCM(key)
    with src.open("rb") as fi, dst.open("wb") as fo:
        head = fi.read(20)
        if head[:8] != b"DSEAL1\0\0":
            raise ValueError("not a DYNAMIS sealed file")
        chunk, prefix = struct.unpack(">I", head[8:12])[0], head[12:20]
        n = 0
        block = fi.read(chunk + 16)
        while block:
            nxt = fi.read(chunk + 16)
            fo.write(aead.decrypt(prefix + struct.pack(">I", n), block, f"{path_label}|{n}|{int(not nxt)}".encode()))
            n += 1
            block = nxt


class PullRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    repo: str = Field(max_length=200)
    revision: str = Field(default="main", max_length=128)
    files: list[str] = Field(default_factory=list, max_length=64)
    include: list[str] = Field(default_factory=list, max_length=16)
    name: str | None = Field(default=None, max_length=64)
    kind: str = Field(default="chat", pattern="^(chat|embed)$")
    accept_license: str = Field(max_length=64)
    # The model's publisher, paid a royalty on every paid answer the model gives on a DYNAMIS GPU (USD per million
    # output tokens, added to the provider's tariff for the buyer). Signed into the manifest with everything else.
    publisher_wallet: str | None = Field(default=None, pattern=r"^0x[0-9a-fA-F]{40}$")
    royalty_usd_per_m_out: float = Field(default=0.0, ge=0, le=10)
    encrypt: bool = False
    replace: bool = False


class CandidateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    repo: str = Field(max_length=200)
    revision: str = Field(default="main", max_length=128)


class ApproveRequest(BaseModel):
    """What the operator approves: files of one inspection, at its commit, under the licence it showed."""
    model_config = ConfigDict(extra="forbid")
    files: list[str] = Field(min_length=1, max_length=64)
    name: str | None = Field(default=None, max_length=64)
    kind: str = Field(default="chat", pattern="^(chat|embed)$")
    accept_license: str = Field(max_length=64)
    publisher_wallet: str | None = Field(default=None, pattern=r"^0x[0-9a-fA-F]{40}$")
    royalty_usd_per_m_out: float = Field(default=0.0, ge=0, le=10)
    encrypt: bool = False
    replace: bool = False


CANDIDATE = re.compile(r"cand-[0-9a-f]{12}")
CANDIDATE_TTL = 7 * 86400  # an inspection older than a week is inspected again before approval


def file_role(name: str) -> str:
    low = name.lower()
    if low.endswith(REFUSED):
        return "refused"  # pickle formats run code when loaded
    if low.endswith(WEIGHTS):
        return "weights"
    if low.endswith(ALLOWED) or name in ("LICENSE", "LICENSE.txt", "NOTICE"):
        return "extra"
    return "skipped"


LICENCE_FILES = ("LICENSE", "LICENSE.txt", "LICENSE.md", "LICENCE", "LICENCE.txt", "LICENCE.md")


def licence_text(repo: str, commit: str, siblings: list[dict[str, Any]]) -> tuple[str, str]:
    """The licence file published with the model (public text, at most 256 KB), for the licence check."""
    for s in siblings:
        name = s.get("rfilename")
        if name in LICENCE_FILES and int(s.get("size") or 0) <= 256 * 1024:
            url = f"{HF}/{repo}/resolve/{commit}/{urllib.parse.quote(name)}"
            try:
                with _opener.open(_hf_request(url), timeout=30) as r:
                    return name, r.read(256 * 1024).decode("utf-8", errors="replace")
            except (urllib.error.URLError, TimeoutError, OSError):
                return name, ""
    return "", ""


def inspect(store: Store, repo: str, revision: str) -> dict[str, Any]:
    """Read a repository's card, file list and licence text from Hugging Face, download no model file, and keep the
    result for approval."""
    info = hf_info(repo, revision)
    commit = info.get("sha")
    if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise PullError("Hugging Face did not name the commit of this revision")
    files = []
    for s in info.get("siblings", []):
        if not isinstance(s, dict) or not FILE.fullmatch(str(s.get("rfilename", ""))):
            continue
        name = s["rfilename"]
        files.append({"path": name, "size": int(s.get("size") or 0), "role": file_role(name),
                      "pinnable": bool((s.get("lfs") or {}).get("sha256") or s.get("blobId"))})
    lic_file, lic_text = licence_text(repo, commit, [s for s in info.get("siblings", []) if isinstance(s, dict)])
    cand = {"id": "cand-" + secrets.token_hex(6), "repo": repo, "revision": revision, "commit": commit,
            "license": licence_of(info), "licenseFile": lic_file, "licenseText": lic_text[:120000],
            "gated": info.get("gated") or False, "files": files[:500],
            "inspectedAt": int(time.time()), "status": "inspected",
            "url": f"https://huggingface.co/{repo}/tree/{commit}"}
    _atomic_write(store.root / "candidates" / f"{cand['id']}.json", json.dumps(cand).encode())
    return cand


def run_pull(store: Store, job_id: str, req: PullRequest, actor: str, approval: dict[str, Any] | None = None) -> None:
    job_path = store.root / "pulls" / f"{job_id}.json"
    job: dict[str, Any] = {"id": job_id, "repo": req.repo, "revision": req.revision, "status": "resolving",
                           "startedAt": int(time.time()), "done": 0, "total": 0}

    def put(**kw: Any) -> None:
        job.update(kw)
        _atomic_write(job_path, json.dumps(job).encode())

    put()
    with store.pull_lock:
        try:
            put(model=_pull(store, req, actor, put, approval), status="ready", finishedAt=int(time.time()))
        except PullError as e:
            put(status="failed", error=str(e), finishedAt=int(time.time()))
        except Exception as e:  # network, disk: report, never leave the job "running"
            put(status="failed", error=f"{type(e).__name__}: {str(e)[:300]}", finishedAt=int(time.time()))


def _pull(store: Store, req: PullRequest, actor: str, put, approval: dict[str, Any] | None = None) -> str:
    info = hf_info(req.repo, req.revision)
    commit = info.get("sha")
    if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise PullError("Hugging Face did not name the commit of this revision")
    lic = licence_of(info)
    if lic["id"] != req.accept_license:
        raise PullError(f"the model card's licence is {lic['id']!r}{' (' + lic.get('name', '') + ')' if lic.get('name') else ''}; "
                        f"read it and repeat the pull with accept_license={lic['id']!r}")
    gated = info.get("gated") or False
    if gated and not _secret("DYNAMIS_HF_TOKEN"):
        raise PullError(f"the model is gated ({gated}): accept its terms on huggingface.co with the store's account and "
                        "set DYNAMIS_HF_TOKEN_FILE")
    siblings = {s["rfilename"]: s for s in info.get("siblings", []) if isinstance(s, dict) and "rfilename" in s}
    wanted = list(req.files)
    for pattern in req.include:
        wanted += [n for n in siblings if fnmatch.fnmatch(n, pattern) and n not in wanted]
    if not wanted:
        raise PullError("name the files to pull (files or include)")
    for name in wanted:
        if not FILE.fullmatch(name) or ".." in name.split("/"):
            raise PullError(f"invalid file name {name!r}")
        if name.lower().endswith(REFUSED):
            raise PullError(f"{name}: pickle-based formats run code when loaded and are never stored")
        if not name.lower().endswith(ALLOWED) and name not in ("LICENSE", "LICENSE.txt", "NOTICE"):
            raise PullError(f"{name}: only GGUF, safetensors and tokenizer/config files are stored")
        if name not in siblings:
            raise PullError(f"{name} is not in {req.repo} at {commit[:12]}")
    if not any(n.lower().endswith(WEIGHTS) for n in wanted):
        raise PullError("no weights file (.gguf or .safetensors) among the files")
    fmt = "gguf" if any(n.lower().endswith(".gguf") for n in wanted) else "safetensors"
    model_id = (req.name or Path(next(n for n in wanted if n.lower().endswith(WEIGHTS))).stem).lower()
    if not MODEL_ID.fullmatch(model_id):
        raise PullError(f"invalid model id {model_id!r}: lowercase letters, digits, '.', '_' and '-' (max 64)")
    if store.manifest(model_id) and not req.replace:
        raise PullError(f"the store already has a model {model_id!r}; pass replace to pull it again")
    total = sum(int(siblings[n].get("size") or 0) for n in wanted)
    if store.usage() + total * (2 if req.encrypt else 1) > QUOTA:
        raise PullError(f"the store quota ({QUOTA / 1e9:.0f} GB) would be exceeded: {total / 1e9:.2f} GB more")
    if shutil.disk_usage(store.root).free - total * (2 if req.encrypt else 1) < MIN_FREE:
        raise PullError(f"the host would keep less than {MIN_FREE / 1e9:.0f} GB free")
    put(status="downloading", total=total, model=model_id, commit=commit)
    files, done = [], 0
    for name in wanted:
        sib = siblings[name]
        url = f"{HF}/{req.repo}/resolve/{commit}/{urllib.parse.quote(name)}"
        tmp = store.root / "blobs" / f".dl-{secrets.token_hex(6)}"
        h = hashlib.sha256()
        try:
            with _opener.open(_hf_request(url), timeout=60) as r, tmp.open("wb") as f:
                while chunk := r.read(CHUNK):
                    h.update(chunk)
                    f.write(chunk)
                    done += len(chunk)
                    if done > total + (1 << 20):
                        raise PullError(f"{name}: more bytes than Hugging Face listed")
                    put(done=done)
            sha = h.hexdigest()
            size = tmp.stat().st_size
            if size != int(sib.get("size") or -1):
                raise PullError(f"{name}: {size} bytes, Hugging Face lists {sib.get('size')}")
            lfs = sib.get("lfs") or {}
            if lfs.get("sha256"):
                if lfs["sha256"] != sha:
                    raise PullError(f"{name}: SHA-256 {sha} differs from Hugging Face's LFS record {lfs['sha256']}")
                checked = "hf-lfs-sha256"
            elif sib.get("blobId"):
                if _git_blob_sha1(tmp) != sib["blobId"]:
                    raise PullError(f"{name}: git blob hash differs from Hugging Face's record")
                checked = "hf-git-blob-sha1"
            else:
                raise PullError(f"{name}: Hugging Face gives no hash to check it against")
            entry = {"path": name, "size": size, "sha256": sha, "checked": checked}
            if name.lower().endswith(".gguf"):
                put(status="checking")
                try:
                    entry["structure"] = gguf_check(tmp)
                except GGUFError as e:
                    raise PullError(f"{name}: GGUF structure check failed: {e}") from None
            os.replace(tmp, store.blob(sha))
        finally:
            tmp.unlink(missing_ok=True)
        files.append(entry)
    content = {"files": [{k: f[k] for k in ("path", "size", "sha256")} for f in files]}
    encrypted = None
    if req.encrypt:
        key = AESGCM.generate_key(256)
        for f in files:
            if f["path"].lower().endswith(WEIGHTS):
                tmp = store.root / "blobs" / f".enc-{secrets.token_hex(6)}"
                _encrypt_file(store.blob(f["sha256"]), tmp, key, f["path"])
                cipher = _sha256_file(tmp)
                os.replace(tmp, store.blob(cipher))
                f["cipherSha256"], f["cipherSize"] = cipher, store.blob(cipher).stat().st_size
                store.blob(f["sha256"]).unlink()  # plaintext weights are not kept
        _atomic_write(store.root / "keys" / "models" / f"{model_id}.key", key, 0o600)
        encrypted = {"alg": ENC_ALG, "chunk": CHUNK}
    manifest = {
        "schema": "dynamis-model/1", "id": model_id, "kind": req.kind, "format": fmt,
        "source": {"type": "huggingface", "repo": req.repo, "revision": req.revision, "commit": commit,
                   "url": f"https://huggingface.co/{req.repo}/tree/{commit}"},
        "license": {**lic, "acceptedBy": actor, "acceptedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())},
        "gated": gated, "public": False,
        "files": files, "size": total,
        "contentDigest": "sha256:" + hashlib.sha256(seal.canonical(content)).hexdigest(),
        "encrypted": encrypted, "pulledAt": int(time.time()), "store": store.key_id,
    }
    if approval:
        manifest["approval"] = approval
    family = next((f["structure"].get("templateFamily") for f in files if f.get("structure")), None)
    if family:
        manifest["chatTemplate"] = family  # the agent applies its vetted template of this family, not the file's
    if req.publisher_wallet and req.royalty_usd_per_m_out > 0:
        manifest["publisher"] = {"wallet": req.publisher_wallet.lower(), "royaltyUsdPerMOut": req.royalty_usd_per_m_out}
    with store.lock:
        store.save(store.sign(manifest))
    return model_id


# ── GGUF structure check ──
# Run on every downloaded .gguf before the manifest is signed. Pure Python reading with bounds on every count, length
# and offset: a malformed file (the integer-overflow class of GGUF parser bugs) or a chat template reaching for
# Python internals (the Jinja sandbox-escape class, CVE-2024-34359) never enters the store.
GGUF_TYPES = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}  # scalar value types → bytes
GGUF_STRING, GGUF_ARRAY = 8, 9
# ggml tensor types → (elements per block, bytes per block), for the types models ship in; others get no size check.
GGML_BLOCKS = {0: (1, 4), 1: (1, 2), 2: (32, 18), 3: (32, 20), 6: (32, 22), 7: (32, 24), 8: (32, 34), 9: (32, 36),
               10: (256, 84), 11: (256, 110), 12: (256, 144), 13: (256, 176), 14: (256, 210), 15: (256, 292),
               16: (256, 66), 17: (256, 74), 18: (256, 98), 19: (256, 50), 20: (32, 18), 21: (256, 110),
               22: (256, 82), 23: (256, 136), 24: (1, 1), 25: (1, 2), 26: (1, 4), 27: (1, 8), 28: (1, 8),
               29: (256, 56), 30: (1, 2)}
TEMPLATE_RED_FLAGS = re.compile(r"__\w+__|\bimport\b|\bos\.|popen|subprocess|\beval\s*\(|\bexec\s*\(|"
                                r"getattr|\bglobals\b|\bbuiltins\b|mro\b|lipsum|cycler|joiner|namespace\.__", re.I)


class GGUFError(ValueError):
    pass


# Markers of the template families the agent has a vetted replacement for (agent engine.go chatTemplates).
TEMPLATE_FAMILIES = (("<|im_start|>", "chatml"), ("<|start_header_id|>", "llama3"), ("<start_of_turn>", "gemma"),
                     ("[INST]", "mistral"))


def template_family(template: str | None) -> str | None:
    # ChatML that can reason in a <think> block gets one of the agent's qwen3 templates, which open the answer with an
    # empty block; agents before 0.2.10 know neither and refuse such a placement.
    # - "qwen3": tool calls in the XML form (<function=...>, Qwen3.5). From agent 0.2.14 its template offers tools and
    #   Ollama's qwen3.5 parser reads the calls back. The name stays, so manifests signed before keep working.
    # - "qwen3-plain": any other thinking ChatML (Qwen3's JSON tool form among them). It gets the 0.2.10-0.2.13
    #   template, without tools, from agent 0.2.14; earlier agents refuse it as unknown.
    if template and "<|im_start|>" in template and "<think>" in template:
        return "qwen3" if "<function=" in template else "qwen3-plain"
    for marker, family in TEMPLATE_FAMILIES:
        if template and marker in template:
            return family
    return None


def gguf_check(path: Path) -> dict[str, Any]:
    size = path.stat().st_size
    with path.open("rb") as f:
        def need(n: int) -> bytes:
            if n < 0 or f.tell() + n > size:
                raise GGUFError(f"a field runs past the end of the file at byte {f.tell()}")
            return f.read(n)

        def u32() -> int:
            return struct.unpack("<I", need(4))[0]

        def u64() -> int:
            return struct.unpack("<Q", need(8))[0]

        def string(limit: int = 1 << 20) -> str:
            n = u64()
            if n > limit:
                raise GGUFError(f"a string of {n} bytes exceeds the limit of {limit}")
            return need(n).decode("utf-8", errors="replace")

        def value(vtype: int, depth: int = 0):
            if vtype in GGUF_TYPES:
                need(GGUF_TYPES[vtype])
                return None
            if vtype == GGUF_STRING:
                return string(16 << 20)
            if vtype == GGUF_ARRAY and depth == 0:
                etype, count = u32(), u64()
                if count > 4_000_000 or (etype in GGUF_TYPES and count * GGUF_TYPES[etype] > size):
                    raise GGUFError(f"an array of {count} elements cannot fit the file")
                if etype in GGUF_TYPES:
                    need(count * GGUF_TYPES[etype])
                else:
                    for _ in range(count):
                        value(etype, depth + 1)
                return None
            raise GGUFError(f"unknown or nested value type {vtype}")

        if need(4) != b"GGUF":
            raise GGUFError("not a GGUF file (no magic)")
        version = u32()
        if version not in (2, 3):
            raise GGUFError(f"GGUF version {version} is not 2 or 3")
        tensors, kvs = u64(), u64()
        if tensors > 100_000 or kvs > 100_000 or tensors == 0:
            raise GGUFError(f"implausible counts: {tensors} tensors, {kvs} metadata keys")
        alignment, template = 32, None
        for _ in range(kvs):
            key, vtype = string(65536), u32()
            v = value(vtype)
            if key == "general.alignment" and vtype in (4, 5):
                f.seek(f.tell() - 4)
                alignment = u32()
            if key == "tokenizer.chat_template" and isinstance(v, str):
                template = v
        if alignment not in (1, 2, 4, 8, 16, 32, 64, 128, 256, 512, 1024):
            raise GGUFError(f"implausible alignment {alignment}")
        offsets = []
        for _ in range(tensors):
            string(1024)
            dims = u32()
            if not 1 <= dims <= 4:
                raise GGUFError(f"a tensor with {dims} dimensions")
            n = 1
            for _ in range(dims):
                d = u64()
                if d == 0 or d > 1 << 31:
                    raise GGUFError(f"a tensor dimension of {d}")
                n *= d
            if n > 1 << 40:
                raise GGUFError("a tensor with too many elements")
            ttype = u32()
            if ttype > 64:
                raise GGUFError("an unknown tensor type")
            block = GGML_BLOCKS.get(ttype)
            nbytes = (n + block[0] - 1) // block[0] * block[1] if block else 0
            offsets.append((u64(), nbytes))
        data_start = (f.tell() + alignment - 1) // alignment * alignment
        data = size - data_start
        if data <= 0:
            raise GGUFError("no tensor data after the header")
        if any(o >= data or o % alignment or o + nb > data for o, nb in offsets):
            raise GGUFError("a tensor lies outside the data or off its alignment")
    flags = sorted(set(m.group(0) for m in TEMPLATE_RED_FLAGS.finditer(template or "")))[:5]
    if flags:
        raise GGUFError(f"the embedded chat template reaches for code: {', '.join(flags)}")
    return {"ok": True, "version": version, "tensors": tensors, "metadataKeys": kvs,
            "chatTemplate": "present" if template else "none", "templateFamily": template_family(template),
            "checkedAt": int(time.time())}


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


def content_digest(files: list[dict[str, Any]]) -> str:
    return "sha256:" + hashlib.sha256(seal.canonical({"files": [{k: f[k] for k in ("path", "size", "sha256")} for f in files]})).hexdigest()


def verify_document(doc: dict[str, Any], public_key: bytes) -> dict[str, Any]:
    """The manifest of a signed store document, after checking the signature over the exact signed bytes."""
    signed = seal.b64d(doc.get("signed"))
    try:
        Ed25519PublicKey.from_public_bytes(public_key).verify(seal.b64d(doc.get("signature")), signed)
    except InvalidSignature:
        raise ValueError("the store signature does not verify") from None
    manifest = json.loads(signed)
    if manifest.get("schema") != "dynamis-model/1" or manifest.get("contentDigest") != content_digest(manifest["files"]):
        raise ValueError("the manifest's content digest does not match its files")
    return manifest


# ── API ──

store: Store | None = None
app = FastAPI(title="DYNAMIS model store", version=VERSION, docs_url=None, redoc_url=None)
HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}


def _store() -> Store:
    global store
    if store is None:
        store = Store(DATA)
    return store


def _admin(request: Request) -> str:
    secret = _secret("DYNAMIS_STORE_ADMIN_TOKEN")
    scheme, _, given = request.headers.get("authorization", "").partition(" ")
    if not secret:
        raise HTTPException(404, "store administration is not configured")
    if scheme.lower() != "bearer" or not hmac.compare_digest(given.encode(), secret.encode()):
        raise HTTPException(401, "access denied")
    return "operator"


def _summary(doc: dict[str, Any]) -> dict[str, Any]:
    m = doc["manifest"]
    return {k: m.get(k) for k in ("id", "kind", "format", "size", "contentDigest", "gated", "pulledAt",
                                  "publisher", "approval")} | {
        "source": m["source"], "license": {k: v for k, v in m["license"].items() if k in ("id", "name", "link")},
        "encrypted": bool(m.get("encrypted")), "files": len(m["files"]), "url": f"{PUBLIC_BASE}/v1/models/{m['id']}",
        "structure": all(f.get("structure") for f in m["files"] if f["path"].lower().endswith(".gguf")),
        **_owner_status(doc)}


def _owner_status(doc: dict[str, Any]) -> dict[str, Any]:
    """Approved and checked is not yet placeable: the owner signs the manifest offline (ownerkey.py)."""
    kid = ownerkey.signed_by_owner(doc)
    owner = doc.get("owner") or {}
    return {"status": "signed" if kid else "awaiting-signature",
            "ownerSignature": {"keyId": kid, "signedAt": owner.get("signedAt")} if kid else None}


@app.get("/store/healthz")
async def healthz(request: Request) -> dict[str, Any]:
    out: dict[str, Any] = {"ok": True, "version": VERSION}
    scheme, _, given = request.headers.get("authorization", "").partition(" ")
    secret = _secret("DYNAMIS_STORE_ADMIN_TOKEN")
    if secret and scheme.lower() == "bearer" and hmac.compare_digest(given.encode(), secret.encode()):
        s = _store()
        disk = shutil.disk_usage(s.root)
        out |= {"models": len(s.models()), "usedGb": round(s.usage() / 1e9, 3), "quotaGb": QUOTA / 1e9,
                "freeGb": round(disk.free / 1e9, 1), "minFreeGb": MIN_FREE / 1e9}
    return out


@app.get("/store/v1/key")
async def key() -> dict[str, Any]:
    s = _store()
    return {"keyId": s.key_id, "alg": "ed25519", "publicKey": seal.b64e(s.public_key), "ownerKeys": ownerkey.pinned()}


@app.get("/store/v1/models")
async def models(request: Request) -> dict[str, Any]:
    _admin(request)  # the store serves its own relay, not the public
    return {"models": [_summary(d) for d in _store().models()],
            "note": "Each manifest is signed by the store key (GET /store/v1/key); every file is pinned by SHA-256."}


@app.get("/store/v1/models/{model_id}")
async def model(model_id: str, request: Request) -> JSONResponse:
    _admin(request)
    doc = _store().manifest(model_id) if MODEL_ID.fullmatch(model_id) else None
    if not doc:
        raise HTTPException(404, "no such model in the store")
    return JSONResponse(doc, headers=HEADERS)


@app.get("/store/v1/models/{model_id}/files/{path:path}")
async def model_file(model_id: str, path: str, request: Request):
    s = _store()
    doc = s.manifest(model_id) if MODEL_ID.fullmatch(model_id) else None
    entry = next((f for f in doc["manifest"]["files"] if f["path"] == path), None) if doc else None
    if not entry:
        raise HTTPException(404, "no such file")
    # Always a placement token, whatever an older manifest says about "public".
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not s.check_token(token, model_id):
        raise HTTPException(401, "a placement token for this model is required")
    blob = s.blob(entry.get("cipherSha256") or entry["sha256"])
    return FileResponse(blob, media_type="application/octet-stream", headers={**HEADERS, "x-content-sha256": blob.name})


@app.post("/store/v1/pulls")
async def pull(request: Request) -> dict[str, Any]:
    _admin(request)
    raise HTTPException(410, "a model enters the store only by approval: inspect it (POST /store/v1/candidates), "
                             "then approve files of that inspection (POST /store/v1/candidates/{id}/approve)")


@app.post("/store/v1/candidates")
async def candidate(req: CandidateRequest, request: Request) -> dict[str, Any]:
    _admin(request)
    if not REPO.fullmatch(req.repo) or not REVISION.fullmatch(req.revision):
        raise HTTPException(400, "repo must be owner/name and revision a branch, tag or commit")
    try:
        return await asyncio.to_thread(inspect, _store(), req.repo, req.revision)
    except PullError as e:
        raise HTTPException(502, str(e)) from None
    except (urllib.error.URLError, TimeoutError) as e:
        raise HTTPException(502, f"Hugging Face did not answer: {e}") from None


def _candidate(cid: str) -> dict[str, Any]:
    p = _store().root / "candidates" / f"{cid}.json"
    if not CANDIDATE.fullmatch(cid) or not p.exists():
        raise HTTPException(404, "no such inspection")
    return json.loads(p.read_text())


@app.get("/store/v1/candidates")
async def candidates(request: Request) -> dict[str, Any]:
    _admin(request)
    rows = []
    for p in sorted((_store().root / "candidates").glob("cand-*.json"), key=lambda q: q.stat().st_mtime, reverse=True)[:50]:
        c = json.loads(p.read_text())
        rows.append({k: c.get(k) for k in ("id", "repo", "revision", "commit", "license", "gated", "inspectedAt",
                                           "status", "approvedAt", "job", "model")})
    return {"candidates": rows}


@app.get("/store/v1/candidates/{cid}")
async def candidate_detail(cid: str, request: Request) -> dict[str, Any]:
    _admin(request)
    return _candidate(cid)


@app.post("/store/v1/candidates/{cid}/approve", status_code=202)
async def approve(cid: str, req: ApproveRequest, request: Request) -> dict[str, Any]:
    actor = _admin(request)
    cand = _candidate(cid)
    if cand.get("status") == "approved":
        # Approving again is allowed only when the download of the earlier approval failed.
        job = _store().root / "pulls" / f"{cand.get('job')}.json"
        if not job.exists() or json.loads(job.read_text()).get("status") != "failed":
            raise HTTPException(409, "this inspection is already approved")
    elif cand.get("status") != "inspected":
        raise HTTPException(409, f"this inspection is {cand.get('status')}")
    if time.time() - cand["inspectedAt"] > CANDIDATE_TTL:
        raise HTTPException(409, "this inspection is older than a week: inspect the repository again")
    if req.accept_license != cand["license"]["id"]:
        raise HTTPException(400, f"the inspection showed the licence {cand['license']['id']!r}; approve that licence")
    listed = {f["path"]: f for f in cand["files"]}
    for name in req.files:
        if name not in listed:
            raise HTTPException(400, f"{name} was not in the inspection")
        if listed[name]["role"] not in ("weights", "extra"):
            raise HTTPException(400, f"{name}: {listed[name]['role']} files are never stored")
    s = _store()
    job_id = "pull-" + secrets.token_hex(6)
    pull_req = PullRequest(repo=cand["repo"], revision=cand["commit"], files=req.files, name=req.name, kind=req.kind,
                           accept_license=req.accept_license, publisher_wallet=req.publisher_wallet,
                           royalty_usd_per_m_out=req.royalty_usd_per_m_out, encrypt=req.encrypt, replace=req.replace)
    approval = {"candidate": cid, "approvedBy": actor, "approvedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "inspectedRevision": cand["revision"]}
    cand |= {"status": "approved", "approvedAt": int(time.time()), "job": job_id, "files": cand["files"],
             "approvedFiles": req.files}
    _atomic_write(s.root / "candidates" / f"{cid}.json", json.dumps(cand).encode())
    _atomic_write(s.root / "pulls" / f"{job_id}.json", json.dumps({"id": job_id, "status": "queued"}).encode())
    threading.Thread(target=run_pull, args=(s, job_id, pull_req, actor, approval), daemon=True).start()
    return {"job": job_id, "status": "queued", "check": f"/store/v1/pulls/{job_id}"}


@app.get("/store/v1/pulls/{job_id}")
async def pull_status(job_id: str, request: Request) -> dict[str, Any]:
    _admin(request)
    p = _store().root / "pulls" / f"{job_id}.json"
    if not re.fullmatch(r"pull-[0-9a-f]{12}", job_id) or not p.exists():
        raise HTTPException(404, "no such pull")
    return json.loads(p.read_text())


class OwnerSignature(BaseModel):
    model_config = ConfigDict(extra="forbid")
    keyId: str = Field(pattern=r"^owner-[0-9a-f]{16}$")
    signature: str = Field(max_length=200)
    contentDigest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")


@app.post("/store/v1/models/{model_id}/owner-signature")
async def owner_signature(model_id: str, req: OwnerSignature, request: Request) -> dict[str, Any]:
    """The owner's offline signature over the manifest's exact signed bytes; checked against the pinned key."""
    _admin(request)
    s = _store()
    with s.lock:
        doc = s.manifest(model_id) if MODEL_ID.fullmatch(model_id) else None
        if not doc:
            raise HTTPException(404, "no such model in the store")
        if doc["manifest"].get("contentDigest") != req.contentDigest:
            raise HTTPException(409, "the model changed since it was listed for signing; list and check it again")
        if not ownerkey.KEYS:
            raise HTTPException(503, "no owner model key is pinned in this build")
        if not ownerkey.verify_signature(seal.b64d(doc["signed"]), req.keyId, req.signature):
            raise HTTPException(400, "the signature does not verify with the pinned owner key over this manifest")
        doc["owner"] = {"keyId": req.keyId, "signature": req.signature,
                        "signedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        s.save(doc)
    return {"model": model_id, **_owner_status(doc)}


@app.delete("/store/v1/models/{model_id}")
async def delete(model_id: str, request: Request) -> dict[str, Any]:
    _admin(request)
    if not MODEL_ID.fullmatch(model_id) or not _store().manifest(model_id):
        raise HTTPException(404, "no such model in the store")
    _store().delete(model_id)
    return {"deleted": model_id}


class TokenRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str
    provider: str = Field(pattern=r"^p[0-9a-f]{20}$")
    ttl: int = Field(default=3600, ge=60, le=MAX_TOKEN_TTL)


@app.post("/store/v1/tokens")
async def token(req: TokenRequest, request: Request) -> dict[str, Any]:
    _admin(request)
    if not MODEL_ID.fullmatch(req.model) or not _store().manifest(req.model):
        raise HTTPException(404, "no such model in the store")
    return {"token": _store().token(req.model, req.provider, req.ttl), "expiresIn": req.ttl}


class KeyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    certificate: dict[str, Any]


@app.post("/store/v1/models/{model_id}/key")
async def model_key(model_id: str, req: KeyRequest, request: Request) -> dict[str, Any]:
    """The model's decryption key, sealed to an attested enclave's key. Never to a provider-visible host."""
    from .attest import verify_certificate  # attest imports nothing from here; kept lazy for a lean import

    s = _store()
    doc = s.manifest(model_id) if MODEL_ID.fullmatch(model_id) else None
    if not doc or not doc["manifest"].get("encrypted"):
        raise HTTPException(404, "no encrypted model with this id")
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    claims = s.check_token(token, model_id) if scheme.lower() == "bearer" else None
    kbs = _secret("DYNAMIS_KBS_PUBLIC_KEY")
    if not claims or not kbs:
        raise HTTPException(401, "a placement token for this model is required")
    try:
        cert = verify_certificate(req.certificate, seal.b64d(kbs, 32))
    except ValueError as e:
        raise HTTPException(403, f"attestation certificate refused: {e}") from None
    if cert["tier"] != "confidential" or cert["provider"] != claims["p"]:
        raise HTTPException(403, "the key goes only to the attested enclave of the provider named in the token")
    key = (s.root / "keys" / "models" / f"{model_id}.key").read_bytes()
    return {"model": model_id, "sealed": seal.seal_to(seal.b64d(cert["publicKey"], 32), KEY_INFO + model_id.encode(), key)}
