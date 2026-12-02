"""Scénarios complets avec de fausses API (aucun appel réseau)."""
import asyncio

import pytest

from devwatch.app import DevWatch
from devwatch.config import Settings
from devwatch.db import Database
from devwatch.solana import CreditBudgetExceeded

from .fixtures import (CREATE_LOGS, DEV, MINT, NEW, NEW2, OTHER, SWAP_LOGS, TRANSFER_LOGS,
                       create_tx, pumpportal_create, transfer_tx)


class FakeTelegram:
    def __init__(self):
        self.sent: list[str] = []
        self.paused = False

    async def send(self, text, force=False):
        self.sent.append(text)
        return True


class FakeRPC:
    def __init__(self, txs=None, sig_counts=None, budget_exceeded=False):
        self.txs = txs or {}
        self.sig_counts = sig_counts or {}
        self.budget_exceeded = budget_exceeded
        self.calls = []

    async def get_transaction(self, sig, wait_s=6):
        self.calls.append(("tx", sig))
        if self.budget_exceeded:
            raise CreditBudgetExceeded("plafond journalier Helius atteint")
        return self.txs.get(sig)

    async def get_signatures(self, address, limit=1000, before=None):
        self.calls.append(("sigs", address))
        return [{"signature": f"s{i}"} for i in range(self.sig_counts.get(address, 1))][:limit]

    async def get_asset(self, mint):
        return {"content": {"metadata": {"name": "Via Helius", "symbol": "VH"}, "json_uri": ""}}


class FakeWatcher:
    def __init__(self):
        self.wallets = set()

    async def add(self, w):
        self.wallets.add(w)
        return True

    async def remove(self, w):
        self.wallets.discard(w)


class FakeHTTP:
    """Pas de réseau : les métadonnées sont injectées via monkeypatch."""


def make_app(rpc=None, **funding):
    s = Settings()
    s.pumpportal.enabled = False  # pas d'attente de 1,5 s dans les tests
    for k, v in funding.items():
        setattr(s.funding, k, v)
    db = Database(":memory:")
    db.upsert_dev(DEV, "Alice", "personnalite", "A lancé $BIG")
    db.upsert_dev_token(DEV, "OldMint1", "Big", "BIG", ath_usd=4_200_000)
    db.update_dev_stats(DEV, 10, 2, 900_000, 4_200_000)
    app = DevWatch(s, db, FakeTelegram(), FakeHTTP(), rpc=rpc, watcher=FakeWatcher())
    asyncio.run(app.sync_watcher())
    return app


@pytest.fixture(autouse=True)
def no_metadata(monkeypatch):
    async def fake_fetch(http, uri, timeout):
        return {"description": "Le meilleur chien <script>", "twitter": "https://x.com/schien",
                "website": "https://schien.xyz"}
    monkeypatch.setattr("devwatch.app.fetch_metadata", fake_fetch)


def logs(sig, lines):
    return {"signature": sig, "err": None, "logs": lines}


def run(coro):
    return asyncio.run(coro)


def drain(app):
    async def _wait():
        while app._tasks:
            await asyncio.gather(*list(app._tasks))
    return _wait()


# ---------------------------------------------------------------- financement

def test_dev_funds_fresh_wallet_creates_link_and_watches_it():
    rpc = FakeRPC(txs={"t1": transfer_tx(DEV, NEW, 2_500_000_000)}, sig_counts={NEW: 1})
    app = make_app(rpc)
    run(app.on_wallet_logs(DEV, logs("t1", TRANSFER_LOGS)))
    ident = app.identity(NEW)
    assert ident is not None and ident.root_dev == DEV and ident.hops == 1
    assert NEW in app.watcher.wallets
    assert len(app.tg.sent) == 1 and "vient de financer un wallet neuf" in app.tg.sent[0]


def test_old_wallet_is_not_linked():
    rpc = FakeRPC(txs={"t1": transfer_tx(DEV, OTHER)}, sig_counts={OTHER: 50})
    app = make_app(rpc)
    run(app.on_wallet_logs(DEV, logs("t1", TRANSFER_LOGS)))
    assert app.identity(OTHER) is None and app.tg.sent == []


def test_small_amount_is_ignored():
    rpc = FakeRPC(txs={"t1": transfer_tx(DEV, NEW, 10_000_000)})  # 0,01 SOL
    app = make_app(rpc)
    run(app.on_wallet_logs(DEV, logs("t1", TRANSFER_LOGS)))
    assert app.identity(NEW) is None


def test_ignored_destination():
    rpc = FakeRPC(txs={"t1": transfer_tx(DEV, NEW)})
    app = make_app(rpc, ignore_destinations=[NEW])
    run(app.on_wallet_logs(DEV, logs("t1", TRANSFER_LOGS)))
    assert app.identity(NEW) is None


def test_swap_does_not_even_fetch_transaction():
    rpc = FakeRPC()
    app = make_app(rpc)
    run(app.on_wallet_logs(DEV, logs("t1", SWAP_LOGS)))
    assert rpc.calls == []  # aucun crédit dépensé


