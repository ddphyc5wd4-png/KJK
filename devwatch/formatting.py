"""Mise en forme des messages Telegram (HTML). Tout texte venant d'un token est échappé."""
from __future__ import annotations

import html
import time
from dataclasses import dataclass, field

from .db import CATEGORIES, Identity

PLATFORMS = {"pump": "pump.fun", "bonk": "letsbonk.fun", "launchlab": "Raydium LaunchLab"}
LINK_NAMES = {"site": "Site", "x": "X", "telegram": "Telegram"}


@dataclass
class TokenInfo:
    chain: str
    token: str
    creator: str
    name: str = ""
    symbol: str = ""
    platform: str = ""
    description: str = ""
    links: dict[str, str] = field(default_factory=dict)
    native: str = ""
    dev_buy_native: float | None = None
    dev_buy_pct: float | None = None
    mcap_native: float | None = None
    mcap_usd: float | None = None
    tx_id: str = ""
    source: str = ""
    deployed_by: str = ""     # wallet qui a signé la création « au nom » du dev (pump.fun)


def esc(s: object) -> str:
    return html.escape(str(s or ""), quote=True)


def num(v: float, d: int = 2) -> str:
    return f"{v:.{d}f}".replace(".", ",")


def money(v: float | None) -> str:
    if v is None:
        return "?"
    if v >= 1e9:
        return f"{num(v / 1e9, 1)} Md$"
    if v >= 1e6:
        return f"{num(v / 1e6, 1)} M$"
    if v >= 1e3:
        return f"{v / 1e3:.0f} k$"
    return f"{v:.0f} $"


def ago(ts: float | None, now: float | None = None) -> str:
    if not ts:
        return "?"
    s = max(0, (now or time.time()) - ts)
    if s < 120:
        return f"{s:.0f} s"
    if s < 7200:
        return f"{s / 60:.0f} min"
    if s < 172800:
        return f"{s / 3600:.0f} h"
    return f"{s / 86400:.0f} j"


def short(addr: str) -> str:
    return f"{addr[:4]}…{addr[-4:]}" if len(addr or "") > 10 else (addr or "")


def platform_of(mint: str, pool: str | None = None) -> str:
    if pool:
        return PLATFORMS.get(pool, pool)
    if mint.endswith("pump"):
        return "pump.fun"
    if mint.endswith("bonk"):
        return "letsbonk.fun"
    return "inconnue"


def link_line(links: list[tuple[str, str]]) -> str:
    return " | ".join(f'<a href="{esc(u)}">{esc(n)}</a>' for n, u in links)


def dev_title(dev) -> str:
    if dev is None:
        return "Dev inconnu"
    name = dev["name"] or short(dev["wallet"])
    return f"{esc(name)} — {esc(CATEGORIES.get(dev['category'], dev['category']))}"


def token_title(name: str, symbol: str) -> str:
    title = esc(name) or "(sans nom)"
    if symbol:
        title += f" (${esc(symbol)})"
    return title


def format_creation_alert(t: TokenInfo, ident: Identity, dev, past_tokens: list, big_ath: float,
                          top_n: int, chain_label: str, explorer_links: list[tuple[str, str]],
                          now: float | None = None, score_line: str = "") -> str:
    lines = ["🚨 <b>NOUVEAU TOKEN D'UN DEV SUIVI</b>", ""]
    lines.append(f"🪙 <b>{token_title(t.name, t.symbol)}</b>")
    lines.append(f"Contrat : <code>{esc(t.token)}</code>")
    lines.append(f"Chaîne : {esc(chain_label)} | Plateforme : {esc(t.platform or 'inconnue')}")
    if t.description:
        d = t.description.strip().replace("\n", " ")
        lines.append(f"Description : <i>{esc(d[:300])}{'…' if len(d) > 300 else ''}</i>")
    if t.links:
        lines.append("Liens du projet : " + link_line([(LINK_NAMES.get(k, k), u) for k, u in t.links.items()]))
    else:
        lines.append("Liens du projet : aucun")
    if t.dev_buy_native:
        s = f"Achat du dev à la création : {num(t.dev_buy_native)} {esc(t.native)}"
        if t.dev_buy_pct is not None:
            s += f" (~{num(t.dev_buy_pct, 1)} % de la supply)"
        lines.append(s)
    elif t.dev_buy_pct:
        lines.append(f"Achat du dev à la création : ~{num(t.dev_buy_pct, 1)} % de la supply")
    if t.mcap_usd is not None and t.mcap_native is not None:
        lines.append(f"MCap à la création : {money(t.mcap_usd)} ({t.mcap_native:.0f} {esc(t.native)})")
    elif t.mcap_usd is not None:
        lines.append(f"MCap à la création : {money(t.mcap_usd)}")
    elif t.mcap_native is not None:
        lines.append(f"MCap à la création : {t.mcap_native:.0f} {esc(t.native)}")

    lines += ["", f"👤 <b>{dev_title(dev)}</b>"]
    if score_line:
        lines.append(score_line)
    lines.append(f"Wallet créateur : <code>{esc(t.creator)}</code>")
    if t.deployed_by:
        lines.append(f"ℹ️ Lancé <b>au nom du dev</b> par un autre wallet : <code>{esc(t.deployed_by)}</code>")
    if ident.hops > 0:
        root_name = esc((dev["name"] if dev else "") or short(ident.root_dev))
        lines.append(
            f"⚠️ <b>Nouveau wallet probable de {root_name}</b> : financé par "
            f"<code>{esc(short(ident.parent or ''))}</code> avec "
            f"{num(ident.amount or 0)} {esc(t.native)} il y a {ago(ident.linked_at, now)} "
            f"({ident.hops} saut{'s' if ident.hops > 1 else ''})")
        lines.append(f"Wallet principal du dev : <code>{esc(ident.root_dev)}</code>")
    if dev is not None and dev["notes"]:
        lines.append(f"Notes : {esc(dev['notes'])}")

    if dev is not None and dev["stats_updated_at"]:
        lines.append(
            f"Historique : {dev['tokens_created'] or 0} tokens trouvés, "
            f"{dev['tokens_big'] or 0} au-dessus de {money(big_ath)} d'ATH")
        lines.append(f"Moyenne des ATH : {money(dev['avg_ath_usd'])} | Meilleur : {money(dev['max_ath_usd'])}")
    previous = sorted((p for p in past_tokens if p["token"] != t.token and p["created_at"]),
                      key=lambda p: -p["created_at"])
    if previous:
        p = previous[0]
        lines.append(f"Dernier token : {esc(p['symbol'] or p['name'] or short(p['token']))} "
                     f"(ATH {money(p['ath_usd'])}, il y a {ago(p['created_at'], now)})")
    best = [p for p in past_tokens if p["ath_usd"] and p["token"] != t.token][:top_n]
    if best:
        lines.append("Meilleurs tokens passés : " + ", ".join(
            f"{esc(p['symbol'] or p['name'] or short(p['token']))} ({money(p['ath_usd'])})" for p in best))
    elif dev is not None and not dev["stats_updated_at"]:
        lines.append("Historique : pas encore calculé (commande /stats)")

    if explorer_links:
        lines += ["", "🔗 " + link_line(explorer_links)]
    return "\n".join(lines)


