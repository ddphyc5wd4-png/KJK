"""Commande /qui : retrouver qui a lancé un token et dire si c'est un bon dev."""
import asyncio

from devwatch.chains.evm import EVM_CHAINS, EvmAdapter
from devwatch.core import DevWatch
from devwatch.db import Database
from devwatch.discovery import Verdict

from .fakes import FakeEvmAdapter, FakeTelegram, quick_settings
from .test_evm import FakeEvmRPC

DEV = "GoodDevAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
TOKEN = "TokenAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAApump"


class FakeSol(FakeEvmAdapter):
    name, label, family, native = "solana", "Solana", "solana", "SOL"
    geckoterminal_id = "solana"

    def __init__(self, creators):
        super().__init__()
        self.creators = creators

    async def pump_creators(self, mint):
        return self.creators


class FakeGecko:
    def __init__(self, dev=None):
        self.dev = dev

    async def token_developer(self, network, token):
        return self.dev

    async def token_ath(self, network, token):
        return {"name": "Chat", "symbol": "CAT", "ath_usd": 5e6, "mcap_usd": 2e6}


class FakeDiscovery:
    async def examine(self, wallet, seed=None):
        return Verdict(True, "bon dev", {"tokens": 4, "big": 3, "avg_ath": 2e6, "max_ath": 5e6,
                                         "rows": [{"token": "X", "symbol": "XX", "ath_usd": 5e6}]})


def make(adapters, gecko):
    app = DevWatch(quick_settings(), Database(":memory:"), FakeTelegram(), http=None, adapters=adapters,
                   gecko=gecko)
    app.discovery = FakeDiscovery()
    return app


def test_who_pump_token_good_dev_with_follow_button():
    app = make([FakeSol([DEV])], FakeGecko())
    text, buttons = asyncio.run(app.who_report(TOKEN))
    assert "Chat ($CAT)" in text and "ATH : 5,0 M$" in text
    assert DEV in text and "bon dev" in text and "XX (5,0 M$)" in text
    assert buttons == [[("➕ Suivre ce dev", f"adddev|{DEV}")]]
    # le bouton déclenche bien l'ajout
    assert "Ajouté" in asyncio.run(app.handle_command("/adddev", [DEV]))


def test_who_already_followed_and_two_creators():
    app = make([FakeSol([DEV, "DeclaredBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB"])], FakeGecko())
    app.db.upsert_dev(DEV, "Alice")
    text, buttons = asyncio.run(app.who_report(TOKEN))
    assert "Déjà suivi : Alice" in text and "Déployeur" in text and "Créateur déclaré" in text
    assert buttons[0] == [("📋 Fiche du dev", f"dev|{DEV}")]
    assert buttons[1][0][1].startswith("adddev|Declared")


def test_who_falls_back_to_geckoterminal_developer():
    app = make([FakeSol([])], FakeGecko(dev=DEV))
    text, _ = asyncio.run(app.who_report(TOKEN))
    assert DEV in text


def test_who_not_found():
    app = make([FakeSol([])], FakeGecko(dev=None))
    text, buttons = asyncio.run(app.who_report(TOKEN))
    assert "pas trouvé" in text and buttons == []


def test_evm_token_creator_found_on_chain():
    rpc = FakeEvmRPC(head=2000)
    token = "0x00000000000000000000000000000000000000f5"
    creator = "0x00000000000000000000000000000000000000c7"
    rpc.created_at = {token: 1990}
    rpc.blocks = {1990: [{"from": "0xother", "hash": "0xa"}, {"from": creator, "hash": "0xb"}]}
    rpc.receipts = {"0xa": {"logs": []}, "0xb": {"contractAddress": token, "logs": []}}
    orig = rpc.batch

    async def batch(calls):
        if calls and calls[0][0] == "eth_getTransactionReceipt":
            return [rpc.receipts.get(p[0]) for _, p in calls]
        return await orig(calls)
    rpc.batch = batch
    adapter = EvmAdapter(EVM_CHAINS["robinhood"], rpc, 0.02, 4)
    assert asyncio.run(adapter.token_creator(token)) == creator
    assert asyncio.run(adapter.token_creator("0x00000000000000000000000000000000000000ff")) is None   # pas un contrat
