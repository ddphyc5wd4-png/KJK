import asyncio
import json

from devwatch.chains.solana_pda import (b58decode, b58encode, parse_bonding_curve_creator,
                                       parse_bonding_curve_creators, pump_bonding_curve)
from devwatch.config import DiscoveryCfg, Settings
from devwatch.core import DevWatch
from devwatch.db import Database
from devwatch.discovery import Discovery, judge

from .fakes import FakeTelegram, FakeWatcher
from .fixtures import load_real


# ---------------------------------------------------------------- adresses pump.fun (données réelles)

def test_base58_roundtrip():
    for a in ("2QNF42pZwfi8pJV3KRNBZDUDm4v4QtkVy61eBYCVPjS5", "11111111111111111111111111111111"):
        assert b58encode(b58decode(a)) == a


def test_real_bonding_curve_address():
    # Même adresse que la "pair pumpfun" donnée par DexScreener pour ce token
    assert pump_bonding_curve("2QNF42pZwfi8pJV3KRNBZDUDm4v4QtkVy61eBYCVPjS5") == \
        "5CHqYWQzjohoVDhVNfFgD3yu8bi3UoW8S5YqgY3BoNbg"


def test_real_bonding_curve_creators():
    """Cas réel où le créateur déclaré (frais) n'est pas le wallet qui a signé la création."""
    real = load_real("real_bonding_curve")
    c = parse_bonding_curve_creators(real["data"])
    assert c["deployer"] == real["creator"] == "dtrzJPj7yDdvm6eRqBAgxsK2sMJeD9HhBEBB3XMedXy"
    assert c["declared"] == "8nmirmTYS3ZPUrGy57K1JoFP2KDz7pcB6GmqmvpvTcHK"
    assert parse_bonding_curve_creator(real["data"]) == real["creator"]


# ---------------------------------------------------------------- décision

def test_judge():
    good = {"tokens": 5, "big": 3, "avg_ath": 900_000, "max_ath": 4e6}
    assert judge(good, 5, 2, 300_000, 30).ok
    assert "robot" in judge(good, 200, 2, 300_000, 30).reason
    assert not judge({**good, "big": 1}, 5, 2, 300_000, 30).ok
    assert not judge({**good, "avg_ath": 100_000}, 5, 2, 300_000, 30).ok


# ---------------------------------------------------------------- passage complet avec fausses API

GOOD = "GoodDevAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
BOT = "BotDevBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB"
MEH = "MehDevCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCC"


class FakeGecko:
    async def pools(self, network, path, page=1, **params):
        if page > 1:
            return []
        return [
            {"token": "SEED1", "name": "Big1", "dex": "pumpswap", "mcap_usd": 5e6},
            {"token": "SEED2", "name": "Big2", "dex": "pumpswap", "mcap_usd": 3e6},
            {"token": "SMALL", "name": "Small", "dex": "pumpswap", "mcap_usd": 2e5},     # trop petit
            {"token": "RAY", "name": "Ray", "dex": "raydium", "mcap_usd": 9e6},          # pas pump.fun
        ]

    async def token_ath(self, network, token):
        aths = {"SEED1": 8e6, "OLD1": 2e6, "OLD2": 1e5, "SEED2": 3e6}
        return {"name": token, "symbol": token, "ath_usd": aths.get(token)} if token in aths else None


class FakeSol:
    name = "solana"
    family = "solana"
    label = "Solana"
    watching = set()

    def __init__(self):
        self.calls = []

    def bind(self, core):
        pass

    async def watch(self, w):
        return True

    async def unwatch(self, w):
        pass

    async def pump_creators(self, mint):
        return {"SEED1": [GOOD, BOT], "SEED2": [MEH]}.get(mint, [])

    async def find_created_tokens(self, wallet, max_tx):
        self.calls.append(wallet)
        if wallet == GOOD:
            return [("OLD1", 1.0), ("OLD2", 2.0)]       # SEED1 trop ancien : absent de l'historique
        if wallet == BOT:
            return [(f"T{i}", None) for i in range(100)]
        return []


def make(auto_add=True):
    s = Settings()
    s.discovery.auto_add = auto_add
    db = Database(":memory:")
    sol = FakeSol()
    app = DevWatch(s, db, FakeTelegram(), http=None, adapters=[sol])
    d = Discovery(app, sol, FakeGecko(), s.discovery, s.stats.big_ath_usd, max_tx=1000)
    return app, d, sol


def test_discovery_finds_good_dev_and_skips_bot():
    app, d, sol = make()
    found = asyncio.run(d.run_once())
    assert found == [GOOD]
    dev = app.db.get_dev(GOOD)
    assert dev["category"] == "auto" and dev["tokens_big"] == 2          # SEED1 (8 M$) + OLD1 (2 M$)
    assert {r["token"] for r in app.db.dev_tokens(GOOD)} == {"SEED1", "OLD1", "OLD2"}
    assert app.db.get_dev(BOT) is None and app.db.get_dev(MEH) is None
    assert "robot" in json.loads(app.db.kv_get(f"discovery:{BOT}"))["reason"]
    assert any("Nouveau bon dev découvert" in m for m in app.tg.sent)
    # Deuxième passage : personne n'est réexaminé
    sol.calls.clear()
    assert asyncio.run(d.run_once()) == [] and sol.calls == []


def test_discovery_propose_only():
    app, d, _ = make(auto_add=False)
    assert asyncio.run(d.run_once()) == [GOOD]
    assert app.db.get_dev(GOOD) is None
    assert any("/adddev" in m for m in app.tg.sent)
