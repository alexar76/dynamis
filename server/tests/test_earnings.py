"""Provider earnings page: the relay passes four fixed calls to ModelMarket and keeps nothing."""
import json

from fastapi.testclient import TestClient

from dynamis_server import earnings
from dynamis_server.app import app

WALLET = "0x" + "ab" * 20


def test_earnings_calls_pass_only_their_fields_and_key(monkeypatch):
    seen = []

    def call(method, path, body=None, key=""):
        seen.append((method, path, body, key))
        if path == "/dynamis/stats":
            return 200, json.dumps({"paid_calls": 3, "buyers_paid_usd": 0.0001,
                                    "providers_credited_usd": 0.00009}).encode()
        return 200, json.dumps({"ok": True}).encode()

    monkeypatch.setattr(earnings, "_call", call)
    monkeypatch.setattr(earnings, "_totals", (0.0, b""))
    with TestClient(app) as c:
        page = c.get("/earnings")
        assert page.status_code == 200 and "connect-src 'self'" in page.headers["content-security-policy"]
        assert c.get("/earnings.js").status_code == 200
        assert c.get("/v1/earnings/message", params={"wallet": "nope"}).status_code == 400
        assert c.get("/v1/earnings/message", params={"wallet": WALLET}).json() == {"ok": True}
        signed = {"wallet": WALLET, "issued_at": 1, "signature": "0x" + "1" * 130, "extra": "dropped"}
        assert c.post("/v1/earnings/key", json=signed).status_code == 200
        assert c.get("/v1/earnings/account").status_code == 401
        key = {"X-API-Key": "aimk_test"}
        assert c.get("/v1/earnings/account", headers=key).status_code == 200
        terms = {"request_id": "r" * 20, "amount_usdc": "0.1", "recipient": WALLET, "api": "x"}
        assert c.post("/v1/earnings/withdraw/quote", headers=key, json=terms).status_code == 200
        assert c.post("/v1/earnings/withdraw", headers=key, json={**terms, "issued_at": 1, "signature": "s"}).status_code == 200
        totals = c.get("/v1/market/totals")
        assert totals.json()["paid_calls"] == 3 and totals.headers["access-control-allow-origin"] == "*"
        c.get("/v1/market/totals")
        assert "/earnings" in c.get("/sitemap.xml").text
    assert seen[0] == ("GET", f"/dynamis/provider/key/message?wallet={WALLET}", None, "")
    assert seen[1] == ("POST", "/dynamis/provider/key", {"wallet": WALLET, "issued_at": 1,
                                                          "signature": "0x" + "1" * 130}, "")
    assert seen[2] == ("GET", "/account/withdrawals?limit=20", None, "aimk_test")
    assert seen[3][2] == {"request_id": "r" * 20, "amount_usdc": "0.1", "recipient": WALLET}
    assert seen[4][2]["signature"] == "s" and "api" not in seen[4][2]
    assert [s[1] for s in seen].count("/dynamis/stats") == 1  # cached
