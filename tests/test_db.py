import time

from devwatch.db import Database

from .fixtures import DEV, NEW, NEW2


def db():
    return Database(":memory:")


def test_dev_and_links_resolve_to_root():
    d = db()
    assert d.upsert_dev(DEV, "Alice", "dev") is True
    assert d.upsert_dev(DEV, "", "dev") is False          # mise à jour, le nom est gardé
    assert d.get_dev(DEV)["name"] == "Alice"
    assert d.add_link(NEW, DEV, DEV, 1, 2.5, "sig1", 30)
    assert d.add_link(NEW2, DEV, NEW, 2, 1.0, "sig2", 30)
    w = d.watched()
    assert w[DEV].hops == 0
    assert w[NEW].root_dev == DEV and w[NEW].hops == 1
    assert w[NEW2].root_dev == DEV and w[NEW2].parent == NEW and w[NEW2].hops == 2


def test_first_link_wins_and_dev_is_never_a_link():
    d = db()
    d.upsert_dev(DEV, "Alice")
    assert d.add_link(NEW, DEV, DEV, 1, 2.5, "sig1", 30)
    assert not d.add_link(NEW, "autre", "autre", 1, 9, "sig9", 30)
    assert d.watched()[NEW].amount_sol == 2.5
    assert not d.add_link(DEV, "x", "x", 1, 1, "s", 30)


def test_links_expire():
    d = db()
    d.upsert_dev(DEV)
    d.add_link(NEW, DEV, DEV, 1, 1, "s", ttl_days=1)
    assert NEW in d.watched()
    later = time.time() + 2 * 86400
    assert NEW not in d.watched(now=later)
    assert d.purge_expired_links(now=later) == [NEW]


def test_remove_dev_removes_links():
    d = db()
    d.upsert_dev(DEV)
    d.add_link(NEW, DEV, DEV, 1, 1, "s", 30)
    assert set(d.remove_dev(DEV)) == {DEV, NEW}
    assert d.watched() == {}


def test_alert_deduplication():
    d = db()
    assert d.claim_alert("mint1", NEW, DEV, "pumpportal") is True
    assert d.claim_alert("mint1", NEW, DEV, "helius") is False


def test_credits_counter():
    d = db()
    assert d.add_credits(5) == 5
    assert d.add_credits(10) == 15
    assert d.credits_today() == 15
