"""Solana : lecture des transactions (fonctions pures, testées sur de vraies transactions)
et client RPC (Helius, ou RPC public en secours)."""
from __future__ import annotations

import asyncio
import logging
import re
import time
from collections import defaultdict
from typing import Any, Callable

import httpx

log = logging.getLogger(__name__)

LAMPORTS_PER_SOL = 1_000_000_000
# Version maximale de transaction acceptée. Solana utilise la version 1 depuis 2026 :
# avec 0, l'API refuse ces transactions (erreur -32015) et le bot les raterait.
MAX_TX_VERSION = 1
SYSTEM_PROGRAM = "11111111111111111111111111111111"
# Programmes "neutres" qui accompagnent un simple envoi de SOL depuis un wallet
BENIGN_TOP_LEVEL = {
    SYSTEM_PROGRAM,
    "ComputeBudget111111111111111111111111111111",
    "MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr",
    "Memo1UhkJRfHyvLMcVucJwxXeuD728EqVDDwQDxFMNo",
}
_INVOKE_RE = re.compile(r"^Program (\w+) invoke \[(\d+)\]$")
# Indices de création de token dans les logs. Cas réel : l'ancien format pump.fun (« Create ») n'écrit
# PAS la ligne « InitializeMint ». En cas de doute on télécharge la transaction (1 crédit) : c'est
# extract_new_mints() qui décide ensuite, sur les vraies instructions.
_CREATE_RE = re.compile(r"Instruction: (Create\w*|InitializeMint\d?|Initialize|InitializeV\d+)$")


# ---------------------------------------------------------------------------
# Tri rapide à partir des logs (gratuit : on n'a pas encore téléchargé la transaction)
# ---------------------------------------------------------------------------
def classify_logs(logs: list[str] | None) -> set[str]:
    """Retourne {'create'} si un nouveau token est créé, {'transfer'} si c'est
    probablement un simple envoi de SOL, ou un ensemble vide (swap, etc. : ignoré)."""
    kinds: set[str] = set()
    if not logs:
        return kinds
    top_level: set[str] = set()
    for line in logs:
        m = _INVOKE_RE.match(line)
        if m and m.group(2) == "1":
            top_level.add(m.group(1))
        if _CREATE_RE.search(line):
            kinds.add("create")
    if SYSTEM_PROGRAM in top_level and top_level <= BENIGN_TOP_LEVEL:
        kinds.add("transfer")
    return kinds


# ---------------------------------------------------------------------------
# Lecture d'une transaction au format jsonParsed
# ---------------------------------------------------------------------------
def _instructions(tx: dict) -> list[dict]:
    """Instructions dans l'ordre d'exécution (chaque instruction suivie de ses instructions internes)."""
    msg = (tx.get("transaction") or {}).get("message") or {}
    outer = list(msg.get("instructions") or [])
    inner_by_index: dict[int, list] = {}
    for inner in ((tx.get("meta") or {}).get("innerInstructions") or []):
        inner_by_index[inner.get("index", -1)] = inner.get("instructions") or []
    out: list[dict] = []
    for i, ix in enumerate(outer):
        out.append(ix)
        out.extend(inner_by_index.pop(i, []))
    for rest in inner_by_index.values():
        out.extend(rest)
    return out


def _account_keys(tx: dict) -> list[dict]:
    keys = ((tx.get("transaction") or {}).get("message") or {}).get("accountKeys") or []
    return [k if isinstance(k, dict) else {"pubkey": k, "signer": False} for k in keys]


def fee_payer(tx: dict) -> str | None:
    keys = _account_keys(tx)
    return keys[0]["pubkey"] if keys else None


def signers(tx: dict) -> set[str]:
    return {k["pubkey"] for k in _account_keys(tx) if k.get("signer")}


def tx_failed(tx: dict) -> bool:
    return bool((tx.get("meta") or {}).get("err"))


def sol_transfers(tx: dict) -> list[tuple[str, str, int]]:
    """Tous les envois de SOL (source, destination, lamports), dans l'ordre."""
    out = []
    for ix in _instructions(tx):
        if ix.get("program") != "system":
            continue
        parsed = ix.get("parsed")
        if not isinstance(parsed, dict) or parsed.get("type") not in ("transfer", "transferWithSeed"):
            continue
        info = parsed.get("info") or {}
        if info.get("source") and info.get("destination"):
            out.append((info["source"], info["destination"], int(info.get("lamports") or 0)))
    return out


def extract_sol_transfers(tx: dict, source: str) -> dict[str, int]:
    """Lamports envoyés directement par `source` à chaque destinataire."""
    out: dict[str, int] = defaultdict(int)
    for src, dst, lamports in sol_transfers(tx):
        if src == source:
            out[dst] += lamports
    return dict(out)


