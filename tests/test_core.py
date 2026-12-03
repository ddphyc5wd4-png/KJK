"""Scénarios complets avec de fausses API (aucun appel réseau)."""
import asyncio

import pytest

from devwatch.chains.solana import SolanaAdapter
from devwatch.config import Settings
from devwatch.core import DevWatch
from devwatch.db import Database

from .fakes import FakeEvmAdapter, FakeRPC, FakeTelegram, FakeWatcher, drain
from .fixtures import (CREATE_LOGS, DEV, MINT, NEW, NEW2, OTHER, REAL_CHAIN_FINAL, REAL_CHAIN_SOURCE,
                       SWAP_LOGS, TRANSFER_LOGS, create_tx, load_real, pumpportal_create, transfer_tx)

EVM_DEV = "0xabcdef0123456789abcdef0123456789abcdef01"
EVM_NEW = "0x1111111111111111111111111111111111111111"


def make_app(rpc=None, extra_adapters=(), pumpportal=False, **funding):
    s = Settings()
    s.funding.group_window_s = 0          # notifications de financement immédiates dans ces tests
    for k, v in funding.items():
        setattr(s.funding, k, v)
    db = Database(":memory:")
    db.upsert_dev(DEV, "Alice", "personnalite", "A lancé $BIG")
    db.upsert_dev_token("solana", DEV, "OldMint1", "Big", "BIG", ath_usd=4_200_000)
    db.update_dev_stats(DEV, 10, 2, 900_000, 4_200_000)
    sol = SolanaAdapter(rpc or FakeRPC(), min_funding=0.3, pumpportal=pumpportal, watcher=FakeWatcher())
    app = DevWatch(s, db, FakeTelegram(), http=None, adapters=[sol, *extra_adapters])
    asyncio.run(app.sync_watchers())
    return app


def sol(app):
    return app.adapters["solana"]


@pytest.fixture(autouse=True)
def no_metadata(monkeypatch):
    async def fake_fetch(http, uri, timeout):
        return {"description": "Le meilleur chien <script>", "twitter": "https://x.com/schien",
                "website": "https://schien.xyz"}
    monkeypatch.setattr("devwatch.core.fetch_metadata", fake_fetch)


def logs(sig, lines):
    return {"signature": sig, "err": None, "logs": lines}


def run(coro):
    return asyncio.run(coro)


# ---------------------------------------------------------------- financement (Solana)

def test_dev_funds_fresh_wallet_creates_link_and_watches_it():
    rpc = FakeRPC(txs={"t1": transfer_tx(DEV, NEW, 2_500_000_000)}, sig_counts={NEW: 1})
    app = make_app(rpc)
    run(sol(app).on_wallet_logs(DEV, logs("t1", TRANSFER_LOGS)))
    ident = app.identity("solana", NEW)
    assert ident is not None and ident.root_dev == DEV and ident.hops == 1
    assert NEW in sol(app).watching
    assert len(app.tg.sent) == 1 and "vient de financer un wallet neuf" in app.tg.sent[0]
    assert "2,50 SOL" in app.tg.sent[0]


def test_real_funding_through_intermediate_links_final_wallet():
    """Vraie transaction A -> B -> C : si A est un dev suivi, c'est C qui est relié."""
    rpc = FakeRPC(txs={"t1": load_real("real_funding_via_intermediate")})
    app = make_app(rpc)
    app.db.upsert_dev(REAL_CHAIN_SOURCE, "Dev réel")
    run(app.sync_watchers())
    real_logs = load_real("real_funding_via_intermediate")["meta"]["logMessages"]
    run(sol(app).on_wallet_logs(REAL_CHAIN_SOURCE, logs("t1", real_logs)))
    ident = app.identity("solana", REAL_CHAIN_FINAL)
    assert ident is not None and ident.root_dev == REAL_CHAIN_SOURCE


def test_old_wallet_is_not_linked():
    rpc = FakeRPC(txs={"t1": transfer_tx(DEV, OTHER)}, sig_counts={OTHER: 50})
    app = make_app(rpc)
    run(sol(app).on_wallet_logs(DEV, logs("t1", TRANSFER_LOGS)))
    assert app.identity("solana", OTHER) is None and app.tg.sent == []


