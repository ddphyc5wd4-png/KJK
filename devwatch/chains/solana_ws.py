"""Solana, flux temps réel : websocket logsSubscribe (Helius ou RPC public) et PumpPortal."""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Awaitable, Callable

import websockets

from .base import StreamHealth

log = logging.getLogger(__name__)

LogsCallback = Callable[[str, dict], Awaitable[None]]


class _Shard:
    """Une connexion websocket Helius qui surveille un groupe de wallets."""

    def __init__(self, idx: int, url: str, on_logs: LogsCallback):
        self.idx = idx
        self.url = url
        self.on_logs = on_logs
        self.wallets: set[str] = set()
        self.ws = None
        self._req_id = 0
        self._pending: dict[int, str] = {}      # id de requête -> wallet
        self._subs: dict[int, str] = {}         # id d'abonnement -> wallet
        self._wallet_sub: dict[str, int] = {}
        self._send_lock = asyncio.Lock()
        self._tasks: set[asyncio.Task] = set()
        self.task: asyncio.Task | None = None
        self.health = StreamHealth(f"Solana (connexion {idx})")

    async def _send(self, payload: dict):
        async with self._send_lock:
            if self.ws is not None:
                await self.ws.send(json.dumps(payload))

    async def subscribe(self, wallet: str):
        self._req_id += 1
        self._pending[self._req_id] = wallet
        await self._send({"jsonrpc": "2.0", "id": self._req_id, "method": "logsSubscribe",
                          "params": [{"mentions": [wallet]}, {"commitment": "confirmed"}]})

    async def unsubscribe(self, wallet: str):
        sub = self._wallet_sub.pop(wallet, None)
        if sub is not None:
            self._subs.pop(sub, None)
            self._req_id += 1
            await self._send({"jsonrpc": "2.0", "id": self._req_id,
                              "method": "logsUnsubscribe", "params": [sub]})

    async def run(self):
        delay = 1
        while True:
            try:
                async with websockets.connect(self.url, ping_interval=20, ping_timeout=20,
                                              max_size=2**22) as ws:
                    self.ws = ws
                    self._pending.clear()
                    self._subs.clear()
                    self._wallet_sub.clear()
                    for w in list(self.wallets):
                        await self.subscribe(w)
                    log.info("WS Solana #%d connecté (%d wallets)", self.idx, len(self.wallets))
                    self.health.ok()
                    delay = 1
                    async for raw in ws:
                        await self._handle(json.loads(raw))
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("WS Solana #%d déconnecté : %s — reconnexion dans %ds", self.idx, e, delay)
            finally:
                self.ws = None
                self.health.down()
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60)

    async def _handle(self, msg: dict):
        if "id" in msg and msg["id"] in self._pending:
            wallet = self._pending.pop(msg["id"])
            if "result" in msg and wallet in self.wallets:
                self._subs[msg["result"]] = wallet
                self._wallet_sub[wallet] = msg["result"]
            elif "error" in msg:
                log.error("Abonnement refusé pour %s : %s", wallet, msg["error"])
            return
        if msg.get("method") == "logsNotification":
            params = msg.get("params") or {}
            wallet = self._subs.get(params.get("subscription"))
            value = ((params.get("result") or {}).get("value")) or {}
            if wallet and value.get("signature"):
                # On garde une référence à la tâche : sinon Python peut la supprimer en cours de route
                # (la transaction ne serait alors jamais analysée, sans aucune erreur visible).
                task = asyncio.create_task(self._safe_callback(wallet, value))
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)

    async def _safe_callback(self, wallet: str, value: dict):
        try:
            await self.on_logs(wallet, value)
        except Exception:
            log.exception("Erreur pendant le traitement d'une transaction de %s", wallet)


class LogsWatcher:
    """Répartit les wallets surveillés sur plusieurs connexions websocket."""

    def __init__(self, ws_url: str, on_logs: LogsCallback, max_per_conn: int, max_conns: int):
        self.ws_url = ws_url
        self.on_logs = on_logs
        self.max_per_conn = max_per_conn
        self.max_conns = max_conns
        self.shards: list[_Shard] = []
        self.started = False

    def health(self) -> list[StreamHealth]:
        return [s.health for s in self.shards]

    @property
    def wallets(self) -> set[str]:
        return set().union(*(s.wallets for s in self.shards)) if self.shards else set()

    def _shard_for_new(self) -> _Shard | None:
        for s in self.shards:
            if len(s.wallets) < self.max_per_conn:
                return s
        if len(self.shards) < self.max_conns:
            s = _Shard(len(self.shards) + 1, self.ws_url, self.on_logs)
            self.shards.append(s)
            if self.started:
                s.task = asyncio.create_task(s.run())
            return s
        return None

    async def add(self, wallet: str) -> bool:
        if any(wallet in s.wallets for s in self.shards):
            return True
        shard = self._shard_for_new()
        if shard is None:
            log.error("Capacité de surveillance pleine : %s n'est pas surveillé "
                      "(augmente max_subscriptions_per_connection)", wallet)
            return False
        shard.wallets.add(wallet)
        if shard.ws is not None:
            await shard.subscribe(wallet)
        return True

    async def remove(self, wallet: str):
        for s in self.shards:
            if wallet in s.wallets:
                s.wallets.discard(wallet)
                await s.unsubscribe(wallet)

    def start(self):
        self.started = True
        for s in self.shards:
            if s.task is None:
                s.task = asyncio.create_task(s.run())

    async def stop(self):
        for s in self.shards:
            if s.task:
                s.task.cancel()


PUMPPORTAL_WS = "wss://pumpportal.fun/api/data"


async def run_pumpportal(on_create: Callable[[dict], Awaitable[None]], url: str = PUMPPORTAL_WS,
                         health=None, idle_timeout: float = 180,
                         on_migrate: Callable[[dict], Awaitable[None]] | None = None):
    """Créations de tokens pump.fun et letsbonk (et migrations pump.fun si on_migrate est donné).
    Une seule connexion, gratuite (PumpPortal demande de ne pas en ouvrir plusieurs).
    Si aucun message n'arrive pendant `idle_timeout` secondes, on se reconnecte : une connexion
    ouverte mais muette rendrait le bot « sourd » sans qu'il s'en rende compte."""
    delay = 1
    while True:
        try:
            async with websockets.connect(url, ping_interval=20, ping_timeout=20, open_timeout=15) as ws:
                await ws.send(json.dumps({"method": "subscribeNewToken"}))
                if on_migrate:
                    await ws.send(json.dumps({"method": "subscribeMigration"}))
                log.info("PumpPortal connecté")
                if health:
                    health.ok()
                delay = 1
                while True:
                    try:
                        raw = await asyncio.wait_for(ws.recv(), idle_timeout)
                    except asyncio.TimeoutError:
                        raise ConnectionError(f"aucun message depuis {idle_timeout:.0f} s") from None
                    if health:
                        health.ok()
                    try:
                        msg = json.loads(raw)
                    except ValueError:
                        continue
                    if msg.get("txType") == "migrate" and on_migrate and msg.get("mint"):
                        try:
                            await on_migrate(msg)
                        except Exception:
                            log.exception("Erreur pendant le traitement d'une migration PumpPortal")
                        continue
                    if msg.get("txType") == "create" and msg.get("mint") and msg.get("traderPublicKey"):
                        try:
                            await on_create(msg)
                        except Exception:
                            log.exception("Erreur pendant le traitement d'une création PumpPortal")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("PumpPortal déconnecté : %s — reconnexion dans %ds", e, delay)
        if health:
            health.down()
        await asyncio.sleep(delay)
        delay = min(delay * 2, 60)
