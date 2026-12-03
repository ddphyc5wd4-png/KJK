"""Base SQLite : devs suivis, wallets reliés, tokens des devs, alertes et leur suivi.

Chaque wallet relié, token et alerte est rattaché à une chaîne (aujourd'hui : solana).
Un dev est rattaché à une *famille* d'adresses (aujourd'hui : solana).
"""
from __future__ import annotations

import re
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_VERSION = 3

SCHEMA = """
CREATE TABLE IF NOT EXISTS devs(
    wallet TEXT PRIMARY KEY,
    family TEXT NOT NULL DEFAULT 'solana',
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
    chain TEXT NOT NULL DEFAULT 'solana',
    dev_wallet TEXT NOT NULL,
    token TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    symbol TEXT NOT NULL DEFAULT '',
    created_at REAL,
    ath_usd REAL,
    PRIMARY KEY (chain, dev_wallet, token)
);
CREATE TABLE IF NOT EXISTS wallet_links(
    chain TEXT NOT NULL DEFAULT 'solana',
    wallet TEXT NOT NULL,
    root_dev TEXT NOT NULL,
    parent TEXT NOT NULL,
    hops INTEGER NOT NULL,
    amount REAL NOT NULL,
    tx_id TEXT NOT NULL,
    linked_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    PRIMARY KEY (chain, wallet)
);
CREATE TABLE IF NOT EXISTS alerts(
    chain TEXT NOT NULL DEFAULT 'solana',
    token TEXT NOT NULL,
    creator TEXT NOT NULL,
    root_dev TEXT NOT NULL,
    source TEXT NOT NULL,
    created_at REAL NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    symbol TEXT NOT NULL DEFAULT '',
    message TEXT NOT NULL DEFAULT '',
    -- suivi après alerte
    track_until REAL,
    ref_mcap_usd REAL,
    peak_mcap_usd REAL,
    last_mcap_usd REAL,
    last_multiple REAL NOT NULL DEFAULT 0,
    collapsed INTEGER NOT NULL DEFAULT 0,
    dev_initial REAL,
    dev_last REAL,
    dev_sell_level REAL NOT NULL DEFAULT 0,
    muted INTEGER NOT NULL DEFAULT 0,      -- alerte regroupée (dev qui lance en série)
    PRIMARY KEY (chain, token)
);
CREATE TABLE IF NOT EXISTS graduations(
    chain TEXT NOT NULL,
    token TEXT NOT NULL,
    creator TEXT NOT NULL,
    at REAL NOT NULL,
    PRIMARY KEY (chain, token, creator)
);
CREATE TABLE IF NOT EXISTS outbox(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at REAL NOT NULL,
    text TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS kv(
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

CATEGORIES = {
    "personnalite": "Personnalité connue",
    "dev": "Dev connu",
    "auto": "Dev découvert automatiquement",
    "autre": "Autre",
}

_SOLANA_RE = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")


def address_family(addr: str) -> str | None:
    """'solana', ou None si l'adresse n'est pas valide."""
    addr = (addr or "").strip()
    if _SOLANA_RE.match(addr):
        return "solana"
    return None


def normalize_address(addr: str) -> str:
    """Adresse nettoyée (espaces retirés). Les adresses Solana dépendent de la casse."""
    addr = (addr or "").strip()
    return addr


@dataclass
class Identity:
    """Qui se cache derrière un wallet surveillé, sur une chaîne donnée."""
    chain: str
    wallet: str
    root_dev: str          # wallet du dev d'origine
    hops: int              # 0 = c'est le wallet du dev lui-même
    parent: str | None = None
    amount: float | None = None
    linked_at: float | None = None


class Database:
    def __init__(self, path: str | Path):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path))
        self.conn.row_factory = sqlite3.Row
        self._migrate()

    def close(self):
        self.conn.close()

    # ---------- migrations ----------
    def _migrate(self):
        tables = {r[0] for r in self.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        version = 0
        if "kv" in tables:
            r = self.conn.execute("SELECT value FROM kv WHERE key='schema_version'").fetchone()
            version = int(r[0]) if r else (1 if "devs" in tables else 0)
        if version == 1:
            self._migrate_v1_to_v2()
            version = 2
        if version == 2:
            # v2 -> v3 : colonne "muted" pour les alertes regroupées (si elle n'existe pas déjà)
            cols = {r[1] for r in self.conn.execute("PRAGMA table_info(alerts)")}
            if cols and "muted" not in cols:
                self.conn.execute("ALTER TABLE alerts ADD COLUMN muted INTEGER NOT NULL DEFAULT 0")
        self.conn.executescript(SCHEMA)
        self.conn.execute("INSERT INTO kv(key, value) VALUES('schema_version', ?) "
                          "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(SCHEMA_VERSION),))
        self.conn.commit()

    def _migrate_v1_to_v2(self):
        """v1 (Solana seulement) -> v2 (multi-chaînes) : on renomme les anciennes tables et on recopie."""
        c = self.conn
        for t in ("devs", "dev_tokens", "wallet_links", "alerts"):
            c.execute(f"ALTER TABLE {t} RENAME TO old_{t}")
        c.executescript(SCHEMA)
        c.execute("""INSERT INTO devs(wallet, family, name, category, notes, source, added_at, tokens_created,
                     tokens_big, avg_ath_usd, max_ath_usd, stats_updated_at)
                     SELECT wallet, 'solana', name, category, notes, source, added_at, tokens_created,
                     tokens_big, avg_ath_usd, max_ath_usd, stats_updated_at FROM old_devs""")
        c.execute("""INSERT INTO dev_tokens(chain, dev_wallet, token, name, symbol, created_at, ath_usd)
                     SELECT 'solana', dev_wallet, mint, name, symbol, created_at, ath_usd FROM old_dev_tokens""")
        c.execute("""INSERT INTO wallet_links(chain, wallet, root_dev, parent, hops, amount, tx_id,
                     linked_at, expires_at)
                     SELECT 'solana', wallet, root_dev, parent, hops, amount_sol, signature, linked_at,
                     expires_at FROM old_wallet_links""")
        c.execute("""INSERT INTO alerts(chain, token, creator, root_dev, source, created_at, message)
                     SELECT 'solana', mint, creator, root_dev, source, created_at, message FROM old_alerts""")
        for t in ("devs", "dev_tokens", "wallet_links", "alerts"):
            c.execute(f"DROP TABLE old_{t}")
        c.commit()

    # ---------- devs ----------
    def upsert_dev(self, wallet: str, name: str = "", category: str = "dev",
                   notes: str = "", source: str = "manuel") -> bool:
        """Ajoute ou met à jour un dev. Retourne True si c'est un nouveau dev."""
        wallet = normalize_address(wallet)
        family = address_family(wallet)
        if family is None:
            raise ValueError(f"adresse invalide : {wallet}")
        if category not in CATEGORIES:
            category = "autre"
        existed = self.get_dev(wallet) is not None
        self.conn.execute(
            """INSERT INTO devs(wallet, family, name, category, notes, source, added_at)
               VALUES(?,?,?,?,?,?,?)
               ON CONFLICT(wallet) DO UPDATE SET
                 name=CASE WHEN excluded.name != '' THEN excluded.name ELSE devs.name END,
                 category=excluded.category,
                 notes=CASE WHEN excluded.notes != '' THEN excluded.notes ELSE devs.notes END""",
            (wallet, family, name, category, notes, source, time.time()),
        )
        # Un wallet promu "dev" n'est plus un simple lien
        self.conn.execute("DELETE FROM wallet_links WHERE wallet=?", (wallet,))
        self.conn.commit()
        return not existed

    def remove_dev(self, wallet: str) -> list[tuple[str | None, str]]:
        """Supprime un dev et ses wallets reliés.
        Retourne les (chaîne, wallet) à ne plus surveiller (chaîne None = toutes)."""
        wallet = normalize_address(wallet)
        linked = [(r["chain"], r["wallet"]) for r in self.conn.execute(
            "SELECT chain, wallet FROM wallet_links WHERE root_dev=?", (wallet,))]
        cur = self.conn.execute("DELETE FROM devs WHERE wallet=?", (wallet,))
        self.conn.execute("DELETE FROM wallet_links WHERE root_dev=?", (wallet,))
        self.conn.commit()
        return ([(None, wallet)] if cur.rowcount else []) + linked

    def get_dev(self, wallet: str) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM devs WHERE wallet=?",
                                 (normalize_address(wallet),)).fetchone()

    def list_devs(self, family: str | None = None) -> list[sqlite3.Row]:
        if family:
            return list(self.conn.execute("SELECT * FROM devs WHERE family=? ORDER BY added_at", (family,)))
        return list(self.conn.execute("SELECT * FROM devs ORDER BY added_at"))

    def update_dev_stats(self, wallet: str, tokens_created: int, tokens_big: int,
                         avg_ath: float | None, max_ath: float | None):
        self.conn.execute(
            """UPDATE devs SET tokens_created=?, tokens_big=?, avg_ath_usd=?, max_ath_usd=?,
               stats_updated_at=? WHERE wallet=?""",
            (tokens_created, tokens_big, avg_ath, max_ath, time.time(), normalize_address(wallet)),
        )
        self.conn.commit()

    # ---------- tokens des devs ----------
    def upsert_dev_token(self, chain: str, dev_wallet: str, token: str, name: str = "",
                         symbol: str = "", created_at: float | None = None, ath_usd: float | None = None):
        self.conn.execute(
            """INSERT INTO dev_tokens(chain, dev_wallet, token, name, symbol, created_at, ath_usd)
               VALUES(?,?,?,?,?,?,?)
               ON CONFLICT(chain, dev_wallet, token) DO UPDATE SET
                 name=CASE WHEN excluded.name != '' THEN excluded.name ELSE dev_tokens.name END,
                 symbol=CASE WHEN excluded.symbol != '' THEN excluded.symbol ELSE dev_tokens.symbol END,
                 created_at=COALESCE(dev_tokens.created_at, excluded.created_at),
                 ath_usd=COALESCE(excluded.ath_usd, dev_tokens.ath_usd)""",
            (chain, normalize_address(dev_wallet), normalize_address(token), name, symbol,
             created_at, ath_usd),
        )
        self.conn.commit()

    def dev_tokens(self, dev_wallet: str) -> list[sqlite3.Row]:
        return list(self.conn.execute(
            "SELECT * FROM dev_tokens WHERE dev_wallet=? ORDER BY ath_usd DESC NULLS LAST",
            (normalize_address(dev_wallet),)))

    def tokens_to_refresh(self, created_after: float) -> list[sqlite3.Row]:
        """Tokens récents (ou sans ATH connu) dont l'ATH peut encore changer."""
        return list(self.conn.execute(
            """SELECT * FROM dev_tokens
               WHERE ath_usd IS NULL OR created_at IS NULL OR created_at >= ?
               ORDER BY created_at DESC NULLS LAST""", (created_after,)))

    # ---------- wallets reliés ----------
    def add_link(self, chain: str, wallet: str, root_dev: str, parent: str, hops: int,
                 amount: float, tx_id: str, ttl_days: float) -> bool:
        """Enregistre un wallet financé par un dev. Le premier lien trouvé est conservé."""
        wallet = normalize_address(wallet)
        if self.get_dev(wallet) is not None:
            return False
        now = time.time()
        cur = self.conn.execute(
            """INSERT OR IGNORE INTO wallet_links
               (chain, wallet, root_dev, parent, hops, amount, tx_id, linked_at, expires_at)
               VALUES(?,?,?,?,?,?,?,?,?)""",
            (chain, wallet, normalize_address(root_dev), normalize_address(parent), hops, amount,
             tx_id, now, now + ttl_days * 86400),
        )
        self.conn.commit()
        return cur.rowcount == 1

    def purge_expired_links(self, now: float | None = None) -> list[tuple[str, str]]:
        now = now or time.time()
        rows = [(r["chain"], r["wallet"]) for r in self.conn.execute(
            "SELECT chain, wallet FROM wallet_links WHERE expires_at < ?", (now,))]
        self.conn.execute("DELETE FROM wallet_links WHERE expires_at < ?", (now,))
        self.conn.commit()
        return rows

    def recent_links(self, limit: int = 15) -> list[sqlite3.Row]:
        return list(self.conn.execute(
            "SELECT * FROM wallet_links ORDER BY linked_at DESC LIMIT ?", (limit,)))

    def watched(self, chains: dict[str, str], now: float | None = None) -> dict[tuple[str, str], Identity]:
        """Tous les wallets à surveiller, par (chaîne, wallet).
        `chains` = {nom de chaîne: famille}, par ex. {"solana": "solana"}."""
        now = now or time.time()
        out: dict[tuple[str, str], Identity] = {}
        for r in self.conn.execute("SELECT wallet, family FROM devs"):
            for chain, family in chains.items():
                if family == r["family"]:
                    out[(chain, r["wallet"])] = Identity(chain, r["wallet"], r["wallet"], 0)
        for r in self.conn.execute("SELECT * FROM wallet_links WHERE expires_at >= ?", (now,)):
            if r["chain"] in chains:
                out.setdefault((r["chain"], r["wallet"]), Identity(
                    r["chain"], r["wallet"], r["root_dev"], r["hops"], r["parent"], r["amount"],
                    r["linked_at"]))
        return out

    # ---------- alertes ----------
    def claim_alert(self, chain: str, token: str, creator: str, root_dev: str, source: str) -> bool:
        """Réserve le droit d'alerter sur ce token. False s'il a déjà été alerté (déduplication)."""
        cur = self.conn.execute(
            """INSERT OR IGNORE INTO alerts(chain, token, creator, root_dev, source, created_at)
               VALUES(?,?,?,?,?,?)""",
            (chain, normalize_address(token), normalize_address(creator), root_dev, source, time.time()),
        )
        self.conn.commit()
        return cur.rowcount == 1

    def finish_alert(self, chain: str, token: str, name: str, symbol: str, message: str,
                     ref_mcap_usd: float | None, track_days: float):
        self.conn.execute(
            """UPDATE alerts SET name=?, symbol=?, message=?, ref_mcap_usd=?, peak_mcap_usd=?,
               track_until=? WHERE chain=? AND token=?""",
            (name, symbol, message, ref_mcap_usd, ref_mcap_usd, time.time() + track_days * 86400,
             chain, normalize_address(token)))
        self.conn.commit()

    def get_alert(self, chain: str, token: str) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM alerts WHERE chain=? AND token=?",
                                 (chain, normalize_address(token))).fetchone()

    def tracked_alerts(self, now: float | None = None) -> list[sqlite3.Row]:
        return list(self.conn.execute(
            "SELECT * FROM alerts WHERE track_until IS NOT NULL AND track_until >= ? ORDER BY created_at",
            (now or time.time(),)))

    def update_alert(self, chain: str, token: str, **fields):
        allowed = {"ref_mcap_usd", "peak_mcap_usd", "last_mcap_usd", "last_multiple", "collapsed",
                   "dev_initial", "dev_last", "dev_sell_level", "track_until"}
        assert set(fields) <= allowed, fields
        sets = ", ".join(f"{k}=?" for k in fields)
        self.conn.execute(f"UPDATE alerts SET {sets} WHERE chain=? AND token=?",
                          (*fields.values(), chain, normalize_address(token)))
        self.conn.commit()

    def alerts_since(self, ts: float) -> list[sqlite3.Row]:
        return list(self.conn.execute("SELECT * FROM alerts WHERE created_at >= ? ORDER BY created_at", (ts,)))

    def count_dev_alerts_since(self, root_dev: str, ts: float) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM alerts WHERE root_dev=? AND created_at >= ?",
                                 (normalize_address(root_dev), ts)).fetchone()[0]

    def mute_alert(self, chain: str, token: str):
        self.conn.execute("UPDATE alerts SET muted=1, track_until=NULL WHERE chain=? AND token=?",
                          (chain, normalize_address(token)))
        self.conn.commit()

    def alerts_of_dev(self, root_dev: str, limit: int = 10) -> list[sqlite3.Row]:
        return list(self.conn.execute(
            "SELECT * FROM alerts WHERE root_dev=? ORDER BY created_at DESC LIMIT ?",
            (normalize_address(root_dev), limit)))

    def links_since(self, ts: float) -> list[sqlite3.Row]:
        return list(self.conn.execute("SELECT * FROM wallet_links WHERE linked_at >= ? ORDER BY linked_at", (ts,)))

    def links_of_dev(self, root_dev: str) -> list[sqlite3.Row]:
        return list(self.conn.execute(
            "SELECT * FROM wallet_links WHERE root_dev=? AND expires_at >= ? ORDER BY linked_at DESC",
            (normalize_address(root_dev), time.time())))

    def discoveries_since(self, ts: float) -> list[tuple[str, dict]]:
        import json
        out = []
        for r in self.conn.execute("SELECT key, value FROM kv WHERE key LIKE 'discovery:%'"):
            v = json.loads(r["value"])
            if v.get("ok") and v.get("at", 0) >= ts:
                out.append((r["key"].split(":", 1)[1], v))
        return out

    def count(self, table: str) -> int:
        assert table in {"devs", "wallet_links", "alerts", "dev_tokens"}
        return self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    # ---------- migrations (bonding curve terminée) ----------
    def add_graduation(self, chain: str, token: str, creator: str, at: float | None = None) -> bool:
        cur = self.conn.execute("INSERT OR IGNORE INTO graduations(chain, token, creator, at) VALUES(?,?,?,?)",
                                (chain, token, creator, at or time.time()))
        self.conn.commit()
        return cur.rowcount == 1

    def count_graduations(self, creator: str, since: float) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM graduations WHERE creator=? AND at >= ?",
                                 (creator, since)).fetchone()[0]

    def graduations_since(self, since: float) -> list[sqlite3.Row]:
        return list(self.conn.execute("SELECT * FROM graduations WHERE at >= ? ORDER BY at", (since,)))

    def top_graduates(self, since: float, limit: int = 10) -> list[tuple[str, int]]:
        """Créateurs ayant eu le plus de tokens migrés depuis `since` : [(wallet, nombre)]."""
        return [(r[0], r[1]) for r in self.conn.execute(
            "SELECT creator, COUNT(*) AS n FROM graduations WHERE at >= ? GROUP BY creator "
            "ORDER BY n DESC, MAX(at) DESC LIMIT ?", (since, limit))]

    def purge_graduations(self, before: float):
        self.conn.execute("DELETE FROM graduations WHERE at < ?", (before,))
        self.conn.commit()

    # ---------- messages Telegram en attente ----------
    def outbox_add(self, text: str):
        self.conn.execute("INSERT INTO outbox(created_at, text) VALUES(?,?)", (time.time(), text))
        # garde-fou : on ne garde que les 200 derniers
        self.conn.execute("DELETE FROM outbox WHERE id NOT IN (SELECT id FROM outbox ORDER BY id DESC LIMIT 200)")
        self.conn.commit()

    def outbox_list(self) -> list[tuple[int, float, str]]:
        return [(r["id"], r["created_at"], r["text"])
                for r in self.conn.execute("SELECT id, created_at, text FROM outbox ORDER BY id")]

    def outbox_delete(self, msg_id: int):
        self.conn.execute("DELETE FROM outbox WHERE id=?", (msg_id,))
        self.conn.commit()

    # ---------- divers ----------
    def kv_get(self, key: str, default: str | None = None) -> str | None:
        r = self.conn.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return r["value"] if r else default

    def kv_set(self, key: str, value: str):
        self.conn.execute(
            "INSERT INTO kv(key, value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value))
        self.conn.commit()

    def add_credits(self, n: int, provider: str = "helius") -> int:
        key = f"credits:{provider}:" + datetime.now(timezone.utc).strftime("%Y-%m-%d")
        total = int(self.kv_get(key, "0")) + n
        self.kv_set(key, str(total))
        return total

    def credits_daily_average(self, days: int = 7, provider: str = "helius") -> float:
        """Moyenne des crédits par jour sur les `days` derniers jours où des crédits ont été comptés."""
        rows = [int(r["value"]) for r in self.conn.execute(
            "SELECT value FROM kv WHERE key LIKE ? ORDER BY key DESC LIMIT ?", (f"credits:{provider}:%", days))]
        return sum(rows) / len(rows) if rows else 0.0

    def backup_to(self, folder: str | Path, keep: int = 7) -> Path:
        """Copie de sécurité de la base (une par jour), on garde les `keep` plus récentes."""
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        dest = folder / f"devwatch-{datetime.now().strftime('%Y-%m-%d')}.db"
        out = sqlite3.connect(str(dest))
        with out:
            self.conn.backup(out)
        out.close()
        for old in sorted(folder.glob("devwatch-*.db"))[:-keep]:
            old.unlink()
        return dest

    def credits_today(self, provider: str = "helius") -> int:
        key = f"credits:{provider}:" + datetime.now(timezone.utc).strftime("%Y-%m-%d")
        return int(self.kv_get(key, "0"))
