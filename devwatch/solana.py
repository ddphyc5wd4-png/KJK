"""Solana : lecture des transactions (fonctions pures) et client RPC Helius."""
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
SYSTEM_PROGRAM = "11111111111111111111111111111111"
# Programmes "neutres" qui accompagnent un simple envoi de SOL depuis un wallet
BENIGN_TOP_LEVEL = {
    SYSTEM_PROGRAM,
    "ComputeBudget111111111111111111111111111111",
    "MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr",
    "Memo1UhkJRfHyvLMcVucJwxXeuD728EqVDDwQDxFMNo",
}
_INVOKE_RE = re.compile(r"^Program (\w+) invoke \[(\d+)\]$")
_WALLET_RE = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")


def is_valid_address(s: str) -> bool:
    return bool(_WALLET_RE.match(s or ""))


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
        if "Instruction: InitializeMint" in line:
            kinds.add("create")
    if SYSTEM_PROGRAM in top_level and top_level <= BENIGN_TOP_LEVEL:
        kinds.add("transfer")
    return kinds


# ---------------------------------------------------------------------------
# Lecture d'une transaction au format jsonParsed
# ---------------------------------------------------------------------------
def _instructions(tx: dict) -> list[dict]:
    msg = (tx.get("transaction") or {}).get("message") or {}
    out = list(msg.get("instructions") or [])
    for inner in ((tx.get("meta") or {}).get("innerInstructions") or []):
        out.extend(inner.get("instructions") or [])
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


def extract_sol_transfers(tx: dict, source: str) -> dict[str, int]:
    """Lamports envoyés par `source` à chaque destinataire (instructions + instructions internes)."""
    out: dict[str, int] = defaultdict(int)
    for ix in _instructions(tx):
        if ix.get("program") != "system":
            continue
        parsed = ix.get("parsed")
        if not isinstance(parsed, dict) or parsed.get("type") not in ("transfer", "transferWithSeed"):
            continue
        info = parsed.get("info") or {}
        if info.get("source") == source and info.get("destination"):
            out[info["destination"]] += int(info.get("lamports") or 0)
    return dict(out)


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
# Client RPC Helius
# ---------------------------------------------------------------------------
class CreditBudgetExceeded(Exception):
    pass


class HeliusRPC:
    # Coût approximatif en crédits Helius
    COSTS = {"getAsset": 10}

    def __init__(self, api_key: str, http: httpx.AsyncClient, max_rps: float = 8,
                 on_credits: Callable[[int], int] | None = None, max_credits_per_day: int | None = None):
        self.url = f"https://mainnet.helius-rpc.com/?api-key={api_key}"
        self.ws_url = f"wss://mainnet.helius-rpc.com/?api-key={api_key}"
        self.http = http
        self.min_interval = 1.0 / max_rps
        self._lock = asyncio.Lock()
        self._last = 0.0
        self.on_credits = on_credits
        self.max_credits_per_day = max_credits_per_day
        self._id = 0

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
                log.warning("Helius %s : %s (nouvel essai dans %.0fs)", method, e, delay)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 30)

    async def get_transaction(self, signature: str, wait_s: float = 6) -> dict | None:
        """La transaction peut ne pas être encore disponible juste après la notification."""
        deadline = time.monotonic() + wait_s
        while True:
            tx = await self.call("getTransaction", [signature, {
                "encoding": "jsonParsed", "commitment": "confirmed",
                "maxSupportedTransactionVersion": 0}])
            if tx or time.monotonic() > deadline:
                return tx
            await asyncio.sleep(1)

    async def get_signatures(self, address: str, limit: int = 1000, before: str | None = None) -> list[dict]:
        opts: dict[str, Any] = {"limit": limit, "commitment": "confirmed"}
        if before:
            opts["before"] = before
        return await self.call("getSignaturesForAddress", [address, opts]) or []

    async def get_asset(self, mint: str) -> dict | None:
        return await self.call("getAsset", {"id": mint})
