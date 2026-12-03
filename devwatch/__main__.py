"""Point d'entrée : python -m devwatch [run|stats|test-alert]"""
from __future__ import annotations

import argparse
import asyncio
import logging
import signal
import sys
import time
from logging.handlers import RotatingFileHandler

import httpx

from .chains.evm import EVM_CHAINS, EvmAdapter
from .chains.evm_tx import EvmRPC
from .chains.solana import SolanaAdapter
from .chains.solana_tx import SolanaRPC
from .config import Settings, load_settings
from .core import DevWatch
from .discovery import Discovery
from .db import Database, Identity
from .followup import FollowUp
from .formatting import TokenInfo, format_creation_alert
from .market import DexScreener, GeckoTerminal, SolPrice
from .telegram import Telegram

log = logging.getLogger("devwatch")
HEADERS = {"User-Agent": "devwatch/1.0"}


def setup_logging(s: Settings):
    s.log_path.parent.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s : %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(fmt)
    file = RotatingFileHandler(s.log_path, maxBytes=5_000_000, backupCount=5, encoding="utf-8")
    file.setFormatter(fmt)
    root.addHandler(console)
    root.addHandler(file)
    for noisy in ("httpx", "websockets"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def build_adapters(s: Settings, db: Database, http: httpx.AsyncClient) -> list:
    adapters = []
    sol = s.chains.solana
    if sol.enabled:
        if s.helius_api_key:
            rpc = SolanaRPC.helius(s.helius_api_key, http, max_rps=sol.max_rps,
                                   on_credits=db.add_credits, max_credits_per_day=sol.max_credits_per_day)
        else:
            log.warning("Pas de HELIUS_API_KEY : utilisation du RPC public de Solana (gratuit mais lent "
                        "et limité, des événements peuvent être manqués). Ajoute une clé Helius gratuite.")
            rpc = SolanaRPC.public(http)
        adapters.append(SolanaAdapter(rpc, sol.min_funding, sol.pumpportal,
                                      sol.max_subscriptions_per_connection, sol.max_connections,
                                      declared_check_s=sol.check_declared_creator_s))
    for name, info in EVM_CHAINS.items():
        c = getattr(s.chains, name)
        if c.enabled and c.rpc_url:
            explorer = None if not c.explorer_url else ("" if c.explorer_url == "aucun" else c.explorer_url)
            adapters.append(EvmAdapter(info, EvmRPC(c.rpc_url, http, c.max_rps), c.min_funding, c.poll_s,
                                       explorer))
    return adapters


async def cmd_run(s: Settings):
    db = Database(s.db_path)
    async with httpx.AsyncClient(headers=HEADERS) as http:
        tg = Telegram(s.telegram_bot_token, s.telegram_chat_id, http, s.dry_run, db=db)
        app = DevWatch(s, db, tg, http, adapters=build_adapters(s, db, http),
                       sol_price=SolPrice(http), gecko=GeckoTerminal(http))
        n = app.import_devs_file()
        log.info("devs.yaml : %d devs importés ; %d devs en base", n, db.count("devs"))
        await app.sync_watchers()
        for a in app.adapters.values():
            await a.start()
        log.info("Surveillance de %d wallets sur %s (dry_run=%s)", len(app.watched),
                 ", ".join(a.label for a in app.adapters.values()) or "aucune chaîne", s.dry_run)
        if not app.watched:
            log.warning("Aucun dev suivi : ajoute des wallets dans devs.yaml ou via /adddev")

        tasks = [asyncio.create_task(app.housekeeping()),
                 asyncio.create_task(app.ath_refresher()),
                 asyncio.create_task(tg.poll_commands(app.handle_command)),
                 asyncio.create_task(tg.outbox_loop()),
                 asyncio.create_task(app.stream_watchdog()),
                 asyncio.create_task(app.recap_loop())]
        tasks += FollowUp(app, DexScreener(http), s.followup).start()
        if "solana" in app.adapters:
            app.discovery = Discovery(app, app.adapters["solana"], app.gecko, s.discovery,
                                      s.stats.big_ath_usd, s.stats.max_transactions_per_dev)
            tasks.append(asyncio.create_task(app.discovery.loop()))
        await tg.send(f"✅ devwatch démarré — {len(app.watched)} wallets surveillés.", force=True)

        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, stop.set)
            except NotImplementedError:
                pass
        await stop.wait()
        log.info("Arrêt…")
        for t in tasks:
            t.cancel()
        try:   # notifications de financement encore en attente de regroupement : on les envoie
            await asyncio.wait_for(app.flush_all_links(), 10)
        except Exception:  # pragma: no cover
            log.exception("Envoi des notifications en attente")
        for a in app.adapters.values():
            await a.stop()
    db.close()