def format_new_link(chain_label: str, native: str, wallet: str, parent: Identity, dev, amount: float,
                    hops: int, tx_url: str | None) -> str:
    name = esc((dev["name"] if dev else "") or short(parent.root_dev))
    lines = [f"👀 <b>{name}</b> vient de financer un wallet neuf ({esc(chain_label)})",
             f"Nouveau wallet : <code>{esc(wallet)}</code>",
             f"Montant : {num(amount)} {esc(native)} | {hops} saut{'s' if hops > 1 else ''}",
             "Il est maintenant surveillé : s'il crée un token, tu auras l'alerte."]
    if tx_url:
        lines.append(f'<a href="{esc(tx_url)}">Voir la transaction</a>')
    return "\n".join(lines)


def format_bundle(chain_label: str, native: str, root: str, dev, wallets: list[tuple[str, float]],
                  window_s: float) -> str:
    """Un dev a financé plusieurs wallets neufs en peu de temps : lancement probable."""
    name = esc((dev["name"] if dev else "") or short(root))
    total = sum(a for _, a in wallets)
    lines = [f"🚀 <b>{name}</b> a financé <b>{len(wallets)} wallets neufs</b> en moins de "
             f"{window_s:.0f} s ({esc(chain_label)}) : <b>lancement probable</b>",
             f"Total envoyé : {num(total)} {esc(native)}",
             "Tous sont surveillés : dès que l'un d'eux crée un token, tu as l'alerte."]
    for w, a in wallets[:8]:
        lines.append(f"• <code>{esc(w)}</code> ({num(a)} {esc(native)})")
    if len(wallets) > 8:
        lines.append(f"… et {len(wallets) - 8} autre(s)")
    return "\n".join(lines)


# ---------------------------------------------------------------- suivi après alerte
def _head(alert) -> str:
    return f"<b>{token_title(alert['name'], alert['symbol'])}</b>"


def format_multiple(alert, multiple: float, mcap: float) -> str:
    return (f"📈 {_head(alert)} : <b>×{num(multiple, 0) if multiple == int(multiple) else num(multiple, 1)}</b> "
            f"depuis l'alerte\nMCap : {money(alert['ref_mcap_usd'])} → {money(mcap)}\n"
            f"<code>{esc(alert['token'])}</code>")


def format_collapse(alert, drop_pct: float, mcap: float, peak: float) -> str:
    return (f"📉 {_head(alert)} : <b>−{drop_pct:.0f} %</b> depuis son plus haut "
            f"(rug ou effondrement probable)\nMCap : {money(peak)} → {money(mcap)}\n"
            f"<code>{esc(alert['token'])}</code>")


def format_dev_sell(alert, sold_pct: float) -> str:
    what = "a vendu (presque) tout" if sold_pct >= 95 else f"a vendu {sold_pct:.0f} %"
    return (f"🔻 {_head(alert)} : le dev <b>{what}</b> de ses tokens\n"
            f"Créateur : <code>{esc(alert['creator'])}</code>\n<code>{esc(alert['token'])}</code>")
