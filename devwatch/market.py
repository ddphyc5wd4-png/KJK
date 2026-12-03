"""Données publiques gratuites : métadonnées d'un token, prix du SOL, ATH via GeckoTerminal."""
from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import time

import httpx

log = logging.getLogger(__name__)

MAX_METADATA_BYTES = 200_000


def _ipfs(url: str) -> str:
    if url.startswith("ipfs://"):
        return "https://ipfs.io/ipfs/" + url[len("ipfs://"):]
    return url


async def is_public_url(url: str) -> bool:
    """Refuse les adresses locales ou privées (ta box, ton réseau, ton ordinateur) : l'adresse des
    métadonnées est choisie par le créateur du token, potentiellement un arnaqueur."""
    try:
        u = httpx.URL(url)
    except Exception:
        return False
    host = (u.host or "").lower()
    if u.scheme not in ("http", "https") or not host or host == "localhost" or host.endswith((".local", ".internal")):
        return False
    try:
        ips = [ipaddress.ip_address(host)]
    except ValueError:
        try:
            infos = await asyncio.get_running_loop().getaddrinfo(host, u.port or 443)
            ips = [ipaddress.ip_address(i[4][0]) for i in infos]
        except (OSError, ValueError):
            return True   # nom introuvable ici : la requête échouera d'elle-même
    return all(ip.is_global for ip in ips)


async def fetch_metadata(http: httpx.AsyncClient, uri: str, timeout: float) -> dict:
    """Lit le JSON de métadonnées (description, liens). Texte seulement, taille et durée limitées,
    jamais vers une adresse locale ou privée (même après une redirection)."""
    if not uri or not uri.startswith(("http://", "https://", "ipfs://")):
        return {}
    try:
        return await asyncio.wait_for(_fetch_json(http, _ipfs(uri), timeout), timeout)
    except (httpx.HTTPError, ValueError, asyncio.TimeoutError) as e:
        log.info("Métadonnées illisibles (%s) : %s", uri, e)
        return {}


async def _fetch_json(http: httpx.AsyncClient, url: str, timeout: float, redirects: int = 3) -> dict:
    for _ in range(redirects + 1):
        if not await is_public_url(url):
            log.warning("Adresse de métadonnées refusée (locale ou privée) : %s", url)
            return {}
        async with http.stream("GET", url, timeout=timeout, follow_redirects=False) as r:
            if r.is_redirect and r.headers.get("location"):
                url = str(r.url.join(r.headers["location"]))
                continue
            if r.status_code != 200:
                return {}
            body = b""
            async for chunk in r.aiter_bytes():
                body += chunk
                if len(body) > MAX_METADATA_BYTES:
                    return {}
        data = json.loads(body)
        return data if isinstance(data, dict) else {}
    return {}


def extract_links(meta: dict) -> dict[str, str]:
    """Récupère site / X / Telegram, quel que soit le format (pump.fun, Metaplex…)."""
    links: dict[str, str] = {}
    sources = [meta, meta.get("extensions") or {}, meta.get("properties") or {}]
    for src in sources:
        if not isinstance(src, dict):
            continue
        for key, name in (("website", "site"), ("twitter", "x"), ("x", "x"), ("telegram", "telegram")):
            v = src.get(key)
            if isinstance(v, str) and v.startswith(("http://", "https://")) and name not in links:
                links[name] = v
    return links


class SolPrice:
    def __init__(self, http: httpx.AsyncClient, ttl: float = 120):
        self.http = http
        self.ttl = ttl
        self._value: float | None = None
        self._at = 0.0

    async def get(self) -> float | None:
        if self._value and time.monotonic() - self._at < self.ttl:
            return self._value
        for fetch in (self._coingecko, self._dexscreener):
            try:
                self._value = await fetch()
                self._at = time.monotonic()
                return self._value
            except (httpx.HTTPError, KeyError, ValueError, IndexError, TypeError) as e:
                log.info("Prix du SOL indisponible via %s : %s", fetch.__name__, e)
        return self._value

    async def _coingecko(self) -> float:
        r = await self.http.get("https://api.coingecko.com/api/v3/simple/price",
                                params={"ids": "solana", "vs_currencies": "usd"}, timeout=5)
        r.raise_for_status()
        return float(r.json()["solana"]["usd"])

    async def _dexscreener(self) -> float:
        r = await self.http.get(
            "https://api.dexscreener.com/tokens/v1/solana/So11111111111111111111111111111111111111112",
            timeout=5)
        r.raise_for_status()
        pairs = [p for p in r.json() if p.get("baseToken", {}).get("symbol") == "SOL"
                 and p.get("quoteToken", {}).get("symbol") in ("USDC", "USDT")]
        pairs.sort(key=lambda p: (p.get("liquidity") or {}).get("usd") or 0, reverse=True)
        return float(pairs[0]["priceUsd"])


