"""Corrections of 25 December 2026: the paid quote, one slow buyer, models with no size, a delete during a pull,
and models that serve this hub only."""
import asyncio
import base64
import threading
from contextlib import ExitStack

import pytest
from fastapi.testclient import TestClient

from dynamis_server import app as server
from dynamis_server import governance, private, seal
from dynamis_server import store as store_mod
from dynamis_server.app import app
from dynamis_server.fit import ModelSpec, best_fit, fit
from tests.test_server import LAPTOP, connect

WALLET = "0x" + "1" * 40
BODY = {"model": "m", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 512}


@pytest.fixture(autouse=True)
def clean(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "OPEN_ENROLLMENT", True)
    monkeypatch.setenv("DYNAMIS_TRUST_FILE", str(tmp_path / "trusted.json"))
    server.hub.providers.clear()
    private.placements.clear()
    yield
    server.hub.providers.clear()
    private.placements.clear()


def provider(price, *, gen=None, model="m"):
    entry = {"id": model, "kind": "chat", "loaded": True}
    if gen is not None:
        entry |= {"genTokPerSec": gen, "prefillTokPerSec": gen * 10}
    return {"gpu": LAPTOP, "wallet": WALLET, "models": [entry],
            "tariffs": [{"capability": "gpu.chat@v1", "unit": "per_m_out", "price": price}]}


# ── the paid quote ───────────────────────────────────────────────────────────────────────────────────────────


def test_the_paid_quote_goes_to_the_cheapest_ready_provider_not_the_one_that_claims_to_be_fastest():
    with TestClient(app) as c, ExitStack() as stack:
        _, honest, _ = connect(c, stack, state=provider(0.10, gen=20))
        _, greedy, _ = connect(c, stack, state=provider(5.0, gen=100000))   # every speed figure is its own report
        ranked = [p.id for *_, p, _ in server._ranked("m", "chat", BODY)]
        assert ranked[0] == greedy, "by finish time alone the greedy provider is first"
        quote = server._paid_quote(BODY)
        assert quote["provider"] == honest and 100_000 <= quote["rate_micro_usd"] <= 120_000   # 0.10 plus the fee
        # Asked for by name (the completion step re-quotes the provider it was quoted), each answers with its own price.
        assert server._paid_quote(BODY, provider_id=greedy)["rate_micro_usd"] >= 5_000_000


def test_equal_prices_go_to_the_provider_that_finishes_first():
    with TestClient(app) as c, ExitStack() as stack:
        connect(c, stack, state=provider(0.10, gen=5))
        _, fast, _ = connect(c, stack, state=provider(0.10, gen=200))
        assert server._paid_quote(BODY)["provider"] == fast


def test_a_tariff_above_the_operators_ceiling_is_never_quoted(monkeypatch):
    with TestClient(app) as c, ExitStack() as stack:
        _, pid, _ = connect(c, stack, state=provider(50.0))
        with pytest.raises(server.HTTPException) as refused:
            server._paid_quote(BODY)
        assert refused.value.status_code == 503
        with pytest.raises(server.HTTPException):
            server._paid_quote(BODY, provider_id=pid)
        monkeypatch.setattr(server, "MAX_TARIFF_USD_PER_M_OUT", 100.0)
        assert server._paid_quote(BODY)["provider"] == pid


@pytest.mark.parametrize("raw,expected", [("7.5", 7.5), ("", 20.0), ("abc", 20.0), ("0", 20.0), ("-3", 20.0), ("nan", 20.0), ("inf", 20.0)])
def test_the_ceiling_setting_falls_back_to_the_default_when_it_is_not_a_positive_number(monkeypatch, raw, expected):
    monkeypatch.setenv("DYNAMIS_MAX_TARIFF_USD_PER_M_OUT", raw)
    assert server._max_tariff() == expected


# ── one buyer who does not read ──────────────────────────────────────────────────────────────────────────────


