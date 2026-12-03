"""Adaptateur Solana."""
from __future__ import annotations

import asyncio
import logging

from ..formatting import PLATFORMS, TokenInfo, platform_of
from .base import ChainAdapter, StreamHealth
from .solana_pda import (PUMP_PROGRAM, bonding_curve_complete, metaplex_metadata_address,
                         parse_bonding_curve_creators,
                         parse_metaplex_metadata, pump_bonding_curve)
from .solana_tx import (LAMPORTS_PER_SOL, CreditBudgetExceeded, SolanaRPC, classify_logs,
                        extract_new_mints, extract_sol_flows, signers, tx_failed)
from .solana_ws import LogsWatcher, run_pumpportal

log = logging.getLogger(__name__)

PUMP_TOTAL_SUPPLY = 1_000_000_000  # pump.fun et letsbonk : 1 milliard de tokens

# Monnaies de cotation : jamais des « nouveaux tokens ». Cas réel (décembre 2026) : pour les
# lancements pump.fun cotés en WBTC, PumpPortal a donné l'adresse du WBTC comme « mint ».
QUOTE_MINTS = {
    "So11111111111111111111111111111111111111112",   # SOL (wrapped)
    "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",  # USDC
    "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB",  # USDT
    "3NZ9JMVBmGAqocybic2c7LQCJScmgsAZ6vQqTDzcqmJh",  # WBTC (Wormhole)
}


