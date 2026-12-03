"""Commande `python -m devwatch check` : vérifie toute l'installation et explique quoi faire."""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from pathlib import Path

import httpx
import websockets

from .chains.evm import EVM_CHAINS
from .config import Settings
from .db import Database, address_family

OK, WARN, FAIL = "✅", "⚠️ ", "❌"


@dataclass
class Result:
    status: str
    what: str
    detail: str = ""


async def _rpc(http: httpx.AsyncClient, url: str, method: str, params=None):
    r = await http.post(url, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or []},
                        timeout=15)
    r.raise_for_status()
    data = r.json()
    if "error" in data:
        raise RuntimeError(data["error"].get("message", data["error"]))
    return data["result"]


async def check_telegram(http, s: Settings) -> list[Result]:
    if not s.telegram_bot_token or not s.telegram_chat_id:
        return [Result(FAIL, "Telegram", "TELEGRAM_BOT_TOKEN ou TELEGRAM_CHAT_ID manquant dans .env "
                                         "(voir le README, étape 4).")]
    out = []
    try:
        r = await http.get(f"https://api.telegram.org/bot{s.telegram_bot_token}/getMe", timeout=15)
        if r.status_code == 401:
            return [Result(FAIL, "Telegram", "le jeton du bot est refusé : recopie-le depuis @BotFather.")]
        bot = r.json()["result"]
        out.append(Result(OK, "Telegram", f"bot @{bot.get('username')} reconnu"))
    except (httpx.HTTPError, KeyError, ValueError) as e:
        return [Result(FAIL, "Telegram", f"injoignable : {e}")]
    if not s.telegram_chat_id.lstrip("-").isdigit():
        out.append(Result(FAIL, "Chat ID", "TELEGRAM_CHAT_ID doit être un nombre (donné par @userinfobot)."))
    else:
        r = await http.post(f"https://api.telegram.org/bot{s.telegram_bot_token}/getChat",
                            json={"chat_id": s.telegram_chat_id}, timeout=15)
        if r.status_code == 200:
            out.append(Result(OK, "Chat ID", "le bot peut t'écrire"))
        else:
            out.append(Result(FAIL, "Chat ID", "le bot ne peut pas t'écrire : ouvre la conversation avec ton bot "
                                                "dans Telegram et appuie sur « Démarrer », puis vérifie le chat ID."))
    return out


async def check_solana(http, s: Settings) -> list[Result]:
    if not s.chains.solana.enabled:
        return [Result(WARN, "Solana", "désactivé dans config.yaml")]
    out = []
    if s.helius_api_key:
        try:
            await _rpc(http, f"https://mainnet.helius-rpc.com/?api-key={s.helius_api_key}", "getHealth")
            out.append(Result(OK, "Helius", "clé valide"))
        except Exception as e:  # noqa: BLE001
            out.append(Result(FAIL, "Helius", f"clé refusée ou service injoignable ({e}). Vérifie HELIUS_API_KEY."))
    else:
        out.append(Result(WARN, "Helius", "pas de clé : le RPC public sera utilisé (lent, limité). "
                                          "Une clé gratuite est fortement conseillée."))
        try:
            await _rpc(http, "https://api.mainnet-beta.solana.com", "getSlot")
            out.append(Result(OK, "RPC public Solana", "joignable"))
        except Exception as e:  # noqa: BLE001
            out.append(Result(FAIL, "RPC public Solana", f"injoignable : {e}"))
    if s.chains.solana.pumpportal:
        try:
            async with websockets.connect("wss://pumpportal.fun/api/data", open_timeout=10) as ws:
                await ws.send(json.dumps({"method": "subscribeNewToken"}))
                await asyncio.wait_for(ws.recv(), 10)
            out.append(Result(OK, "PumpPortal", "flux des créations pump.fun reçu"))
        except Exception as e:  # noqa: BLE001
            out.append(Result(FAIL, "PumpPortal", f"injoignable : {e}"))
    return out


