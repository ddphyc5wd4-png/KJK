"""Clients HTTP (RPC Solana, RPC EVM, GeckoTerminal, DexScreener, métadonnées, prix du SOL)
testés avec le transport simulé de httpx : aucun accès à internet."""
import asyncio
import json

import httpx
import pytest

from devwatch.chains.evm_tx import EvmRPC
from devwatch.chains.solana_tx import CreditBudgetExceeded, SolanaRPC
from devwatch.config import Settings
from devwatch.market import (DexScreener, GeckoTerminal, SolPrice, best_pairs, extract_links,
                             fetch_metadata)


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    async def fast(_):
        return None
    for mod in ("devwatch.chains.solana_tx", "devwatch.chains.evm_tx", "devwatch.market"):
        monkeypatch.setattr(f"{mod}.asyncio.sleep", fast)


def client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def run(coro):
    return asyncio.run(coro)


# ---------------------------------------------------------------- RPC Solana

def test_solana_rpc_retries_then_succeeds_and_counts_credits():
    calls = []

    def handler(req):
        calls.append(json.loads(req.content)["method"])
        if len(calls) < 3:
            return httpx.Response(429)
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": 42})
    credits = {"n": 0}

    def on_credits(n):
        credits["n"] += n
        return credits["n"]

    async def go():
        async with client(handler) as http:
            rpc = SolanaRPC("https://rpc.test", "wss://x", http, max_rps=1000, on_credits=on_credits)
            return await rpc.call("getSlot", [])
    assert run(go()) == 42
    assert len(calls) == 3 and credits["n"] == 1


def test_solana_rpc_daily_cap():
    def handler(req):
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": None})

    async def go():
        async with client(handler) as http:
            rpc = SolanaRPC("https://rpc.test", "wss://x", http, max_rps=1000,
                            on_credits=lambda n: 30, max_credits_per_day=25)
            await rpc.call("getSlot", [])
    with pytest.raises(CreditBudgetExceeded):
        run(go())


def test_solana_rpc_error_and_token_balance():
    def handler(req):
        body = json.loads(req.content)
        if body["method"] == "getTokenAccountsByOwner":
            return httpx.Response(200, json={"result": {"value": [
                {"account": {"data": {"parsed": {"info": {"tokenAmount": {"uiAmount": 1.5}}}}}},
                {"account": {"data": {"parsed": {"info": {"tokenAmount": {"uiAmount": 2}}}}}}]}})
        return httpx.Response(200, json={"error": {"code": -32000, "message": "boum"}})

    async def go():
        async with client(handler) as http:
            rpc = SolanaRPC("https://rpc.test", "wss://x", http, max_rps=1000)
            bal = await rpc.get_token_balance("owner", "mint")
            with pytest.raises(RuntimeError, match="boum"):
                await rpc.call("getSlot", [], retries=1)
            return bal
    assert run(go()) == 3.5


def test_public_rpc_has_no_das():
    async def go():
        async with httpx.AsyncClient() as http:
            rpc = SolanaRPC.public(http)
            assert rpc.ws_url.startswith("wss://api.mainnet-beta")
            return await rpc.get_asset("x")      # pas d'appel réseau : renvoie None directement
    assert run(go()) is None


# ---------------------------------------------------------------- RPC EVM

def test_evm_batch_keeps_order_and_tolerates_errors():
    def handler(req):
        body = json.loads(req.content)
        out = []
        for c in reversed(body):           # le serveur répond dans le désordre
            if c["params"] and c["params"][0] == "bad":
                out.append({"id": c["id"], "error": {"message": "x"}})
            else:
                out.append({"id": c["id"], "result": f"r-{c['params'][0]}"})
        return httpx.Response(200, json=out)

    async def go():
        async with client(handler) as http:
            rpc = EvmRPC("https://evm.test", http, max_rps=1000)
            return await rpc.batch([("eth_call", ["a"]), ("eth_call", ["bad"]), ("eth_call", ["c"])], chunk=2)
    assert run(go()) == ["r-a", None, "r-c"]


