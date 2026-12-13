"""A store model placed on a provider adds its publisher's royalty to the buyer price and names it in the quote."""
from contextlib import ExitStack

import pytest
from fastapi.testclient import TestClient

from dynamis_server import app as server
from dynamis_server import private
from dynamis_server.app import app
from tests.test_server import LAPTOP, connect

WALLET, PUBLISHER = "0x" + "ab" * 20, "0x" + "cd" * 20


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(server, "OPEN_ENROLLMENT", True)
    monkeypatch.setattr(server, "FEE_BPS", 1000)
    server.hub.providers.clear()
    private.placements.clear()
    yield
    server.hub.providers.clear()
    private.placements.clear()


def test_royalty_goes_into_the_buyer_rate_and_the_quote():
    state = {"gpu": LAPTOP, "wallet": WALLET, "models": [{"id": "ours-q4", "kind": "chat", "loaded": True}],
             "tariffs": [{"capability": "gpu.chat@v1", "unit": "per_m_out", "price": 0.10}]}
    body = {"model": "ours-q4", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 50}
    with TestClient(app) as c, ExitStack() as stack:
        _, pid, _ = connect(c, stack, state=state)
        plain = server._paid_quote(body)
        assert "publisher_wallet" not in plain and plain["rate_micro_usd"] == 111_111
        private.placements["pl-1"] = {"id": "pl-1", "model": "ours", "servedAs": "ours-q4", "provider": pid,
                                      "status": "ready", "publisher": {"wallet": PUBLISHER, "royaltyUsdPerMOut": 0.05}}
        quote = server._paid_quote(body)
        assert quote["rate_micro_usd"] == 166_667 and quote["provider_rate_micro_usd"] == 100_000
        assert quote["publisher_wallet"] == PUBLISHER and quote["publisher_rate_micro_usd"] == 50_000
        assert quote["provider_rate_micro_usd"] + quote["publisher_rate_micro_usd"] <= quote["rate_micro_usd"]
        private.placements["pl-1"]["status"] = "loading"  # not ready: no royalty, no surcharge
        assert server._paid_quote(body) == plain


def test_any_model_and_a_price_cap_choose_only_market_providers_within_it(monkeypatch, tmp_path):
    monkeypatch.setenv("DYNAMIS_TRUST_FILE", str(tmp_path / "trusted.json"))
    cheap = {"gpu": LAPTOP, "wallet": WALLET, "models": [{"id": "m1", "kind": "chat", "loaded": True}],
             "tariffs": [{"capability": "gpu.chat@v1", "unit": "per_m_out", "price": 0.10}]}
    dear = {**cheap, "models": [{"id": "m2", "kind": "chat", "loaded": True}],
            "tariffs": [{"capability": "gpu.chat@v1", "unit": "per_m_out", "price": 0.50}]}
    body = {"model": "any", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 512}
    with TestClient(app) as c, ExitStack() as stack:
        _, cheap_id, _ = connect(c, stack, state=cheap)
        _, dear_id, _ = connect(c, stack, state=dear)
        quote = server._paid_quote(body, max_rate=117_187)
        assert quote["provider"] == cheap_id and quote["model"] == "m1"
        with pytest.raises(server.HTTPException):
            server._paid_quote({**body, "model": "m2"}, max_rate=117_187)
        # A provider that serves only our own hub ("hub" access) is never sold to outside buyers.
        import json
        (tmp_path / "trusted.json").write_text(json.dumps({"providers": [], "access": {cheap_id: "hub"}}))
        with pytest.raises(server.HTTPException):
            server._paid_quote(body, max_rate=117_187)
        assert server._paid_quote(body)["provider"] == dear_id