def test_a_full_queue_ends_that_request_only_and_the_tunnel_stays():
    with TestClient(app) as c, ExitStack() as stack:
        ws, pid, _ = connect(c, stack, state={"gpu": LAPTOP})
        p = server.hub.providers[pid]
        stalled: asyncio.Queue = asyncio.Queue(maxsize=64)
        for i in range(64):
            stalled.put_nowait({"type": "chunk", "rid": "slow", "data": ""})
        p.pending["slow"] = stalled

        ws.send_json({"type": "chunk", "rid": "slow", "data": base64.b64encode(b"x").decode()})
        ws.send_json({"type": "ping"})
        assert ws.receive_json() == {"type": "cancel", "rid": "slow"}      # the agent is told to stop that one
        assert ws.receive_json()["type"] == "pong"                          # and the tunnel is alive
        assert server.hub.providers.get(pid) is p and "slow" not in p.pending
        assert stalled.qsize() == 64
        frames = [stalled.get_nowait() for _ in range(64)]
        assert frames[-1]["type"] == "error", "the stalled reader finds an error after the frames it has"

        # Another buyer on the same provider is served as usual.
        result = {}
        t = threading.Thread(target=lambda: result.setdefault("r", c.get(f"/p/{pid}/stream")))
        t.start()
        req = ws.receive_json()
        ws.send_json({"type": "head", "rid": req["rid"], "status": 200, "headers": {"content-type": "text/event-stream"}})
        ws.send_json({"type": "chunk", "rid": req["rid"], "data": base64.b64encode(b"data: a\n\n").decode()})
        ws.send_json({"type": "end", "rid": req["rid"]})
        t.join(5)
        assert result["r"].status_code == 200 and result["r"].text == "data: a\n\n"
        # A late frame of the ended request is dropped without a word.
        ws.send_json({"type": "chunk", "rid": "slow", "data": ""})
        ws.send_json({"type": "ping"})
        assert ws.receive_json()["type"] == "pong"


