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

from .app import DevWatch
from .config import Settings, load_settings
from .db import Database, Identity
from .formatting import TokenInfo, format_creation_alert
from .market import GeckoTerminal, SolPrice
from .solana import HeliusRPC
from .stats import update_dev_history
from .streams import HeliusLogsWatcher, run_pumpportal
from .telegram import Telegram

log = logging.getLogger("devwatch")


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


def make_rpc(s: Settings, db: Database, http: httpx.AsyncClient) -> HeliusRPC | None:
    if not s.helius_api_key:
        return None
    return HeliusRPC(s.helius_api_key, http, s.helius.max_rps, on_credits=db.add_credits,
                     max_credits_per_day=s.helius.max_credits_per_day)


async def cmd_run(s: Settings):
    db = Database(s.db_path)
    async with httpx.AsyncClient(headers={"User-Agent": "devwatch/1.0"}) as http:
        tg = Telegram(s.telegram_bot_token, s.telegram_chat_id, http, s.dry_run)
        rpc = make_rpc(s, db, http)
        app = DevWatch(s, db, tg, http, rpc=rpc, sol_price=SolPrice(http), gecko=GeckoTerminal(http))
        n = app.import_devs_file()
        log.info("devs.yaml : %d devs importés ; %d devs en base", n, db.count("devs"))
        if rpc is None:
            log.warning("Pas de HELIUS_API_KEY : seuls les wallets déjà en base sont reconnus "
                        "(via PumpPortal). La détection des nouveaux wallets est DÉSACTIVÉE.")
        else:
            app.watcher = HeliusLogsWatcher(rpc.ws_url, app.on_wallet_logs,
                                            s.helius.max_subscriptions_per_connection,
                                            s.helius.max_connections)
        await app.sync_watcher()
        if app.watcher:
            app.watcher.start()
        log.info("Surveillance de %d wallets (dry_run=%s)", len(app.watched), s.dry_run)
        if not app.watched:
            log.warning("Aucun dev suivi : ajoute des wallets dans devs.yaml ou via /adddev")

        tasks = [asyncio.create_task(app.housekeeping()),
                 asyncio.create_task(app.ath_refresher()),
                 asyncio.create_task(tg.poll_commands(app.handle_command))]
        if s.pumpportal.enabled:
            tasks.append(asyncio.create_task(run_pumpportal(app.on_pumpportal_create)))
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
        if app.watcher:
            await app.watcher.stop()
    db.close()


async def cmd_stats(s: Settings, wallet: str | None):
    db = Database(s.db_path)
    async with httpx.AsyncClient(headers={"User-Agent": "devwatch/1.0"}) as http:
        rpc = make_rpc(s, db, http)
        if rpc is None:
            print("Il faut HELIUS_API_KEY dans .env pour calculer l'historique.")
            return
        app = DevWatch(s, db, None, http)
        app.import_devs_file()
        wallets = [wallet] if wallet else [d["wallet"] for d in db.list_devs()]
        gecko = GeckoTerminal(http)
        for w in wallets:
            if db.get_dev(w) is None:
                db.upsert_dev(w, source="stats")
            await update_dev_history(db, rpc, gecko, w, s.stats.max_transactions_per_dev,
                                     s.stats.max_tokens_per_dev, s.stats.big_ath_usd)
        print(f"Terminé. Crédits Helius utilisés aujourd'hui : {db.credits_today()}")
    db.close()


async def cmd_test_alert(s: Settings):
    """Envoie une fausse alerte pour vérifier que Telegram fonctionne."""
    async with httpx.AsyncClient() as http:
        tg = Telegram(s.telegram_bot_token, s.telegram_chat_id, http, dry_run=False)
        if not tg.configured:
            print("TELEGRAM_BOT_TOKEN et TELEGRAM_CHAT_ID manquent dans .env")
            return
        db = Database(":memory:")
        db.upsert_dev("DevWa11et1111111111111111111111111111111111", "Dev Exemple", "dev",
                      "Ceci est un TEST")
        db.update_dev_stats("DevWa11et1111111111111111111111111111111111", 12, 3, 850_000, 4_200_000)
        ident = Identity("NewWa11et111111111111111111111111111111111", "DevWa11et1111111111111111111111111111111111",
                         1, "DevWa11et1111111111111111111111111111111111", 2.5, time.time() - 720)
        info = TokenInfo(mint="TESTmint11111111111111111111111111111111pump", creator=ident.wallet,
                         name="Token Test", symbol="TEST", platform="pump.fun",
                         description="Message de test envoyé par devwatch.", dev_buy_sol=1.5,
                         dev_buy_pct=4.2, mcap_sol=30, mcap_usd=6000)
        text = "🧪 <b>TEST</b>\n" + format_creation_alert(info, ident, db.get_dev(ident.root_dev), [],
                                                         s.stats.big_ath_usd, 5)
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
    args = p.parse_args(argv)

    s = load_settings(args.dir)
    setup_logging(s)
    if args.cmd == "stats":
        asyncio.run(cmd_stats(s, args.wallet))
    elif args.cmd == "test-alert":
        asyncio.run(cmd_test_alert(s))
    else:
        asyncio.run(cmd_run(s))


if __name__ == "__main__":
    main()
