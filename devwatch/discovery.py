"""Découverte automatique de bons devs (Solana / pump.fun pour l'instant).

1. On liste les tokens pump.fun qui réussissent en ce moment (GeckoTerminal : pools
   tendance et pools PumpSwap les plus actifs), au-dessus d'une mcap minimum.
2. Pour chacun, on lit son déployeur et son créateur déclaré dans le compte
   « bonding curve » (1 appel) ; les deux sont examinés s'ils diffèrent.
3. Pour chaque créateur jamais examiné, on retrouve ses autres tokens et leur ATH.
4. S'il a plusieurs gros succès (et n'est pas un robot qui lance des centaines de
   tokens), il est ajouté à la surveillance (ou proposé, selon la config).
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass

from .formatting import esc, money, short
from .stats import compute_stats, recompute_dev_stats

log = logging.getLogger(__name__)

PUMP_DEXES = {"pumpswap", "pump-fun"}


@dataclass
class Verdict:
    ok: bool
    reason: str
    stats: dict


def judge(stats: dict, created: int, min_big: int, min_avg: float, max_created: int) -> Verdict:
    """Décide si un créateur est un « bon dev »."""
    if created > max_created:
        return Verdict(False, f"robot lanceur en série ({created} tokens récents)", stats)
    if stats["big"] < min_big:
        return Verdict(False, f"{stats['big']} gros succès seulement", stats)
    if (stats["avg_ath"] or 0) < min_avg:
        return Verdict(False, f"moyenne des ATH trop basse ({money(stats['avg_ath'])})", stats)
    return Verdict(True, "bon dev", stats)


class Discovery:
    def __init__(self, core, adapter, gecko, cfg, big_ath: float, max_tx: int):
        self.core = core
        self.sol = adapter
        self.gecko = gecko
        self.cfg = cfg
        self.big_ath = big_ath
        self.max_tx = max_tx
        self.running = False
        self._grad_running: set[str] = set()

    # ------------------------------------------------------------------ étapes
    async def candidates(self) -> list[dict]:
        seen: dict[str, dict] = {}
        for page in range(1, self.cfg.pages + 1):
            for path, params in (("trending_pools", {"duration": "24h"}),
                                 ("dexes/pumpswap/pools", {"sort": "h24_volume_usd_desc"})):
                for p in await self.gecko.pools("solana", path, page, **params):
                    if (p["dex"] in PUMP_DEXES and p["token"] and (p["mcap_usd"] or 0) >= self.cfg.min_mcap_usd
                            and p["token"] not in seen):
                        seen[p["token"]] = p
        return sorted(seen.values(), key=lambda p: -(p["mcap_usd"] or 0))

    def _seen_key(self, wallet: str) -> str:
        return f"discovery:{wallet}"

    def already_checked(self, wallet: str, now: float) -> bool:
        raw = self.core.db.kv_get(self._seen_key(wallet))
        if not raw:
            return False
        return now - json.loads(raw)["at"] < self.cfg.recheck_after_days * 86400

    async def examine(self, wallet: str, seed: dict | None = None) -> Verdict:
        """Historique du créateur (sans l'ajouter à la base des devs tant qu'il n'est pas retenu).
        Le token de départ compte toujours : on sait qu'il est à lui, même si sa création est trop
        ancienne pour apparaître dans les transactions examinées."""
        created = await self.sol.find_created_tokens(wallet, self.max_tx)
        if seed and seed["token"] not in {t for t, _ in created}:
            created.append((seed["token"], None))
        if len(created) > self.cfg.max_tokens_created:
            return judge(compute_stats([], self.big_ath), len(created), self.cfg.min_big_tokens,
                         self.cfg.min_avg_ath_usd, self.cfg.max_tokens_created)
        rows = []
        for token, ts in created:
            info = await self.gecko.token_ath("solana", token)
            rows.append({"token": token, "created_at": ts, "ath_usd": (info or {}).get("ath_usd"),
                         "name": (info or {}).get("name", ""), "symbol": (info or {}).get("symbol", "")})
        stats = compute_stats(rows, self.big_ath)
        v = judge(stats, len(created), self.cfg.min_big_tokens, self.cfg.min_avg_ath_usd,
                  self.cfg.max_tokens_created)
        v.stats["rows"] = rows
        return v

    async def run_once(self) -> list[str]:
        """Un passage complet. Retourne les wallets retenus."""
        if self.running:
            return []
        self.running = True
        found: list[str] = []
        try:
            now = time.time()
            cands = await self.candidates()
            log.info("Découverte : %d tokens pump.fun au-dessus de %s", len(cands), money(self.cfg.min_mcap_usd))
            examined = 0
            for c in cands:
                if examined >= self.cfg.max_new_creators_per_run:
                    break
                for creator in await self.sol.pump_creators(c["token"]):
                    if (examined >= self.cfg.max_new_creators_per_run
                            or self.core.db.get_dev(creator) is not None
                            or self.already_checked(creator, now)):
                        continue
                    examined += 1
                    v = await self.examine(creator, c)
                    self.core.db.kv_set(self._seen_key(creator), json.dumps(
                        {"at": now, "ok": v.ok, "reason": v.reason, "seed": c["token"]}))
                    log.info("Découverte : %s (lié à %s) -> %s", creator, c["name"], v.reason)
                    if v.ok:
                        found.append(creator)
                        await self._accept(creator, c, v)
        finally:
            self.running = False
        return found

    async def consider_graduate(self, wallet: str, token: str, graduations: int) -> bool:
        """Un créateur dont plusieurs tokens ont migré récemment : on l'analyse. Retenu si les critères
        habituels sont remplis OU s'il n'est pas un robot lanceur en série (ses tokens décollent)."""
        now = time.time()
        if (wallet in self._grad_running or self.already_checked(wallet, now)
                or self.core.db.get_dev(wallet) is not None):
            return False
        day = time.strftime("%Y-%m-%d")
        used = int(self.core.db.kv_get(f"discovery:grad_checks:{day}", "0"))
        if used >= self.cfg.max_graduate_checks_per_day:
            return False
        self.core.db.kv_set(f"discovery:grad_checks:{day}", str(used + 1))
        self._grad_running.add(wallet)
        try:
            v = await self.examine(wallet, {"token": token})
            ok = v.ok or not v.reason.startswith("robot")
            migr = (f"{graduations} tokens ont migré" if graduations > 1 else "1 token a migré")
            reason = v.reason if v.ok else (f"{migr} en {self.cfg.graduations_window_days:.0f} j"
                                            if ok else v.reason)
            self.core.db.kv_set(self._seen_key(wallet), json.dumps(
                {"at": now, "ok": ok, "reason": reason, "seed": token, "via": "migrations"}))
            log.info("Découverte (migrations) : %s (%d migrations) -> %s", wallet, graduations, reason)
            if ok:
                await self._accept(wallet, {"token": token, "name": f"{graduations} migrations récentes",
                                            "mcap_usd": None}, Verdict(True, reason, v.stats))
            return ok
        finally:
            self._grad_running.discard(wallet)

    async def _accept(self, wallet: str, seed: dict, v: Verdict):
        st = v.stats
        best = sorted((r for r in st.get("rows", []) if r["ath_usd"]), key=lambda r: -r["ath_usd"])[:5]
        best_txt = ", ".join(f"{r['symbol'] or short(r['token'])} ({money(r['ath_usd'])})" for r in best)
        notes = f"Découvert automatiquement ({seed['name']}) ; meilleurs : {best_txt or '?'}"
        via = f"{esc(seed['name'])}" + (f" (mcap {money(seed['mcap_usd'])})" if seed.get("mcap_usd") else "")
        lines = ["🔎 <b>Nouveau bon dev découvert</b>",
                 f"Wallet : <code>{esc(wallet)}</code>",
                 f"Trouvé via : {via}",
                 f"Raison : {esc(v.reason)}",
                 f"{st['tokens']} tokens trouvés, {st['big']} au-dessus de {money(self.big_ath)} d'ATH, "
                 f"moyenne {money(st['avg_ath'])}",
                 f"Meilleurs : {esc(best_txt)}"]
        if self.cfg.auto_add:
            self.core.db.upsert_dev(wallet, f"Auto {short(wallet)}", "auto", notes, source="decouverte")
            for r in st.get("rows", []):
                self.core.db.upsert_dev_token("solana", wallet, r["token"], r["name"], r["symbol"],
                                              r["created_at"], r["ath_usd"])
            recompute_dev_stats(self.core.db, wallet, self.big_ath)
            await self.core.sync_watchers()
            lines.append("✅ Ajouté à la surveillance. Renomme-le avec /adddev "
                         f"{esc(wallet)} &lt;nom&gt;, ou retire-le avec /deldev {esc(wallet)}")
        else:
            lines.append(f"Pour le suivre : /adddev {esc(wallet)} &lt;nom&gt;")
        await self.core.tg.send("\n".join(lines))

    async def loop(self, first_delay_s: float = 900):
        if not self.cfg.enabled or not self.cfg.every_hours:
            return
        await asyncio.sleep(first_delay_s)
        while True:
            try:
                await self.run_once()
            except Exception:
                log.exception("Découverte")
            await asyncio.sleep(self.cfg.every_hours * 3600)