def test_small_amount_is_ignored():
    rpc = FakeRPC(txs={"t1": transfer_tx(DEV, NEW, 10_000_000)})  # 0,01 SOL
    app = make_app(rpc)
    run(sol(app).on_wallet_logs(DEV, logs("t1", TRANSFER_LOGS)))
    assert app.identity("solana", NEW) is None


def test_ignored_destination():
    rpc = FakeRPC(txs={"t1": transfer_tx(DEV, NEW)})
    app = make_app(rpc, ignore_destinations=[NEW])
    run(sol(app).on_wallet_logs(DEV, logs("t1", TRANSFER_LOGS)))
    assert app.identity("solana", NEW) is None


def test_swap_does_not_even_fetch_transaction():
    rpc = FakeRPC()
    app = make_app(rpc)
    run(sol(app).on_wallet_logs(DEV, logs("t1", SWAP_LOGS)))
    assert rpc.calls == []  # aucun crédit dépensé


def test_two_hops_then_stop():
    rpc = FakeRPC(txs={"t1": transfer_tx(DEV, NEW), "t2": transfer_tx(NEW, NEW2),
                       "t3": transfer_tx(NEW2, OTHER)}, sig_counts={NEW: 1, NEW2: 1, OTHER: 1})
    app = make_app(rpc, max_hops=2)
    run(sol(app).on_wallet_logs(DEV, logs("t1", TRANSFER_LOGS)))
    run(sol(app).on_wallet_logs(NEW, logs("t2", TRANSFER_LOGS)))
    run(sol(app).on_wallet_logs(NEW2, logs("t3", TRANSFER_LOGS)))
    assert app.identity("solana", NEW2).hops == 2 and app.identity("solana", NEW2).root_dev == DEV
    assert app.identity("solana", OTHER) is None  # 3e saut refusé


def test_budget_exceeded_warns_once():
    rpc = FakeRPC(budget_exceeded=True)
    app = make_app(rpc)
    run(sol(app).on_wallet_logs(DEV, logs("t1", TRANSFER_LOGS)))
    run(sol(app).on_wallet_logs(DEV, logs("t2", TRANSFER_LOGS)))
    assert len(app.tg.sent) == 1 and "plafond" in app.tg.sent[0]


# ---------------------------------------------------------------- créations (Solana)

def test_unknown_creator_no_alert():
    app = make_app()
    async def go():
        await sol(app).on_pumpportal_create(pumpportal_create(creator=OTHER))
        await drain(app)
    run(go())
    assert app.tg.sent == []


def test_known_dev_creation_alert_pumpportal():
    app = make_app()
    async def go():
        await sol(app).on_pumpportal_create(pumpportal_create(creator=DEV))
        await drain(app)
    run(go())
    assert len(app.tg.sent) == 1
    msg = app.tg.sent[0]
    assert "Super Chien" in msg and "$SCHIEN" in msg and MINT in msg
    assert "Alice" in msg and "Personnalité connue" in msg and "Chaîne : Solana" in msg
    assert "BIG (4,2 M$)" in msg
    assert "https://x.com/schien" in msg and "gmgn.ai" in msg
    assert "&lt;script&gt;" in msg and "<script>" not in msg   # texte du créateur échappé
    assert "Nouveau wallet probable" not in msg
    alert = app.db.get_alert("solana", MINT)
    assert alert["track_until"] is not None and alert["symbol"] == "SCHIEN"


def test_new_wallet_creation_full_scenario_and_dedup():
    """Alice finance un wallet neuf, qui crée ensuite un token : l'alerte le relie à Alice.
    Le token est vu par PumpPortal ET par le RPC : une seule alerte."""
    rpc = FakeRPC(txs={"t1": transfer_tx(DEV, NEW), "c1": create_tx(NEW, MINT)}, sig_counts={NEW: 1})
    app = make_app(rpc, notify_new_link=False)

    async def go():
        await sol(app).on_wallet_logs(DEV, logs("t1", TRANSFER_LOGS))
        await sol(app).on_pumpportal_create(pumpportal_create(creator=NEW))
        await drain(app)
        await sol(app).on_wallet_logs(NEW, logs("c1", CREATE_LOGS))   # même token via le RPC
    run(go())
    assert len(app.tg.sent) == 1
    msg = app.tg.sent[0]
    assert "Nouveau wallet probable de Alice" in msg
    assert "2,50 SOL" in msg and "1 saut" in msg
    assert app.db.count("alerts") == 1


