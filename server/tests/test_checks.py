"""Probation enrollment and spot checks: a stranger is listed at once but serves buyers only after verified checks."""
import asyncio
import sys
from contextlib import ExitStack

import pytest
from fastapi.testclient import TestClient

from dynamis_server import app as server
from dynamis_server import checks, governance, peers
from dynamis_server.app import app
from tests.test_server import LAPTOP, connect

STATE = {"gpu": LAPTOP, "models": [{"id": "chat", "kind": "chat", "loaded": True}]}


@pytest.fixture(autouse=True)
def probation(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "OPEN_ENROLLMENT", False)
    monkeypatch.setenv("DYNAMIS_PROVIDER_IDS", "")
    monkeypatch.delenv("DYNAMIS_PROVIDER_IDS_FILE", raising=False)
    monkeypatch.setenv("DYNAMIS_TRUST_FILE", str(tmp_path / "trusted.json"))
    server.hub.providers.clear()
    yield
    server.hub.providers.clear()


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def answering(code_back: bool, status: int = 200):
    async def send(p, body):
        import re
        code = re.search(r"[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{4}", body["messages"][0]["content"]).group(0)
        text = code if code_back else "Hello! How can I help?"
        return status, {"choices": [{"message": {"content": text}}], "usage": {"completion_tokens": 7}}
    return send


def test_closed_enrollment_still_refuses_strangers(monkeypatch):
    monkeypatch.delenv("DYNAMIS_ENROLLMENT", raising=False)
    with TestClient(app) as c, ExitStack() as stack:
        with pytest.raises(Exception):
            connect(c, stack, state=STATE)


def test_a_stranger_on_probation_is_listed_but_serves_only_after_three_passes(monkeypatch):
    monkeypatch.setenv("DYNAMIS_ENROLLMENT", "probation")
    with TestClient(app) as c, ExitStack() as stack:
        _, pid, _ = connect(c, stack, state=STATE)
        listed = c.get("/v1/providers").json()["providers"]
        assert [p["id"] for p in listed] == [pid] and listed[0]["checks"]["status"] == "probation"
        assert listed[0]["approved"] is False
        assert c.get("/v1/market/models").json()["models"] == []
        assert c.post(f"/p/{pid}/v1/chat/completions", json={}).status_code == 503
        p = server.hub.providers[pid]
        run(checks.check_one(p, answering(False)))
        assert checks.record.view(pid)["fails"] == 1
        for _ in range(3):
            run(checks.check_one(p, answering(True)))
        view = c.get("/v1/checks", params={"provider": pid}).json()
        assert view["providers"][pid]["status"] == "verified" and view["providers"][pid]["passes"] == 3
        assert view["recent"][0]["result"] == "pass" and view["recent"][-1]["result"] == "fail"
        assert [m["id"] for m in c.get("/v1/market/models").json()["models"]] == ["chat"]
        # Busy or offline answers are skipped, not failures; three real failures in a row suspend it again.
        run(checks.check_one(p, answering(True, status=429)))
        assert checks.record.view(pid)["failStreak"] == 0
        for _ in range(3):
            run(checks.check_one(p, answering(False, status=500)))
        assert checks.record.status(pid) == "failing"
        assert c.get("/v1/market/models").json()["models"] == []
        run(checks.check_one(p, answering(True)))
        assert checks.record.status(pid) == "verified"


def test_an_approved_provider_serves_at_once_and_is_suspended_when_failing(monkeypatch):
    monkeypatch.delenv("DYNAMIS_ENROLLMENT", raising=False)
    monkeypatch.setattr(server, "OPEN_ENROLLMENT", True)
    with TestClient(app) as c, ExitStack() as stack:
        _, pid, _ = connect(c, stack, state=STATE)
        assert [m["id"] for m in c.get("/v1/market/models").json()["models"]] == ["chat"]
        p = server.hub.providers[pid]
        for _ in range(3):
            run(checks.check_one(p, answering(False)))
        assert c.get("/v1/market/models").json()["models"] == []
        assert c.get("/v1/providers").json()["providers"][0]["checks"]["status"] == "failing"


