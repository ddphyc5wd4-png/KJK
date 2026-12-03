"""Adaptateur EVM : fonctions pures (avec de vraies transactions)
et scénarios complets avec un faux RPC (aucun appel réseau)."""
import asyncio

from devwatch.chains.evm import EVM_CHAINS, EvmAdapter
from devwatch.chains.evm_tx import (created_token_candidates, decode_abi_string, first_block_where,
                                    is_plain_transfer, may_create_contract)
from devwatch.config import Settings
from devwatch.core import DevWatch
from devwatch.db import Database

from .fakes import FakeTelegram, drain
from .fixtures import load_real

DEV = "0x00000000000000000000000000000000000000d1"
NEW = "0x00000000000000000000000000000000000000a1"
OLD = "0x00000000000000000000000000000000000000b1"
CONTRACT = "0x00000000000000000000000000000000000000c1"


# ---------------------------------------------------------------- vraies données

def test_real_launchpad_creation():
    """Vraie création via un launchpad (relevée sur une L2 Arbitrum Orbit, même mécanique partout)."""
    real = load_real("real_evm_create_launchpad")
    assert real["tx"]["to"]                                  # appel d'un launchpad, pas un déploiement direct
    assert may_create_contract(real["tx"])
    assert real["token"] in created_token_candidates(real["receipt"])
    assert decode_abi_string(real["symbol_ret"])


def test_real_direct_deploy_on_robinhood():
    real = load_real("real_evm_create_robinhood")
    assert real["tx"]["to"] is None
    assert created_token_candidates(real["receipt"])[0] == real["token"]
    assert decode_abi_string(real["name_ret"]) == "MRV"
    assert decode_abi_string(real["symbol_ret"]) == "Minerva"


def test_decode_bytes32_symbol():
    # Anciens tokens (ex. MKR) : symbol() renvoie un bytes32
    assert decode_abi_string("0x" + b"MKR".hex().ljust(64, "0")) == "MKR"
    assert decode_abi_string("0x") == ""


def test_tx_kinds():
    assert is_plain_transfer({"to": NEW, "value": "0x1", "input": "0x"})
    assert not is_plain_transfer({"to": NEW, "value": "0x0", "input": "0x"})
    assert not is_plain_transfer({"to": NEW, "value": "0x1", "input": "0xa9059cbb"})
    assert may_create_contract({"to": None, "input": "0x60806040"})


def test_binary_search():
    async def pred(b):
        return b >= 137
    assert asyncio.run(first_block_where(pred, 100, 200)) == 137
    assert asyncio.run(first_block_where(pred, 100, 120)) is None


# ---------------------------------------------------------------- faux RPC

class FakeEvmRPC:
    """Chaîne simulée : le wallet DEV envoie des transactions à certains blocs."""
    def __init__(self, head=1000):
        self.head = head
        self.dev_nonce_at = {}            # bloc -> nonce de DEV à partir de ce bloc
        self.blocks = {}                  # bloc -> liste de transactions
        self.receipts = {}
        self.codes = {}                   # (adresse, bloc ou "latest") -> code
        self.created_at = {}              # adresse -> bloc de création
        self.nonces_latest = {}
        self.tokens = {}                  # adresse -> (name, symbol)
        self.requests = 0

    def _dev_nonce(self, block):
        n = 0
        for b, v in sorted(self.dev_nonce_at.items()):
            if block >= b:
                n = v
        return n

    async def block_number(self):
        return self.head

    async def nonce(self, address, block="latest"):
        if address == DEV:
            return self._dev_nonce(self.head if block == "latest" else block)
        return self.nonces_latest.get(address, 0)

    async def code(self, address, block="latest"):
        if address in self.created_at:
            b = self.head if block == "latest" else block
            return "0x6080" if b >= self.created_at[address] else "0x"
        return "0x6080" if address == CONTRACT else "0x"

    async def block(self, number):
        return {"transactions": self.blocks.get(number, [])}

    async def receipt(self, h):
        return self.receipts.get(h)

    async def batch(self, calls):
        out = []
        for m, p in calls:
            if m == "eth_getTransactionCount":
                out.append(hex(await self.nonce(p[0], int(p[1], 16) if p[1] != "latest" else "latest")))
            elif m == "eth_getCode":
                out.append(await self.code(p[0]))
            elif m == "eth_call":
                to, data = p[0]["to"], p[0]["data"]
                if to not in self.tokens:
                    out.append(None)
                    continue
                name, symbol = self.tokens[to]
                def enc(s):
                    return "0x" + (32).to_bytes(32, "big").hex() + len(s).to_bytes(32, "big").hex() \
                                    + s.encode().hex().ljust(64, "0")
                out.append({"0x06fdde03": enc(name), "0x95d89b41": enc(symbol),
                            "0x313ce567": "0x" + "12".rjust(64, "0")}.get(data, "0x" + "0" * 64))
        return out