def test_creation_via_rpc_only():
    rpc = FakeRPC(txs={"c1": create_tx(DEV, MINT)})
    app = make_app(rpc)
    run(sol(app).on_wallet_logs(DEV, logs("c1", CREATE_LOGS)))
    assert len(app.tg.sent) == 1 and "Via RPC" in app.tg.sent[0]


def test_real_creation_transaction_triggers_alert():
    tx = load_real("real_create_pumpfun_v2")
    creator = tx["transaction"]["message"]["accountKeys"][0]["pubkey"]
    rpc = FakeRPC(txs={"c1": tx})
    app = make_app(rpc)
    app.db.upsert_dev(creator, "Créateur réel")
    run(app.sync_watchers())
    run(sol(app).on_wallet_logs(creator, logs("c1", tx["meta"]["logMessages"])))
    assert len(app.tg.sent) == 1 and "Créateur réel" in app.tg.sent[0]


def test_creation_not_signed_by_watched_wallet_is_ignored():
    # Quelqu'un d'autre crée un token et mentionne le wallet du dev (ex. airdrop) : pas d'alerte
    rpc = FakeRPC(txs={"c1": create_tx(OTHER, MINT)})
    app = make_app(rpc)
    run(sol(app).on_wallet_logs(DEV, logs("c1", CREATE_LOGS)))
    assert app.tg.sent == []


# ---------------------------------------------------------------- multi-chaînes

def test_core_works_with_another_chain():
    evm = FakeEvmAdapter()
    app = make_app(extra_adapters=[evm])
    app.db.upsert_dev(EVM_DEV, "Bob")
    run(app.sync_watchers())
    assert EVM_DEV in evm.watching and EVM_DEV not in sol(app).watching
    assert DEV in sol(app).watching and DEV not in evm.watching
    run(app.on_funding("ethereum", EVM_DEV, EVM_NEW.upper().replace("0X", "0x"), 0.5, "0xtx"))
    ident = app.identity("ethereum", EVM_NEW)
    assert ident is not None and ident.root_dev == EVM_DEV
    assert "0,50 ETH" in app.tg.sent[-1] and "Ethereum" in app.tg.sent[-1]
    run(app.on_funding("ethereum", EVM_DEV, "0x2222222222222222222222222222222222222222", 0.01, "0xtx2"))
    assert app.identity("ethereum", "0x2222222222222222222222222222222222222222") is None  # < min


# ---------------------------------------------------------------- commandes

def test_commands_add_list_delete():
    app = make_app()
    w = "7xKXtg2CW87d97TXJSDpbD5jBkheTqA83TZRuJosgAsU"
    r = run(app.handle_command("/addperso", [w, "Bob", "Célèbre"]))
    assert "Ajouté" in r and "Solana" in r and app.db.get_dev(w)["category"] == "personnalite"
    assert w in sol(app).watching
    assert "Bob Célèbre" in run(app.handle_command("/devs", []))
    assert "Supprimé" in run(app.handle_command("/deldev", [w]))
    assert w not in sol(app).watching
    assert "Usage" in run(app.handle_command("/adddev", ["nimportequoi"]))


def test_add_evm_dev_without_evm_chain_is_kept_for_later():
    app = make_app()
    r = run(app.handle_command("/adddev", [EVM_DEV, "Bob"]))
    assert "aucune chaîne de ce type" in r and app.db.get_dev(EVM_DEV) is not None


