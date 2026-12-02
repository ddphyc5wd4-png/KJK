"""Historique d'un dev : tokens qu'il a créés et leur ATH."""
from __future__ import annotations

import logging
import time

from .db import Database
from .market import GeckoTerminal
from .solana import HeliusRPC, extract_new_mints, signers, tx_failed

log = logging.getLogger(__name__)


async def find_created_tokens(rpc: HeliusRPC, wallet: str, max_tx: int) -> list[tuple[str, float | None]]:
    """Parcourt les transactions récentes du wallet et garde les créations de tokens signées par lui.
    Coût : ~1 crédit Helius par transaction examinée."""
    sigs: list[dict] = []
    before = None
    while len(sigs) < max_tx:
        page = await rpc.get_signatures(wallet, limit=min(1000, max_tx - len(sigs)), before=before)
        if not page:
            break
        sigs.extend(page)
        before = page[-1]["signature"]
        if len(page) < 1000:
            break
    found: list[tuple[str, float | None]] = []
    for i, s in enumerate(sigs, 1):
        if s.get("err"):
            continue
        tx = await rpc.get_transaction(s["signature"], wait_s=0)
        if not tx or tx_failed(tx) or wallet not in signers(tx):
            continue
        for mint in extract_new_mints(tx):
            found.append((mint, s.get("blockTime")))
        if i % 50 == 0:
            log.info("  %d/%d transactions examinées, %d tokens trouvés", i, len(sigs), len(found))
    return found


async def update_dev_history(db: Database, rpc: HeliusRPC, gecko: GeckoTerminal, wallet: str,
                             max_tx: int, max_tokens: int, big_ath: float) -> dict:
    log.info("Historique de %s…", wallet)
    created = await find_created_tokens(rpc, wallet, max_tx)
    for mint, ts in created:
        db.upsert_dev_token(wallet, mint, created_at=ts)
    # On calcule l'ATH des tokens les plus récents (GeckoTerminal est limité à ~30 req/min)
    for mint, _ in created[:max_tokens]:
        info = await gecko.token_ath(mint)
        if info:
            db.upsert_dev_token(wallet, mint, info["name"], info["symbol"], ath_usd=info["ath_usd"])
    res = recompute_dev_stats(db, wallet, big_ath)
    log.info("  -> %s", res)
    return res


def recompute_dev_stats(db: Database, wallet: str, big_ath: float) -> dict:
    """Recalcule les statistiques d'un dev à partir de ses tokens en base."""
    rows = db.dev_tokens(wallet)
    aths = [r["ath_usd"] for r in rows if r["ath_usd"]]
    big = sum(1 for a in aths if a >= big_ath)
    avg = sum(aths) / len(aths) if aths else None
    db.update_dev_stats(wallet, len(rows), big, avg, max(aths) if aths else None)
    return {"tokens": len(rows), "big": big, "avg_ath": avg, "max_ath": max(aths) if aths else None}


async def refresh_recent_aths(db: Database, gecko: GeckoTerminal, max_age_days: float,
                              big_ath: float, max_tokens: int, now: float | None = None) -> int:
    """Met à jour l'ATH des tokens récents des devs suivis (GeckoTerminal ne connaît un
    token qu'après un certain temps). L'ATH ne fait que monter : on garde le plus haut connu."""
    now = now or time.time()
    rows = db.tokens_to_refresh(now - max_age_days * 86400)[:max_tokens]
    changed_devs: set[str] = set()
    updated = 0
    for r in rows:
        info = await gecko.token_ath(r["mint"])
        if not info or not info["ath_usd"]:
            continue
        new_ath = max(info["ath_usd"], r["ath_usd"] or 0)
        if new_ath != r["ath_usd"]:
            db.upsert_dev_token(r["dev_wallet"], r["mint"], info["name"], info["symbol"], ath_usd=new_ath)
            changed_devs.add(r["dev_wallet"])
            updated += 1
    for dev in changed_devs:
        if db.get_dev(dev) is not None:
            recompute_dev_stats(db, dev, big_ath)
    log.info("ATH mis à jour : %d token(s) sur %d vérifiés", updated, len(rows))
    return updated
