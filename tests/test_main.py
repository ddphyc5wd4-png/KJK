"""Point d'entrée : construction des chaînes selon la config, erreurs de config lisibles."""
import asyncio

import httpx
import pytest

from devwatch.__main__ import build_adapters, main
from devwatch.config import Settings
from devwatch.db import Database


def adapters_for(settings):
    async def go():
        async with httpx.AsyncClient() as http:      # rien n'est contacté : on construit seulement
            return build_adapters(settings, Database(":memory:"), http)
    return asyncio.run(go())


def test_default_chains_without_helius_key_use_public_rpc():
    a = {x.name: x for x in adapters_for(Settings())}
    assert set(a) == {"solana", "ethereum", "robinhood"}
    assert "api.mainnet-beta.solana.com" in a["solana"].rpc.url
    assert a["robinhood"].explorer == "https://robinhoodchain.blockscout.com"


def test_helius_key_and_disabled_chains():
    s = Settings()
    s.helius_api_key = "CLE"
    s.chains.ethereum.enabled = False
    s.chains.robinhood.explorer_url = "aucun"
    a = {x.name: x for x in adapters_for(s)}
    assert "ethereum" not in a
    assert "helius-rpc.com/?api-key=CLE" in a["solana"].rpc.url
    assert a["robinhood"].explorer == ""


def test_bad_config_gives_clear_message(tmp_path, capsys):
    (tmp_path / "config.yaml").write_text("chains:\n  elysium:\n    enabled: true\n")
    with pytest.raises(SystemExit) as e:
        main(["--dir", str(tmp_path), "check"])
    assert e.value.code == 1
    out = capsys.readouterr().out
    assert "chains.elysium" in out and "indentation" in out