def test_stats_command_runs_in_background(monkeypatch):
    app = make_app()
    app.gecko = object()

    async def fake_stats(wallet):
        return {"tokens": 3, "big": 1, "avg_ath": 500_000, "max_ath": 1_200_000}
    monkeypatch.setattr(app, "run_stats", fake_stats)

    async def go():
        r = await app.handle_command("/stats", [DEV])
        assert "lancé" in r
        assert "Déjà en cours" in await app.handle_command("/stats", [DEV])
        await drain(app)
    run(go())
    assert "3 tokens trouvés" in app.tg.replies[0]
    assert "Ajoute d'abord" in run(app.handle_command("/stats", ["7xKXtg2CW87d97TXJSDpbD5jBkheTqA83TZRuJosgAsU"]))


def test_pause_resume_and_status():
    app = make_app()
    run(app.handle_command("/pause", []))
    assert app.tg.paused
    run(app.handle_command("/resume", []))
    assert not app.tg.paused
    st = run(app.handle_command("/status", []))
    assert "Devs suivis : 1" in st and "Solana" in st


# ---------------------------------------------------------------- token lancé « au nom » d'un dev suivi

def _bonding_curve(deployer, declared):
    import base64
    from devwatch.chains.solana_pda import PUMP_PROGRAM, b58decode
    raw = bytearray(206)
    raw[49:81] = b58decode(declared)
    raw[174:206] = b58decode(deployer)
    return {"owner": PUMP_PROGRAM, "data": [base64.b64encode(bytes(raw)).decode(), "base64"]}


def test_token_launched_on_behalf_of_watched_dev():
    rpc = FakeRPC()
    app = make_app(rpc, pumpportal=True)
    msg = pumpportal_create(creator=OTHER)                 # signé par un wallet inconnu…
    rpc.accounts = {msg["bondingCurveKey"]: _bonding_curve(OTHER, DEV)}   # …au nom d'Alice
    other = pumpportal_create(creator=NEW2, mint="AutreMintZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZpump")
    rpc.accounts[other["bondingCurveKey"]] = _bonding_curve(NEW2, NEW2)     # créateur normal

    async def go():
        await sol(app).on_pumpportal_create(msg)
        await sol(app).on_pumpportal_create(other)
        n = await sol(app).check_declared_creators_once()
        await drain(app)
        return n
    assert run(go()) == 1
    assert ("getMultipleAccounts", 2) in rpc.calls          # une seule requête pour les 2 créations
    assert len(app.tg.sent) == 1
    msg_txt = app.tg.sent[0]
    assert "Alice" in msg_txt and "au nom du dev" in msg_txt and OTHER in msg_txt


# ---------------------------------------------------------------- adresse de token fausse (cas réel WBTC)

WBTC = "3NZ9JMVBmGAqocybic2c7LQCJScmgsAZ6vQqTDzcqmJh"


def test_pumpportal_wrong_mint_is_corrected_from_the_transaction():
    """Cas réel : pour un lancement coté en WBTC, PumpPortal a donné l'adresse du WBTC.
    Le bot doit relire la transaction et alerter sur le VRAI nouveau token."""
    msg = pumpportal_create(creator=DEV)
    real_bc = msg["bondingCurveKey"]                  # bonding curve du vrai token (MINT)
    msg["mint"] = WBTC
    rpc = FakeRPC(txs={"5igSig": create_tx(DEV, MINT)})
    app = make_app(rpc)

    async def go():
        await sol(app).on_pumpportal_create(msg)
        await drain(app)
    run(go())
    assert real_bc == msg["bondingCurveKey"]
    assert len(app.tg.sent) == 1 and MINT in app.tg.sent[0] and WBTC not in app.tg.sent[0]


def test_quote_mint_never_alerted_via_rpc():
    rpc = FakeRPC(txs={"c1": create_tx(DEV, WBTC)})
    app = make_app(rpc)
    run(sol(app).on_wallet_logs(DEV, logs("c1", CREATE_LOGS)))
    assert app.tg.sent == []


