"""Suivi des tokens après l'alerte : multiples (×2, ×5, ×10), effondrement, ventes du dev.

Les décisions sont des fonctions pures (faciles à tester) ; la classe FollowUp se charge
seulement d'aller chercher les données et d'envoyer les messages.
"""
from __future__ import annotations

import asyncio
import logging

from .config import FollowupCfg
from .formatting import format_collapse, format_dev_sell, format_multiple

log = logging.getLogger(__name__)


def price_events(ref: float | None, peak: float | None, mcap: float, last_multiple: float,
                 collapsed: bool, multiples: list[float], collapse_pct: float,
                 min_ref: float = 0) -> dict:
    """Décide quoi annoncer à partir de la mcap actuelle.
    Retourne {"ref", "peak", "multiple" (nouveau palier atteint ou None), "collapse" (% ou None)}."""
    ref = ref or mcap           # pas de mcap connue au moment de l'alerte : on part d'ici
    peak = max(peak or ref, mcap)
    base = max(ref, min_ref)   # pas de ×10 « gratuit » depuis une mcap minuscule
    reached = [m for m in sorted(multiples) if mcap >= base * m and m > last_multiple]
    multiple = reached[-1] if reached else None
    collapse = None
    if not collapsed and peak > 0 and peak >= min_ref:   # « rug » d'un token resté minuscule : sans intérêt
        drop = (1 - mcap / peak) * 100
        if drop >= collapse_pct:
            collapse = drop
    return {"ref": ref, "peak": peak, "multiple": multiple, "collapse": collapse}


def dev_sell_event(initial: float | None, current: float, last_level: float,
                   levels: list[float]) -> float | None:
    """Nouveau palier de vente du dev atteint (en %), ou None."""
    if not initial or initial <= 0:
        return None
    sold = max(0.0, (1 - current / initial) * 100)
    reached = [lv for lv in sorted(levels) if sold >= lv and lv > last_level]
    return reached[-1] if reached else None


class FollowUp:
    def __init__(self, core, dexscreener, cfg: FollowupCfg):
        self.core = core
        self.ds = dexscreener
        self.cfg = cfg

    async def check_prices_once(self):
        rows = self.core.db.tracked_alerts()
        by_chain: dict[str, list] = {}
        for r in rows:
            by_chain.setdefault(r["chain"], []).append(r)
        for chain, alerts in by_chain.items():
            adapter = self.core.adapters.get(chain)
            if adapter is None or not adapter.dexscreener_id:
                continue
            data = await self.ds.tokens(adapter.dexscreener_id, [a["token"] for a in alerts])
            for a in alerts:
                d = data.get(a["token"])
                if d and d["mcap_usd"]:
                    await self.process_price(a, d["mcap_usd"])

    async def process_price(self, a, mcap: float):
        ev = price_events(a["ref_mcap_usd"], a["peak_mcap_usd"], mcap, a["last_multiple"],
                          bool(a["collapsed"]), self.cfg.multiples, self.cfg.collapse_from_peak_pct,
                          self.cfg.min_ref_mcap_usd)
        fields = {"ref_mcap_usd": ev["ref"], "peak_mcap_usd": ev["peak"], "last_mcap_usd": mcap}
        if ev["multiple"]:
            fields["last_multiple"] = ev["multiple"]
        if ev["collapse"]:
            fields["collapsed"] = 1
        self.core.db.update_alert(a["chain"], a["token"], **fields)
        a = self.core.db.get_alert(a["chain"], a["token"])
        if ev["multiple"]:
            await self.core.tg.send(format_multiple(a, ev["multiple"], mcap))
        if ev["collapse"]:
            await self.core.tg.send(format_collapse(a, ev["collapse"], mcap, ev["peak"]))

    async def check_dev_balances_once(self):
        for a in self.core.db.tracked_alerts():
            adapter = self.core.adapters.get(a["chain"])
            if adapter is None or a["dev_sell_level"] >= max(self.cfg.dev_sell_pct or [0]):
                continue
            bal = await adapter.token_balance(a["creator"], a["token"])
            if bal is None:
                continue
            if a["dev_initial"] is None:
                # Premier relevé : c'est la référence (tokens achetés à la création)
                self.core.db.update_alert(a["chain"], a["token"], dev_initial=bal, dev_last=bal)
                continue
            level = dev_sell_event(a["dev_initial"], bal, a["dev_sell_level"], self.cfg.dev_sell_pct)
            fields = {"dev_last": bal}
            if level:
                fields["dev_sell_level"] = level
            self.core.db.update_alert(a["chain"], a["token"], **fields)
            if level:
                sold = (1 - bal / a["dev_initial"]) * 100
                await self.core.tg.send(format_dev_sell(a, sold))

    async def _loop(self, fn, every: float, name: str):
        while True:
            try:
                await fn()
            except Exception:  # noqa: BLE001 — le suivi ne doit jamais arrêter le bot
                log.exception("Suivi (%s)", name)
            await asyncio.sleep(every)

    def start(self) -> list[asyncio.Task]:
        if not self.cfg.enabled:
            return []
        return [asyncio.create_task(self._loop(self.check_prices_once, self.cfg.price_poll_s, "prix")),
                asyncio.create_task(self._loop(self.check_dev_balances_once, self.cfg.dev_balance_poll_s,
                                               "ventes du dev"))]

