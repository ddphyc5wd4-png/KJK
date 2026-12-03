"""Cœur du programme, indépendant des chaînes : relie les adaptateurs, la base et Telegram."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path

import yaml

from .config import Settings
from .db import CATEGORIES, Database, Identity, address_family, normalize_address
from .formatting import (TokenInfo, ago, esc, format_bundle, format_creation_alert, format_new_link,
                         link_line, money, num, short, token_title)
from .market import extract_links, fetch_metadata
from .performance import dev_performance, dev_score, peak_multiple, score_badge
from .stats import recompute_dev_stats, refresh_recent_aths, update_dev_history

log = logging.getLogger(__name__)


class DevWatch:
    def __init__(self, settings: Settings, db: Database, telegram, http, adapters: list | None = None,
                 sol_price=None, gecko=None):
        self.s = settings
        self.db = db
        self.tg = telegram
        self.http = http
        self.adapters = {a.name: a for a in (adapters or [])}
        for a in self.adapters.values():
            a.bind(self)
        self.sol_price = sol_price   # TODO multi-chaînes : un prix par monnaie native
        self.gecko = gecko
        self.watched: dict[tuple[str, str], Identity] = {}
        self._budget_warned: dict[str, str] = {}
        self._tasks: set[asyncio.Task] = set()
        self._stats_running: set[str] = set()
        self._down_alerted: set[str] = set()   # flux pour lesquels l'alarme est partie
        self._pending_links: dict[tuple[str, str], list] = {}   # financements en attente de regroupement
        self.discovery = None   # branché par __main__ si la chaîne Solana est active
        self.started_at = time.time()

    # ------------------------------------------------------------------ état
    @property
    def chain_families(self) -> dict[str, str]:
        return {name: a.family for name, a in self.adapters.items()}

    def refresh_watched(self):
        self.watched = self.db.watched(self.chain_families)

    def identity(self, chain: str, wallet: str | None) -> Identity | None:
        if not wallet:
            return None
        return self.watched.get((chain, normalize_address(wallet)))

    def adapters_for(self, wallet: str) -> list:
        fam = address_family(wallet)
        return [a for a in self.adapters.values() if a.family == fam]

    def spawn(self, coro):
        t = asyncio.create_task(coro)
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)
        return t

    async def sync_watchers(self):
        """Aligne les abonnements de chaque chaîne sur la liste des wallets surveillés."""
        self.refresh_watched()
        for name, adapter in self.adapters.items():
            wanted = sorted((i for (c, _), i in self.watched.items() if c == name), key=lambda i: i.hops)
            wanted_set = {i.wallet for i in wanted}
            for w in set(adapter.watching) - wanted_set:
                await adapter.unwatch(w)
            for ident in wanted:  # les devs d'abord, puis les liens les plus proches
                await adapter.watch(ident.wallet)

    def import_devs_file(self) -> int:
        path = Path(self.s.base_dir) / self.s.devs_file
        if not path.exists():
            return 0
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        n = 0
        for d in data.get("devs") or []:
            wallet = str(d.get("wallet", "")).strip()
            if address_family(wallet) is None:
                log.error("devs.yaml : adresse invalide ignorée : %r", wallet)
                continue
            self.db.upsert_dev(wallet, str(d.get("nom") or ""), str(d.get("categorie") or "dev"),
                               str(d.get("notes") or ""), source="fichier")
            n += 1
        return n

    # ------------------------------------------------------------ événements des chaînes
    async def on_creation(self, ident: Identity, info: TokenInfo, uri: str = ""):
        """Un wallet surveillé vient de créer un token.
        L'alerte part TOUT DE SUITE ; la description et les liens (souvent lents à charger depuis IPFS)
        sont ajoutés ensuite en modifiant le message."""
        if not self.db.claim_alert(info.chain, info.token, info.creator, ident.root_dev, info.source):
            return  # déjà alerté (un autre flux a été plus rapide)
        timeout = self.s.alert.metadata_timeout_s
        meta_task = asyncio.create_task(fetch_metadata(self.http, uri, timeout)) if uri else None
        if self.sol_price is not None and info.mcap_native is not None and info.native == "SOL":
            try:   # prix du SOL : presque toujours déjà en mémoire
                price = await asyncio.wait_for(self.sol_price.get(), min(timeout, 2))
            except asyncio.TimeoutError:
                price = None
            if price:
                info.mcap_usd = info.mcap_native * price

        dev = self.db.get_dev(ident.root_dev)
        self.db.upsert_dev_token(info.chain, ident.root_dev, info.token, info.name, info.symbol, time.time())
        if dev is not None and dev["stats_updated_at"]:
            recompute_dev_stats(self.db, ident.root_dev, self.s.stats.big_ath_usd)
            dev = self.db.get_dev(ident.root_dev)
        log.info("ALERTE [%s] : %s (%s) créé par %s (dev %s, %d saut(s))",
                 info.chain, info.name, info.token, info.creator, ident.root_dev, ident.hops)

        # Dev mis en silence par toi (/silence) : alerte gardée pour le récap, pas envoyée
        if self.is_silenced(ident.root_dev):
            self.db.finish_alert(info.chain, info.token, info.name, info.symbol, "", info.mcap_usd, 0)
            self.db.mute_alert(info.chain, info.token)
            if meta_task:
                meta_task.cancel()
            log.info("Alerte non envoyée : dev %s en silence", ident.root_dev)
            return

        # Dev qui lance en série : alerte regroupée
        limit = self.s.alert.max_alerts_per_dev_per_hour
        if limit:
            n = self.db.count_dev_alerts_since(ident.root_dev, time.time() - 3600)
            if n > limit:
                self.db.finish_alert(info.chain, info.token, info.name, info.symbol, "", info.mcap_usd, 0)
                self.db.mute_alert(info.chain, info.token)
                if meta_task:
                    meta_task.cancel()
                if n == limit + 1:
                    name = esc((dev["name"] if dev else "") or short(ident.root_dev))
                    await self.tg.send(
                        f"🔁 <b>{name}</b> lance des tokens en série ({n} en 1 h). Ses prochaines "
                        "créations de l'heure sont regroupées : tu les verras avec /recap.\n"
                        f"Dernier : {token_title(info.name, info.symbol)} <code>{esc(info.token)}</code>")
                return

        instant = self.s.alert.instant
        if meta_task and not instant:
            self._apply_metadata(info, await meta_task)
            meta_task = None
        text = self._alert_text(info, ident, dev)
        self.db.finish_alert(info.chain, info.token, info.name, info.symbol, text, info.mcap_usd,
                             self.s.followup.track_days)
        buttons = self.dev_buttons(ident.root_dev)
        msg_id = await self.tg.send_alert(text, buttons=buttons)
        if meta_task:
            before = (info.description, dict(info.links), info.name, info.symbol)
            self._apply_metadata(info, await meta_task)
            if (info.description, info.links, info.name, info.symbol) != before:
                text = self._alert_text(info, ident, dev)
                self.db.finish_alert(info.chain, info.token, info.name, info.symbol, text, info.mcap_usd,
                                     self.s.followup.track_days)
                await self.tg.edit(msg_id, text, buttons=buttons)

    @staticmethod
    def _apply_metadata(info: TokenInfo, meta: dict):
        info.description = str(meta.get("description") or "")
        info.links = extract_links(meta)
        info.name = info.name or str(meta.get("name") or "")
        info.symbol = info.symbol or str(meta.get("symbol") or "")

    def _alert_text(self, info: TokenInfo, ident: Identity, dev) -> str:
        adapter = self.adapters.get(info.chain)
        score, _, perf = self.dev_score(ident.root_dev, exclude_token=info.token)
        past = perf.summary() if perf.alerts else "première alerte pour ce dev"
        score_line = f"{score_badge(score)} Score du dev : <b>{score}/100</b> — alertes passées : {past}"
        return format_creation_alert(
            info, ident, dev, self.db.dev_tokens(ident.root_dev), self.s.stats.big_ath_usd,
            self.s.alert.top_past_tokens, adapter.label if adapter else info.chain,
            adapter.token_links(info.token) if adapter else [], score_line=score_line)

    def dev_score(self, wallet: str, exclude_token: str | None = None):
        """(score 0-100, raisons, performance après alerte) d'un dev."""
        alerts = [a for a in self.db.alerts_of_dev(wallet, limit=1000) if a["token"] != exclude_token]
        perf = dev_performance(alerts, self.s.followup.min_ref_mcap_usd)
        score, reasons = dev_score(self.db.get_dev(wallet), perf, self.s.stats.big_ath_usd)
        return score, reasons, perf

    def is_silenced(self, wallet: str) -> bool:
        until = self.db.kv_get(f"silence:{wallet}")
        return bool(until) and float(until) > time.time()

    @staticmethod
    def dev_buttons(wallet: str):
        return [[("📋 Fiche du dev", f"dev|{wallet}"), ("📊 Historique", f"stats|{wallet}")],
                [("🔕 Ne plus suivre ce dev", f"askdel|{wallet}")]]

    async def on_funding(self, chain: str, parent_wallet: str, dest: str, amount: float, tx_id: str):
        """Un wallet surveillé vient d'envoyer `amount` (monnaie native) à `dest`."""
        adapter = self.adapters[chain]
        parent = self.identity(chain, parent_wallet)
        if parent is None:
            return
        f = self.s.funding
        hops = parent.hops + 1
        dest = normalize_address(dest)
        why = None
        if hops > f.max_hops:
            why = f"trop de sauts ({hops})"
        elif amount < adapter.min_funding:
            why = f"montant trop petit ({amount:.4f} {adapter.native})"
        elif dest in {normalize_address(a) for a in f.ignore_destinations}:
            why = "adresse ignorée"
        elif self.identity(chain, dest) is not None:
            why = "déjà surveillé"
        elif not await adapter.is_fresh(dest, f.fresh_max_transactions):
            why = "wallet déjà utilisé"   # (ou impossible à vérifier)
        if why:
            log.debug("Envoi [%s] %s -> %s (%.4f %s) ignoré : %s",
                      chain, parent.wallet, dest, amount, adapter.native, why)
            return
        if not self.db.add_link(chain, dest, parent.root_dev, parent.wallet, hops, amount, tx_id,
                                f.link_ttl_days):
            return
        log.info("Lien [%s] : %s financé par %s (%.3f %s, dev %s, %d saut(s))",
                 chain, dest, parent.wallet, amount, adapter.native, parent.root_dev, hops)
        self.refresh_watched()
        await adapter.watch(dest)
        if f.notify_new_link and not self.is_silenced(parent.root_dev):
            # Les financements d'un même dev sont regroupés sur une courte fenêtre : financer
            # plusieurs wallets neufs d'un coup annonce souvent un lancement (achats « bundle »).
            key = (chain, parent.root_dev)
            batch = self._pending_links.setdefault(key, [])
            batch.append((dest, parent, amount, hops, tx_id))
            if self.s.funding.group_window_s <= 0:
                await self.flush_links(key)
            elif len(batch) == 1:
                self.spawn(self._flush_links_later(key))

    async def _flush_links_later(self, key: tuple[str, str]):
        await asyncio.sleep(self.s.funding.group_window_s)
        await self.flush_links(key)

    async def flush_all_links(self):
        for key in list(self._pending_links):
            await self.flush_links(key)

    async def flush_links(self, key: tuple[str, str]):
        batch = self._pending_links.pop(key, [])
        if not batch:
            return
        chain, root = key
        adapter = self.adapters[chain]
        dev = self.db.get_dev(root)
        buttons = [[("📋 Fiche du dev", f"dev|{root}")]]
        if len(batch) == 1:
            dest, parent, amount, hops, tx_id = batch[0]
            await self.tg.send(format_new_link(adapter.label, adapter.native, dest, parent, dev, amount, hops,
                                               adapter.tx_url(tx_id)), buttons=buttons)
        else:
            await self.tg.send(format_bundle(adapter.label, adapter.native, root, dev,
                                             [(d, a) for d, _, a, _, _ in batch],
                                             self.s.funding.group_window_s), buttons=buttons)

    async def on_graduation(self, chain: str, token: str, creators: list[str]):
        """Un token a terminé sa bonding curve (migration pump.fun), confirmé sur la chaîne."""
        alert = self.db.get_alert(chain, token)
        flag = f"grad:{chain}:{token}"
        if (alert is not None and not alert["muted"] and self.s.followup.notify_graduation
                and not self.db.kv_get(flag)):
            self.db.kv_set(flag, "1")
            adapter = self.adapters.get(chain)
            await self.tg.send(
                f"🎓 <b>{token_title(alert['name'], alert['symbol'])}</b> a migré : sa bonding curve est "
                f"terminée, le token a vraiment décollé (alerté il y a {ago(alert['created_at'])}).\n"
                f"<code>{esc(token)}</code>\n" + link_line((adapter.token_links(token) if adapter else [])[:2]),
                buttons=self.dev_buttons(alert["root_dev"]))
        d = self.s.discovery
        since = time.time() - d.graduations_window_days * 86400
        for creator in creators:
            self.db.add_graduation(chain, token, creator)
            if (self.discovery is None or not d.from_graduations or self.db.get_dev(creator) is not None):
                continue
            n = self.db.count_graduations(creator, since)
            if n >= d.min_graduations:
                self.spawn(self.discovery.consider_graduate(creator, token, n))

    async def warn_budget(self, chain: str, why: str):
        day = time.strftime("%Y-%m-%d")
        log.warning("[%s] %s", chain, why)
        if self._budget_warned.get(chain) != day:
            self._budget_warned[chain] = day
            await self.tg.send(f"⚠️ {esc(why)}. Les nouveaux wallets ne sont plus repérés sur "
                               f"{esc(chain)} jusqu'à demain (les devs connus restent surveillés "
                               "via PumpPortal sur pump.fun).", force=True)

    # ------------------------------------------------------------- tâches de fond
    async def housekeeping(self):
        while True:
            await asyncio.sleep(3600)
            day = time.strftime("%Y-%m-%d")
            if self.s.db_path and self.db.kv_get("backup:last") != day:
                try:
                    dest = self.db.backup_to(Path(self.s.base_dir) / self.s.data_dir / "backups")
                    self.db.kv_set("backup:last", day)
                    log.info("Sauvegarde de la base : %s", dest)
                except Exception:
                    log.exception("Sauvegarde de la base")
            self.db.purge_graduations(time.time() - 90 * 86400)
            expired = self.db.purge_expired_links()
            if expired:
                log.info("%d wallets reliés expirés, plus surveillés", len(expired))
                await self.sync_watchers()

    async def check_streams_once(self, now: float | None = None):
        """Alarme si un flux temps réel est coupé depuis trop longtemps ; message quand il revient."""
        limit = self.s.alert.stream_down_alarm_s
        if not limit:
            return
        now = now or time.time()
        for a in self.adapters.values():
            for h in a.health():
                down_for = now - h.last_ok
                if not h.connected and down_for > limit and h.name not in self._down_alerted:
                    self._down_alerted.add(h.name)
                    await self.tg.send(f"⚠️ <b>Flux coupé</b> : {esc(h.name)} ne répond plus depuis "
                                       f"{down_for / 60:.0f} min. Le bot réessaie tout seul ; les "
                                       "alertes de cette source peuvent manquer en attendant.", force=True)
                elif h.connected and h.name in self._down_alerted:
                    self._down_alerted.discard(h.name)
                    await self.tg.send(f"✅ Flux rétabli : {esc(h.name)}", force=True)

    async def stream_watchdog(self, every_s: float = 30):
        while True:
            await asyncio.sleep(every_s)
            try:
                await self.check_streams_once()
            except Exception:
                log.exception("Surveillance des flux")

    def daily_recap(self, now: float | None = None) -> str:
        now = now or time.time()
        since = now - 86400
        alerts = self.db.alerts_since(since)
        links = self.db.links_since(since)
        found = self.db.discoveries_since(since)
        lines = ["📋 <b>Récap des dernières 24 h</b>", ""]
        if alerts:
            lines.append(f"🚨 <b>{len(alerts)} alerte(s)</b>")
            muted = sum(1 for r in alerts if r["muted"])
            if muted:
                lines.append(f"(dont {muted} regroupée(s) : devs qui lancent en série)")
            for r in alerts:
                dev = self.db.get_dev(r["root_dev"])
                mult = (r["last_mcap_usd"] / r["ref_mcap_usd"]
                        if r["last_mcap_usd"] and r["ref_mcap_usd"] else None)
                perf = f" → ×{num(mult, 1)}" if mult else ""
                lines.append(f"• {token_title(r['name'], r['symbol'])} ({esc(r['chain'])}) — "
                             f"{esc((dev['name'] if dev else '') or short(r['root_dev']))} — "
                             f"mcap {money(r['last_mcap_usd'])}{perf}")
        else:
            lines.append("🚨 Aucune alerte.")
        lines.append(f"👀 Nouveaux wallets financés par des devs suivis : {len(links)}")
        if found:
            lines.append(f"🔎 Devs découverts : {len(found)}")
        lines.append(f"👥 Devs suivis : {self.db.count('devs')} | wallets reliés actifs : "
                     f"{sum(1 for i in self.watched.values() if i.hops > 0)}")
        problems = [h.name for a in self.adapters.values() for h in a.health() if not h.connected]
        lines.append("🩺 Flux : " + ("tout fonctionne" if not problems else "coupés : " + ", ".join(problems)))
        sol_rpc = getattr(self.adapters.get("solana"), "rpc", None)
        if getattr(sol_rpc, "on_credits", None):
            lines.append(f"Crédits Helius aujourd'hui : {self.db.credits_today()}")
        return "\n".join(lines)

    def weekly_report(self, now: float | None = None) -> tuple[str, list]:
        """Bilan des 7 derniers jours + suggestions. Retourne (texte, boutons)."""
        now = now or time.time()
        min_ref = self.s.followup.min_ref_mcap_usd
        alerts = [a for a in self.db.alerts_since(now - 7 * 86400) if not a["muted"]]
        lines = ["📊 <b>Bilan de la semaine</b>", ""]
        if not alerts:
            lines.append("Aucune alerte cette semaine.")
        else:
            perf = dev_performance(alerts, min_ref)
            lines.append(f"🚨 {perf.alerts} alerte(s) — résultat connu pour {perf.measured} : "
                         f"{perf.x2} à ×2+, {perf.x5} à ×5+, {perf.x10} à ×10+, {perf.collapses} effondrement(s)")
            ranked = sorted(((peak_multiple(a, min_ref) or 0, a) for a in alerts), key=lambda x: -x[0])
            best = [(m, a) for m, a in ranked if m >= 1][:3]
            if best:
                lines += ["", "🏆 <b>Meilleures alertes</b>"] + [
                    f"• {token_title(a['name'], a['symbol'])} : ×{num(m, 1)} (dev "
                    f"{esc((self.db.get_dev(a['root_dev']) or {'name': ''})['name'] or short(a['root_dev']))})"
                    for m, a in best]
            by_dev: dict[str, list] = {}
            for a in alerts:
                by_dev.setdefault(a["root_dev"], []).append(a)
            lines += ["", "👥 <b>Devs actifs cette semaine</b>"]
            for root, rows in sorted(by_dev.items(), key=lambda kv: -self.dev_score(kv[0])[0])[:10]:
                dev = self.db.get_dev(root)
                score = self.dev_score(root)[0]
                lines.append(f"• {score_badge(score)} {esc((dev['name'] if dev else '') or short(root))} "
                             f"({score}/100) : {dev_performance(rows, min_ref).summary()}")
        # Suggestions : devs qui ne donnent rien depuis un mois
        buttons = []
        month = self.db.alerts_since(now - 30 * 86400)
        weak = []
        for root in {a["root_dev"] for a in month}:
            p = dev_performance([a for a in month if a["root_dev"] == root], min_ref)
            if p.measured >= 3 and p.x2 == 0 and self.db.get_dev(root) is not None:
                weak.append((root, p))
        if weak:
            lines += ["", "💡 <b>À ne plus suivre ?</b> (3 alertes ou plus en 30 jours, aucune à ×2)"]
            for root, p in weak[:5]:
                dev = self.db.get_dev(root)
                lines.append(f"• {esc(dev['name'] or short(root))} : {p.summary()}")
                buttons.append([(f"🔕 Ne plus suivre {(dev['name'] or short(root))[:20]}", f"askdel|{root}")])
        found = self.db.discoveries_since(now - 7 * 86400)
        lines += ["", f"🔎 Devs découverts cette semaine : {len(found)} | "
                      f"👀 nouveaux wallets reliés : {len(self.db.links_since(now - 7 * 86400))}"]
        return "\n".join(lines), buttons

    async def recap_loop(self):
        hour = self.s.alert.daily_recap_hour
        if hour is None or hour < 0:
            return
        while True:
            now = time.time()
            lt = time.localtime(now)
            target = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, hour, 0, 0, 0, 0, -1))
            if target <= now:
                target += 86400
            await asyncio.sleep(target - now)
            try:
                await self.tg.send(self.daily_recap(), force=True)
                if time.localtime().tm_wday == self.s.alert.weekly_report_day:
                    text, buttons = self.weekly_report()
                    await self.tg.send(text, force=True, buttons=buttons)
            except Exception:
                log.exception("Récap quotidien")

    def dev_card(self, wallet: str) -> str:
        """Fiche complète d'un dev (commande /dev)."""
        dev = self.db.get_dev(wallet)
        if dev is None:
            return "Ce wallet n'est pas suivi. Ajoute-le avec /adddev ou /addperso."
        lines = [f"👤 <b>{esc(dev['name'] or short(dev['wallet']))}</b> — "
                 f"{esc(CATEGORIES.get(dev['category'], dev['category']))}",
                 f"Wallet : <code>{esc(dev['wallet'])}</code>",
                 f"Ajouté par : {esc(dev['source'])}, il y a {ago(dev['added_at'])}"]
        chains = [a.label for a in self.adapters_for(dev["wallet"])]
        lines.append("Surveillé sur : " + (", ".join(chains) if chains else "aucune chaîne active"))
        score, reasons, perf = self.dev_score(dev["wallet"])
        lines.append(f"{score_badge(score)} <b>Score : {score}/100</b> ({esc(', '.join(reasons))})")
        lines.append(f"Résultats après alerte : {perf.summary()}")
        grads = self.db.count_graduations(dev["wallet"], time.time() - 30 * 86400)
        if grads:
            lines.append(f"🎓 Tokens ayant migré (30 derniers jours) : {grads}")
        if dev["notes"]:
            lines.append(f"Notes : {esc(dev['notes'])}")
        if dev["stats_updated_at"]:
            lines.append(f"Historique : {dev['tokens_created'] or 0} tokens, {dev['tokens_big'] or 0} au-dessus de "
                         f"{money(self.s.stats.big_ath_usd)} d'ATH ; moyenne {money(dev['avg_ath_usd'])}, "
                         f"meilleur {money(dev['max_ath_usd'])} (calculé il y a {ago(dev['stats_updated_at'])})")
        else:
            lines.append(f"Historique : pas encore calculé — /stats {esc(dev['wallet'])}")
        best = [r for r in self.db.dev_tokens(dev["wallet"]) if r["ath_usd"]][:10]
        if best:
            lines += ["", "<b>Meilleurs tokens</b>"] + [
                f"• {esc(r['symbol'] or r['name'] or short(r['token']))} ({esc(r['chain'])}) : ATH {money(r['ath_usd'])}"
                for r in best]
        links = self.db.links_of_dev(dev["wallet"])
        if links:
            lines += ["", f"<b>Wallets reliés surveillés ({len(links)})</b>"] + [
                f"• <code>{esc(r['wallet'])}</code> ({esc(r['chain'])}, {num(r['amount'])}, "
                f"{r['hops']} saut(s), il y a {ago(r['linked_at'])})" for r in links[:15]]
        alerts = self.db.alerts_of_dev(dev["wallet"])
        if alerts:
            lines += ["", "<b>Dernières alertes</b>"] + [
                f"• {token_title(r['name'], r['symbol'])} il y a {ago(r['created_at'])}"
                + (f" — ×{num(r['last_mcap_usd'] / r['ref_mcap_usd'], 1)}"
                   if r["last_mcap_usd"] and r["ref_mcap_usd"] else "") for r in alerts]
        return "\n".join(lines)

    def export_devs(self) -> str:
        """Tous les devs au format de devs.yaml (sauvegarde à copier-coller)."""
        devs = self.db.list_devs()
        if not devs:
            return "Aucun dev à exporter."
        out = ["devs:"]
        for d in devs:
            out.append(f'  - wallet: "{d["wallet"]}"')
            if d["name"]:
                out.append(f'    nom: "{d["name"].replace(chr(34), "")}"')
            out.append(f'    categorie: {d["category"]}')
            if d["notes"]:
                out.append(f'    notes: "{d["notes"].replace(chr(34), "")[:200]}"')
        return ("💾 Ta liste de devs (à copier dans devs.yaml pour la sauvegarder) :\n<pre>"
                + esc("\n".join(out)) + "</pre>")

    @property
    def gecko_networks(self) -> dict[str, str]:
        return {n: a.geckoterminal_id for n, a in self.adapters.items() if a.geckoterminal_id}

    async def ath_refresher(self, first_delay_s: float = 600):
        """Met à jour l'ATH des tokens récents des devs suivis, à intervalle régulier."""
        st = self.s.stats
        if not st.refresh_ath_every_hours or self.gecko is None:
            return
        await asyncio.sleep(first_delay_s)
        while True:
            try:
                await refresh_recent_aths(self.db, self.gecko, self.gecko_networks,
                                          st.refresh_ath_max_age_days, st.big_ath_usd,
                                          st.refresh_ath_max_tokens)
            except Exception:
                log.exception("Mise à jour des ATH")
            await asyncio.sleep(st.refresh_ath_every_hours * 3600)

    async def run_stats(self, wallet: str) -> dict:
        st = self.s.stats
        return await update_dev_history(self.db, self.adapters_for(wallet), self.gecko, wallet,
                                        st.max_transactions_per_dev, st.max_tokens_per_dev, st.big_ath_usd)

    async def _stats_and_report(self, wallet: str):
        try:
            res = await self.run_stats(wallet)
            dev = self.db.get_dev(wallet)
            best = [r for r in self.db.dev_tokens(wallet) if r["ath_usd"]][:5]
            lines = [f"📊 Historique de <b>{esc((dev['name'] if dev else '') or short(wallet))}</b>",
                     f"{res['tokens']} tokens trouvés, {res['big']} au-dessus de "
                     f"{money(self.s.stats.big_ath_usd)} d'ATH",
                     f"Moyenne des ATH : {money(res['avg_ath'])} | Meilleur : {money(res['max_ath'])}"]
            if best:
                lines.append("Meilleurs : " + ", ".join(
                    f"{esc(r['symbol'] or short(r['token']))} ({money(r['ath_usd'])})" for r in best))
            await self.tg.reply("\n".join(lines))
        except Exception as e:
            log.exception("Historique de %s", wallet)
            await self.tg.reply(f"❌ Historique de {esc(short(wallet))} impossible : {esc(e)}")
        finally:
            self._stats_running.discard(wallet)

    def top_report(self, days: float = 30) -> tuple[str, list]:
        """Classement des créateurs dont le plus de tokens ont migré (vu par le bot)."""
        top = self.db.top_graduates(time.time() - days * 86400, limit=10)
        if not top:
            return ("Aucune migration enregistrée pour l'instant : le classement se remplit pendant que le "
                    "bot tourne (environ une migration par minute sur pump.fun)."), []
        lines = [f"🏅 <b>Créateurs dont le plus de tokens ont migré</b> ({days:.0f} derniers jours)", ""]
        buttons = []
        for i, (w, n) in enumerate(top, 1):
            dev = self.db.get_dev(w)
            if dev is not None:
                label = f"✅ suivi ({esc(dev['name'] or short(w))})"
            else:
                seen = self.db.kv_get(f"discovery:{w}")
                verdict = json.loads(seen).get("reason") if seen else None
                label = "non suivi" + (f" — analysé : {esc(verdict)}" if verdict else "")
                if len(buttons) < 5:
                    buttons.append([(f"➕ Suivre {short(w)} ({n} migrations)", f"adddev|{w}")])
            lines.append(f"{i}. <code>{esc(w)}</code> : 🎓 {n} — {label}")
        lines += ["", "Un même créateur peut être un robot qui lance beaucoup de tokens : vérifie avec /qui "
                      "sur un de ses tokens, ou /dev après l'avoir suivi."]
        return "\n".join(lines), buttons

    async def find_token_creators(self, token: str) -> tuple[str | None, list[str]]:
        """(chaîne, [créateurs]) d'un token : pump.fun via la bonding curve (déployeur + créateur
        déclaré), sinon l'adresse de développeur donnée par GeckoTerminal."""
        fam = address_family(token)
        for adapter in self.adapters.values():
            if adapter.family != fam:
                continue
            creators = []
            if hasattr(adapter, "pump_creators"):
                try:
                    creators = await adapter.pump_creators(token)
                except Exception as e:
                    log.info("Bonding curve de %s illisible : %s", token, e)
            if not creators and adapter.geckoterminal_id:
                dev = await self.gecko.token_developer(adapter.geckoterminal_id, token)
                creators = [normalize_address(dev)] if dev else []
            if creators:
                return adapter.name, creators
        return None, []

    async def _who_and_report(self, token: str):
        try:
            await self.tg.reply(*await self.who_report(token))
        except Exception as e:
            log.exception("/qui %s", token)
            await self.tg.reply(f"❌ Recherche impossible : {esc(e)}")

    async def who_report(self, token: str) -> tuple[str, list]:
        """Texte + boutons de la réponse à /qui."""
        chain, creators = await self.find_token_creators(token)
        if not creators:
            return ("Je n'ai pas trouvé le créateur de ce token (ni pump.fun, ni GeckoTerminal ne le "
                    "connaissent). Vérifie l'adresse, ou réessaie dans quelques minutes s'il est tout neuf."), []
        adapter = self.adapters[chain]
        tok = await self.gecko.token_ath(adapter.geckoterminal_id, token) if adapter.geckoterminal_id else None
        title = token_title((tok or {}).get("name", ""), (tok or {}).get("symbol", "")) if tok else esc(short(token))
        lines = [f"🔍 <b>Qui a lancé {title} ?</b> ({esc(adapter.label)})"]
        if tok:
            lines.append(f"MCap actuelle : {money(tok.get('mcap_usd'))} | ATH : {money(tok.get('ath_usd'))}")
        buttons = []
        for i, w in enumerate(creators[:2]):
            role = ("Créateur" if len(creators) == 1 else
                    ("Déployeur (a signé la création)" if i == 0 else "Créateur déclaré (touche les frais)"))
            lines += ["", f"👤 <b>{role}</b> : <code>{esc(w)}</code>"]
            grads = self.db.count_graduations(w, time.time() - 30 * 86400)
            if grads:
                lines.append(f"🎓 {grads} de ses tokens ont migré ces 30 derniers jours (vu par le bot)")
            dev = self.db.get_dev(w)
            if dev is not None:
                lines.append(f"✅ Déjà suivi : {esc(dev['name'] or short(w))} "
                             f"({esc(CATEGORIES.get(dev['category'], dev['category']))})")
                if dev["stats_updated_at"]:
                    lines.append(f"{dev['tokens_big'] or 0} gros succès sur {dev['tokens_created'] or 0} tokens, "
                                 f"meilleur ATH {money(dev['max_ath_usd'])}")
                buttons.append([("📋 Fiche du dev", f"dev|{w}")])
                continue
            if self.discovery is not None and chain == "solana":
                v = await self.discovery.examine(w, {"token": token})
                st = v.stats
                verdict = "👍 <b>bon dev</b>" if v.ok else f"👎 {esc(v.reason)}"
                lines.append(f"{st['tokens']} token(s) trouvés, {st['big']} au-dessus de "
                             f"{money(self.s.stats.big_ath_usd)} d'ATH, moyenne {money(st['avg_ath'])} — {verdict}")
                best = sorted((r for r in st.get("rows", []) if r["ath_usd"]), key=lambda r: -r["ath_usd"])[:5]
                if best:
                    lines.append("Meilleurs : " + ", ".join(
                        f"{esc(r['symbol'] or short(r['token']))} ({money(r['ath_usd'])})" for r in best))
            else:
                lines.append("Historique non disponible sur cette chaîne.")
            buttons.append([("➕ Suivre ce dev", f"adddev|{w}")])
        return "\n".join(lines), buttons

    async def _discover_and_report(self):
        try:
            found = await self.discovery.run_once()
            await self.tg.reply(f"🔎 Découverte terminée : {len(found)} nouveau(x) bon(s) dev(s).")
        except Exception as e:
            log.exception("Découverte")
            await self.tg.reply(f"❌ Découverte interrompue : {esc(e)}")

    # ------------------------------------------------------------------ commandes
    async def handle_command(self, cmd: str, args: list[str]) -> str:
        if cmd in ("/start", "/aide", "/help"):
            return HELP
        if cmd in ("/adddev", "/addperso"):
            if not args or address_family(args[0]) is None:
                return f"Usage : {cmd} &lt;wallet&gt; [nom] (adresse Solana)"
            wallet = normalize_address(args[0])
            category = "personnalite" if cmd == "/addperso" else "dev"
            name = " ".join(args[1:])
            new = self.db.upsert_dev(wallet, name, category, source="telegram")
            await self.sync_watchers()
            chains = [a.label for a in self.adapters_for(wallet)]
            where = (f"surveillé sur {', '.join(chains)}" if chains else
                     "⚠️ aucune chaîne de ce type n'est encore active : il sera surveillé quand elle le sera")
            return (f"{'Ajouté' if new else 'Mis à jour'} : <code>{esc(wallet)}</code> "
                    f"({esc(name) or 'sans nom'}, {CATEGORIES[category]}), {where}.\n"
                    f"Pour son historique : /stats {esc(wallet)}")
        if cmd == "/askdel":
            if not args or self.db.get_dev(args[0]) is None:
                return "Ce wallet n'est plus suivi."
            dev = self.db.get_dev(args[0])
            return (f"Ne plus suivre <b>{esc(dev['name'] or short(dev['wallet']))}</b> "
                    f"et ses wallets reliés ?", [[("✅ Oui, ne plus le suivre", f"deldev|{dev['wallet']}")],
                                                 [("🔕 Plutôt le mettre en silence 24 h", f"silence|{dev['wallet']}")]])
        if cmd == "/deldev":
            if not args:
                return "Usage : /deldev &lt;wallet&gt;"
            removed = self.db.remove_dev(args[0])
            await self.sync_watchers()
            return (f"Supprimé ({len(removed)} wallet(s) plus surveillé(s))." if removed
                    else "Ce wallet n'est pas dans la liste.")
        if cmd == "/stats":
            if not args or address_family(args[0]) is None:
                return "Usage : /stats &lt;wallet&gt;"
            wallet = normalize_address(args[0])
            if self.gecko is None or not self.adapters_for(wallet):
                return "Historique indisponible pour cette adresse (chaîne non active)."
            if wallet in self._stats_running:
                return "Déjà en cours pour ce wallet."
            if self.db.get_dev(wallet) is None:
                return "Ajoute d'abord ce wallet avec /adddev ou /addperso."
            self._stats_running.add(wallet)
            self.spawn(self._stats_and_report(wallet))
            return ("⏳ Calcul de l'historique lancé (quelques minutes). "
                    "Je t'envoie le résultat dès que c'est fini.")
        if cmd == "/dev":
            if not args or address_family(args[0]) is None:
                return "Usage : /dev &lt;wallet&gt;"
            return self.dev_card(normalize_address(args[0]))
        if cmd == "/qui":
            if not args or address_family(args[0]) is None:
                return ("Usage : /qui &lt;adresse du token&gt; — je retrouve qui l'a lancé et si c'est un bon dev.")
            if self.gecko is None:
                return "Recherche indisponible."
            self.spawn(self._who_and_report(normalize_address(args[0])))
            return "🔍 Je cherche qui a lancé ce token (jusqu'à quelques minutes)…"
        if cmd == "/silence":
            if not args or address_family(args[0]) is None or self.db.get_dev(args[0]) is None:
                return "Usage : /silence &lt;wallet d'un dev suivi&gt; [heures, 24 par défaut ; 0 = réactiver]"
            try:
                hours = float(args[1]) if len(args) > 1 else 24
            except ValueError:
                return "Le nombre d'heures doit être un nombre, par exemple /silence &lt;wallet&gt; 12"
            dev = self.db.get_dev(args[0])
            name = esc(dev["name"] or short(dev["wallet"]))
            if hours <= 0:
                self.db.kv_set(f"silence:{dev['wallet']}", "0")
                return f"🔔 Alertes de {name} réactivées."
            self.db.kv_set(f"silence:{dev['wallet']}", str(time.time() + hours * 3600))
            return (f"🔕 {name} en silence pendant {num(hours, 0)} h : il reste surveillé, ses créations "
                    f"iront dans /recap. Pour réactiver : /silence {esc(dev['wallet'])} 0")
        if cmd == "/top":
            return self.top_report()
        if cmd == "/export":
            return self.export_devs()
        if cmd == "/semaine":
            return self.weekly_report()
        if cmd == "/recap":
            return self.daily_recap()
        if cmd == "/decouvrir":
            if self.discovery is None:
                return "Découverte indisponible (Solana non actif)."
            if self.discovery.running:
                return "Une découverte est déjà en cours."
            self.spawn(self._discover_and_report())
            return "🔎 Découverte lancée (peut prendre 30 min). Je t'écris pour chaque bon dev trouvé."
        if cmd == "/devs":
            devs = self.db.list_devs()
            if not devs:
                return "Aucun dev suivi. Ajoute-en avec /adddev ou dans devs.yaml."
            scored = sorted(((self.dev_score(d["wallet"])[0], d) for d in devs), key=lambda x: -x[0])
            lines = [f"<b>{len(devs)} devs suivis</b> (du meilleur score au moins bon)"]
            for score, d in scored[:60]:
                stats = (f" — {d['tokens_big'] or 0} gros / {d['tokens_created'] or 0} tokens, "
                         f"meilleur {money(d['max_ath_usd'])}") if d["stats_updated_at"] else ""
                lines.append(f"• {score_badge(score)} {score} — {esc(d['name'] or short(d['wallet']))} "
                             f"[{CATEGORIES.get(d['category'], d['category'])}] "
                             f"<code>{esc(d['wallet'])}</code>{stats}")
            return "\n".join(lines)
        if cmd == "/liens":
            rows = self.db.recent_links()
            if not rows:
                return "Aucun nouveau wallet détecté pour l'instant."
            out = ["<b>Derniers wallets financés par des devs suivis</b>"]
            for r in rows:
                a = self.adapters.get(r["chain"])
                out.append(f"• <code>{esc(r['wallet'])}</code> ← {esc(short(r['parent']))} "
                           f"({num(r['amount'])} {a.native if a else ''}, {r['hops']} saut(s), {esc(r['chain'])})")
            return "\n".join(out)
        if cmd == "/suivi":
            rows = self.db.tracked_alerts()
            if not rows:
                return "Aucun token en cours de suivi."
            out = [f"<b>{len(rows)} token(s) suivis après alerte</b>"]
            for r in rows[-20:]:
                mult = (r["last_mcap_usd"] / r["ref_mcap_usd"]
                        if r["last_mcap_usd"] and r["ref_mcap_usd"] else None)
                out.append(f"• {token_title(r['name'], r['symbol'])} : mcap {money(r['last_mcap_usd'])}"
                           + (f" (×{num(mult, 1)})" if mult else ""))
            return "\n".join(out)
        if cmd == "/status":
            lines = ["<b>Statut</b>",
                     f"Mode : {'DRY-RUN (alertes dans le log)' if self.s.dry_run else 'réel'}"
                     f"{' — EN PAUSE' if self.tg.paused else ''}",
                     f"Devs suivis : {self.db.count('devs')} | wallets reliés : {self.db.count('wallet_links')}",
                     f"Alertes envoyées (total) : {self.db.count('alerts')} | "
                     f"tokens suivis : {len(self.db.tracked_alerts())}"]
            lines += [a.status() for a in self.adapters.values()]
            return "\n".join(lines)
        if cmd == "/pause":
            self.tg.paused = True
            return "⏸ Alertes en pause (la surveillance continue). /resume pour reprendre."
        if cmd == "/resume":
            self.tg.paused = False
            return "▶️ Alertes réactivées."
        return "Commande inconnue. /aide pour la liste."