def test_rpc_creation_reads_token2022_metadata_on_chain():
    rpc = FakeRPC(txs={"c1": create_tx(DEV, MINT)})
    rpc.accounts = {MINT: {"data": {"parsed": {"info": {"extensions": [
        {"extension": "tokenMetadata", "state": {"name": "Nom Chaîne", "symbol": "NC", "uri": ""}}]}}}}}
    rpc.get_asset = None   # ne doit pas être nécessaire
    app = make_app(rpc)
    run(sol(app).on_wallet_logs(DEV, logs("c1", CREATE_LOGS)))
    assert "Nom Chaîne" in app.tg.sent[0] and "$NC" in app.tg.sent[0]


def test_metaplex_metadata_parsing():
    import base64
    from devwatch.chains.solana_pda import parse_metaplex_metadata

    def s(x, pad):
        b = x.encode().ljust(pad, b"\x00")
        return len(b).to_bytes(4, "little") + b
    raw = b"\x04" + b"\x01" * 64 + s("Chien Bonk", 32) + s("CBONK", 10) + s("https://x.y/m.json", 200)
    assert parse_metaplex_metadata(base64.b64encode(raw).decode()) == {
        "name": "Chien Bonk", "symbol": "CBONK", "uri": "https://x.y/m.json"}


def test_serial_launcher_alerts_are_grouped():
    app = make_app()
    app.s.alert.max_alerts_per_dev_per_hour = 2

    async def go():
        for i in range(5):
            m = f"Serie{'ABCDE'[i]}ZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZpump"
            await sol(app).on_pumpportal_create(pumpportal_create(creator=DEV, mint=m, name=f"Serie {i}"))
            await drain(app)
    run(go())
    alerts = [m for m in app.tg.sent if "NOUVEAU TOKEN" in m]
    assert len(alerts) == 2
    assert sum("lance des tokens en série" in m for m in app.tg.sent) == 1
    assert app.db.count("alerts") == 5
    assert "regroupée" in app.daily_recap() and "Serie 4" in app.daily_recap()
    assert len(app.db.tracked_alerts()) == 2          # les alertes regroupées ne sont pas suivies


def test_alert_has_buttons_and_delete_needs_confirmation():
    app = make_app()

    async def go():
        await sol(app).on_pumpportal_create(pumpportal_create(creator=DEV))
        await drain(app)
    run(go())
    labels = [b[1] for row in app.tg.buttons[0] for b in row]
    assert f"dev|{DEV}" in labels and f"askdel|{DEV}" in labels
    text, buttons = run(app.handle_command("/askdel", [DEV]))
    assert "Alice" in text and buttons[0][0][1] == f"deldev|{DEV}"
    assert app.db.get_dev(DEV) is not None                     # rien supprimé sans confirmation
    assert "Supprimé" in run(app.handle_command("/deldev", [DEV]))
    assert "carte" not in run(app.handle_command("/dev", [DEV]))


def test_stats_on_evm_explains_limitation():
    app = make_app()
    assert "pas encore disponible" in run(app.handle_command("/stats", [EVM_DEV]))


def test_export_roundtrips_through_devs_yaml(tmp_path):
    import html
    import re
    import yaml
    app = make_app()
    app.db.upsert_dev(EVM_DEV, 'Bob "le dev"', "dev", "notes")
    txt = run(app.handle_command("/export", []))
    data = yaml.safe_load(html.unescape(re.search(r"<pre>(.*)</pre>", txt, re.S).group(1)))
    wallets = {d["wallet"]: d for d in data["devs"]}
    assert wallets[DEV]["categorie"] == "personnalite" and wallets[EVM_DEV]["nom"] == "Bob le dev"


def test_several_fresh_wallets_funded_at_once_give_one_launch_signal():
    """Avant un lancement, un dev finance souvent plusieurs wallets neufs d'un coup."""
    w = [f"Bund1e{c}AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA" for c in "BCDEF"]
    rpc = FakeRPC(txs={f"t{i}": transfer_tx(DEV, w[i], 1_000_000_000) for i in range(5)},
                  sig_counts={x: 1 for x in w})
    app = make_app(rpc)
    app.s.funding.group_window_s = 0.2

    async def go():
        for i in range(5):
            await sol(app).on_wallet_logs(DEV, logs(f"t{i}", TRANSFER_LOGS))
        assert all(x in sol(app).watching for x in w)      # surveillés tout de suite
        assert app.tg.sent == []                             # notification pas encore partie
        await drain(app)
    run(go())
    assert len(app.tg.sent) == 1
    msg = app.tg.sent[0]
    assert "5 wallets neufs" in msg and "lancement probable" in msg and "5,00 SOL" in msg


