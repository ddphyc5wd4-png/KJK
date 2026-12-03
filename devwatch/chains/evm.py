"""Adaptateur EVM générique : Ethereum et Robinhood Chain (un réglage par chaîne).
Ajouter une autre chaîne EVM = une ligne dans EVM_CHAINS + une rubrique dans config.yaml."""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

from ..formatting import TokenInfo, short
from .base import ChainAdapter, StreamHealth
from .evm_tx import (SEL_BALANCE_OF, SEL_DECIMALS, SEL_NAME, SEL_SYMBOL, WEI, EvmRPC,
                     created_token_candidates, decode_abi_string, first_block_where, hex_int,
                     is_plain_transfer, may_create_contract)

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class EvmChainInfo:
    name: str
    label: str
    native: str
    chain_id: int
    dexscreener_id: str
    geckoterminal_id: str
    explorer: str            # "" si inconnu


# Vérifié le 2026-12-03 (chain ID renvoyé par les RPC, identifiants GeckoTerminal / DexScreener)
EVM_CHAINS = {
    "ethereum": EvmChainInfo("ethereum", "Ethereum", "ETH", 1, "ethereum", "eth", "https://etherscan.io"),
    "robinhood": EvmChainInfo("robinhood", "Robinhood Chain", "ETH", 4663, "robinhood", "robinhood",
                              "https://robinhoodchain.blockscout.com"),
}


