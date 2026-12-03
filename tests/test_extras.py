"""Petites améliorations : /silence, dernier token du dev, lien Jupiter, projection des crédits,
sauvegarde de la base."""
import asyncio
import time

import pytest

from devwatch.db import Database

from .fakes import drain
from .test_core import DEV, NEW, TRANSFER_LOGS, logs, make_app, pumpportal_create, run, sol, transfer_tx
from .fakes import FakeRPC


@pytest.fixture(autouse=True)
def no_metadata(monkeypatch):
    async def fake_fetch(http, uri, timeout):
        return {}
    monkeypatch.setattr("devwatch.core.fetch_metadata", fake_fetch)


def test_silence_keeps_watching_but_mutes_alerts_and_links():
    rpc = FakeRPC(txs={"t1": transfer_tx(DEV, NEW, 2_500_000_000)}, sig_counts={NEW: 1})
    app = make_app(rpc)
    assert "en silence pendant 24 h" in run(app.handle_command("/silence", [DEV]))

    async def go():
        await sol(app).on_wallet_logs(DEV, logs("t1", TRANSFER_LOGS))      # financement : relié mais muet
        await sol(app).on_pumpportal_create(pumpportal_create(creator=DEV))
        await drain(app)
    run(go())
    assert app.tg.sent == []
    assert app.identity("solana", NEW) is not None                         # toujours surveillé
    assert app.db.count("alerts") == 1 and "regroupée" in app.daily_recap()
    assert "réactivées" in run(app.handle_command("/silence", [DEV, "0"]))
    assert not app.is_silenced(DEV)
    assert "Usage" in run(app.handle_command("/silence", ["7xKXtg2CW87d97TXJSDpbD5jBkheTqA83TZRuJosgAsU"]))
    _, buttons = run(app.handle_command("/askdel", [DEV]))
    assert buttons[1][0][1] == f"silence|{DEV}"


def test_alert_shows_last_token_and_jupiter_link():
    app = make_app()
    app.db.upsert_dev_token("solana", DEV, "OldMint2", "Récent", "REC", created_at=time.time() - 3 * 86400,
                            ath_usd=2_300_000)

    async def go():
        await sol(app).on_pumpportal_create(pumpportal_create(creator=DEV))
        await drain(app)
    run(go())
    msg = app.tg.sent[0]
    assert "Dernier token : REC (ATH 2,3 M$, il y a 3 j)" in msg
    assert "https://jup.ag/swap/SOL-" in msg


def test_credit_projection():
    db = Database(":memory:")
    for day, n in (("2026-12-01", 20_000), ("2026-12-02", 40_000)):
        db.kv_set(f"credits:helius:{day}", str(n))
    assert db.credits_daily_average(7) == 30_000


def test_daily_backup_keeps_last_seven(tmp_path):
    db = Database(tmp_path / "devwatch.db")
    db.upsert_dev(DEV, "Alice")
    folder = tmp_path / "backups"
    folder.mkdir()
    for i in range(10):
        (folder / f"devwatch-2026-11-{10 + i:02d}.db").write_text("ancienne")
    dest = db.backup_to(folder, keep=7)
    files = sorted(p.name for p in folder.glob("devwatch-*.db"))
    assert len(files) == 7 and dest.name in files
    assert Database(dest).get_dev(DEV)["name"] == "Alice"          # la copie est une vraie base lisible
    asyncio.run(asyncio.sleep(0))


def test_help_and_command_menu_are_consistent():
    """Chaque commande du menu Telegram est expliquée dans /aide et comprise par le bot."""
    from devwatch.core import COMMANDS, HELP
    app = make_app()
    for name, desc in COMMANDS:
        assert name == "aide" or f"/{name}" in HELP, name
        assert len(desc) <= 256
        r = run(app.handle_command(f"/{name}", []))
        text = r[0] if isinstance(r, tuple) else r
        assert "Commande inconnue" not in text, name
