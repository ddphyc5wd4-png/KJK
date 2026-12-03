"""Performance des devs, score sur 100 et bilan hebdomadaire."""
import asyncio
import time

from devwatch.core import DevWatch
from devwatch.db import Database
from devwatch.performance import dev_performance, dev_score, peak_multiple

from .fakes import FakeAdapter, FakeTelegram, quick_settings

GOOD = "GoodDevAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
BAD = "BadDevBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB"


def alert(ref, peak, collapsed=0, sold=0, muted=0):
    return {"ref_mcap_usd": ref, "peak_mcap_usd": peak, "collapsed": collapsed, "dev_sell_level": sold,
            "muted": muted}


def test_peak_multiple_uses_minimum_reference():
    assert peak_multiple(alert(2_000, 40_000), 10_000) == 4.0      # depuis 10 k$, pas 2 k$
    assert peak_multiple(alert(50_000, 100_000), 10_000) == 2.0
    assert peak_multiple(alert(None, None), 10_000) is None


def test_performance_summary():
    p = dev_performance([alert(10_000, 25_000), alert(10_000, 70_000), alert(10_000, 9_000, collapsed=1),
                         alert(10_000, 500_000, muted=1)], 10_000)
    assert (p.alerts, p.measured, p.x2, p.x5, p.collapses) == (3, 3, 2, 1, 1)
    assert p.summary() == "3 alerte(s) : 2 à ×2 ou plus, 1 à ×5+, meilleure ×7,0, 1 effondrement(s)"


def test_score_rewards_history_and_results():
    great_dev = {"stats_updated_at": 1, "tokens_big": 3, "avg_ath_usd": 2e6}
    great = dev_performance([alert(10_000, 50_000), alert(10_000, 30_000)], 10_000)
    s1, why = dev_score(great_dev, great)
    assert s1 == 100 and "3 gros succès passé(s)" in why
    poor = dev_performance([alert(10_000, 11_000, collapsed=1, sold=100)] * 3, 10_000)
    s2, why2 = dev_score({"stats_updated_at": 1, "tokens_big": 0, "avg_ath_usd": 10_000}, poor)
    assert s2 == 0 and "revend souvent tout" in why2
    s3, _ = dev_score(None, dev_performance([], 10_000))
    assert s3 == 40                                       # inconnu : score neutre


def make():
    db = Database(":memory:")
    db.upsert_dev(GOOD, "Bon")
    db.upsert_dev(BAD, "Mauvais")
    app = DevWatch(quick_settings(), db, FakeTelegram(), http=None, adapters=[FakeAdapter()])
    asyncio.run(app.sync_watchers())
    return app


def add_alert(db, token, root, ref, peak, name, days_ago=1):
    db.claim_alert("solana", token, "Createur", root, "rpc")
    db.finish_alert("solana", token, name, name[:3].upper(), "", ref, 7)
    db.update_alert("solana", token, peak_mcap_usd=peak)
    db.conn.execute("UPDATE alerts SET created_at=? WHERE token=?", (time.time() - days_ago * 86400, token))
    db.conn.commit()


def test_weekly_report_ranks_and_suggests():
    app = make()
    add_alert(app.db, "TokFusee", GOOD, 20_000, 160_000, "Fusée")
    add_alert(app.db, "TokLune", GOOD, 20_000, 50_000, "Lune")
    for i in range(3):
        add_alert(app.db, f"TokPlat{i}", BAD, 20_000, 22_000, f"Plat{i}")
    text, buttons = app.weekly_report()
    assert "5 alerte(s)" in text and "2 à ×2+" in text
    assert text.index("Fusée") < text.index("Lune")                 # classées par multiple
    assert "×8,0" in text
    assert text.index("Bon") < text.index("Mauvais (")              # meilleur score en premier
    assert "À ne plus suivre" in text and "Mauvais" in text.split("À ne plus suivre")[1]
    assert buttons == [[("🔕 Ne plus suivre Mauvais", f"askdel|{BAD}")]]
    # le score apparaît dans la fiche et la liste
    assert "Score :" in app.dev_card(GOOD)
    devs = asyncio.run(app.handle_command("/devs", []))
    assert devs.index("Bon") < devs.index("Mauvais")


def test_weekly_report_empty_week():
    text, buttons = make().weekly_report()
    assert "Aucune alerte cette semaine" in text and buttons == []
