"""Migrations pump.fun (bonding curve terminée) : suivi des tokens alertés et découverte en direct."""
import asyncio
import base64
import json

import websockets

from devwatch.chains.solana import SolanaAdapter
from devwatch.chains.solana_pda import PUMP_PROGRAM, b58decode, pump_bonding_curve
from devwatch.chains.solana_ws import run_pumpportal
from devwatch.core import DevWatch
from devwatch.db import Database
from devwatch.discovery import Discovery

from .fakes import FakeRPC, FakeTelegram, FakeWatcher, drain, quick_settings

DEV = "DEVwaLLetAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
NEWDEV = "GradDevBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB"
MINTS = [f"Grad{c}MintCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCpump" for c in "ABCDE"]


def bc_account(deployer, declared, complete=True):
    raw = bytearray(206)
    raw[48] = 1 if complete else 0
    raw[49:81] = b58decode(declared)
    raw[174:206] = b58decode(deployer)
    return {"owner": PUMP_PROGRAM, "data": [base64.b64encode(bytes(raw)).decode(), "base64"]}


def make(discovery=None):
    s = quick_settings()
    db = Database(":memory:")
    db.upsert_dev(DEV, "Alice")
    rpc = FakeRPC()
    sol = SolanaAdapter(rpc, pumpportal=False, watcher=FakeWatcher())
    app = DevWatch(s, db, FakeTelegram(), http=None, adapters=[sol])
    app.discovery = discovery
    asyncio.run(app.sync_watchers())
    return app, sol, rpc


# ---------------------------------------------------------------- flux PumpPortal

def test_pumpportal_subscribes_to_both_and_dispatches():
    received = {"create": [], "migrate": []}
    subs = []

    async def server(ws):
        subs.append(json.loads(await ws.recv())["method"])
        subs.append(json.loads(await ws.recv())["method"])
        await ws.send(json.dumps({"txType": "create", "mint": "M1", "traderPublicKey": "T1"}))
        await ws.send(json.dumps({"txType": "migrate", "mint": "M2", "pool": "pump-amm"}))
        await ws.wait_closed()

    async def go():
        async with websockets.serve(server, "127.0.0.1", 0) as srv:
            url = f"ws://127.0.0.1:{srv.sockets[0].getsockname()[1]}"

            async def on_create(m):
                received["create"].append(m["mint"])

            async def on_migrate(m):
                received["migrate"].append(m["mint"])
            task = asyncio.create_task(run_pumpportal(on_create, url, on_migrate=on_migrate))
            for _ in range(100):
                await asyncio.sleep(0.02)
                if received["migrate"]:
                    break
            task.cancel()
    asyncio.run(go())
    assert subs == ["subscribeNewToken", "subscribeMigration"]
    assert received == {"create": ["M1"], "migrate": ["M2"]}


# ---------------------------------------------------------------- vérification sur la chaîne

def test_only_completed_bonding_curves_count():
    app, sol, rpc = make()
    rpc.accounts = {pump_bonding_curve(MINTS[0]): bc_account(NEWDEV, NEWDEV, complete=True),
                    pump_bonding_curve(MINTS[1]): bc_account(NEWDEV, NEWDEV, complete=False)}

    async def go():
        await sol.on_pumpportal_migrate({"mint": MINTS[0]})
        await sol.on_pumpportal_migrate({"mint": MINTS[1]})          # message non confirmé par la chaîne
        await sol.on_pumpportal_migrate({"mint": "So11111111111111111111111111111111111111112"})  # cotation
        return await sol.check_migrations_once()
    assert asyncio.run(go()) == 1
    assert ("getMultipleAccounts", 2) in rpc.calls                    # une seule requête groupée
    assert app.db.count_graduations(NEWDEV, 0) == 1


def test_alerted_token_gets_graduation_message_once():
    app, _sol, _rpc = make()
    app.db.claim_alert("solana", MINTS[0], DEV, DEV, "pumpportal")
    app.db.finish_alert("solana", MINTS[0], "Chien", "DOG", "msg", 5_000, 7)

    async def go():
        await app.on_graduation("solana", MINTS[0], [DEV])
        await app.on_graduation("solana", MINTS[0], [DEV])
    asyncio.run(go())
    grads = [m for m in app.tg.sent if "a migré" in m]
    assert len(grads) == 1 and "DOG" in grads[0]


# ---------------------------------------------------------------- découverte par les migrations

class FakeSolForDiscovery:
    def __init__(self, created):
        self.created = created

    async def find_created_tokens(self, wallet, max_tx):
        return list(self.created)


class FakeGecko:
    async def token_ath(self, network, token):
        return {"name": token, "symbol": token[:4], "ath_usd": 200_000}


def test_third_graduation_triggers_analysis_and_adds_dev():
    app, _sol, _rpc = make()
    s = app.s
    d = Discovery(app, FakeSolForDiscovery([(m, None) for m in MINTS[:4]]), FakeGecko(), s.discovery,
                  s.stats.big_ath_usd, 1000)
    app.discovery = d

    async def go():
        for m in MINTS[:3]:
            await app.on_graduation("solana", m, [NEWDEV])
            await drain(app)
    asyncio.run(go())
    dev = app.db.get_dev(NEWDEV)
    assert dev is not None and dev["category"] == "auto"
    assert any("Nouveau bon dev découvert" in m and "3 tokens ont migré" in m for m in app.tg.sent)
    assert "🎓 Tokens ayant migré" in app.dev_card(NEWDEV)


def test_serial_launcher_with_migrations_is_rejected_and_daily_cap():
    app, _sol, _rpc = make()
    s = app.s
    s.discovery.max_graduate_checks_per_day = 1
    robot = Discovery(app, FakeSolForDiscovery([(f"T{i}", None) for i in range(100)]), FakeGecko(),
                      s.discovery, s.stats.big_ath_usd, 1000)
    app.discovery = robot
    assert asyncio.run(robot.consider_graduate(NEWDEV, MINTS[0], 5)) is False
    assert app.db.get_dev(NEWDEV) is None
    # plafond journalier atteint : un autre créateur n'est pas analysé aujourd'hui
    assert asyncio.run(robot.consider_graduate("AutreDevDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDD", MINTS[1], 5)) is False
    assert app.db.kv_get("discovery:AutreDevDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDD") is None   # jamais analysé


def test_followed_dev_graduations_do_not_trigger_analysis():
    app, _sol, _rpc = make()

    class Boom:
        async def consider_graduate(self, *a):
            raise AssertionError("ne doit pas être appelé")
    app.discovery = Boom()

    async def go():
        for m in MINTS[:4]:
            await app.on_graduation("solana", m, [DEV])
        await drain(app)
    asyncio.run(go())
    assert app.db.count_graduations(DEV, 0) == 4



def test_top_ranking_of_graduates():
    app, _sol, _rpc = make()
    assert "Aucune migration" in app.top_report()[0]
    for m in MINTS[:3]:
        app.db.add_graduation("solana", m, NEWDEV)
    app.db.add_graduation("solana", MINTS[3], DEV)
    text, buttons = app.top_report()
    assert text.index(NEWDEV) < text.index(DEV)               # 3 migrations avant 1
    assert "🎓 3 — non suivi" in text and "✅ suivi (Alice)" in text
    assert buttons == [[(f"➕ Suivre {NEWDEV[:4]}…{NEWDEV[-4:]} (3 migrations)", f"adddev|{NEWDEV}")]]