async def cmd_stats(s: Settings, wallet: str | None):
    db = Database(s.db_path)
    async with httpx.AsyncClient(headers=HEADERS) as http:
        if not s.helius_api_key:
            print("⚠️ Pas de HELIUS_API_KEY : le RPC public sera utilisé (lent).")
        app = DevWatch(s, db, None, http, adapters=build_adapters(s, db, http), gecko=GeckoTerminal(http))
        app.import_devs_file()
        wallets = [wallet] if wallet else [d["wallet"] for d in db.list_devs()]
        for w in wallets:
            if db.get_dev(w) is None:
                db.upsert_dev(w, source="stats")
            res = await app.run_stats(w)
            print(f"{w} : {res}")
        print(f"Terminé. Crédits Helius utilisés aujourd'hui : {db.credits_today()}")
    db.close()


async def cmd_test_alert(s: Settings):
    """Envoie une fausse alerte pour vérifier que Telegram fonctionne."""
    async with httpx.AsyncClient() as http:
        tg = Telegram(s.telegram_bot_token, s.telegram_chat_id, http, dry_run=False)
        if not tg.configured:
            print("TELEGRAM_BOT_TOKEN et TELEGRAM_CHAT_ID manquent dans .env")
            return
        dev_w = "DevWa11et1111111111111111111111111111111111"
        db = Database(":memory:")
        db.upsert_dev(dev_w, "Dev Exemple", "dev", "Ceci est un TEST")
        db.update_dev_stats(dev_w, 12, 3, 850_000, 4_200_000)
        ident = Identity("solana", "NewWa11et111111111111111111111111111111111", dev_w, 1, dev_w, 2.5,
                         time.time() - 720)
        info = TokenInfo(chain="solana", token="TESTmint11111111111111111111111111111111pump",
                         creator=ident.wallet, name="Token Test", symbol="TEST", platform="pump.fun",
                         description="Message de test envoyé par devwatch.", native="SOL",
                         dev_buy_native=1.5, dev_buy_pct=4.2, mcap_native=30, mcap_usd=6000)
        sol = SolanaAdapter.__new__(SolanaAdapter)  # juste pour les liens
        text = "🧪 <b>TEST</b>\n" + format_creation_alert(info, ident, db.get_dev(dev_w), [],
                                                         s.stats.big_ath_usd, 5, "Solana",
                                                         SolanaAdapter.token_links(sol, info.token))
        ok = await tg.send(text, force=True)
        print("Message envoyé ✅" if ok else "Échec de l'envoi ❌ (voir le message d'erreur ci-dessus)")


def main(argv=None):
    p = argparse.ArgumentParser(prog="devwatch", description="Alertes quand un dev suivi crée un token")
    p.add_argument("--dir", default=".", help="dossier contenant config.yaml et .env")
    sub = p.add_subparsers(dest="cmd")
    sub.add_parser("run", help="lancer la surveillance (par défaut)")
    st = sub.add_parser("stats", help="calculer l'historique (tokens + ATH) des devs suivis")
    st.add_argument("wallet", nargs="?", help="un seul wallet (sinon tous)")
    sub.add_parser("test-alert", help="envoyer une alerte de test sur Telegram")
    sub.add_parser("check", help="vérifier l'installation (clés, Telegram, accès aux chaînes)")
    args = p.parse_args(argv)

    try:
        s = load_settings(args.dir)
    except Exception as e:
        print(f"❌ config.yaml : {e}")
        print("   Vérifie l'orthographe et l'indentation (des espaces, pas de tabulations).")
        sys.exit(1)
    if args.cmd == "check":
        from .check import print_report, run_checks
        sys.exit(print_report(asyncio.run(run_checks(s))))
    setup_logging(s)
    if args.cmd == "stats":
        asyncio.run(cmd_stats(s, args.wallet))
    elif args.cmd == "test-alert":
        asyncio.run(cmd_test_alert(s))
    else:
        asyncio.run(cmd_run(s))


if __name__ == "__main__":
    main()