def test_an_oversized_frame_still_closes_the_tunnel():
    with TestClient(app) as c, ExitStack() as stack:
        ws, pid, _ = connect(c, stack, state={"gpu": LAPTOP})
        p = server.hub.providers[pid]
        p.pending["big"] = asyncio.Queue(maxsize=64)
        ws.send_json({"type": "chunk", "rid": "big", "data": "A" * (4 * ((server.MAX_CHUNK + 2) // 3) + 4)})
        with pytest.raises(Exception):
            for _ in range(3):
                ws.receive_json()


# ── models with no size, cards with no bandwidth ─────────────────────────────────────────────────────────────


def test_a_model_without_a_size_is_not_a_model_to_match():
    assert server._spec({"id": "x", "layers": 1, "kvHeads": 1, "headDim": 1}) is None
    assert server._spec({"id": "x", "paramsB": 0, "layers": 1, "kvHeads": 1, "headDim": 1}) is None
    assert server._spec({"id": "x", "paramsB": 8, "layers": 32, "kvHeads": 8, "headDim": 128}) is not None
    assert server._spec({"id": "x", "fileGb": 4.5, "layers": 32, "kvHeads": 8, "headDim": 128}) is not None


def test_fit_never_divides_by_zero():
    sizeless = ModelSpec("x", 0.0, 1, 1, 1)
    assert fit(sizeless, 8.0, 256.0).mode == "none"
    assert best_fit(sizeless, 8.0, 256.0).mode == "none"
    real = ModelSpec("y", 14.0, 48, 8, 128)
    assert fit(real, 7.5, 0.0).mode == "none"
    assert fit(real, 7.5, 256.0).mode in ("partial", "full")


def test_match_answers_when_a_provider_announces_a_sizeless_model_or_an_unmeasured_card():
    shared = {"id": "x", "mine": True, "shareMode": "anyProvider", "layers": 1, "kvHeads": 1, "headDim": 1}
    with TestClient(app) as c, ExitStack() as stack:
        _, p1, _ = connect(c, stack, state={"gpu": LAPTOP, "models": [shared]})
        _, p2, _ = connect(c, stack, state={"gpu": {"name": "unmeasured", "vramTotalGb": 8, "vramFreeGb": 7.5, "bandwidthGbs": 0}})
        for params in ({"provider": p1}, {"provider": p2}, {"model": "x"}, {"model": "qwen2.5-14b-instruct"}, {"model": "llama-3.1-8b-instruct"}):
            r = c.get("/v1/match", params=params)
            assert r.status_code in (200, 404), (params, r.status_code, r.text[:200])


# ── a delete while another model is being pulled ─────────────────────────────────────────────────────────────


def test_deleting_a_model_leaves_a_running_pull_its_files(tmp_path):
    st = store_mod.Store(tmp_path)
    blobs = tmp_path / "blobs"
    finished, partial, orphan = blobs / ("a" * 64), blobs / ".dl-0123456789ab", blobs / ("b" * 64)
    for f in (finished, partial, orphan):
        f.write_bytes(b"x")
    assert st.pull_lock.acquire(blocking=False)              # a pull is running
    try:
        st.delete("some-other-model")
        assert finished.exists() and partial.exists() and orphan.exists()
    finally:
        st.pull_lock.release()
    st.delete("some-other-model")                             # no pull: unused blobs go, a temp file never
    assert not finished.exists() and not orphan.exists() and partial.exists()


# ── a model that serves this hub only ────────────────────────────────────────────────────────────────────────


def test_an_internal_model_is_not_served_on_the_provider_door(monkeypatch):
    monkeypatch.setattr(server, "PILOT", True)
    governance.set_policy("nc-model", decision="internal", verdict="not_allowed")
    state = {"gpu": LAPTOP, "models": [{"id": "nc-model", "kind": "chat", "storeModel": "nc-model", "loaded": True},
                                       {"id": "open-model", "kind": "chat", "loaded": True}]}
    with TestClient(app) as c, ExitStack() as stack:
        ws, pid, _ = connect(c, stack, state=state)
        assert [m["id"] for m in c.get(f"/p/{pid}/").json()["models"]] == ["open-model"]
        assert c.post(f"/p/{pid}/v1/chat/completions", json={"model": "nc-model", "messages": []}).status_code == 403
        assert c.post(f"/p/{pid}/v1/chat/completions", json={"messages": []}).status_code == 403, "no model named"
        assert c.post(f"/p/{pid}/v1/chat/completions", content=b"not json").status_code == 403

        result = {}
        t = threading.Thread(target=lambda: result.setdefault(
            "r", c.post(f"/p/{pid}/v1/chat/completions", json={"model": "open-model", "messages": []})))
        t.start()
        req = ws.receive_json()
        assert req["type"] == "request"
        ws.send_json({"type": "response", "rid": req["rid"], "status": 200, "headers": {"content-type": "application/json"},
                      "body": base64.b64encode(b'{"ok":true}').decode()})
        t.join(5)
        assert result["r"].status_code == 200

        # Cleared for sale, the same model is served here like any other.
        governance.set_policy("nc-model", decision="sell")
        assert [m["id"] for m in c.get(f"/p/{pid}/").json()["models"]] == ["nc-model", "open-model"]


def test_a_sealed_request_cannot_reach_a_provider_that_holds_an_internal_model(monkeypatch):
    from tests.test_private import Agent

    monkeypatch.setattr(server, "PILOT", True)
    governance.set_policy("nc-model", decision="internal", verdict="not_allowed")
    held = {"id": "nc-model", "kind": "chat", "storeModel": "nc-model", "loaded": True}
    with TestClient(app) as c, ExitStack() as stack:
        a = Agent(c, stack, models=(held,))
        env, _ = seal.seal_request(a.seal_key.public_key().public_bytes_raw(), {"model": "nc-model", "messages": []},
                                   path="/v1/chat/completions", provider=a.id)
        r = c.post("/market/v1/sealed", json=env)
        assert r.status_code == 403 and "serves this hub only" in r.json()["detail"]
