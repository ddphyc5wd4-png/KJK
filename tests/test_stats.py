import asyncio
import time

from devwatch.db import Database
from devwatch.stats import refresh_recent_aths

from .fixtures import DEV


class FakeGecko:
    def __init__(self, aths):
        self.aths = aths
        self.asked = []

    async def token_ath(self, mint):
        self.asked.append(mint)
        if mint not in self.aths:
            return None   # pas encore indexé par GeckoTerminal
        return {"name": mint.title(), "symbol": mint.upper(), "ath_usd": self.aths[mint], "mcap_usd": 1}


def test_refresh_fills_new_token_and_updates_dev_stats():
    db = Database(":memory:")
    db.upsert_dev(DEV, "Alice")
    now = time.time()
    db.upsert_dev_token(DEV, "old", created_at=now - 90 * 86400, ath_usd=2_000_000)  # vieux, ATH connu
    db.upsert_dev_token(DEV, "fresh", created_at=now - 3600)                         # alerté il y a 1 h
    db.upsert_dev_token(DEV, "notyet", created_at=now - 60)                          # pas encore indexé
    gecko = FakeGecko({"fresh": 3_500_000, "old": 9_999_999})

    n = asyncio.run(refresh_recent_aths(db, gecko, max_age_days=30, big_ath=1_000_000, max_tokens=50))

    assert n == 1
    assert "old" not in gecko.asked                     # trop vieux : pas re-vérifié
    toks = {r["mint"]: r for r in db.dev_tokens(DEV)}
    assert toks["fresh"]["ath_usd"] == 3_500_000 and toks["fresh"]["symbol"] == "FRESH"
    assert toks["notyet"]["ath_usd"] is None
    dev = db.get_dev(DEV)
    assert dev["tokens_created"] == 3 and dev["tokens_big"] == 2 and dev["max_ath_usd"] == 3_500_000


def test_ath_never_goes_down():
    db = Database(":memory:")
    db.upsert_dev(DEV)
    db.upsert_dev_token(DEV, "tok", created_at=time.time(), ath_usd=5_000_000)
    asyncio.run(refresh_recent_aths(db, FakeGecko({"tok": 1_000}), 30, 1_000_000, 50))
    assert db.dev_tokens(DEV)[0]["ath_usd"] == 5_000_000