def test_evm_helpers():
    def handler(req):
        m = json.loads(req.content)["method"]
        res = {"eth_blockNumber": "0x10", "eth_getTransactionCount": "0x3", "eth_getCode": "0x",
               "eth_call": None}[m]
        if m == "eth_call":
            return httpx.Response(200, json={"error": {"message": "execution reverted"}})
        return httpx.Response(200, json={"result": res})

    async def go():
        async with client(handler) as http:
            rpc = EvmRPC("https://evm.test", http, max_rps=1000)
            return (await rpc.block_number(), await rpc.nonce("0x1", 5), await rpc.code("0x1"),
                    await rpc.eth_call("0x1", "0x"))
    assert run(go()) == (16, 3, "0x", None)


# ---------------------------------------------------------------- métadonnées

def test_fetch_metadata_ipfs_and_size_limit():
    seen = []

    def handler(req):
        seen.append(str(req.url))
        if "big" in str(req.url):
            return httpx.Response(200, content=b"{" + b" " * 300_000 + b"}")
        return httpx.Response(200, json={"description": "ok", "twitter": "https://x.com/a",
                                         "website": "javascript:alert(1)", "telegram": "https://t.me/a"})

    async def go():
        async with client(handler) as http:
            meta = await fetch_metadata(http, "ipfs://QmAbc", 2)
            big = await fetch_metadata(http, "https://big.test/m.json", 2)
            bad = await fetch_metadata(http, "file:///etc/passwd", 2)
            return meta, big, bad
    meta, big, bad = run(go())
    assert seen[0] == "https://ipfs.io/ipfs/QmAbc"
    assert meta["description"] == "ok" and big == {} and bad == {}
    links = extract_links(meta)
    assert links == {"x": "https://x.com/a", "telegram": "https://t.me/a"}   # lien javascript: rejeté


def test_extract_links_from_extensions():
    assert extract_links({"extensions": {"website": "https://site.io"}}) == {"site": "https://site.io"}


# ---------------------------------------------------------------- prix, GeckoTerminal, DexScreener

def test_sol_price_falls_back_to_dexscreener():
    def handler(req):
        if "coingecko" in str(req.url):
            return httpx.Response(429)
        return httpx.Response(200, json=[
            {"baseToken": {"symbol": "SOL"}, "quoteToken": {"symbol": "USDC"}, "priceUsd": "150.5",
             "liquidity": {"usd": 9e6}},
            {"baseToken": {"symbol": "SOL"}, "quoteToken": {"symbol": "USDT"}, "priceUsd": "1",
             "liquidity": {"usd": 10}}])

    async def go():
        async with client(handler) as http:
            p = SolPrice(http)
            return await p.get(), await p.get()      # 2e appel : valeur en cache
    assert run(go()) == (150.5, 150.5)


def test_geckoterminal_ath_and_pools():
    def handler(req):
        u = str(req.url)
        if "/tokens/MINT1" in u:
            return httpx.Response(200, json={"data": {
                "attributes": {"name": "Chien", "symbol": "DOG", "normalized_total_supply": "1000000",
                               "market_cap_usd": "50000"},
                "relationships": {"top_pools": {"data": [{"id": "solana_POOL1"}]}}}})
        if "/ohlcv/" in u:
            return httpx.Response(200, json={"data": {"attributes": {"ohlcv_list": [
                [1, 0.1, 0.5, 0.05, 0.2, 1], [2, 0.2, 2.0, 0.1, 1.5, 1]]}}})
        if "trending_pools" in u:
            return httpx.Response(200, json={"data": [{"attributes": {"name": "Chien / SOL", "fdv_usd": "2e6"},
                "relationships": {"base_token": {"data": {"id": "solana_MINT1"}},
                                  "dex": {"data": {"id": "pumpswap"}}}}]})
        return httpx.Response(404)

    async def go():
        async with client(handler) as http:
            g = GeckoTerminal(http, min_interval=0)
            return (await g.token_ath("solana", "MINT1"), await g.pools("solana", "trending_pools"),
                    await g.token_ath("solana", "inconnu"))
    ath, pools, missing = run(go())
    assert ath["ath_usd"] == 2_000_000 and ath["symbol"] == "DOG"
    assert pools == [{"token": "MINT1", "name": "Chien", "dex": "pumpswap", "mcap_usd": 2e6}]
    assert missing is None