class GeckoTerminal:
    """API publique GeckoTerminal (~30 requêtes/min), toutes chaînes."""
    BASE = "https://api.geckoterminal.com/api/v2/networks"

    def __init__(self, http: httpx.AsyncClient, min_interval: float = 2.2):
        self.http = http
        self.min_interval = min_interval
        self._last = 0.0
        self._lock = asyncio.Lock()   # partagé entre la découverte et la mise à jour des ATH

    async def _get(self, path: str, params: dict | None = None) -> dict | None:
        for attempt in range(4):
            async with self._lock:
                wait = self._last + self.min_interval - time.monotonic()
                if wait > 0:
                    await asyncio.sleep(wait)
                self._last = time.monotonic()
            try:
                r = await self.http.get(self.BASE + path, params=params, timeout=20)
                if r.status_code == 404:
                    return None
                if r.status_code == 429:
                    await asyncio.sleep(15 * (attempt + 1))
                    continue
                r.raise_for_status()
                return r.json()
            except httpx.HTTPError as e:
                log.warning("GeckoTerminal %s : %s", path, e)
                await asyncio.sleep(3)
        return None

    async def pools(self, network: str, path: str, page: int = 1, **params) -> list[dict]:
        """Liste de pools : path = "trending_pools" ou "dexes/pumpswap/pools", etc.
        Retourne [{"token", "name", "dex", "mcap_usd"}]."""
        data = await self._get(f"/{network}/{path}", {"page": page, **params})
        out = []
        for p in (data or {}).get("data") or []:
            a = p.get("attributes") or {}
            rel = p.get("relationships") or {}
            token = ((rel.get("base_token") or {}).get("data") or {}).get("id", "").split("_", 1)[-1]
            mcap = a.get("market_cap_usd") or a.get("fdv_usd")
            out.append({"token": token, "name": (a.get("name") or "").split(" / ")[0],
                        "dex": ((rel.get("dex") or {}).get("data") or {}).get("id", ""),
                        "mcap_usd": float(mcap) if mcap else None})
        return out

    async def token_developer(self, network: str, token: str) -> str | None:
        """Adresse du développeur d'un token, selon GeckoTerminal (toutes chaînes)."""
        info = await self._get(f"/{network}/tokens/{token}/info")
        dev = (((info or {}).get("data") or {}).get("attributes") or {}).get("developer_address")
        return dev or None

    async def token_ath(self, network: str, token: str) -> dict | None:
        """Retourne {name, symbol, ath_usd, mcap_usd} ou None si le token n'est pas indexé.
        ATH = plus haut journalier du pool principal × supply (approximatif : mèches incluses)."""
        tok = await self._get(f"/{network}/tokens/{token}")
        if not tok:
            return None
        data = tok.get("data") or {}
        a = data.get("attributes") or {}
        try:
            supply = float(a.get("normalized_total_supply") or 0)
        except (TypeError, ValueError):
            supply = 0.0
        pools = ((data.get("relationships") or {}).get("top_pools") or {}).get("data") or []
        ath = None
        if pools and supply:
            pool = pools[0]["id"].split("_", 1)[-1]
            o = await self._get(f"/{network}/pools/{pool}/ohlcv/day",
                                {"aggregate": 1, "limit": 1000, "currency": "usd", "token": "base"})
            candles = (((o or {}).get("data") or {}).get("attributes") or {}).get("ohlcv_list") or []
            highs = [c[2] for c in candles if len(c) > 2 and c[2]]
            if highs:
                ath = max(highs) * supply
        mcap = a.get("market_cap_usd") or a.get("fdv_usd")
        return {"name": a.get("name") or "", "symbol": a.get("symbol") or "",
                "ath_usd": ath, "mcap_usd": float(mcap) if mcap else None}


class DexScreener:
    """API publique DexScreener : prix / mcap / liquidité actuels (jusqu'à 30 tokens par requête)."""
    BASE = "https://api.dexscreener.com/tokens/v1"

    def __init__(self, http: httpx.AsyncClient, min_interval: float = 0.5):
        self.http = http
        self.min_interval = min_interval
        self._last = 0.0

    async def tokens(self, chain_id: str, tokens: list[str]) -> dict[str, dict]:
        """{token: {"mcap_usd", "liquidity_usd", "price_usd"}} (pair la plus liquide de chaque token)."""
        out: dict[str, dict] = {}
        for i in range(0, len(tokens), 30):
            chunk = tokens[i:i + 30]
            wait = self._last + self.min_interval - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            self._last = time.monotonic()
            try:
                r = await self.http.get(f"{self.BASE}/{chain_id}/{','.join(chunk)}", timeout=15)
                if r.status_code == 429:
                    await asyncio.sleep(10)
                    continue
                r.raise_for_status()
                pairs = r.json()
            except (httpx.HTTPError, ValueError) as e:
                log.info("DexScreener : %s", e)
                continue
            out.update(best_pairs(pairs if isinstance(pairs, list) else [], chunk))
        return out


def best_pairs(pairs: list[dict], wanted: list[str]) -> dict[str, dict]:
    """Garde, pour chaque token demandé, la pair la plus liquide."""
    lower = {t.lower(): t for t in wanted}
    best: dict[str, tuple[float, dict]] = {}
    for p in pairs:
        addr = ((p.get("baseToken") or {}).get("address") or "")
        key = lower.get(addr.lower())
        if key is None:
            continue
        liq = float((p.get("liquidity") or {}).get("usd") or 0)
        if key not in best or liq > best[key][0]:
            best[key] = (liq, p)
    out = {}
    for token, (liq, p) in best.items():
        mcap = p.get("marketCap") or p.get("fdv")
        out[token] = {"mcap_usd": float(mcap) if mcap else None, "liquidity_usd": liq,
                      "price_usd": float(p["priceUsd"]) if p.get("priceUsd") else None}
    return out
