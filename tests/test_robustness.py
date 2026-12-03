"""Robustesse : messages Telegram longs ou refusés, file d'attente, flux muet, alarme des flux,
récap quotidien, fiche d'un dev, course « wallet relié qui crée tout de suite » sur EVM."""
import asyncio
import json
import time

import websockets

from devwatch.chains.base import StreamHealth
from devwatch.chains.evm import EVM_CHAINS, EvmAdapter
from devwatch.chains.solana_ws import run_pumpportal
from devwatch.core import DevWatch
from devwatch.db import Database
from devwatch.telegram import MAX_LEN, Telegram, split_message

from .fakes import FakeEvmAdapter, FakeTelegram, drain, quick_settings
from .test_evm import DEV as EVM_DEV, NEW as EVM_NEW, FakeEvmRPC


# ---------------------------------------------------------------- Telegram

def test_split_long_message_never_cuts_tags():
    lines = [f"• <b>Dev {i}</b> <code>{'x' * 40}</code>" for i in range(300)]
    parts = split_message("\n".join(lines))
    assert len(parts) > 1
    assert all(len(p) <= MAX_LEN for p in parts)
    assert all(p.count("<b>") == p.count("</b>") for p in parts)
    assert sum(p.count("<b>") for p in parts) == 300


def test_split_single_huge_line_drops_tags():
    parts = split_message("<b>" + "a" * 5000 + "</b>")
    assert len(parts[0]) <= MAX_LEN and "<b>" not in parts[0]


class Resp:
    def __init__(self, code, body=None):
        self.status_code = code
        self._body = body or {}
        self.text = json.dumps(self._body)

    def json(self):
        return self._body


class FakeHTTP:
    def __init__(self, codes):
        self.codes = list(codes)
        self.payloads = []

    async def post(self, url, json=None, timeout=None):
        self.payloads.append(json)
        code = self.codes.pop(0) if self.codes else 200
        if code == "down":
            import httpx
            raise httpx.ConnectError("réseau coupé")
        return Resp(code)


def test_html_refused_is_resent_as_plain_text():
    http = FakeHTTP([400, 200])
    tg = Telegram("T", "1", http, dry_run=False)
    assert asyncio.run(tg.send("<b>Chien</b> &amp; chat")) is True
    assert http.payloads[1]["text"] == "Chien & chat" and "parse_mode" not in http.payloads[1]


def test_unreachable_telegram_goes_to_outbox_then_is_resent(monkeypatch):
    async def no_sleep(_):
        return None
    monkeypatch.setattr("devwatch.telegram.asyncio.sleep", no_sleep)
    db = Database(":memory:")
    http = FakeHTTP(["down"] * 5)
    tg = Telegram("T", "1", http, dry_run=False, db=db)
    assert asyncio.run(tg.send("🚨 alerte importante")) is False
    assert [t for _, _, t in db.outbox_list()] == ["🚨 alerte importante"]
    http.codes = [200]
    assert asyncio.run(tg.flush_outbox_once()) == 1
    assert db.outbox_list() == []
    assert http.payloads[-1]["text"] == "🚨 alerte importante"


def test_dry_run_never_queues():
    db = Database(":memory:")
    tg = Telegram("T", "1", FakeHTTP([]), dry_run=True, db=db)
    asyncio.run(tg.send("x"))
    assert db.outbox_list() == []


# ---------------------------------------------------------------- PumpPortal muet

