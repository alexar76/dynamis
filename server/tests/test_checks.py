"""Probation enrollment and spot checks: a stranger is listed at once but serves buyers only after verified checks."""
import asyncio
from contextlib import ExitStack

import pytest
from fastapi.testclient import TestClient

from dynamis_server import app as server
from dynamis_server import checks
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


def test_forwarded_for_counts_only_from_our_proxy():
    class WS:
        def __init__(self, peer, xff):
            self.client = type("C", (), {"host": peer})()
            self.headers = {"x-forwarded-for": xff}

    assert server._tunnel_source(WS("172.18.0.1", "6.6.6.6, 203.0.113.9")) == "203.0.113.9"
    assert server._tunnel_source(WS("198.51.100.7", "203.0.113.9")) == "198.51.100.7"
