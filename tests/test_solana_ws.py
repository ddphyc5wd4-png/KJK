"""Surveillance en direct des wallets Solana, contre un faux serveur websocket local qui imite
le vrai (logsSubscribe / logsNotification / logsUnsubscribe). Aucun accès à internet."""
import asyncio
import json

import websockets

from devwatch.chains.solana_ws import LogsWatcher


class FakeSolanaWS:
    """Imite un nœud Solana : accepte les abonnements et peut envoyer des notifications."""

    def __init__(self):
        self.conns = []            # connexions ouvertes
        self.subs = {}             # id d'abonnement -> (connexion, wallet)
        self.unsubscribed = []
        self.next_id = 100

    async def handler(self, ws):
        self.conns.append(ws)
        try:
            async for raw in ws:
                msg = json.loads(raw)
                if msg["method"] == "logsSubscribe":
                    self.next_id += 1
                    self.subs[self.next_id] = (ws, msg["params"][0]["mentions"][0])
                    await ws.send(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": self.next_id}))
                elif msg["method"] == "logsUnsubscribe":
                    self.unsubscribed.append(msg["params"][0])
                    self.subs.pop(msg["params"][0], None)
        except websockets.ConnectionClosed:
            pass

    def sub_of(self, wallet):
        return next((sid for sid, (_, w) in self.subs.items() if w == wallet), None)

    async def notify(self, wallet, signature):
        sid = self.sub_of(wallet)
        ws, _ = self.subs[sid]
        await ws.send(json.dumps({"jsonrpc": "2.0", "method": "logsNotification", "params": {
            "subscription": sid, "result": {"value": {"signature": signature, "err": None, "logs": []}}}}))


async def wait_for(cond, timeout=3):
    for _ in range(int(timeout / 0.02)):
        if cond():
            return True
        await asyncio.sleep(0.02)
    return False


def test_subscribe_notify_unsubscribe_and_resubscribe_after_disconnect():
    async def go():
        server = FakeSolanaWS()
        received = []

        async def on_logs(wallet, value):
            received.append((wallet, value["signature"]))

        async with websockets.serve(server.handler, "127.0.0.1", 0) as srv:
            url = f"ws://127.0.0.1:{srv.sockets[0].getsockname()[1]}"
            w = LogsWatcher(url, on_logs, max_per_conn=2, max_conns=2)
            await w.add("WalletA")
            await w.add("WalletB")
            await w.add("WalletC")                     # 3e wallet -> 2e connexion
            assert await w.add("WalletD")              # 4e : 2e connexion
            assert not await w.add("WalletE")          # capacité pleine : refusé proprement
            w.start()
            assert await wait_for(lambda: len(server.subs) == 4)
            assert len(server.conns) == 2

            # notification -> le bon wallet est appelé
            await server.notify("WalletC", "sig1")
            assert await wait_for(lambda: received == [("WalletC", "sig1")])

            # ajout en cours de route -> abonnement immédiat ; retrait -> désabonnement
            await w.remove("WalletA")
            assert await wait_for(lambda: len(server.unsubscribed) == 1)
            await w.add("WalletE")                     # la place libérée est réutilisée
            assert await wait_for(lambda: server.sub_of("WalletE") is not None)

            # coupure de connexion -> reconnexion et réabonnement automatiques
            for c in list(server.conns):
                await c.close()
            server.subs.clear()
            assert await wait_for(lambda: len(server.subs) == 4, timeout=6)
            assert {wl for _, wl in server.subs.values()} == {"WalletB", "WalletC", "WalletD", "WalletE"}
            await server.notify("WalletE", "sig2")
            assert await wait_for(lambda: ("WalletE", "sig2") in received)
            assert all(h.connected for h in w.health())
            await w.stop()
    asyncio.run(go())


def test_callback_error_does_not_break_the_stream():
    async def go():
        server = FakeSolanaWS()
        received = []

        async def on_logs(wallet, value):
            if value["signature"] == "bad":
                raise RuntimeError("bug simulé")
            received.append(value["signature"])

        async with websockets.serve(server.handler, "127.0.0.1", 0) as srv:
            w = LogsWatcher(f"ws://127.0.0.1:{srv.sockets[0].getsockname()[1]}", on_logs, 10, 1)
            await w.add("W1")
            w.start()
            assert await wait_for(lambda: server.sub_of("W1") is not None)
            await server.notify("W1", "bad")
            await server.notify("W1", "good")
            assert await wait_for(lambda: received == ["good"])
            await w.stop()
    asyncio.run(go())