# Menu des commandes affiché par Telegram quand on tape « / » (nom, description courte)
COMMANDS = [
    ("aide", "Liste des commandes"),
    ("qui", "Qui a lancé ce token ? Bon dev ou pas ?"),
    ("adddev", "Suivre un dev : /adddev wallet nom"),
    ("addperso", "Suivre une personnalité : /addperso wallet nom"),
    ("dev", "Fiche complète d'un dev"),
    ("devs", "Devs suivis, classés par score"),
    ("stats", "Calculer l'historique d'un dev"),
    ("silence", "Couper un dev un moment : /silence wallet heures"),
    ("deldev", "Ne plus suivre un dev"),
    ("decouvrir", "Chercher de nouveaux bons devs"),
    ("top", "Créateurs dont les tokens migrent le plus"),
    ("recap", "Récap des dernières 24 h"),
    ("semaine", "Bilan de la semaine"),
    ("suivi", "Tokens alertés en cours de suivi"),
    ("liens", "Derniers wallets neufs financés"),
    ("status", "État du bot"),
    ("pause", "Couper les alertes"),
    ("resume", "Remettre les alertes"),
    ("export", "Sauvegarder ta liste de devs"),
]

HELP = """<b>devwatch</b> — alerte quand un dev suivi crée un token

🔍 <b>Chercher</b>
/qui &lt;token&gt; — qui a lancé ce token ? bon dev ou pas ? (bouton pour le suivre)
/decouvrir — chercher de nouveaux bons devs maintenant

👥 <b>Tes devs</b>
/adddev &lt;wallet&gt; [nom] — suivre un dev
/addperso &lt;wallet&gt; &lt;nom&gt; — suivre une personnalité connue
/devs — liste des devs suivis, classés par score
/dev &lt;wallet&gt; — fiche complète (score, tokens, wallets reliés, alertes)
/stats &lt;wallet&gt; — calculer l'historique (tokens + ATH)
/silence &lt;wallet&gt; [heures] — couper ses alertes un moment (il reste surveillé)
/deldev &lt;wallet&gt; — ne plus suivre
/export — ta liste au format devs.yaml (sauvegarde)

📊 <b>Résultats</b>
/top — créateurs dont le plus de tokens ont migré (30 j), avec bouton pour les suivre
/recap — récapitulatif des dernières 24 h
/semaine — bilan de la semaine et devs à ne plus suivre
/suivi — tokens alertés en cours de suivi
/liens — derniers wallets neufs financés par tes devs

⚙️ <b>Bot</b>
/status — état du bot
/pause, /resume — couper / remettre les alertes

Astuce : sous chaque alerte, des boutons ouvrent la fiche du dev ou arrêtent de le suivre."""
