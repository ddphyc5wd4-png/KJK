"""Mise en forme des messages Telegram (HTML). Tout texte venant d'un token est échappé."""
from __future__ import annotations

import html
import time
from dataclasses import dataclass, field

from .db import CATEGORIES, Identity

PLATFORMS = {"pump": "pump.fun", "bonk": "letsbonk.fun", "launchlab": "Raydium LaunchLab"}


@dataclass
class TokenInfo:
    mint: str
    creator: str
    name: str = ""
    symbol: str = ""
    platform: str = ""
    description: str = ""
    links: dict[str, str] = field(default_factory=dict)
    image: str = ""
    dev_buy_sol: float | None = None
    dev_buy_pct: float | None = None
    mcap_sol: float | None = None
    mcap_usd: float | None = None
    supply: float | None = None
    signature: str = ""
    source: str = ""


def esc(s: object) -> str:
    return html.escape(str(s or ""), quote=True)


def money(v: float | None) -> str:
    if v is None:
        return "?"
    if v >= 1e9:
        return f"{v/1e9:.1f} Md$".replace(".", ",")
    if v >= 1e6:
        return f"{v/1e6:.1f} M$".replace(".", ",")
    if v >= 1e3:
        return f"{v/1e3:.0f} k$"
    return f"{v:.0f} $"


def num(v: float, d: int = 2) -> str:
    return f"{v:.{d}f}".replace(".", ",")


def ago(ts: float | None, now: float | None = None) -> str:
    if not ts:
        return "?"
    s = max(0, (now or time.time()) - ts)
    if s < 120:
        return f"{s:.0f} s"
    if s < 7200:
        return f"{s/60:.0f} min"
    if s < 172800:
        return f"{s/3600:.0f} h"
    return f"{s/86400:.0f} j"


def short(addr: str) -> str:
    return f"{addr[:4]}…{addr[-4:]}" if len(addr) > 10 else addr


def platform_of(mint: str, pool: str | None = None) -> str:
    if pool:
        return PLATFORMS.get(pool, pool)
    if mint.endswith("pump"):
        return "pump.fun"
    if mint.endswith("bonk"):
        return "letsbonk.fun"
    return "inconnue"


def dev_title(dev) -> str:
    if dev is None:
        return "Dev inconnu"
    name = dev["name"] or short(dev["wallet"])
    return f"{esc(name)} — {esc(CATEGORIES.get(dev['category'], dev['category']))}"


def format_creation_alert(t: TokenInfo, ident: Identity, dev, past_tokens: list,
                          big_ath: float, top_n: int, now: float | None = None) -> str:
    lines = ["🚨 <b>NOUVEAU TOKEN D'UN DEV SUIVI</b>", ""]
    title = esc(t.name) or "(sans nom)"
    if t.symbol:
        title += f" (${esc(t.symbol)})"
    lines.append(f"🪙 <b>{title}</b>")
    lines.append(f"Contrat : <code>{esc(t.mint)}</code>")
    lines.append(f"Plateforme : {esc(t.platform or platform_of(t.mint))}")
    if t.description:
        d = t.description.strip().replace("\n", " ")
        lines.append(f"Description : <i>{esc(d[:300])}{'…' if len(d) > 300 else ''}</i>")
    if t.links:
        parts = [f'<a href="{esc(u)}">{ {"site": "Site", "x": "X", "telegram": "Telegram"}.get(k, k) }</a>'
                 for k, u in t.links.items()]
        lines.append("Liens du projet : " + " | ".join(parts))
    else:
        lines.append("Liens du projet : aucun")
    if t.dev_buy_sol is not None:
        s = f"Achat du dev à la création : {num(t.dev_buy_sol)} SOL"
        if t.dev_buy_pct is not None:
            s += f" (~{num(t.dev_buy_pct, 1)} % de la supply)"
        lines.append(s)
    if t.mcap_usd is not None or t.mcap_sol is not None:
        s = f"MCap à la création : {money(t.mcap_usd)}"
        if t.mcap_sol is not None:
            s += f" ({t.mcap_sol:.0f} SOL)"
        lines.append(s)

    lines += ["", f"👤 <b>{dev_title(dev)}</b>"]
    lines.append(f"Wallet créateur : <code>{esc(t.creator)}</code>")
    if ident.hops > 0:
        root_name = esc((dev["name"] if dev else "") or short(ident.root_dev))
        lines.append(
            f"⚠️ <b>Nouveau wallet probable de {root_name}</b> : financé par "
            f"<code>{esc(short(ident.parent or ''))}</code> avec "
            f"{num(ident.amount_sol or 0)} SOL il y a {ago(ident.linked_at, now)} "
            f"({ident.hops} saut{'s' if ident.hops > 1 else ''})")
        lines.append(f"Wallet principal du dev : <code>{esc(ident.root_dev)}</code>")
    if dev is not None and dev["notes"]:
        lines.append(f"Notes : {esc(dev['notes'])}")

    if dev is not None and dev["stats_updated_at"]:
        lines.append(
            f"Historique : {dev['tokens_created'] or 0} tokens trouvés, "
            f"{dev['tokens_big'] or 0} au-dessus de {money(big_ath)} d'ATH")
        lines.append(f"Moyenne des ATH : {money(dev['avg_ath_usd'])} | Meilleur : {money(dev['max_ath_usd'])}")
    best = [p for p in past_tokens if p["ath_usd"] and p["mint"] != t.mint][:top_n]
    if best:
        lines.append("Meilleurs tokens passés : " + ", ".join(
            f"{esc(p['symbol'] or p['name'] or short(p['mint']))} ({money(p['ath_usd'])})" for p in best))
    elif dev is not None and not dev["stats_updated_at"]:
        lines.append("Historique : pas encore calculé (commande <code>stats</code>)")

    m = esc(t.mint)
    lines += ["", f'🔗 <a href="https://dexscreener.com/solana/{m}">DexScreener</a> | '
                  f'<a href="https://gmgn.ai/sol/token/{m}">GMGN</a> | '
                  f'<a href="https://solscan.io/token/{m}">Solscan</a> | '
                  f'<a href="https://pump.fun/coin/{m}">pump.fun</a>']
    return "\n".join(lines)


def format_new_link(wallet: str, ident_parent: Identity, dev, amount_sol: float, hops: int,
                    signature: str) -> str:
    name = esc((dev["name"] if dev else "") or short(ident_parent.root_dev))
    return (f"👀 <b>{name}</b> vient de financer un wallet neuf\n"
            f"Nouveau wallet : <code>{esc(wallet)}</code>\n"
            f"Montant : {num(amount_sol)} SOL | {hops} saut{'s' if hops > 1 else ''}\n"
            f"Il est maintenant surveillé : s'il crée un token, tu auras l'alerte.\n"
            f'<a href="https://solscan.io/tx/{esc(signature)}">Voir la transaction</a>')
