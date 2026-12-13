"""Password-protected provider trust management for one relay."""

import fcntl
import json
import os
import re
import secrets
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Annotated, Callable, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from . import governance

WEB = Path(__file__).parent / "web"
PROVIDER_ID = re.compile(r"p[0-9a-f]{20}")
PRIVATE_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "connect-src 'self'; form-action 'none'; base-uri 'none'; frame-ancestors 'none'"
    ),
}


class TrustChange(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    trusted: bool


Mode = Literal["automatic", "manual"]
Access = Literal["owner", "hub", "public"]
Priority = Annotated[int, Field(ge=1, le=999, strict=True)]


class RoutingChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Mode


class PriorityChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    priority: Priority | None


class AccessChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    access: Access


class TrustedRegistry(BaseModel):
    providers: set[str] = Field(default_factory=set)
    mode: Mode = "automatic"
    priorities: dict[str, Priority] = Field(default_factory=dict)
    access: dict[str, Access] = Field(default_factory=dict)

    def access_for(self, pid: str) -> Access:
        # Existing trusted providers retain hub access. Other enrolled
        # providers keep their existing public market participation.
        return self.access.get(pid, "hub" if pid in self.providers else "public")


def _require_token(request: Request, variable: str) -> None:
    secret = os.environ.get(variable, "")
    if not secret:
        raise HTTPException(404, "Operator access is not configured", headers=PRIVATE_HEADERS)
    auth, _, provided = request.headers.get("authorization", "").partition(" ")
    if auth.lower() != "bearer" or not secrets.compare_digest(provided.encode(), secret.encode()):
        raise HTTPException(401, "Access denied", headers=PRIVATE_HEADERS)


def _read(path: Path) -> TrustedRegistry:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return TrustedRegistry()
    # Existing deployments store only a JSON array of provider IDs.
    config = TrustedRegistry.model_validate({"providers": data} if isinstance(data, list) else data)
    if not all(PROVIDER_ID.fullmatch(pid) for pid in config.providers | config.priorities.keys() | config.access.keys()):
        raise ValueError("Invalid trusted provider registry")
    return config


def _registry_path() -> Path:
    return Path(os.environ.get("DYNAMIS_TRUST_FILE", "/app/operator/trusted-providers.json"))


def inference_policy(pid: str) -> tuple[bool, Access]:
    config = _read(_registry_path())
    return pid in config.providers, config.access_for(pid)


def trusted_inference_allowed(request: Request, pid: str) -> bool:
    # The read-only registry token and operator password never grant inference.
    secret = os.environ.get("DYNAMIS_TRUSTED_INFERENCE_TOKEN", "")
    if not secret or secret in {os.environ.get("DYNAMIS_TRUST_READER_TOKEN"), os.environ.get("DYNAMIS_ADMIN_PASSWORD")}:
        return False
    scheme, _, provided = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not secrets.compare_digest(provided.encode(), secret.encode()):
        return False
    # Check every call so revocation takes effect even for an already fetched provider list.
    return pid in _read(_registry_path()).providers


def _update(path: Path, change: Callable[[TrustedRegistry], None]) -> TrustedRegistry:
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        config = _read(path)
        change(config)
        data = config.model_dump(mode="json")
        data["providers"] = sorted(config.providers)
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as pending:
            temp = Path(pending.name)
            try:
                json.dump(data, pending)
                pending.flush()
                os.fsync(pending.fileno())
                os.replace(temp, path)
            finally:
                temp.unlink(missing_ok=True)
        return config


def operator_router(online: Callable, enrolled: Callable[[str], bool]) -> APIRouter:
    router = APIRouter(include_in_schema=False)

    def password(request: Request) -> None:
        governance.require_admin_network(request)
        _require_token(request, "DYNAMIS_ADMIN_PASSWORD")

    @router.get("/admin")
    async def panel(request: Request):
        governance.require_admin_network(request)
        if not os.environ.get("DYNAMIS_ADMIN_PASSWORD"):
            raise HTTPException(404, "Operator access is not configured")
        return FileResponse(WEB / "admin.html", media_type="text/html", headers=PRIVATE_HEADERS)

    @router.get("/admin.js")
    async def panel_script(request: Request):
        governance.require_admin_network(request)
        return FileResponse(WEB / "admin.js", media_type="text/javascript", headers=PRIVATE_HEADERS)

    @router.get("/admin-models.js")
    async def models_script(request: Request):
        governance.require_admin_network(request)
        return FileResponse(WEB / "admin-models.js", media_type="text/javascript", headers=PRIVATE_HEADERS)

    @router.get("/v1/operator/providers", dependencies=[Depends(password)])
    async def providers():
        config = _read(_registry_path())
        connected = {p.id: p for p in online()}
        rows = []
        for pid in sorted(connected.keys() | config.providers | config.access.keys()):
            provider = connected.get(pid)
            state = provider.state if provider is not None else {}
            rows.append({
                "id": pid, "name": provider.name if provider else "dynamis-" + pid[1:],
                "status": state.get("status", "online") if provider else "offline",
                "gpu": state.get("gpu", {}).get("name"), "os": state.get("os"),
                "models": [{"id": m["id"], "loaded": bool(m.get("loaded"))} for m in state.get("models", [])],
                "trusted": pid in config.providers and enrolled(pid),
                "priority": config.priorities.get(pid),
                "access": config.access_for(pid),
            })
        return JSONResponse({"providers": rows, "mode": config.mode}, headers=PRIVATE_HEADERS)

    @router.put("/v1/operator/providers/{pid}/trust", dependencies=[Depends(password)])
    async def trust(pid: str, change: TrustChange):
        if not PROVIDER_ID.fullmatch(pid) or (change.trusted and not enrolled(pid)):
            raise HTTPException(404, "Enrolled provider not found", headers=PRIVATE_HEADERS)
        def save(config: TrustedRegistry) -> None:
            if change.trusted:
                config.providers.add(pid)
                config.access.setdefault(pid, "hub")
            else:
                # Revoking inference trust must not widen sharing permission.
                if pid in config.providers:
                    config.access.setdefault(pid, "hub")
                config.providers.discard(pid)
                config.priorities.pop(pid, None)

        config = _update(_registry_path(), save)
        return JSONResponse({"id": pid, "trusted": pid in config.providers}, headers=PRIVATE_HEADERS)

    @router.put("/v1/operator/providers/{pid}/access", dependencies=[Depends(password)])
    async def provider_access(pid: str, change: AccessChange):
        if not PROVIDER_ID.fullmatch(pid) or not enrolled(pid):
            raise HTTPException(404, "Enrolled provider not found", headers=PRIVATE_HEADERS)

        def save(config: TrustedRegistry) -> None:
            config.access[pid] = change.access

        config = _update(_registry_path(), save)
        return JSONResponse({"id": pid, "access": config.access_for(pid)}, headers=PRIVATE_HEADERS)

    @router.put("/v1/operator/routing", dependencies=[Depends(password)])
    async def routing(change: RoutingChange):
        def save(config: TrustedRegistry) -> None:
            config.mode = change.mode

        config = _update(_registry_path(), save)
        return JSONResponse({"mode": config.mode}, headers=PRIVATE_HEADERS)

    @router.put("/v1/operator/providers/{pid}/priority", dependencies=[Depends(password)])
    async def priority(pid: str, change: PriorityChange):
        if not PROVIDER_ID.fullmatch(pid) or not enrolled(pid):
            raise HTTPException(404, "Enrolled provider not found", headers=PRIVATE_HEADERS)

        def save(config: TrustedRegistry) -> None:
            if pid not in config.providers:
                raise HTTPException(409, "Provider is not trusted", headers=PRIVATE_HEADERS)
            if change.priority is None:
                config.priorities.pop(pid, None)
            else:
                config.priorities[pid] = change.priority

        config = _update(_registry_path(), save)
        return JSONResponse({"id": pid, "priority": config.priorities.get(pid)}, headers=PRIVATE_HEADERS)

    @router.get("/v1/operator/trusted")
    async def trusted(request: Request):
        _require_token(request, "DYNAMIS_TRUST_READER_TOKEN")
        config = _read(_registry_path())
        providers = sorted(pid for pid in config.providers if enrolled(pid))
        return JSONResponse({"providers": providers, "mode": config.mode,
            "priorities": {pid: config.priorities[pid] for pid in providers if pid in config.priorities}}, headers=PRIVATE_HEADERS)

    return router