def test_two_hops_then_stop():
    rpc = FakeRPC(txs={"t1": transfer_tx(DEV, NEW), "t2": transfer_tx(NEW, NEW2),
                       "t3": transfer_tx(NEW2, OTHER)}, sig_counts={NEW: 1, NEW2: 1, OTHER: 1})
    app = make_app(rpc, max_hops=2)
    run(app.on_wallet_logs(DEV, logs("t1", TRANSFER_LOGS)))
    run(app.on_wallet_logs(NEW, logs("t2", TRANSFER_LOGS)))
    run(app.on_wallet_logs(NEW2, logs("t3", TRANSFER_LOGS)))
    assert app.identity(NEW2).hops == 2 and app.identity(NEW2).root_dev == DEV
    assert app.identity(OTHER) is None  # 3e saut refusé


def test_budget_exceeded_warns_once():
    rpc = FakeRPC(budget_exceeded=True)
    app = make_app(rpc)
    run(app.on_wallet_logs(DEV, logs("t1", TRANSFER_LOGS)))
    run(app.on_wallet_logs(DEV, logs("t2", TRANSFER_LOGS)))
    assert len(app.tg.sent) == 1 and "plafond" in app.tg.sent[0]


# ---------------------------------------------------------------- créations

def test_unknown_creator_no_alert():
    app = make_app(FakeRPC())
    async def go():
        await app.on_pumpportal_create(pumpportal_create(creator=OTHER))
        await drain(app)
    run(go())
    assert app.tg.sent == []


def test_known_dev_creation_alert_pumpportal():
    app = make_app(FakeRPC())
    async def go():
        await app.on_pumpportal_create(pumpportal_create(creator=DEV))
        await drain(app)
    run(go())
    assert len(app.tg.sent) == 1
    msg = app.tg.sent[0]
    assert "Super Chien" in msg and "$SCHIEN" in msg and MINT in msg
    assert "Alice" in msg and "Personnalité connue" in msg
    assert "BIG (4,2 M$)" in msg
    assert "https://x.com/schien" in msg
    assert "&lt;script&gt;" in msg and "<script>" not in msg   # texte du créateur échappé
    assert "Nouveau wallet probable" not in msg


def test_new_wallet_creation_full_scenario_and_dedup():
    """Alice finance un wallet neuf, qui crée ensuite un token : l'alerte le relie à Alice.
    Le token est vu par PumpPortal ET par Helius : une seule alerte."""
    rpc = FakeRPC(txs={"t1": transfer_tx(DEV, NEW), "c1": create_tx(NEW, MINT)}, sig_counts={NEW: 1})
    app = make_app(rpc, notify_new_link=False)

    async def go():
        await app.on_wallet_logs(DEV, logs("t1", TRANSFER_LOGS))
        await app.on_pumpportal_create(pumpportal_create(creator=NEW))
        await drain(app)
        await app.on_wallet_logs(NEW, logs("c1", CREATE_LOGS))   # même token via Helius
    run(go())
    assert len(app.tg.sent) == 1
    msg = app.tg.sent[0]
    assert "Nouveau wallet probable de Alice" in msg
    assert "2,50 SOL" in msg and "1 saut" in msg
    assert app.db.count("alerts") == 1


def test_creation_via_helius_only():
    rpc = FakeRPC(txs={"c1": create_tx(DEV, MINT)})
    app = make_app(rpc)
    run(app.on_wallet_logs(DEV, logs("c1", CREATE_LOGS)))
    assert len(app.tg.sent) == 1 and "Via Helius" in app.tg.sent[0]


def test_creation_not_signed_by_watched_wallet_is_ignored():
    # Quelqu'un d'autre crée un token et mentionne le wallet du dev (ex. airdrop) : pas d'alerte
    rpc = FakeRPC(txs={"c1": create_tx(OTHER, MINT)})
    app = make_app(rpc)
    run(app.on_wallet_logs(DEV, logs("c1", CREATE_LOGS)))
    assert app.tg.sent == []


# ---------------------------------------------------------------- commandes

def test_commands_add_list_delete():
    app = make_app(FakeRPC())
    w = "7xKXtg2CW87d97TXJSDpbD5jBkheTqA83TZRuJosgAsU"
    r = run(app.handle_command("/addperso", [w, "Bob", "Célèbre"]))
    assert "Ajouté" in r and app.db.get_dev(w)["category"] == "personnalite"
    assert w in app.watcher.wallets
    assert "Bob Célèbre" in run(app.handle_command("/devs", []))
    assert "invalide" not in run(app.handle_command("/deldev", [w]))
    assert w not in app.watcher.wallets
    assert "Usage" in run(app.handle_command("/adddev", ["nimportequoi"]))


def test_pause_resume_and_status():
    app = make_app(FakeRPC())
    run(app.handle_command("/pause", []))
    assert app.tg.paused
    run(app.handle_command("/resume", []))
    assert not app.tg.paused
    assert "Devs suivis : 1" in run(app.handle_command("/status", []))