class SolanaAdapter(ChainAdapter):
    name = "solana"
    label = "Solana"
    family = "solana"
    native = "SOL"
    dexscreener_id = "solana"
    geckoterminal_id = "solana"

    def __init__(self, rpc: SolanaRPC, min_funding: float = 0.3, pumpportal: bool = True,
                 max_per_conn: int = 200, max_conns: int = 4, watcher=None, declared_check_s: float = 30):
        super().__init__()
        self.rpc = rpc
        self.min_funding = min_funding
        self.pumpportal = pumpportal
        self.watcher = watcher if watcher is not None else LogsWatcher(
            rpc.ws_url, self.on_wallet_logs, max_per_conn, max_conns)
        self._tasks: list[asyncio.Task] = []
        self.declared_check_s = declared_check_s if pumpportal else 0
        self._declared_queue: list[dict] = []
        self._migration_queue: list[str] = []
        self.migrations_seen = 0
        self.pumpportal_health = StreamHealth("PumpPortal (créations pump.fun)")
        self.creations_seen = 0
        self.notifications = 0      # transactions des wallets surveillés reçues en direct
        self.tx_fetched = 0         # transactions téléchargées (création ou envoi de SOL probable)

    # ---------------------------------------------------------------- surveillance
    async def start(self):
        self.watcher.start()
        if self.pumpportal:
            self._tasks.append(asyncio.create_task(
                run_pumpportal(self.on_pumpportal_create, health=self.pumpportal_health,
                               on_migrate=self.on_pumpportal_migrate)))
            self._tasks.append(asyncio.create_task(self._migration_loop()))
            if self.declared_check_s:
                self._tasks.append(asyncio.create_task(self._declared_loop()))

    async def stop(self):
        for t in self._tasks:
            t.cancel()
        await self.watcher.stop()

    async def watch(self, wallet: str) -> bool:
        return await self.watcher.add(wallet)

    async def unwatch(self, wallet: str):
        await self.watcher.remove(wallet)

    @property
    def watching(self) -> set[str]:
        return self.watcher.wallets

    def health(self) -> list[StreamHealth]:
        out = list(self.watcher.health()) if hasattr(self.watcher, "health") else []
        if self.pumpportal:
            out.append(self.pumpportal_health)
        return out

    def status(self) -> str:
        s = (f"Solana : {len(self.watching)} wallets surveillés en direct, "
             f"{self.notifications} transactions reçues ({self.tx_fetched} analysées)")
        if self.pumpportal:
            s += f", {self.creations_seen} créations pump.fun vues"
        if self.rpc.on_credits:
            s += f", crédits Helius aujourd'hui : {self.core.db.credits_today()}"
            if self.rpc.max_credits_per_day:
                s += f" / {self.rpc.max_credits_per_day}"
            avg = self.core.db.credits_daily_average(7)
            if avg:
                month = avg * 30
                warn = " ⚠️ au-dessus de l'offre gratuite (1 M)" if month > 1_000_000 else ""
                s += f" ; au rythme des 7 derniers jours : ~{month / 1000:.0f} k crédits/mois{warn}"
        else:
            s += " (RPC public : limité)"
        return s

    # ---------------------------------------------------------------- PumpPortal
    async def on_pumpportal_create(self, msg: dict):
        """Appelé pour CHAQUE création pump.fun : doit rester très rapide."""
        self.creations_seen += 1
        creator = msg.get("traderPublicKey")
        ident = self.core.identity(self.name, creator)
        if ident is None:
            # Le signataire n'est pas suivi. Le token a peut-être été lancé « au nom » d'un dev
            # suivi (créateur déclaré) : on le vérifiera par lot, sans ralentir le flux.
            if (self.declared_check_s and msg.get("pool") == "pump" and msg.get("bondingCurveKey")
                    and self.core.watched):
                self._declared_queue.append(msg)
                del self._declared_queue[:-500]   # garde-fou mémoire
            return
        self.core.spawn(self._alert_pumpportal(ident, msg, creator))

    async def _alert_pumpportal(self, ident, msg: dict, creator: str, deployed_by: str = ""):
        mint = await self.verified_mint(msg, expected_signer=None if deployed_by else creator)
        if mint is None:
            return
        info = self._info_from_pumpportal(msg, creator)
        info.token = mint
        if msg.get("pool") != "pump" or mint != msg.get("mint"):
            # Chiffres de PumpPortal non fiables ici (cas réel letsbonk : « achat de 100 % de la
            # supply », mcap de 6 000 SOL) : on ne les affiche pas, et on lit le nom sur la chaîne.
            info.dev_buy_native = info.dev_buy_pct = info.mcap_native = None
            info.platform = PLATFORMS.get(msg.get("pool"), info.platform)
            if not info.name:
                md = await self.read_token_metadata(mint)
                info.name, info.symbol = md.get("name", ""), md.get("symbol", "")
        if deployed_by:
            info.deployed_by = deployed_by
            info.source = "pumpportal-declare"
        await self.core.on_creation(ident, info, msg.get("uri") or "")

    async def verified_mint(self, msg: dict, expected_signer: str | None = None) -> str | None:
        """Vérifie l'adresse du token annoncée par PumpPortal.
        - pump.fun : l'adresse de la bonding curve se calcule à partir du token ; si elle ne correspond
          pas (cas réel : lancements cotés en WBTC), on relit la vraie transaction.
        - autres plateformes (letsbonk…) : cas réel, PumpPortal a annoncé une monnaie de cotation comme
          token ET un « créateur » absent de la transaction. On relit TOUJOURS la transaction, et le dev
          suivi doit l'avoir signée."""
        mint, bc, pool = msg.get("mint"), msg.get("bondingCurveKey"), msg.get("pool")
        if pool == "pump" and mint not in QUOTE_MINTS and bc and pump_bonding_curve(mint) == bc:
            return mint
        if pool == "pump":
            log.warning("PumpPortal : adresse de token incohérente (%s) pour %s, vérification sur la chaîne",
                        mint, msg.get("signature"))
        try:
            tx = await self.rpc.get_transaction(msg.get("signature") or "")
        except Exception as e:
            log.warning("Impossible de relire la transaction %s : %s", msg.get("signature"), e)
            return None
        if not tx:
            return None
        if pool != "pump" and expected_signer and expected_signer not in signers(tx):
            log.warning("PumpPortal (%s) : %s n'a pas signé la création %s, alerte ignorée",
                        pool, expected_signer, msg.get("signature"))
            return None
        mints = [m for m in extract_new_mints(tx) if m not in QUOTE_MINTS]
        if bc and pool == "pump":
            mints = [m for m in mints if pump_bonding_curve(m) == bc] or mints
        return mints[0] if mints else None

    def _info_from_pumpportal(self, msg: dict, creator: str) -> TokenInfo:
        info = TokenInfo(
            chain=self.name, token=msg["mint"], creator=creator, name=msg.get("name") or "",
            symbol=msg.get("symbol") or "", platform=platform_of(msg["mint"], msg.get("pool")),
            tx_id=msg.get("signature") or "", source="pumpportal", native=self.native)
        try:
            if msg.get("solAmount") is not None:
                info.dev_buy_native = float(msg["solAmount"])
            if msg.get("initialBuy") is not None:
                info.dev_buy_pct = float(msg["initialBuy"]) / PUMP_TOTAL_SUPPLY * 100
            if msg.get("marketCapSol") is not None:
                info.mcap_native = float(msg["marketCapSol"])
        except (TypeError, ValueError):
            pass
        return info

    async def on_pumpportal_migrate(self, msg: dict):
        """Un token pump.fun a terminé sa bonding curve (il a « migré ») : vérifié plus tard, par lot."""
        self.migrations_seen += 1
        mint = msg.get("mint")
        if mint and mint not in QUOTE_MINTS:
            self._migration_queue.append(mint)
            del self._migration_queue[:-500]

    async def check_migrations_once(self) -> int:
        """Vérifie en UNE requête que les bonding curves sont vraiment terminées, lit leurs créateurs
        et prévient le cœur du bot. Retourne le nombre de migrations confirmées."""
        batch, self._migration_queue = self._migration_queue[:100], self._migration_queue[100:]
        if not batch:
            return 0
        res = await self.rpc.call("getMultipleAccounts",
                                  [[pump_bonding_curve(m) for m in batch], {"encoding": "base64"}])
        n = 0
        for mint, acc in zip(batch, (res or {}).get("value") or []):
            if not acc or acc.get("owner") != PUMP_PROGRAM:
                continue
            data = acc["data"][0]
            if not bonding_curve_complete(data):
                continue           # message PumpPortal non confirmé par la chaîne : ignoré
            c = parse_bonding_curve_creators(data)
            creators = list(dict.fromkeys(w for w in (c["deployer"], c["declared"]) if w))
            n += 1
            await self.core.on_graduation(self.name, mint, creators)
        return n

    async def _migration_loop(self, every_s: float = 30):
        while True:
            await asyncio.sleep(every_s)
            try:
                await self.check_migrations_once()
            except CreditBudgetExceeded as e:
                await self.core.warn_budget(self.name, str(e))
            except Exception as e:
                log.info("Vérification des migrations : %s", e)

    async def check_declared_creators_once(self) -> int:
        """Lit en UNE requête les bonding curves des créations récentes dont le signataire
        n'est pas suivi, et alerte si le créateur déclaré est un dev suivi."""
        batch, self._declared_queue = self._declared_queue[:100], self._declared_queue[100:]
        if not batch:
            return 0
        res = await self.rpc.call("getMultipleAccounts",
                                  [[m["bondingCurveKey"] for m in batch], {"encoding": "base64"}])
        found = 0
        for msg, acc in zip(batch, (res or {}).get("value") or []):
            if not acc or acc.get("owner") != PUMP_PROGRAM:
                continue
            declared = parse_bonding_curve_creators(acc["data"][0])["declared"]
            ident = self.core.identity(self.name, declared)
            if ident is None or declared == msg.get("traderPublicKey"):
                continue
            found += 1
            self.core.spawn(self._alert_pumpportal(ident, msg, declared,
                                                   deployed_by=msg.get("traderPublicKey") or ""))
        return found

    async def _declared_loop(self):
        while True:
            await asyncio.sleep(self.declared_check_s)
            try:
                await self.check_declared_creators_once()
            except CreditBudgetExceeded as e:
                await self.core.warn_budget(self.name, str(e))
            except Exception as e:
                log.info("Vérification des créateurs déclarés : %s", e)

    # ---------------------------------------------------- transactions des wallets suivis
    async def on_wallet_logs(self, wallet: str, value: dict):
        self.notifications += 1
        if value.get("err"):
            return
        kinds = classify_logs(value.get("logs"))
        log.debug("Transaction de %s : %s %s", wallet, value.get("signature"), kinds or "(ignorée)")
        if not kinds:
            return  # swap, etc. : on ne télécharge même pas la transaction
        sig = value["signature"]
        self.tx_fetched += 1
        try:
            if "create" in kinds and self.pumpportal:
                await asyncio.sleep(1.5)  # laisse PumpPortal (données plus riches) alerter d'abord
            tx = await self.rpc.get_transaction(sig)
            if not tx or tx_failed(tx):
                return
            if "create" in kinds:
                await self._handle_creation(wallet, tx, sig)
            if "transfer" in kinds:
                for dest, lamports in extract_sol_flows(tx, wallet).items():
                    await self.core.on_funding(self.name, wallet, dest, lamports / LAMPORTS_PER_SOL, sig)
        except CreditBudgetExceeded as e:
            await self.core.warn_budget(self.name, str(e))

    async def _handle_creation(self, wallet: str, tx: dict, sig: str):
        ident = self.core.identity(self.name, wallet)
        if ident is None or wallet not in signers(tx):
            return  # la transaction mentionne le wallet mais n'est pas signée par lui
        for mint in extract_new_mints(tx):
            info = TokenInfo(chain=self.name, token=mint, creator=wallet, platform=platform_of(mint),
                             tx_id=sig, source="rpc", native=self.native)
            if mint in QUOTE_MINTS:
                continue
            md = await self.read_token_metadata(mint)
            info.name, info.symbol = md.get("name", ""), md.get("symbol", "")
            await self.core.on_creation(ident, info, md.get("uri", ""))

    async def read_token_metadata(self, mint: str) -> dict:
        """Nom, ticker et lien des métadonnées, lus directement sur la chaîne (1 requête, marche aussi
        avec le RPC public) : extension Token-2022 (pump.fun) ou compte Metaplex (tokens classiques).
        En dernier recours : getAsset (Helius)."""
        try:
            res = await self.rpc.call("getMultipleAccounts", [[mint, metaplex_metadata_address(mint)],
                                                              {"encoding": "jsonParsed"}])
            values = [*list((res or {}).get("value") or []), None, None]
            mint_acc, meta_acc = values[0], values[1]
            data = (mint_acc or {}).get("data")
            if isinstance(data, dict):
                for ext in (data.get("parsed") or {}).get("info", {}).get("extensions") or []:
                    if ext.get("extension") == "tokenMetadata":
                        st = ext.get("state") or {}
                        return {"name": st.get("name", ""), "symbol": st.get("symbol", ""), "uri": st.get("uri", "")}
            if meta_acc and isinstance(meta_acc.get("data"), list):
                parsed = parse_metaplex_metadata(meta_acc["data"][0])
                if parsed:
                    return parsed
        except CreditBudgetExceeded:
            raise
        except Exception as e:
            log.info("Métadonnées de %s illisibles sur la chaîne : %s", mint, e)
        try:
            asset = await self.rpc.get_asset(mint) or {}
            content = asset.get("content") or {}
            md = content.get("metadata") or {}
            return {"name": md.get("name") or "", "symbol": md.get("symbol") or "",
                    "uri": content.get("json_uri") or ""}
        except CreditBudgetExceeded:
            raise
        except Exception as e:
            log.info("getAsset %s : %s", mint, e)
        return {}

    # ---------------------------------------------------------------- requêtes
    async def is_fresh(self, wallet: str, max_transactions: int) -> bool | None:
        try:
            sigs = await self.rpc.get_signatures(wallet, limit=max_transactions + 1)
        except CreditBudgetExceeded as e:
            await self.core.warn_budget(self.name, str(e))
            return None
        return len(sigs) <= max_transactions

    async def find_created_tokens(self, wallet: str, max_tx: int) -> list[tuple[str, float | None]]:
        """Parcourt les transactions récentes du wallet et garde les créations signées par lui.
        Coût : ~1 crédit Helius par transaction examinée."""
        sigs: list[dict] = []
        before = None
        while len(sigs) < max_tx:
            page = await self.rpc.get_signatures(wallet, limit=min(1000, max_tx - len(sigs)), before=before)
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
            tx = await self.rpc.get_transaction(s["signature"], wait_s=0)
            if not tx or tx_failed(tx) or wallet not in signers(tx):
                continue
            for mint in extract_new_mints(tx):
                found.append((mint, s.get("blockTime")))
            if i % 50 == 0:
                log.info("  %d/%d transactions examinées, %d tokens trouvés", i, len(sigs), len(found))
        return found

    async def pump_creators(self, mint: str) -> list[str]:
        """Wallets derrière un token pump.fun, lus dans son compte bonding curve (1 seul appel) :
        le déployeur et, s'il est différent, le créateur déclaré. Vide si ce n'est pas pump.fun."""
        acc = await self.rpc.call("getAccountInfo", [pump_bonding_curve(mint), {"encoding": "base64"}])
        value = (acc or {}).get("value")
        if not value or value.get("owner") != PUMP_PROGRAM:
            return []
        c = parse_bonding_curve_creators(value["data"][0])
        return list(dict.fromkeys(w for w in (c["deployer"], c["declared"]) if w))

    async def token_balance(self, owner: str, token: str) -> float | None:
        try:
            return await self.rpc.get_token_balance(owner, token)
        except CreditBudgetExceeded:
            return None

    # ---------------------------------------------------------------- liens
    def token_links(self, token: str) -> list[tuple[str, str]]:
        links = [("DexScreener", f"https://dexscreener.com/solana/{token}"),
                 ("GMGN", f"https://gmgn.ai/sol/token/{token}"),
                 ("Solscan", f"https://solscan.io/token/{token}"),
                 ("Jupiter (acheter)", f"https://jup.ag/swap/SOL-{token}")]
        if token.endswith("pump"):
            links.append(("pump.fun", f"https://pump.fun/coin/{token}"))
        return links

    def address_url(self, address: str) -> str:
        return f"https://solscan.io/account/{address}"

    def tx_url(self, tx_id: str) -> str:
        return f"https://solscan.io/tx/{tx_id}"
