import sqlite3
import time

from devwatch.db import Database, address_family, normalize_address

from .fixtures import DEV, NEW, NEW2

CHAINS = {"solana": "solana"}
EVM_DEV = "0xAbCdEf0123456789abcdef0123456789ABCDEF01"


def db():
    return Database(":memory:")


def test_address_families():
    assert address_family("7xKXtg2CW87d97TXJSDpbD5jBkheTqA83TZRuJosgAsU") == "solana"
    assert address_family(EVM_DEV) == "evm"
    assert address_family("pas une adresse") is None
    assert address_family("0OIl" * 10) is None   # caractères interdits en base58
    assert normalize_address(EVM_DEV) == EVM_DEV.lower()


def test_dev_and_links_resolve_to_root():
    d = db()
    assert d.upsert_dev(DEV, "Alice", "dev") is True
    assert d.upsert_dev(DEV, "", "dev") is False          # mise à jour, le nom est gardé
    assert d.get_dev(DEV)["name"] == "Alice"
    assert d.add_link("solana", NEW, DEV, DEV, 1, 2.5, "sig1", 30)
    assert d.add_link("solana", NEW2, DEV, NEW, 2, 1.0, "sig2", 30)
    w = d.watched(CHAINS)
    assert w[("solana", DEV)].hops == 0
    assert w[("solana", NEW)].root_dev == DEV and w[("solana", NEW)].hops == 1
    assert w[("solana", NEW2)].parent == NEW and w[("solana", NEW2)].hops == 2


def test_evm_dev_is_watched_on_every_evm_chain_only():
    d = db()
    d.upsert_dev(EVM_DEV, "Bob")
    d.upsert_dev(DEV, "Alice")
    w = d.watched({"solana": "solana", "ethereum": "evm", "robinhood": "evm"})
    assert ("ethereum", EVM_DEV.lower()) in w and ("robinhood", EVM_DEV.lower()) in w
    assert ("solana", EVM_DEV.lower()) not in w and ("ethereum", DEV) not in w


def test_first_link_wins_and_dev_is_never_a_link():
    d = db()
    d.upsert_dev(DEV, "Alice")
    assert d.add_link("solana", NEW, DEV, DEV, 1, 2.5, "sig1", 30)
    assert not d.add_link("solana", NEW, "autre", "autre", 1, 9, "sig9", 30)
    assert d.watched(CHAINS)[("solana", NEW)].amount == 2.5
    assert not d.add_link("solana", DEV, "x", "x", 1, 1, "s", 30)


def test_links_expire():
    d = db()
    d.upsert_dev(DEV)
    d.add_link("solana", NEW, DEV, DEV, 1, 1, "s", ttl_days=1)
    assert ("solana", NEW) in d.watched(CHAINS)
    later = time.time() + 2 * 86400
    assert ("solana", NEW) not in d.watched(CHAINS, now=later)
    assert d.purge_expired_links(now=later) == [("solana", NEW)]


def test_remove_dev_removes_links():
    d = db()
    d.upsert_dev(DEV)
    d.add_link("solana", NEW, DEV, DEV, 1, 1, "s", 30)
    assert set(d.remove_dev(DEV)) == {(None, DEV), ("solana", NEW)}
    assert d.watched(CHAINS) == {}


def test_alert_deduplication_per_chain():
    d = db()
    assert d.claim_alert("solana", "tok1", NEW, DEV, "pumpportal") is True
    assert d.claim_alert("solana", "tok1", NEW, DEV, "rpc") is False
    assert d.claim_alert("ethereum", "tok1", NEW, DEV, "rpc") is True


def test_credits_counter():
    d = db()
    assert d.add_credits(5) == 5
    assert d.add_credits(10) == 15
    assert d.credits_today() == 15