def test_dexscreener_batches_of_30_and_best_pair():
    batches = []

    def handler(req):
        toks = str(req.url).rsplit("/", 1)[1].split(",")
        batches.append(len(toks))
        return httpx.Response(200, json=[{"baseToken": {"address": t}, "marketCap": 1000, "priceUsd": "1",
                                          "liquidity": {"usd": 5}} for t in toks])

    async def go():
        async with client(handler) as http:
            return await DexScreener(http, min_interval=0).tokens("solana", [f"T{i}" for i in range(65)])
    data = run(go())
    assert batches == [30, 30, 5] and len(data) == 65


def test_best_pairs_picks_most_liquid_and_ignores_others():
    pairs = [{"baseToken": {"address": "0xAbC"}, "marketCap": 1, "liquidity": {"usd": 10}},
             {"baseToken": {"address": "0xabc"}, "fdv": 9, "liquidity": {"usd": 99}, "priceUsd": "2"},
             {"baseToken": {"address": "autre"}, "marketCap": 5}]
    assert best_pairs(pairs, ["0xabc"]) == {"0xabc": {"mcap_usd": 9.0, "liquidity_usd": 99.0, "price_usd": 2.0}}


def test_metadata_never_fetched_from_local_or_private_addresses():
    seen = []

    def handler(req):
        seen.append(str(req.url))
        if "redirige" in str(req.url):
            return httpx.Response(302, headers={"location": "http://192.168.1.1/admin"})
        return httpx.Response(200, json={"description": "ok"})

    async def go():
        async with client(handler) as http:
            return [await fetch_metadata(http, u, 2) for u in (
                "http://127.0.0.1/m.json", "http://localhost/m.json", "http://192.168.1.1/m.json",
                "http://[::1]/m.json", "http://monrouteur.local/m.json", "https://redirige.test/m.json",
                "https://8.8.8.8/m.json")]
    res = run(go())
    assert res[:6] == [{}] * 6
    assert res[6] == {"description": "ok"}
    assert not any("192.168" in u or "127.0.0.1" in u or "localhost" in u for u in seen)


# ---------------------------------------------------------------- commande check (réponses simulées)

def test_check_telegram_cases():
    from devwatch.check import FAIL, OK, check_telegram
    s = Settings()
    s.telegram_bot_token, s.telegram_chat_id = "TOK", "12345"

    def make(get_me, get_chat):
        def handler(req):
            if req.url.path.endswith("/getMe"):
                return httpx.Response(get_me, json={"ok": get_me == 200, "result": {"username": "monbot"}})
            return httpx.Response(get_chat, json={})
        return handler

    async def go(h, settings=s):
        async with client(h) as http:
            return await check_telegram(http, settings)
    r = run(go(make(401, 200)))
    assert r[0].status == FAIL and "BotFather" in r[0].detail
    r = run(go(make(200, 400)))
    assert r[0].status == OK and "@monbot" in r[0].detail and r[1].status == FAIL and "Démarrer" in r[1].detail
    r = run(go(make(200, 200)))
    assert [x.status for x in r] == [OK, OK]
    empty = Settings()
    assert run(go(make(200, 200), empty))[0].status == FAIL


def test_check_evm_detects_wrong_chain():
    from devwatch.check import FAIL, OK, check_evm
    s = Settings()

    def handler(req):
        chain = "0x1" if "publicnode" in str(req.url) else "0x2105"     # Robinhood répond comme Base : erreur
        return httpx.Response(200, json={"result": chain})

    async def go():
        async with client(handler) as http:
            return await check_evm(http, s)
    r = {x.what: x for x in run(go())}
    assert r["Ethereum"].status == OK
    assert r["Robinhood Chain"].status == FAIL and "4663" in r["Robinhood Chain"].detail