def test_pumpportal_reconnects_when_silent():
    connections = []

    async def silent_server(ws):
        connections.append(1)
        await ws.recv()                 # la demande d'abonnement
        await ws.wait_closed()          # puis plus rien

    async def go():
        async with websockets.serve(silent_server, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            health = StreamHealth("PumpPortal")

            async def on_create(msg):
                pass
            task = asyncio.create_task(run_pumpportal(on_create, f"ws://127.0.0.1:{port}", health,
                                                      idle_timeout=0.3))
            await asyncio.sleep(2.0)
            task.cancel()
    asyncio.run(go())
    assert len(connections) >= 2     # le bot s'est reconnecté tout seul


# ---------------------------------------------------------------- alarme des flux

class HealthAdapter(FakeEvmAdapter):
    def __init__(self):
        super().__init__()
        self.h = StreamHealth("RPC test")

    def health(self):
        return [self.h]


def test_stream_alarm_once_then_recovery():
    a = HealthAdapter()
    app = DevWatch(quick_settings(), Database(":memory:"), FakeTelegram(), http=None, adapters=[a])
    a.h.ok()
    a.h.down()
    now = time.time()
    asyncio.run(app.check_streams_once(now + 60))
    assert app.tg.sent == []                              # coupure courte : pas d'alarme
    asyncio.run(app.check_streams_once(now + 400))
    asyncio.run(app.check_streams_once(now + 500))
    assert len(app.tg.sent) == 1 and "Flux coupé" in app.tg.sent[0]
    a.h.ok()
    asyncio.run(app.check_streams_once())
    assert "rétabli" in app.tg.sent[-1] and len(app.tg.sent) == 2


# ---------------------------------------------------------------- récap et fiche d'un dev

def make_app():
    db = Database(":memory:")
    db.upsert_dev("0xabcdef0123456789abcdef0123456789abcdef01", "Bob", "dev", "très fort")
    app = DevWatch(quick_settings(), db, FakeTelegram(), http=None, adapters=[FakeEvmAdapter()])
    asyncio.run(app.sync_watchers())
    return app


def test_daily_recap_and_dev_card():
    app = make_app()
    dev = "0xabcdef0123456789abcdef0123456789abcdef01"
    db = app.db
    db.claim_alert("ethereum", "0xtok", "0xnew", dev, "rpc")
    db.finish_alert("ethereum", "0xtok", "Chien", "DOG", "msg", 10_000, 7)
    db.update_alert("ethereum", "0xtok", last_mcap_usd=35_000)
    db.add_link("ethereum", "0x2222222222222222222222222222222222222222", dev, dev, 1, 0.5, "0xh", 30)
    db.upsert_dev_token("ethereum", dev, "0xold", "Ancien", "OLD", ath_usd=3e6)
    recap = app.daily_recap()
    assert "1 alerte(s)" in recap and "DOG" in recap and "×3,5" in recap and "Bob" in recap
    assert "Nouveaux wallets financés par des devs suivis : 1" in recap
    card = app.dev_card(dev)
    assert "Bob" in card and "très fort" in card and "Ethereum" in card
    assert "OLD" in card and "3,0 M$" in card
    assert "0x2222" in card and "Chien" in card
    assert "pas suivi" in app.dev_card("0x9999999999999999999999999999999999999999")


def test_ignore_destinations_case_insensitive():
    app = make_app()
    app.s.funding.ignore_destinations = ["0x2222222222222222222222222222222222222222".upper().replace("0X", "0x")]
    asyncio.run(app.on_funding("ethereum", "0xabcdef0123456789abcdef0123456789abcdef01",
                               "0x2222222222222222222222222222222222222222", 1.0, "0xh"))
    assert app.identity("ethereum", "0x2222222222222222222222222222222222222222") is None


# ---------------------------------------------------------------- EVM : wallet relié qui crée aussitôt

def test_evm_new_wallet_creating_before_next_poll_is_caught():
    """Le dev finance un wallet neuf, qui crée son token AVANT la vérification suivante.
    Sans le nonce relevé au moment du lien, cette création passerait inaperçue."""
    rpc = FakeEvmRPC()
    token = "0x00000000000000000000000000000000000000e9"
    rpc.dev_nonce_at = {0: 3, 1010: 4}
    rpc.blocks = {1010: [{"from": EVM_DEV, "hash": "0xf1", "to": EVM_NEW, "value": hex(10 ** 17), "input": "0x"}],
                  1015: [{"from": EVM_NEW, "hash": "0xc1", "to": None, "value": "0x0", "input": "0x6080"}]}
    rpc.receipts = {"0xc1": {"status": "0x1", "contractAddress": token, "logs": []}}
    rpc.created_at = {token: 1015}
    rpc.tokens = {token: ("Vite", "FAST")}
    new_nonce = {"v": 0}
    orig_nonce = rpc.nonce

    async def nonce(address, block="latest"):
        if address == EVM_NEW:
            b = rpc.head if block == "latest" else block
            return new_nonce["v"] if b >= 1015 else 0
        return await orig_nonce(address, block)
    rpc.nonce = nonce

    async def batch(calls):
        out = []
        for m, p in calls:
            if m == "eth_getTransactionCount" and p[0] == EVM_NEW:
                b = rpc.head if p[1] == "latest" else int(p[1], 16)
                out.append(hex(new_nonce["v"] if b >= 1015 else 0))
            else:
                out += await FakeEvmRPC.batch(rpc, [(m, p)])
        return out
    rpc.batch = batch

    db = Database(":memory:")
    db.upsert_dev(EVM_DEV, "Bob")
    adapter = EvmAdapter(EVM_CHAINS["robinhood"], rpc, 0.02, 4)
    app = DevWatch(quick_settings(), db, FakeTelegram(), http=None, adapters=[adapter])

    async def go():
        await app.sync_watchers()
        rpc.head = 1000
        await adapter.poll_once()            # référence
        rpc.head = 1012
        await adapter.poll_once()            # voit le financement -> lien, wallet neuf surveillé
        await drain(app)
        new_nonce["v"] = 1                   # le nouveau wallet crée son token au bloc 1015…
        rpc.head = 1020
        await adapter.poll_once()            # …et la vérification suivante le retrouve
        await drain(app)
    asyncio.run(go())
    assert any("$FAST" in m and "Nouveau wallet probable de Bob" in m for m in app.tg.sent)


# ---------------------------------------------------------------- commande check

def test_check_local_reports(tmp_path):
    from devwatch.check import FAIL, OK, WARN, check_local, print_report
    from devwatch.config import load_settings
    (tmp_path / "devs.yaml").write_text('devs:\n  - wallet: "pasbon"\n  - wallet: "7xKXtg2CW87d97TXJSDpbD5jBkheTqA83TZRuJosgAsU"\n')
    s = load_settings(tmp_path)
    res = {r.what: r for r in check_local(s)}
    assert res[".env"].status == FAIL
    assert res["devs.yaml"].status == FAIL and "pasbon" in res["devs.yaml"].detail
    assert res["Devs suivis"].status == OK and "1 dans" in res["Devs suivis"].detail
    assert res["Mode"].status == WARN
    assert print_report(list(res.values())) == 1


def test_unknown_config_key_is_refused(tmp_path):
    import pytest
    from devwatch.config import load_settings
    (tmp_path / "config.yaml").write_text("funding:\n  max_hop: 2\n")
    with pytest.raises(ValueError, match=r"funding\.max_hop"):
        load_settings(tmp_path)


def test_send_alert_returns_message_id_and_edit_payload():
    class H:
        def __init__(self):
            self.calls = []

        async def post(self, url, json=None, timeout=None):
            self.calls.append((url.rsplit("/", 1)[1], json))
            return Resp(200, {"ok": True, "result": {"message_id": 777}})
    h = H()
    tg = Telegram("T", "1", h, dry_run=False)
    mid = asyncio.run(tg.send_alert("<b>alerte</b>", buttons=[[("📋", "dev|W")]]))
    assert mid == 777
    assert asyncio.run(tg.edit(777, "<b>alerte complète</b>", buttons=[[("📋", "dev|W")]])) is True
    method, payload = h.calls[-1]
    assert method == "editMessageText" and payload["message_id"] == 777
    assert payload["text"] == "<b>alerte complète</b>" and payload["reply_markup"]["inline_keyboard"]
    # en dry-run : aucun envoi, aucune modification
    tg2 = Telegram("T", "1", h, dry_run=True)
    n = len(h.calls)
    assert asyncio.run(tg2.send_alert("x")) is None and asyncio.run(tg2.edit(None, "y")) is False
    assert len(h.calls) == n