class EvmAdapter(ChainAdapter):
    family = "evm"

    def __init__(self, info: EvmChainInfo, rpc: EvmRPC, min_funding: float, poll_s: float,
                 explorer: str | None = None):
        super().__init__()
        self.info = info
        self.name, self.label, self.native = info.name, info.label, info.native
        self.dexscreener_id, self.geckoterminal_id = info.dexscreener_id, info.geckoterminal_id
        self.explorer = (explorer if explorer is not None else info.explorer).rstrip("/")
        self.rpc = rpc
        self.min_funding = min_funding
        self.poll_s = poll_s
        self._watching: set[str] = set()
        self._nonce: dict[str, int] = {}
        self._last_head: int | None = None
        self._task: asyncio.Task | None = None
        self.activity_seen = 0      # transactions envoyées par des wallets surveillés
        self._health = StreamHealth(f"{info.label} (RPC)")
        self._pending_nonce: dict[str, int] = {}   # nonce relevé lors du contrôle « wallet neuf »
        self.polls = 0

    # ---------------------------------------------------------------- surveillance
    async def start(self):
        self._task = asyncio.create_task(self._loop())

    async def stop(self):
        if self._task:
            self._task.cancel()

    async def watch(self, wallet: str) -> bool:
        w = wallet.lower()
        self._watching.add(w)
        # Wallet tout juste relié : on connaît déjà son nonce (relevé par is_fresh). Ainsi, s'il crée
        # son token avant la vérification suivante, la transaction sera quand même retrouvée.
        if w in self._pending_nonce and w not in self._nonce:
            self._nonce[w] = self._pending_nonce.pop(w)
        return True

    def health(self) -> list[StreamHealth]:
        return [self._health] if self._watching else []

    async def unwatch(self, wallet: str):
        self._watching.discard(wallet.lower())
        self._nonce.pop(wallet.lower(), None)

    @property
    def watching(self) -> set[str]:
        return self._watching

    def status(self) -> str:
        return (f"{self.label} : {len(self._watching)} wallets surveillés, "
                f"{self.activity_seen} transactions détectées, {self.rpc.requests} requêtes RPC")

    async def _loop(self):
        delay = self.poll_s
        while True:
            try:
                await self.poll_once()
                self._health.ok()
                delay = self.poll_s
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self._health.down()
                log.warning("%s : vérification impossible (%s), nouvel essai dans %.0fs", self.label, e, delay)
                delay = min(delay * 2, 120)
            await asyncio.sleep(delay)

    async def poll_once(self):
        """Une vérification : le nonce de tous les wallets surveillés, en une requête groupée."""
        self.polls += 1
        if not self._watching:
            return
        head = await self.rpc.block_number()
        wallets = sorted(self._watching)
        nonces = await self.rpc.batch([("eth_getTransactionCount", [w, hex(head)]) for w in wallets])
        lo = self._last_head if self._last_head is not None else head
        for w, n in zip(wallets, nonces):
            if n is None:
                continue
            n = hex_int(n)
            prev = self._nonce.get(w)
            self._nonce[w] = n
            if prev is not None and n > prev:
                self.core.spawn(self._safe(self.handle_activity(w, prev, n, lo, head)))
        self._last_head = head

    async def _safe(self, coro):
        try:
            await coro
        except Exception:
            log.exception("%s : erreur pendant l'analyse d'une transaction", self.label)

    async def handle_activity(self, wallet: str, prev_nonce: int, new_nonce: int, lo: int, hi: int):
        """Le wallet a envoyé (new_nonce - prev_nonce) transaction(s) entre les blocs lo et hi."""
        k, start, seen = prev_nonce, lo, set()
        while k < new_nonce:
            async def above(b: int, target: int = k) -> bool:
                return await self.rpc.nonce(wallet, b) > target

            b = await first_block_where(above, start, hi)
            if b is None:
                log.warning("%s : transaction de %s introuvable entre les blocs %d et %d",
                            self.label, wallet, start, hi)
                return
            block = await self.rpc.block(b) or {}
            for tx in block.get("transactions") or []:
                if (tx.get("from") or "").lower() == wallet and tx["hash"] not in seen:
                    seen.add(tx["hash"])
                    self.activity_seen += 1
                    await self.process_tx(wallet, tx, b)
            k, start = await self.rpc.nonce(wallet, b), b

    async def process_tx(self, wallet: str, tx: dict, block_number: int):
        if is_plain_transfer(tx):
            dest = tx["to"].lower()
            if await self.rpc.code(dest) == "0x":   # un wallet, pas un contrat
                await self.core.on_funding(self.name, wallet, dest, hex_int(tx["value"]) / WEI, tx["hash"])
            return
        if not may_create_contract(tx):
            return
        receipt = await self.rpc.receipt(tx["hash"])
        if not receipt or hex_int(receipt.get("status")) != 1:
            return
        for addr in created_token_candidates(receipt):
            if await self.rpc.code(addr, block_number - 1) != "0x":
                continue  # le contrat existait déjà : ce n'est pas une création
            info = await self.read_token(addr)
            if info is None:
                continue  # pas un token ERC-20
            ident = self.core.identity(self.name, wallet)
            if ident is None:
                return
            platform = "déploiement direct" if not tx.get("to") else f"via le contrat {short(tx['to'])}"
            await self.core.on_creation(ident, TokenInfo(
                chain=self.name, token=addr, creator=wallet, name=info["name"], symbol=info["symbol"],
                platform=platform, tx_id=tx["hash"], source="rpc", native=self.native))

    async def token_creator(self, token: str, windows: tuple[int, ...] = (500, 5000, 50000)) -> str | None:
        """Wallet qui a créé un token RÉCENT : on cherche le bloc où son contrat apparaît, puis la
        transaction qui l'a créé. Limité à l'historique gardé par le RPC (court sur les RPC publics)."""
        token = token.lower()
        head = await self.rpc.block_number()
        if await self.rpc.code(token) == "0x":
            return None                       # pas un contrat
        block = None
        for back in windows:
            lo = max(0, head - back)
            try:
                if await self.rpc.code(token, lo) != "0x":
                    continue                  # existait déjà : on cherche plus loin
            except RuntimeError:
                return None                   # historique indisponible aussi loin

            async def exists(b: int) -> bool:
                return await self.rpc.code(token, b) != "0x"
            try:
                block = await first_block_where(exists, lo, head)
            except RuntimeError:
                return None
            break
        if block is None:
            return None
        blk = await self.rpc.block(block) or {}
        txs = blk.get("transactions") or []
        receipts = await self.rpc.batch([("eth_getTransactionReceipt", [t["hash"]]) for t in txs])
        for t, rc in zip(txs, receipts):
            if rc and token in created_token_candidates(rc):
                return (t.get("from") or "").lower() or None
        return None

    async def read_token(self, address: str) -> dict | None:
        name, symbol, decimals = await self.rpc.batch([
            ("eth_call", [{"to": address, "data": SEL_NAME}, "latest"]),
            ("eth_call", [{"to": address, "data": SEL_SYMBOL}, "latest"]),
            ("eth_call", [{"to": address, "data": SEL_DECIMALS}, "latest"])])
        if not symbol or decimals in (None, "0x"):
            return None
        return {"name": decode_abi_string(name), "symbol": decode_abi_string(symbol),
                "decimals": hex_int(decimals)}

    # ---------------------------------------------------------------- requêtes
    async def is_fresh(self, wallet: str, max_transactions: int) -> bool | None:
        try:
            n, code = await self.rpc.batch([("eth_getTransactionCount", [wallet, "latest"]),
                                            ("eth_getCode", [wallet, "latest"])])
        except Exception as e:
            log.info("%s : fraîcheur de %s inconnue (%s)", self.label, wallet, e)
            return None
        if n is None or code is None:
            return None
        fresh = code == "0x" and hex_int(n) <= max_transactions
        if fresh:
            self._pending_nonce[wallet.lower()] = hex_int(n)
        return fresh

    async def token_balance(self, owner: str, token: str) -> float | None:
        data = SEL_BALANCE_OF + owner.lower().replace("0x", "").rjust(64, "0")
        bal, dec = await self.rpc.batch([("eth_call", [{"to": token, "data": data}, "latest"]),
                                         ("eth_call", [{"to": token, "data": SEL_DECIMALS}, "latest"])])
        if bal is None:
            return None
        return hex_int(bal) / 10 ** (hex_int(dec) if dec else 18)

    # ---------------------------------------------------------------- liens
    def token_links(self, token: str) -> list[tuple[str, str]]:
        links = [("DexScreener", f"https://dexscreener.com/{self.dexscreener_id}/{token}"),
                 ("GeckoTerminal", f"https://www.geckoterminal.com/{self.geckoterminal_id}/tokens/{token}")]
        if self.explorer:
            links.append(("Explorateur", f"{self.explorer}/token/{token}"))
        return links

    def address_url(self, address: str) -> str | None:
        return f"{self.explorer}/address/{address}" if self.explorer else None

    def tx_url(self, tx_id: str) -> str | None:
        return f"{self.explorer}/tx/{tx_id}" if self.explorer else None
