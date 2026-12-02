"""Historique d'un dev : tokens qu'il a créés et leur ATH (toutes chaînes)."""
from __future__ import annotations

import logging
import time

from .db import Database
from .market import GeckoTerminal

log = logging.getLogger(__name__)


async def update_dev_history(db: Database, adapters: list, gecko: GeckoTerminal, wallet: str,
                             max_tx: int, max_tokens: int, big_ath: float) -> dict:
    """Retrouve les tokens créés par `wallet` sur chaque chaîne de sa famille, puis leur ATH."""
    log.info("Historique de %s…", wallet)
    for adapter in adapters:
        created = await adapter.find_created_tokens(wallet, max_tx)
        log.info("  %s : %d token(s) créés trouvés", adapter.label, len(created))
        for token, ts in created:
            db.upsert_dev_token(adapter.name, wallet, token, created_at=ts)
        if not adapter.geckoterminal_id:
            continue
        # On calcule l'ATH des tokens les plus récents (GeckoTerminal est limité à ~30 req/min)
        for token, _ in created[:max_tokens]:
            info = await gecko.token_ath(adapter.geckoterminal_id, token)
            if info:
                db.upsert_dev_token(adapter.name, wallet, token, info["name"], info["symbol"],
                                    ath_usd=info["ath_usd"])
    res = recompute_dev_stats(db, wallet, big_ath)
    log.info("  -> %s", res)
    return res


def compute_stats(rows, big_ath: float) -> dict:
    aths = [r["ath_usd"] for r in rows if r["ath_usd"]]
    return {"tokens": len(rows), "big": sum(1 for a in aths if a >= big_ath),
            "avg_ath": sum(aths) / len(aths) if aths else None, "max_ath": max(aths) if aths else None}


def recompute_dev_stats(db: Database, wallet: str, big_ath: float) -> dict:
    """Recalcule les statistiques d'un dev à partir de ses tokens en base."""
    res = compute_stats(db.dev_tokens(wallet), big_ath)
    db.update_dev_stats(wallet, res["tokens"], res["big"], res["avg_ath"], res["max_ath"])
    return res


async def refresh_recent_aths(db: Database, gecko: GeckoTerminal, networks: dict[str, str],
                              max_age_days: float, big_ath: float, max_tokens: int,
                              now: float | None = None) -> int:
    """Met à jour l'ATH des tokens récents des devs suivis (GeckoTerminal ne connaît un
    token qu'après un certain temps). L'ATH ne fait que monter : on garde le plus haut connu.
    `networks` = {chaîne: identifiant GeckoTerminal}."""
    now = now or time.time()
    rows = [r for r in db.tokens_to_refresh(now - max_age_days * 86400) if r["chain"] in networks]
    rows = rows[:max_tokens]
    changed_devs: set[str] = set()
    updated = 0
    for r in rows:
        info = await gecko.token_ath(networks[r["chain"]], r["token"])
        if not info or not info["ath_usd"]:
            continue
        new_ath = max(info["ath_usd"], r["ath_usd"] or 0)
        if new_ath != r["ath_usd"]:
            db.upsert_dev_token(r["chain"], r["dev_wallet"], r["token"], info["name"], info["symbol"],
                                ath_usd=new_ath)
            changed_devs.add(r["dev_wallet"])
            updated += 1
    for dev in changed_devs:
        if db.get_dev(dev) is not None:
            recompute_dev_stats(db, dev, big_ath)
    log.info("ATH mis à jour : %d token(s) sur %d vérifiés", updated, len(rows))
    return updated
