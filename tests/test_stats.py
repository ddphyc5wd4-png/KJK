import asyncio
import time

from devwatch.db import Database
from devwatch.stats import refresh_recent_aths, update_dev_history

from .fakes import FakeAdapter
from .fixtures import DEV

NETS = {"solana": "solana"}


class FakeGecko:
    def __init__(self, aths):
        self.aths = aths
        self.asked = []

    async def token_ath(self, network, token):
        self.asked.append((network, token))
        if token not in self.aths:
            return None   # pas encore indexé par GeckoTerminal
        return {"name": token.title(), "symbol": token.upper(), "ath_usd": self.aths[token], "mcap_usd": 1}


def test_refresh_fills_new_token_and_updates_dev_stats():
    db = Database(":memory:")
    db.upsert_dev(DEV, "Alice")
    now = time.time()
    db.upsert_dev_token("solana", DEV, "old", created_at=now - 90 * 86400, ath_usd=2_000_000)
    db.upsert_dev_token("solana", DEV, "fresh", created_at=now - 3600)
    db.upsert_dev_token("solana", DEV, "notyet", created_at=now - 60)
    gecko = FakeGecko({"fresh": 3_500_000, "old": 9_999_999})

    n = asyncio.run(refresh_recent_aths(db, gecko, NETS, max_age_days=30, big_ath=1_000_000, max_tokens=50))

    assert n == 1
    assert ("solana", "old") not in gecko.asked          # trop vieux : pas re-vérifié
    toks = {r["token"]: r for r in db.dev_tokens(DEV)}
    assert toks["fresh"]["ath_usd"] == 3_500_000 and toks["fresh"]["symbol"] == "FRESH"
    assert toks["notyet"]["ath_usd"] is None
    dev = db.get_dev(DEV)
    assert dev["tokens_created"] == 3 and dev["tokens_big"] == 2 and dev["max_ath_usd"] == 3_500_000


def test_ath_never_goes_down():
    db = Database(":memory:")
    db.upsert_dev(DEV)
    db.upsert_dev_token("solana", DEV, "tok", created_at=time.time(), ath_usd=5_000_000)
    asyncio.run(refresh_recent_aths(db, FakeGecko({"tok": 1_000}), NETS, 30, 1_000_000, 50))
    assert db.dev_tokens(DEV)[0]["ath_usd"] == 5_000_000


def test_history_uses_each_chain_network():
    class Creator(FakeAdapter):
        geckoterminal_id = "solana"

        async def find_created_tokens(self, wallet, max_tx):
            return [("TokAAA", 1.0), ("TokBBB", 2.0)]

    db = Database(":memory:")
    w = "BobDevQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQ"
    db.upsert_dev(w)
    gecko = FakeGecko({"TokAAA": 2_000_000})
    res = asyncio.run(update_dev_history(db, [Creator()], gecko, w, 100, 10, 1_000_000))
    assert res["tokens"] == 2 and res["big"] == 1
    assert ("solana", "TokAAA") in gecko.asked