def test_migration_from_v1(tmp_path):
    """Une base créée par la toute première version (Solana seulement) est convertie sans perte."""
    path = tmp_path / "old.db"
    c = sqlite3.connect(path)
    c.executescript("""
        CREATE TABLE devs(wallet TEXT PRIMARY KEY, name TEXT NOT NULL DEFAULT '', category TEXT NOT NULL
          DEFAULT 'dev', notes TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT 'manuel',
          added_at REAL NOT NULL, tokens_created INTEGER, tokens_big INTEGER, avg_ath_usd REAL,
          max_ath_usd REAL, stats_updated_at REAL);
        CREATE TABLE dev_tokens(dev_wallet TEXT NOT NULL, mint TEXT NOT NULL, name TEXT NOT NULL DEFAULT '',
          symbol TEXT NOT NULL DEFAULT '', created_at REAL, ath_usd REAL, PRIMARY KEY (dev_wallet, mint));
        CREATE TABLE wallet_links(wallet TEXT PRIMARY KEY, root_dev TEXT NOT NULL, parent TEXT NOT NULL,
          hops INTEGER NOT NULL, amount_sol REAL NOT NULL, signature TEXT NOT NULL, linked_at REAL NOT NULL,
          expires_at REAL NOT NULL);
        CREATE TABLE alerts(mint TEXT PRIMARY KEY, creator TEXT NOT NULL, root_dev TEXT NOT NULL,
          source TEXT NOT NULL, created_at REAL NOT NULL, message TEXT NOT NULL DEFAULT '');
        CREATE TABLE kv(key TEXT PRIMARY KEY, value TEXT NOT NULL);
    """)
    now = time.time()
    c.execute("INSERT INTO devs(wallet, name, added_at) VALUES(?, 'Alice', ?)", (DEV, now))
    c.execute("INSERT INTO dev_tokens(dev_wallet, mint, symbol, ath_usd) VALUES(?, 'm1', 'BIG', 4e6)", (DEV,))
    c.execute("INSERT INTO wallet_links VALUES(?,?,?,1,2.5,'sig',?,?)", (NEW, DEV, DEV, now, now + 86400))
    c.execute("INSERT INTO alerts VALUES('m2', ?, ?, 'pumpportal', ?, 'msg')", (NEW, DEV, now))
    c.commit()
    c.close()

    d = Database(path)
    assert d.get_dev(DEV)["family"] == "solana"
    assert d.dev_tokens(DEV)[0]["token"] == "m1"
    assert d.watched(CHAINS)[("solana", NEW)].amount == 2.5
    assert d.claim_alert("solana", "m2", NEW, DEV, "x") is False
    assert d.kv_get("schema_version") == "3"


def test_migration_v2_to_v3(tmp_path):
    """Une base v2 (sans la colonne 'muted') est complétée sans perte."""
    path = tmp_path / "v2.db"
    c = sqlite3.connect(path)
    c.executescript("""
        CREATE TABLE alerts(chain TEXT NOT NULL DEFAULT 'solana', token TEXT NOT NULL, creator TEXT NOT NULL,
          root_dev TEXT NOT NULL, source TEXT NOT NULL, created_at REAL NOT NULL, name TEXT NOT NULL DEFAULT '',
          symbol TEXT NOT NULL DEFAULT '', message TEXT NOT NULL DEFAULT '', track_until REAL, ref_mcap_usd REAL,
          peak_mcap_usd REAL, last_mcap_usd REAL, last_multiple REAL NOT NULL DEFAULT 0,
          collapsed INTEGER NOT NULL DEFAULT 0, dev_initial REAL, dev_last REAL,
          dev_sell_level REAL NOT NULL DEFAULT 0, PRIMARY KEY (chain, token));
        CREATE TABLE kv(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        INSERT INTO kv VALUES('schema_version', '2');
    """)
    c.execute("INSERT INTO alerts(token, creator, root_dev, source, created_at) VALUES('t1','c','d','x',1)")
    c.commit()
    c.close()
    d = Database(path)
    assert d.get_alert("solana", "t1")["muted"] == 0
    assert d.kv_get("schema_version") == "3"
