"""Cœur du programme : relie les flux, la base et Telegram."""
from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path

import yaml

from .config import Settings
from .db import CATEGORIES, Database, Identity
from .formatting import TokenInfo, esc, format_creation_alert, format_new_link, money, platform_of, short
from .market import extract_links, fetch_metadata
from .solana import (LAMPORTS_PER_SOL, CreditBudgetExceeded, classify_logs, extract_new_mints,
                     extract_sol_transfers, is_valid_address, signers, tx_failed)
from .stats import refresh_recent_aths

log = logging.getLogger(__name__)

PUMP_TOTAL_SUPPLY = 1_000_000_000  # pump.fun et letsbonk : 1 milliard de tokens


class DevWatch:
    def __init__(self, settings: Settings, db: Database, telegram, http, rpc=None, watcher=None,
                 sol_price=None, gecko=None):
        self.s = settings
        self.db = db
        self.tg = telegram
        self.http = http
        self.rpc = rpc
        self.watcher = watcher
        self.sol_price = sol_price
        self.gecko = gecko
        self.watched: dict[str, Identity] = {}
        self._budget_warned_day: str | None = None
        self._tasks: set[asyncio.Task] = set()
        self.started_at = time.time()
        self.seen_creations = 0

    # ------------------------------------------------------------------ état
    def refresh_watched(self):
        self.watched = self.db.watched()

    def identity(self, wallet: str) -> Identity | None:
        return self.watched.get(wallet)

    def _spawn(self, coro):
        t = asyncio.create_task(coro)
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)
        return t

    async def sync_watcher(self):
        """Aligne les abonnements websocket sur la liste des wallets surveillés."""
        self.refresh_watched()
        if self.watcher is None:
            return
        for w in set(self.watcher.wallets) - set(self.watched):
            await self.watcher.remove(w)
        # Les devs d'abord, puis les liens les plus proches
        for ident in sorted(self.watched.values(), key=lambda i: i.hops):
            await self.watcher.add(ident.wallet)

    def import_devs_file(self) -> int:
        path = Path(self.s.base_dir) / self.s.devs_file
        if not path.exists():
            return 0
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        n = 0
        for d in data.get("devs") or []:
            wallet = str(d.get("wallet", "")).strip()
            if not is_valid_address(wallet):
                log.error("devs.yaml : adresse invalide ignorée : %r", wallet)
                continue
            self.db.upsert_dev(wallet, str(d.get("nom") or ""), str(d.get("categorie") or "dev"),
                               str(d.get("notes") or ""), source="fichier")
            n += 1
        return n

    # ------------------------------------------------------------ créations
    async def on_pumpportal_create(self, msg: dict):
        """Appelé pour CHAQUE création pump.fun : doit rester très rapide."""
        self.seen_creations += 1
        creator = msg.get("traderPublicKey")
        ident = self.identity(creator)
        if ident is None:
            return
        info = TokenInfo(
            mint=msg["mint"], creator=creator, name=msg.get("name") or "", symbol=msg.get("symbol") or "",
            platform=platform_of(msg["mint"], msg.get("pool")), signature=msg.get("signature") or "",
            source="pumpportal")
        try:
            if msg.get("solAmount") is not None:
                info.dev_buy_sol = float(msg["solAmount"])
            if msg.get("initialBuy") is not None:
                info.dev_buy_pct = float(msg["initialBuy"]) / PUMP_TOTAL_SUPPLY * 100
            if msg.get("marketCapSol") is not None:
                info.mcap_sol = float(msg["marketCapSol"])
        except (TypeError, ValueError):
            pass
        self._spawn(self.handle_creation(ident, info, msg.get("uri") or ""))

    async def handle_creation(self, ident: Identity, info: TokenInfo, uri: str = ""):
        if not self.db.claim_alert(info.mint, info.creator, ident.root_dev, info.source):
            return  # déjà alerté (l'autre flux a été plus rapide)
        timeout = self.s.alert.metadata_timeout_s
        meta_task = asyncio.create_task(fetch_metadata(self.http, uri, timeout)) if uri else None
        price = None
        if self.sol_price is not None and info.mcap_sol is not None:
            try:
                price = await asyncio.wait_for(self.sol_price.get(), timeout)
            except asyncio.TimeoutError:
                price = None
        if price and info.mcap_sol is not None:
            info.mcap_usd = info.mcap_sol * price
        if meta_task:
            meta = await meta_task
            info.description = str(meta.get("description") or "")
            info.links = extract_links(meta)
            info.name = info.name or str(meta.get("name") or "")
            info.symbol = info.symbol or str(meta.get("symbol") or "")

        dev = self.db.get_dev(ident.root_dev)
        self.db.upsert_dev_token(ident.root_dev, info.mint, info.name, info.symbol, time.time())
        past = self.db.dev_tokens(ident.root_dev)
        text = format_creation_alert(info, ident, dev, past, self.s.stats.big_ath_usd,
                                     self.s.alert.top_past_tokens)
        self.db.set_alert_message(info.mint, text)
        log.info("ALERTE : %s (%s) créé par %s (dev %s, %d saut(s))",
                 info.name, info.mint, info.creator, ident.root_dev, ident.hops)
        await self.tg.send(text)

    # ------------------------------------------------- transactions des wallets suivis
    async def on_wallet_logs(self, wallet: str, value: dict):
        if value.get("err") or self.rpc is None:
            return
        kinds = classify_logs(value.get("logs"))
        if not kinds:
            return
        sig = value["signature"]
        try:
            if "create" in kinds and self.s.pumpportal.enabled:
                await asyncio.sleep(1.5)  # laisse PumpPortal (données plus riches) alerter d'abord
            tx = await self.rpc.get_transaction(sig)
        except CreditBudgetExceeded as e:
            await self._warn_budget(str(e))
            return
        if not tx or tx_failed(tx):
            return
        if "create" in kinds:
            await self._handle_tx_creation(wallet, tx, sig)
        if "transfer" in kinds:
            await self._handle_tx_funding(wallet, tx, sig)

    async def _handle_tx_creation(self, wallet: str, tx: dict, sig: str):
        ident = self.identity(wallet)
        if ident is None or wallet not in signers(tx):
            return  # la transaction mentionne le wallet mais n'est pas signée par lui
        for mint in extract_new_mints(tx):
            info = TokenInfo(mint=mint, creator=wallet, platform=platform_of(mint), signature=sig,
                             source="helius")
            uri = ""
            try:
                asset = await self.rpc.get_asset(mint) or {}
                content = asset.get("content") or {}
                md = content.get("metadata") or {}
                info.name, info.symbol = md.get("name") or "", md.get("symbol") or ""
                uri = content.get("json_uri") or ""
            except Exception as e:  # noqa: BLE001
                log.info("getAsset %s : %s", mint, e)
            await self.handle_creation(ident, info, uri)

    async def _handle_tx_funding(self, wallet: str, tx: dict, sig: str):
        parent = self.identity(wallet)
        if parent is None:
            return
        f = self.s.funding
        hops = parent.hops + 1
        if hops > f.max_hops:
            return
        ignore = set(f.ignore_destinations)
        for dest, lamports in extract_sol_transfers(tx, wallet).items():
            amount = lamports / LAMPORTS_PER_SOL
            if amount < f.min_sol or dest in ignore or dest in self.watched:
                continue
            try:
                sigs = await self.rpc.get_signatures(dest, limit=f.fresh_max_signatures + 1)
            except CreditBudgetExceeded as e:
                await self._warn_budget(str(e))
                return
            if len(sigs) > f.fresh_max_signatures:
                continue  # wallet déjà utilisé : pas un "nouveau wallet"
            if not self.db.add_link(dest, parent.root_dev, wallet, hops, amount, sig, f.link_ttl_days):
                continue
            log.info("Lien : %s financé par %s (%.2f SOL, dev %s, %d saut(s))",
                     dest, wallet, amount, parent.root_dev, hops)
            self.refresh_watched()
            if self.watcher is not None:
                await self.watcher.add(dest)
            if f.notify_new_link:
                await self.tg.send(format_new_link(dest, parent, self.db.get_dev(parent.root_dev),
                                                   amount, hops, sig))

    async def _warn_budget(self, why: str):
        day = time.strftime("%Y-%m-%d")
        log.warning(why)
        if self._budget_warned_day != day:
            self._budget_warned_day = day
            await self.tg.send(f"⚠️ {esc(why)}. Les créations pump.fun restent détectées via "
                               "PumpPortal, mais les nouveaux wallets ne sont plus repérés "
                               "jusqu'à demain.", force=True)

    # ------------------------------------------------------------- tâches de fond
    async def housekeeping(self):
        while True:
            await asyncio.sleep(3600)
            expired = self.db.purge_expired_links()
            if expired:
                log.info("%d wallets reliés expirés, plus surveillés", len(expired))
                await self.sync_watcher()

    async def ath_refresher(self, first_delay_s: float = 600):
        """Met à jour l'ATH des tokens récents des devs suivis, à intervalle régulier."""
        st = self.s.stats
        if not st.refresh_ath_every_hours or self.gecko is None:
            return
        await asyncio.sleep(first_delay_s)
        while True:
            try:
                await refresh_recent_aths(self.db, self.gecko, st.refresh_ath_max_age_days,
                                          st.big_ath_usd, st.refresh_ath_max_tokens)
            except Exception:  # noqa: BLE001 — ne jamais arrêter le bot pour ça
                log.exception("Mise à jour des ATH")
            await asyncio.sleep(st.refresh_ath_every_hours * 3600)

    # ------------------------------------------------------------------ commandes
    async def handle_command(self, cmd: str, args: list[str]) -> str:
        if cmd in ("/start", "/aide", "/help"):
            return HELP
        if cmd in ("/adddev", "/addperso"):
            if not args or not is_valid_address(args[0]):
                return f"Usage : {cmd} &lt;wallet&gt; [nom]"
            category = "personnalite" if cmd == "/addperso" else "dev"
            name = " ".join(args[1:])
            new = self.db.upsert_dev(args[0], name, category, source="telegram")
            await self.sync_watcher()
            return (f"{'Ajouté' if new else 'Mis à jour'} : <code>{esc(args[0])}</code> "
                    f"({esc(name) or 'sans nom'}, {CATEGORIES[category]}). "
                    "Historique : lance <code>python -m devwatch stats</code> sur l'ordinateur.")
        if cmd == "/deldev":
            if not args:
                return "Usage : /deldev &lt;wallet&gt;"
            removed = self.db.remove_dev(args[0])
            await self.sync_watcher()
            return (f"Supprimé ({len(removed)} wallet(s) plus surveillé(s))." if removed
                    else "Ce wallet n'est pas dans la liste.")
        if cmd == "/devs":
            devs = self.db.list_devs()
            if not devs:
                return "Aucun dev suivi. Ajoute-en avec /adddev ou dans devs.yaml."
            lines = [f"<b>{len(devs)} devs suivis</b>"]
            for d in devs[:60]:
                stats = (f" — {d['tokens_big'] or 0} gros / {d['tokens_created'] or 0} tokens, "
                         f"meilleur {money(d['max_ath_usd'])}") if d["stats_updated_at"] else ""
                lines.append(f"• {esc(d['name'] or short(d['wallet']))} "
                             f"[{CATEGORIES.get(d['category'], d['category'])}] "
                             f"<code>{esc(d['wallet'])}</code>{stats}")
            return "\n".join(lines)
        if cmd == "/liens":
            rows = self.db.recent_links()
            if not rows:
                return "Aucun nouveau wallet détecté pour l'instant."
            return "\n".join(["<b>Derniers wallets financés par des devs suivis</b>"] + [
                f"• <code>{esc(r['wallet'])}</code> ← {esc(short(r['parent']))} "
                f"({r['amount_sol']:.2f} SOL, {r['hops']} saut(s))" for r in rows])
        if cmd == "/status":
            ws = len(self.watcher.wallets) if self.watcher else 0
            return (f"<b>Statut</b>\n"
                    f"Mode : {'DRY-RUN (alertes dans le log)' if self.s.dry_run else 'réel'}"
                    f"{' — EN PAUSE' if self.tg.paused else ''}\n"
                    f"Devs suivis : {self.db.count('devs')} | wallets reliés : {self.db.count('wallet_links')}\n"
                    f"Wallets surveillés en direct (Helius) : {ws}\n"
                    f"Créations vues depuis le démarrage : {self.seen_creations}\n"
                    f"Alertes envoyées (total) : {self.db.count('alerts')}\n"
                    f"Crédits Helius aujourd'hui : {self.db.credits_today()} / "
                    f"{self.s.helius.max_credits_per_day}")
        if cmd == "/pause":
            self.tg.paused = True
            return "⏸ Alertes en pause (la surveillance continue). /resume pour reprendre."
        if cmd == "/resume":
            self.tg.paused = False
            return "▶️ Alertes réactivées."
        return "Commande inconnue. /aide pour la liste."


HELP = """<b>devwatch</b> — alerte quand un dev suivi crée un token
/adddev &lt;wallet&gt; [nom] — suivre un dev
/addperso &lt;wallet&gt; &lt;nom&gt; — suivre une personnalité connue
/deldev &lt;wallet&gt; — ne plus suivre
/devs — liste des devs suivis
/liens — derniers nouveaux wallets détectés
/status — état du bot
/pause, /resume — couper / remettre les alertes"""
