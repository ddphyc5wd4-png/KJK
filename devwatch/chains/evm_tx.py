"""EVM (Ethereum, Robinhood Chain, Elysium…) : lecture des données (fonctions pures) et client RPC.

Pourquoi on ne lit pas tous les blocs : sur Robinhood Chain et Elysium il y a ~10 blocs par
seconde ; tout télécharger ferait des dizaines de Go par jour. À la place, on demande
régulièrement le *nonce* de chaque wallet surveillé (= nombre de transactions qu'il a
envoyées). Quand il augmente, une recherche dichotomique retrouve le bloc exact, et on ne
télécharge que ce bloc.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Awaitable, Callable

import httpx

log = logging.getLogger(__name__)

WEI = 10 ** 18
# Événement ERC-20 Transfer(address,address,uint256)
TRANSFER_TOPIC = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
ZERO_TOPIC = "0x" + "0" * 64
# Sélecteurs de fonctions ERC-20
SEL_NAME = "0x06fdde03"
SEL_SYMBOL = "0x95d89b41"
SEL_DECIMALS = "0x313ce567"
SEL_BALANCE_OF = "0x70a08231"


def hex_int(v: str | None) -> int:
    return int(v, 16) if v and v != "0x" else 0


def decode_abi_string(data: str | None) -> str:
    """Décode le retour de name()/symbol() : chaîne ABI dynamique, ou bytes32 (anciens tokens)."""
    if not data or data == "0x":
        return ""
    raw = bytes.fromhex(data[2:])
    try:
        if len(raw) >= 64:
            offset = int.from_bytes(raw[:32], "big")
            if offset + 32 <= len(raw):
                length = int.from_bytes(raw[offset:offset + 32], "big")
                if offset + 32 + length <= len(raw) and length < 1000:
                    return raw[offset + 32:offset + 32 + length].decode("utf-8", "replace").strip("\x00")
        if len(raw) == 32:  # bytes32
            return raw.rstrip(b"\x00").decode("utf-8", "replace")
    except (ValueError, UnicodeDecodeError):
        pass
    return ""


def is_plain_transfer(tx: dict) -> bool:
    """Envoi de monnaie native vers une adresse, sans appel de contrat."""
    return bool(tx.get("to")) and hex_int(tx.get("value")) > 0 and tx.get("input") in ("0x", "", None)


def may_create_contract(tx: dict) -> bool:
    """Déploiement direct (to vide) ou appel de contrat (une "factory" peut créer un token)."""
    return not tx.get("to") or tx.get("input") not in ("0x", "", None)


def created_token_candidates(receipt: dict) -> list[str]:
    """Adresses qui ont pu être créées par la transaction : le contrat déployé, et tout contrat
    qui émet un « mint » ERC-20 (Transfer depuis l'adresse zéro). À confirmer ensuite en
    vérifiant que le contrat n'existait pas au bloc précédent."""
    out: list[str] = []
    if receipt.get("contractAddress"):
        out.append(receipt["contractAddress"].lower())
    for lg in receipt.get("logs") or []:
        topics = lg.get("topics") or []
        if len(topics) >= 2 and topics[0] == TRANSFER_TOPIC and topics[1] == ZERO_TOPIC:
            a = (lg.get("address") or "").lower()
            if a and a not in out:
                out.append(a)
    return out


async def first_block_where(pred: Callable[[int], Awaitable[bool]], lo: int, hi: int) -> int | None:
    """Plus petit bloc b dans ]lo, hi] tel que pred(b) est vrai (pred croissante), ou None."""
    if hi <= lo or not await pred(hi):
        return None
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if await pred(mid):
            hi = mid
        else:
            lo = mid
    return hi


class EvmRPC:
    def __init__(self, url: str, http: httpx.AsyncClient, max_rps: float = 10):
        self.url = url
        self.http = http
        self.min_interval = 1.0 / max_rps
        self._lock = asyncio.Lock()
        self._last = 0.0
        self.requests = 0

    async def _throttle(self):
        async with self._lock:
            wait = self._last + self.min_interval - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            self._last = time.monotonic()

    async def _post(self, payload, retries: int = 4):
        delay = 1.0
        for attempt in range(retries + 1):
            await self._throttle()
            self.requests += 1
            try:
                r = await self.http.post(self.url, json=payload, timeout=30)
                if r.status_code == 429 or r.status_code >= 500:
                    raise httpx.HTTPStatusError(f"HTTP {r.status_code}", request=r.request, response=r)
                r.raise_for_status()
                return r.json()
            except (httpx.HTTPError, ValueError) as e:
                if attempt == retries:
                    raise
                log.warning("RPC EVM (%s) : %s (nouvel essai dans %.0fs)", self.url.split("/")[2], e, delay)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 30)

    async def call(self, method: str, params: list) -> Any:
        data = await self._post({"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
        if "error" in data:
            raise RuntimeError(f"{method}: {data['error']}")
        return data.get("result")

    async def batch(self, calls: list[tuple[str, list]], chunk: int = 100) -> list[Any]:
        """Plusieurs appels en une seule requête HTTP. Une erreur individuelle donne None."""
        out: list[Any] = []
        for i in range(0, len(calls), chunk):
            part = calls[i:i + chunk]
            data = await self._post([{"jsonrpc": "2.0", "id": j, "method": m, "params": p}
                                     for j, (m, p) in enumerate(part)])
            by_id = {d.get("id"): d for d in (data if isinstance(data, list) else [])}
            out.extend(by_id.get(j, {}).get("result") for j in range(len(part)))
        return out

    # ---- raccourcis ----
    async def block_number(self) -> int:
        return hex_int(await self.call("eth_blockNumber", []))

    async def nonce(self, address: str, block: int | str = "latest") -> int:
        tag = hex(block) if isinstance(block, int) else block
        return hex_int(await self.call("eth_getTransactionCount", [address, tag]))

    async def code(self, address: str, block: int | str = "latest") -> str:
        tag = hex(block) if isinstance(block, int) else block
        return await self.call("eth_getCode", [address, tag]) or "0x"

    async def block(self, number: int) -> dict | None:
        return await self.call("eth_getBlockByNumber", [hex(number), True])

    async def receipt(self, tx_hash: str) -> dict | None:
        return await self.call("eth_getTransactionReceipt", [tx_hash])

    async def eth_call(self, to: str, data: str) -> str | None:
        try:
            return await self.call("eth_call", [{"to": to, "data": data}, "latest"])
        except RuntimeError:
            return None
