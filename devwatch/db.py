"""Base SQLite : devs suivis, wallets reliés, tokens des devs, alertes envoyées."""
from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS devs(
    wallet TEXT PRIMARY KEY,
    name TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT 'dev',
    notes TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'manuel',
    added_at REAL NOT NULL,
    tokens_created INTEGER,
    tokens_big INTEGER,
    avg_ath_usd REAL,
    max_ath_usd REAL,
    stats_updated_at REAL
);
CREATE TABLE IF NOT EXISTS dev_tokens(
    dev_wallet TEXT NOT NULL,
    mint TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    symbol TEXT NOT NULL DEFAULT '',
    created_at REAL,
    ath_usd REAL,
    PRIMARY KEY (dev_wallet, mint)
);
CREATE TABLE IF NOT EXISTS wallet_links(
    wallet TEXT PRIMARY KEY,
    root_dev TEXT NOT NULL,
    parent TEXT NOT NULL,
    hops INTEGER NOT NULL,
    amount_sol REAL NOT NULL,
    signature TEXT NOT NULL,
    linked_at REAL NOT NULL,
    expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS alerts(
    mint TEXT PRIMARY KEY,
    creator TEXT NOT NULL,
    root_dev TEXT NOT NULL,
    source TEXT NOT NULL,
    created_at REAL NOT NULL,
    message TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS kv(
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

CATEGORIES = {
    "personnalite": "Personnalité connue",
    "dev": "Dev connu",
    "autre": "Autre",
}


@dataclass
class Identity:
    """Qui se cache derrière un wallet surveillé."""
    wallet: str
    root_dev: str          # wallet du dev d'origine
    hops: int              # 0 = c'est le wallet du dev lui-même
    parent: str | None = None
    amount_sol: float | None = None
    linked_at: float | None = None


class Database:
    def __init__(self, path: str | Path):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path))
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def close(self):
        self.conn.close()

    # ---------- devs ----------
    def upsert_dev(self, wallet: str, name: str = "", category: str = "dev",
                   notes: str = "", source: str = "manuel") -> bool:
        """Ajoute ou met à jour un dev. Retourne True si c'est un nouveau dev."""
        if category not in CATEGORIES:
            category = "autre"
        existed = self.get_dev(wallet) is not None
        self.conn.execute(
            """INSERT INTO devs(wallet, name, category, notes, source, added_at)
               VALUES(?,?,?,?,?,?)
               ON CONFLICT(wallet) DO UPDATE SET
                 name=CASE WHEN excluded.name != '' THEN excluded.name ELSE devs.name END,
                 category=excluded.category,
                 notes=CASE WHEN excluded.notes != '' THEN excluded.notes ELSE devs.notes END""",
            (wallet, name, category, notes, source, time.time()),
        )
        # Un wallet promu "dev" n'est plus un simple lien
        self.conn.execute("DELETE FROM wallet_links WHERE wallet=?", (wallet,))
        self.conn.commit()
        return not existed

    def remove_dev(self, wallet: str) -> list[str]:
        """Supprime un dev et ses wallets reliés. Retourne tous les wallets à ne plus surveiller."""
        linked = [r["wallet"] for r in self.conn.execute(
            "SELECT wallet FROM wallet_links WHERE root_dev=?", (wallet,))]
        cur = self.conn.execute("DELETE FROM devs WHERE wallet=?", (wallet,))
        self.conn.execute("DELETE FROM wallet_links WHERE root_dev=?", (wallet,))
        self.conn.commit()
        return ([wallet] if cur.rowcount else []) + linked

    def get_dev(self, wallet: str) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM devs WHERE wallet=?", (wallet,)).fetchone()

    def list_devs(self) -> list[sqlite3.Row]:
        return list(self.conn.execute("SELECT * FROM devs ORDER BY added_at"))

    def update_dev_stats(self, wallet: str, tokens_created: int, tokens_big: int,
                         avg_ath: float | None, max_ath: float | None):
        self.conn.execute(
            """UPDATE devs SET tokens_created=?, tokens_big=?, avg_ath_usd=?, max_ath_usd=?,
               stats_updated_at=? WHERE wallet=?""",
            (tokens_created, tokens_big, avg_ath, max_ath, time.time(), wallet),
        )
        self.conn.commit()

    # ---------- tokens des devs ----------
    def upsert_dev_token(self, dev_wallet: str, mint: str, name: str = "", symbol: str = "",
                         created_at: float | None = None, ath_usd: float | None = None):
        self.conn.execute(
            """INSERT INTO dev_tokens(dev_wallet, mint, name, symbol, created_at, ath_usd)
               VALUES(?,?,?,?,?,?)
               ON CONFLICT(dev_wallet, mint) DO UPDATE SET
                 name=CASE WHEN excluded.name != '' THEN excluded.name ELSE dev_tokens.name END,
                 symbol=CASE WHEN excluded.symbol != '' THEN excluded.symbol ELSE dev_tokens.symbol END,
                 created_at=COALESCE(dev_tokens.created_at, excluded.created_at),
                 ath_usd=COALESCE(excluded.ath_usd, dev_tokens.ath_usd)""",
            (dev_wallet, mint, name, symbol, created_at, ath_usd),
        )
        self.conn.commit()

    def dev_tokens(self, dev_wallet: str) -> list[sqlite3.Row]:
        return list(self.conn.execute(
            "SELECT * FROM dev_tokens WHERE dev_wallet=? ORDER BY ath_usd DESC NULLS LAST",
            (dev_wallet,)))

    def tokens_to_refresh(self, created_after: float) -> list[sqlite3.Row]:
        """Tokens récents (ou sans ATH connu) dont l'ATH peut encore changer."""
        return list(self.conn.execute(
            """SELECT * FROM dev_tokens
               WHERE ath_usd IS NULL OR created_at IS NULL OR created_at >= ?
               ORDER BY created_at DESC NULLS LAST""", (created_after,)))

    # ---------- wallets reliés ----------
    def add_link(self, wallet: str, root_dev: str, parent: str, hops: int,
                 amount_sol: float, signature: str, ttl_days: float) -> bool:
        """Enregistre un wallet financé par un dev. Le premier lien trouvé est conservé."""
        if self.get_dev(wallet) is not None:
            return False
        now = time.time()
        cur = self.conn.execute(
            """INSERT OR IGNORE INTO wallet_links
               (wallet, root_dev, parent, hops, amount_sol, signature, linked_at, expires_at)
               VALUES(?,?,?,?,?,?,?,?)""",
            (wallet, root_dev, parent, hops, amount_sol, signature, now, now + ttl_days * 86400),
        )
        self.conn.commit()
        return cur.rowcount == 1

    def purge_expired_links(self, now: float | None = None) -> list[str]:
        now = now or time.time()
        rows = [r["wallet"] for r in self.conn.execute(
            "SELECT wallet FROM wallet_links WHERE expires_at < ?", (now,))]
        self.conn.execute("DELETE FROM wallet_links WHERE expires_at < ?", (now,))
        self.conn.commit()
        return rows

    def recent_links(self, limit: int = 15) -> list[sqlite3.Row]:
        return list(self.conn.execute(
            "SELECT * FROM wallet_links ORDER BY linked_at DESC LIMIT ?", (limit,)))

    def watched(self, now: float | None = None) -> dict[str, Identity]:
        """Tous les wallets à surveiller : devs + wallets reliés non expirés."""
        now = now or time.time()
        out: dict[str, Identity] = {}
        for r in self.conn.execute("SELECT wallet FROM devs"):
            out[r["wallet"]] = Identity(r["wallet"], r["wallet"], 0)
        for r in self.conn.execute("SELECT * FROM wallet_links WHERE expires_at >= ?", (now,)):
            out.setdefault(r["wallet"], Identity(
                r["wallet"], r["root_dev"], r["hops"], r["parent"], r["amount_sol"], r["linked_at"]))
        return out

    # ---------- alertes ----------
    def claim_alert(self, mint: str, creator: str, root_dev: str, source: str) -> bool:
        """Réserve le droit d'alerter sur ce token. False s'il a déjà été alerté (déduplication)."""
        cur = self.conn.execute(
            "INSERT OR IGNORE INTO alerts(mint, creator, root_dev, source, created_at) VALUES(?,?,?,?,?)",
            (mint, creator, root_dev, source, time.time()),
        )
        self.conn.commit()
        return cur.rowcount == 1

    def set_alert_message(self, mint: str, message: str):
        self.conn.execute("UPDATE alerts SET message=? WHERE mint=?", (message, mint))
        self.conn.commit()

    def count(self, table: str) -> int:
        assert table in {"devs", "wallet_links", "alerts", "dev_tokens"}
        return self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    # ---------- divers ----------
    def kv_get(self, key: str, default: str | None = None) -> str | None:
        r = self.conn.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return r["value"] if r else default

    def kv_set(self, key: str, value: str):
        self.conn.execute(
            "INSERT INTO kv(key, value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value))
        self.conn.commit()

    def add_credits(self, n: int) -> int:
        key = "credits:" + datetime.now(timezone.utc).strftime("%Y-%m-%d")
        total = int(self.kv_get(key, "0")) + n
        self.kv_set(key, str(total))
        return total

    def credits_today(self) -> int:
        key = "credits:" + datetime.now(timezone.utc).strftime("%Y-%m-%d")
        return int(self.kv_get(key, "0"))
