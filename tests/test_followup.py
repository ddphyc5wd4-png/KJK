import asyncio

from devwatch.config import FollowupCfg, Settings
from devwatch.core import DevWatch
from devwatch.db import Database
from devwatch.followup import FollowUp, dev_sell_event, price_events

from .fakes import FakeAdapter, FakeTelegram

MULTS = [2, 5, 10]


# ---------------------------------------------------------------- décisions (fonctions pures)

def test_multiples_announced_once_each():
    ev = price_events(10_000, 10_000, 21_000, 0, False, MULTS, 80)
    assert ev["multiple"] == 2
    ev = price_events(10_000, 21_000, 25_000, 2, False, MULTS, 80)
    assert ev["multiple"] is None                # ×2 déjà annoncé
    ev = price_events(10_000, 25_000, 120_000, 2, False, MULTS, 80)
    assert ev["multiple"] == 10                  # saut direct : on annonce le plus haut palier


def test_no_reference_mcap_uses_first_observation():
    ev = price_events(None, None, 50_000, 0, False, MULTS, 80)
    assert ev["ref"] == 50_000 and ev["multiple"] is None


def test_collapse_from_peak():
    ev = price_events(10_000, 100_000, 15_000, 5, False, MULTS, 80)
    assert ev["collapse"] == 85.0
    assert price_events(10_000, 100_000, 15_000, 5, True, MULTS, 80)["collapse"] is None  # déjà dit
    assert price_events(10_000, 100_000, 30_000, 5, False, MULTS, 80)["collapse"] is None


def test_dev_sell_levels():
    assert dev_sell_event(1000, 800, 0, [50, 95]) is None
    assert dev_sell_event(1000, 400, 0, [50, 95]) == 50
    assert dev_sell_event(1000, 400, 50, [50, 95]) is None
    assert dev_sell_event(1000, 10, 50, [50, 95]) == 95
    assert dev_sell_event(0, 0, 0, [50, 95]) is None        # le dev n'avait rien acheté


# ---------------------------------------------------------------- boucle complète avec fausses API

class FakeDS:
    def __init__(self):
        self.mcap = {}

    async def tokens(self, chain_id, tokens):
        return {t: {"mcap_usd": self.mcap[t], "liquidity_usd": 1, "price_usd": 1}
                for t in tokens if t in self.mcap}


class BalanceAdapter(FakeAdapter):
    def __init__(self):
        super().__init__()
        self.balance = 1000.0

    async def token_balance(self, owner, token):
        return self.balance


def test_followup_end_to_end():
    db = Database(":memory:")
    adapter = BalanceAdapter()
    app = DevWatch(Settings(), db, FakeTelegram(), http=None, adapters=[adapter])
    db.claim_alert("solana", "TokDOGXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXX", "NewWaLLetRRRRRRRRRRRRRRRRRRRRRRRRRRRRRRRRRRR", "BobDevQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQ", "rpc")
    db.finish_alert("solana", "TokDOGXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXX", "Chien", "DOG", "msg", 10_000, track_days=7)
    ds = FakeDS()
    fu = FollowUp(app, ds, FollowupCfg())

    async def go():
        ds.mcap["TokDOGXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXX"] = 25_000
        await fu.check_prices_once()          # ×2
        await fu.check_dev_balances_once()    # 1er relevé = référence
        adapter.balance = 300.0
        await fu.check_dev_balances_once()    # 70 % vendus -> palier 50
        ds.mcap["TokDOGXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXX"] = 3_000
        await fu.check_prices_once()          # −88 % depuis le plus haut
        await fu.check_prices_once()          # rien de nouveau
    asyncio.run(go())
    sent = app.tg.sent
    assert len(sent) == 3
    assert "×2" in sent[0] and "DOG" in sent[0]
    assert "le dev <b>a vendu 70 %</b>" in sent[1]
    assert "−88 %" in sent[2]


def test_no_free_x10_from_tiny_mcap():
    """Cas réel : un token alerté à 2 k$ « fait ×10 » en 30 s. On compte depuis au moins 10 k$."""
    ev = price_events(2_000, 2_000, 21_000, 0, False, MULTS, 80, min_ref=10_000)
    assert ev["multiple"] == 2 and ev["ref"] == 2_000
    assert price_events(2_000, 2_000, 15_000, 0, False, MULTS, 80, min_ref=10_000)["multiple"] is None


def test_no_collapse_alarm_for_tiny_tokens():
    """Cas réel : « −85 % » de 2 k$ à 290 $ = bruit. Seulement si le token a atteint 10 k$."""
    assert price_events(2_000, 2_000, 290, 0, False, MULTS, 80, min_ref=10_000)["collapse"] is None
    assert price_events(2_000, 50_000, 5_000, 0, False, MULTS, 80, min_ref=10_000)["collapse"] == 90.0