def test_single_funding_still_gives_normal_message():
    rpc = FakeRPC(txs={"t1": transfer_tx(DEV, NEW, 2_500_000_000)}, sig_counts={NEW: 1})
    app = make_app(rpc)
    app.s.funding.group_window_s = 0.1

    async def go():
        await sol(app).on_wallet_logs(DEV, logs("t1", TRANSFER_LOGS))
        await drain(app)
    run(go())
    assert len(app.tg.sent) == 1 and "vient de financer un wallet neuf" in app.tg.sent[0]


def test_full_real_story_funding_then_creation():
    """Histoire 100 % réelle (décembre 2026) : ABNL41… envoie 2,06 SOL à 9uEVsj…, wallet neuf, qui
    crée ensuite le token A4GrPb… (pump.fun, ancien format). Si ABNL41… est un dev suivi, le bot doit
    relier 9uEVsj… et alerter « nouveau wallet probable » à la création."""
    funding = load_real("real_funding_direct")
    creation = load_real("real_create_pump_legacy")
    funder, funded = "ABNL41SwMLVRaCq6okEWsWyvLwm56nazUNwMrTHgmuyf", "9uEVsjh48XYjRVTj4Vaf5grceGnjj5cYfax4BNRyLGR7"
    rpc = FakeRPC(txs={"f": funding, "c": creation}, sig_counts={funded: 1})
    app = make_app(rpc)
    app.db.upsert_dev(funder, "Dev réel")
    run(app.sync_watchers())
    run(sol(app).on_wallet_logs(funder, logs("f", funding["meta"]["logMessages"])))
    assert app.identity("solana", funded).root_dev == funder
    run(sol(app).on_wallet_logs(funded, logs("c", creation["meta"]["logMessages"])))
    alert = [m for m in app.tg.sent if "NOUVEAU TOKEN" in m]
    assert len(alert) == 1
    assert "A4GrPbosf6EYspS1boHT9sadvsRyxRQDE5GNtgsJMrin" in alert[0]
    assert "Nouveau wallet probable de Dev réel" in alert[0] and "2,06 SOL" in alert[0]


def test_pending_funding_notifications_are_sent_on_shutdown():
    rpc = FakeRPC(txs={"t1": transfer_tx(DEV, NEW, 2_500_000_000)}, sig_counts={NEW: 1})
    app = make_app(rpc)
    app.s.funding.group_window_s = 3600          # ne partirait qu'au bout d'une heure

    async def go():
        await sol(app).on_wallet_logs(DEV, logs("t1", TRANSFER_LOGS))
        assert app.tg.sent == []
        await app.flush_all_links()               # ce que fait l'arrêt du bot
        for t in list(app._tasks):
            t.cancel()
    run(go())
    assert len(app.tg.sent) == 1 and "wallet neuf" in app.tg.sent[0]


def test_alert_is_instant_then_completed_with_metadata(monkeypatch):
    """La vitesse compte : l'alerte part sans attendre les métadonnées (IPFS lent), puis est complétée."""
    gate = asyncio.Event()

    async def slow_fetch(http, uri, timeout):
        await gate.wait()
        return {"description": "Arrivée plus tard", "twitter": "https://x.com/lent"}
    monkeypatch.setattr("devwatch.core.fetch_metadata", slow_fetch)
    app = make_app()

    async def go():
        task = asyncio.create_task(sol(app).on_pumpportal_create(pumpportal_create(creator=DEV)))
        for _ in range(50):
            await asyncio.sleep(0.01)
            if app.tg.sent:
                break
        first = app.tg.sent[0]
        assert "Super Chien" in first and "Arrivée plus tard" not in first   # partie AVANT les métadonnées
        gate.set()
        await task
        await drain(app)
    run(go())
    assert len(app.tg.edits) == 1
    assert "Arrivée plus tard" in app.tg.sent[0] and "https://x.com/lent" in app.tg.sent[0]
    assert "Arrivée plus tard" in app.db.get_alert("solana", MINT)["message"]