async def check_evm(http, s: Settings) -> list[Result]:
    out = []
    for name, info in EVM_CHAINS.items():
        c = getattr(s.chains, name)
        if not c.enabled:
            continue
        try:
            chain_id = int(await _rpc(http, c.rpc_url, "eth_chainId"), 16)
            if chain_id != info.chain_id:
                out.append(Result(FAIL, info.label, f"le RPC répond pour la chaîne {chain_id}, pas "
                                                    f"{info.chain_id} : mauvaise adresse dans config.yaml ?"))
            else:
                out.append(Result(OK, info.label, "RPC joignable"))
        except Exception as e:  # noqa: BLE001
            out.append(Result(FAIL, info.label, f"RPC injoignable ({e}). Change rpc_url ou mets enabled: false."))
    return out


async def check_data(http, s: Settings) -> list[Result]:
    out = []
    for name, url in (("DexScreener", "https://api.dexscreener.com/tokens/v1/solana/"
                                      "So11111111111111111111111111111111111111112"),
                      ("GeckoTerminal", "https://api.geckoterminal.com/api/v2/networks/solana/dexes")):
        try:
            r = await http.get(url, timeout=15)
            out.append(Result(OK if r.status_code == 200 else WARN, name,
                              "joignable" if r.status_code == 200 else f"réponse {r.status_code}"))
        except httpx.HTTPError as e:
            out.append(Result(FAIL, name, f"injoignable : {e}"))
    return out


def check_local(s: Settings) -> list[Result]:
    out = []
    env = Path(s.base_dir) / ".env"
    out.append(Result(OK, ".env", "trouvé") if env.exists() else
               Result(FAIL, ".env", "absent : copie .env.example en .env et remplis-le (README, étape 5)."))
    devs_file = Path(s.base_dir) / s.devs_file
    n_file = 0
    bad = []
    if devs_file.exists():
        import yaml
        try:
            data = yaml.safe_load(devs_file.read_text(encoding="utf-8")) or {}
            for d in data.get("devs") or []:
                w = str(d.get("wallet", "")).strip()
                if address_family(w) is None:
                    bad.append(w or "(vide)")
                else:
                    n_file += 1
        except yaml.YAMLError as e:
            out.append(Result(FAIL, s.devs_file, f"illisible (erreur d'indentation ?) : {e}"))
    if bad:
        out.append(Result(FAIL, s.devs_file, "adresses invalides : " + ", ".join(bad[:5])))
    n_db = Database(s.db_path).count("devs") if s.db_path.exists() else 0
    if n_file + n_db == 0:
        out.append(Result(WARN, "Devs suivis", "aucun pour l'instant : ajoute-en dans devs.yaml, avec /adddev, "
                                               "ou laisse la découverte automatique en trouver."))
    else:
        out.append(Result(OK, "Devs suivis", f"{n_file} dans {s.devs_file}, {n_db} en base"))
    out.append(Result(WARN if s.dry_run else OK, "Mode",
                      "dry_run: true → les alertes ne sont PAS envoyées (mets false dans config.yaml quand "
                      "tout est prêt)" if s.dry_run else "réel : les alertes sont envoyées sur Telegram"))
    return out


async def run_checks(s: Settings) -> list[Result]:
    results = check_local(s)
    async with httpx.AsyncClient(headers={"User-Agent": "devwatch/1.0"}) as http:
        for group in await asyncio.gather(check_telegram(http, s), check_solana(http, s), check_evm(http, s),
                                          check_data(http, s)):
            results += group
    return results


def print_report(results: list[Result]) -> int:
    print("\nVérification de devwatch\n" + "=" * 24)
    for r in results:
        print(f"{r.status} {r.what} : {r.detail}")
    fails = sum(r.status == FAIL for r in results)
    print("\n" + ("Tout est prêt 🎉" if not fails else f"{fails} problème(s) à corriger (voir ❌ ci-dessus)."))
    return 1 if fails else 0