def extract_sol_flows(tx: dict, source: str) -> dict[str, int]:
    """Destinataires FINAUX du SOL parti de `source`, en suivant les wallets qui ne font que
    transiter dans la même transaction.

    Exemple réel : A -> B -> C dans une seule transaction (B est un intermédiaire signataire,
    son solde retombe à 0). On retourne {C: montant}, pas {B: …}.
    """
    reached = {source}
    received: dict[str, int] = defaultdict(int)
    forwarders: set[str] = set()
    for src, dst, lamports in sol_transfers(tx):
        if src in reached:
            if src != source:
                forwarders.add(src)
            if dst != source:
                received[dst] += lamports
                reached.add(dst)
    return {d: amount for d, amount in received.items() if d not in forwarders}


def extract_new_mints(tx: dict) -> list[str]:
    """Adresses des tokens créés dans la transaction."""
    mints: list[str] = []
    for ix in _instructions(tx):
        if ix.get("program") not in ("spl-token", "spl-token-2022"):
            continue
        parsed = ix.get("parsed")
        if isinstance(parsed, dict) and parsed.get("type") in ("initializeMint", "initializeMint2"):
            mint = (parsed.get("info") or {}).get("mint")
            if mint and mint not in mints:
                mints.append(mint)
    return mints


# ---------------------------------------------------------------------------
# Client RPC
# ---------------------------------------------------------------------------
class CreditBudgetExceeded(Exception):
    pass


class SolanaRPC:
    # Coût approximatif en crédits Helius (prudent)
    COSTS = {"getAsset": 10, "getTokenAccountsByOwner": 10}

    def __init__(self, url: str, ws_url: str, http: httpx.AsyncClient, max_rps: float = 8,
                 on_credits: Callable[[int], int] | None = None, max_credits_per_day: int | None = None,
                 supports_das: bool = True):
        self.url = url
        self.ws_url = ws_url
        self.http = http
        self.min_interval = 1.0 / max_rps
        self._lock = asyncio.Lock()
        self._last = 0.0
        self.on_credits = on_credits
        self.max_credits_per_day = max_credits_per_day
        self.supports_das = supports_das
        self._id = 0

    @classmethod
    def helius(cls, api_key: str, http, **kw) -> "SolanaRPC":
        return cls(f"https://mainnet.helius-rpc.com/?api-key={api_key}",
                   f"wss://mainnet.helius-rpc.com/?api-key={api_key}", http, **kw)

    @classmethod
    def public(cls, http) -> "SolanaRPC":
        """RPC public de Solana : gratuit et sans clé, mais lent et limité. Pour essayer seulement."""
        return cls("https://api.mainnet-beta.solana.com", "wss://api.mainnet-beta.solana.com",
                   http, max_rps=3, supports_das=False)

    async def _throttle(self):
        async with self._lock:
            wait = self._last + self.min_interval - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            self._last = time.monotonic()

    async def call(self, method: str, params: Any, retries: int = 4) -> Any:
        cost = self.COSTS.get(method, 1)
        if self.on_credits:
            total = self.on_credits(cost)
            if self.max_credits_per_day and total > self.max_credits_per_day:
                raise CreditBudgetExceeded(f"plafond journalier Helius atteint ({total} crédits)")
        delay = 1.0
        for attempt in range(retries + 1):
            await self._throttle()
            self._id += 1
            try:
                r = await self.http.post(self.url, json={
                    "jsonrpc": "2.0", "id": self._id, "method": method, "params": params}, timeout=20)
                if r.status_code == 429 or r.status_code >= 500:
                    raise httpx.HTTPStatusError(f"HTTP {r.status_code}", request=r.request, response=r)
                r.raise_for_status()
                data = r.json()
                if "error" in data:
                    raise RuntimeError(f"{method}: {data['error']}")
                return data.get("result")
            except (httpx.HTTPError, RuntimeError) as e:
                if attempt == retries:
                    raise
                log.warning("RPC Solana %s : %s (nouvel essai dans %.0fs)", method, e, delay)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 30)

    async def get_transaction(self, signature: str, wait_s: float = 6) -> dict | None:
        """La transaction peut ne pas être encore disponible juste après la notification."""
        deadline = time.monotonic() + wait_s
        while True:
            tx = await self.call("getTransaction", [signature, {
                "encoding": "jsonParsed", "commitment": "confirmed",
                "maxSupportedTransactionVersion": MAX_TX_VERSION}])
            if tx or time.monotonic() > deadline:
                return tx
            await asyncio.sleep(1)

    async def get_signatures(self, address: str, limit: int = 1000, before: str | None = None) -> list[dict]:
        opts: dict[str, Any] = {"limit": limit, "commitment": "confirmed"}
        if before:
            opts["before"] = before
        return await self.call("getSignaturesForAddress", [address, opts]) or []

    async def get_asset(self, mint: str) -> dict | None:
        if not self.supports_das:
            return None
        return await self.call("getAsset", {"id": mint})

    async def get_token_balance(self, owner: str, mint: str) -> float:
        res = await self.call("getTokenAccountsByOwner",
                              [owner, {"mint": mint}, {"encoding": "jsonParsed", "commitment": "confirmed"}])
        total = 0.0
        for acc in (res or {}).get("value") or []:
            info = (((acc.get("account") or {}).get("data") or {}).get("parsed") or {}).get("info") or {}
            amount = (info.get("tokenAmount") or {}).get("uiAmount")
            total += float(amount or 0)
        return total