def test_no_edit_when_metadata_brings_nothing(monkeypatch):
    async def empty(http, uri, timeout):
        return {}
    monkeypatch.setattr("devwatch.core.fetch_metadata", empty)
    app = make_app()

    async def go():
        await sol(app).on_pumpportal_create(pumpportal_create(creator=DEV))
        await drain(app)
    run(go())
    assert len(app.tg.sent) == 1 and app.tg.edits == []


# ---------------------------------------------------------------- letsbonk (données réelles)

BONK_REAL_CREATOR = "D5A8oW32as79KX7GsQC9AQwV8hTLjFhCYYqKtPPUWkAp"
BONK_REAL_MINT = "DfKiVJzBeMqmUhBaMcnBKeUb8H3orR9MCXsef4Lmr7CF"


def test_real_letsbonk_pumpportal_message_is_not_trusted():
    """Cas réel : pour cette création letsbonk, PumpPortal annonçait une monnaie de cotation comme
    token et un « créateur » absent de la transaction. Même si ce « créateur » est suivi : pas d'alerte."""
    msg = load_real("real_pumpportal_bonk_msg")
    tx = load_real("real_create_letsbonk")
    rpc = FakeRPC(txs={msg["signature"]: tx})
    app = make_app(rpc)
    app.db.upsert_dev(msg["traderPublicKey"], "Faux créateur")
    run(app.sync_watchers())

    async def go():
        await sol(app).on_pumpportal_create(msg)
        await drain(app)
    run(go())
    assert app.tg.sent == []


def test_real_letsbonk_creation_detected_via_dev_wallet():
    tx = load_real("real_create_letsbonk")
    rpc = FakeRPC(txs={"c": tx})
    rpc.accounts = {BONK_REAL_MINT: {"data": {"parsed": {"info": {"extensions": [
        {"extension": "tokenMetadata", "state": {"name": "QuantumPad", "symbol": "QPAD", "uri": ""}}]}}}}}
    app = make_app(rpc)
    app.db.upsert_dev(BONK_REAL_CREATOR, "Dev letsbonk")
    run(app.sync_watchers())
    run(sol(app).on_wallet_logs(BONK_REAL_CREATOR, logs("c", tx["meta"]["logMessages"])))
    assert len(app.tg.sent) == 1
    assert BONK_REAL_MINT in app.tg.sent[0] and "QuantumPad" in app.tg.sent[0] and "Dev letsbonk" in app.tg.sent[0]


def test_letsbonk_pumpportal_with_real_signer_gives_real_token():
    """Si PumpPortal annonce le bon créateur : on prend quand même le token RÉELLEMENT créé."""
    msg = dict(load_real("real_pumpportal_bonk_msg"))
    msg["traderPublicKey"] = BONK_REAL_CREATOR
    tx = load_real("real_create_letsbonk")
    rpc = FakeRPC(txs={msg["signature"]: tx})
    app = make_app(rpc)
    app.db.upsert_dev(BONK_REAL_CREATOR, "Dev letsbonk")
    run(app.sync_watchers())

    async def go():
        await sol(app).on_pumpportal_create(msg)
        await drain(app)
    run(go())
    assert len(app.tg.sent) == 1
    txt = app.tg.sent[0]
    assert BONK_REAL_MINT in txt and msg["mint"] not in txt
    assert "letsbonk" in txt and "Achat du dev" not in txt and "MCap à la création" not in txt


def test_alert_shows_score_from_previous_alerts_only():
    app = make_app()

    async def go():
        await sol(app).on_pumpportal_create(pumpportal_create(creator=DEV))
        await drain(app)
    run(go())
    msg = app.tg.sent[0]
    assert "Score du dev" in msg and "première alerte pour ce dev" in msg
    assert "MCap à la création : 30 SOL" in msg          # prix du SOL inconnu : pas de « ? »