def make(rpc):
    db = Database(":memory:")
    db.upsert_dev(DEV, "Bob", "dev")
    adapter = EvmAdapter(EVM_CHAINS["robinhood"], rpc, min_funding=0.02, poll_s=4)
    app = DevWatch(Settings(), db, FakeTelegram(), http=None, adapters=[adapter])
    asyncio.run(app.sync_watchers())
    return app, adapter


def run_polls(app, adapter, rpc, heads):
    async def go():
        for h in heads:
            rpc.head = h
            await adapter.poll_once()
            await drain(app)
    asyncio.run(go())


def test_funding_detected_by_nonce_and_binary_search():
    rpc = FakeEvmRPC()
    rpc.dev_nonce_at = {0: 5, 1037: 6, 1050: 7}
    rpc.blocks = {1037: [{"from": DEV, "hash": "0xf1", "to": NEW, "value": hex(5 * 10 ** 16), "input": "0x"}],
                  1050: [{"from": DEV, "hash": "0xf2", "to": OLD, "value": hex(10 ** 18), "input": "0x"}]}
    rpc.nonces_latest = {NEW: 0, OLD: 40}
    app, adapter = make(rpc)
    run_polls(app, adapter, rpc, [1000, 1060])     # 1er relevé = référence ; puis 2 transactions
    assert adapter.activity_seen == 2
    ident = app.identity("robinhood", NEW)
    assert ident is not None and ident.root_dev == DEV and ident.amount == 0.05
    assert app.identity("robinhood", OLD) is None          # wallet déjà utilisé
    assert NEW in adapter.watching
    assert "0,05 ETH" in app.tg.sent[0] and "Robinhood Chain" in app.tg.sent[0]


def test_creation_via_launchpad_detected():
    rpc = FakeEvmRPC()
    token = "0x00000000000000000000000000000000000000e1"
    rpc.dev_nonce_at = {0: 1, 1020: 2}
    rpc.blocks = {1020: [{"from": DEV, "hash": "0xc1", "to": CONTRACT, "value": "0x0", "input": "0xabcdef"}]}
    rpc.receipts = {"0xc1": {"status": "0x1", "contractAddress": None, "logs": [
        {"address": token, "topics": ["0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef",
                                      "0x" + "0" * 64, "0x" + "0" * 24 + DEV[2:]]}]}}
    rpc.created_at = {token: 1020}
    rpc.tokens = {token: ("Chien Robin", "RDOG")}
    app, adapter = make(rpc)
    run_polls(app, adapter, rpc, [1000, 1030])
    assert len(app.tg.sent) == 1
    msg = app.tg.sent[0]
    assert "Chien Robin" in msg and "$RDOG" in msg and "Robinhood Chain" in msg
    assert "robinhoodchain.blockscout.com/token/" + token in msg


def test_existing_token_transfer_is_not_a_creation():
    """Un mint sur un token qui existait déjà (pas créé dans ce bloc) : pas d'alerte."""
    rpc = FakeEvmRPC()
    token = "0x00000000000000000000000000000000000000e2"
    rpc.dev_nonce_at = {0: 1, 1020: 2}
    rpc.blocks = {1020: [{"from": DEV, "hash": "0xc2", "to": token, "value": "0x0", "input": "0x40c10f19"}]}
    rpc.receipts = {"0xc2": {"status": "0x1", "logs": [
        {"address": token, "topics": ["0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef",
                                      "0x" + "0" * 64, "0x" + "0" * 64]}]}}
    rpc.created_at = {token: 500}
    rpc.tokens = {token: ("Vieux", "OLD")}
    app, adapter = make(rpc)
    run_polls(app, adapter, rpc, [1000, 1030])
    assert app.tg.sent == []


def test_links_without_explorer():
    adapter = EvmAdapter(EVM_CHAINS["ethereum"], FakeEvmRPC(), 0.02, 6, explorer="")
    assert [n for n, _ in adapter.token_links("0xabc")] == ["DexScreener", "GeckoTerminal"]
    assert adapter.tx_url("0x1") is None
    eth = EvmAdapter(EVM_CHAINS["ethereum"], FakeEvmRPC(), 0.02, 6)
    assert eth.tx_url("0x1") == "https://etherscan.io/tx/0x1"