def test_reasoning_text_counts_and_unloaded_lmstudio_models_are_not_picked():
    assert checks.verdict("AB-CD", 200, {"choices": [{"message": {"content": "", "reasoning_content": "AB-CD"}}]})[0]
    assert checks.verdict("AB-CD", 200, {"choices": []})[0] is False
    assert checks.pick_model({"models": [{"id": "big", "engine": "lmstudio", "loaded": False},
                                         {"id": "embed", "kind": "embed", "loaded": True},
                                         {"id": "small", "engine": "lmstudio", "loaded": True}]}) == "small"


def test_probation_slots_are_bounded_per_address_and_overall(monkeypatch):
    monkeypatch.setenv("DYNAMIS_ENROLLMENT", "probation")
    monkeypatch.setattr(server, "PROBATION_PER_SOURCE", 2)
    monkeypatch.setattr(server, "PROBATION_MAX", 3)
    with TestClient(app) as c, ExitStack() as stack:
        connect(c, stack, state=STATE)
        connect(c, stack, state=STATE)
        with pytest.raises(Exception):
            connect(c, stack, state=STATE)  # a third stranger from the same address
        assert len(server.hub.providers) == 2
        # An approved provider is not counted against probation and still gets in.
        monkeypatch.setattr(server, "OPEN_ENROLLMENT", True)
        connect(c, stack, state=STATE)
        assert len(server.hub.providers) == 3


def test_forwarded_for_counts_only_from_our_proxy(monkeypatch):
    class WS:
        def __init__(self, peer, xff):
            self.client = type("C", (), {"host": peer})()
            self.headers = {"x-forwarded-for": xff}

    monkeypatch.setattr(peers, "TRUSTED_PROXIES", peers.parse_trusted_proxies("172.18.0.1"))
    assert server._tunnel_source(WS("172.18.0.1", "6.6.6.6, 203.0.113.9")) == "203.0.113.9"
    # a neighbour container: neither a fresh probation slot nor an address from the admin list
    assert server._tunnel_source(WS("172.18.0.7", "203.0.113.9")) == "172.18.0.7"
    assert governance.client_ip(WS("172.18.0.7", "203.0.113.9")) == "172.18.0.7"
    assert governance.client_ip(WS("172.18.0.1", "6.6.6.6, 203.0.113.9")) == "203.0.113.9"
    assert server._tunnel_source(WS("198.51.100.7", "203.0.113.9")) == "198.51.100.7"

_ROUTES = (
    "Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\tWindow\tIRTT\n"
    "eth0\t00000000\t010012AC\t0003\t0\t0\t0\t00000000\t0\t0\t0\n"
    "eth0\t000012AC\t00000000\t0001\t0\t0\t0\t0000FFFF\t0\t0\t0\n"
)


@pytest.mark.skipif(sys.byteorder != "little", reason="/proc/net/route is in host byte order")
def test_gateway_is_one_address_and_a_neighbour_is_not_it(tmp_path, monkeypatch):
    table = tmp_path / "route"
    table.write_text(_ROUTES)
    gateway = peers.default_gateway(str(table))
    monkeypatch.setattr(peers, "default_gateway", lambda: gateway)
    nets = peers.parse_trusted_proxies("127.0.0.0/8,::1/128,gateway")
    assert [str(n) for n in nets] == ["127.0.0.0/8", "::1/128", "172.18.0.1/32"]
    monkeypatch.setattr(peers, "TRUSTED_PROXIES", nets)
    assert peers.trusted_proxy("172.18.0.1") and not peers.trusted_proxy("172.18.0.7")


def test_a_wrong_proxy_setting_stops_the_start(tmp_path):
    (tmp_path / "route").write_text(_ROUTES.splitlines(keepends=True)[0])
    for path in (tmp_path / "route", tmp_path / "missing"):
        with pytest.raises(ValueError):
            peers.default_gateway(str(path))
    with pytest.raises(ValueError):
        peers.parse_trusted_proxies("172.18.0.1, nginx")
