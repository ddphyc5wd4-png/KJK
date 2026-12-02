"""Lecture de config.yaml et de .env."""
from __future__ import annotations

import os
from dataclasses import dataclass, field, fields, is_dataclass
from pathlib import Path

import yaml
from dotenv import load_dotenv


@dataclass
class FundingCfg:
    min_sol: float = 0.3
    fresh_max_signatures: int = 3
    max_hops: int = 2
    link_ttl_days: float = 30
    notify_new_link: bool = True
    ignore_destinations: list[str] = field(default_factory=list)


@dataclass
class HeliusCfg:
    max_credits_per_day: int = 25000
    max_subscriptions_per_connection: int = 200
    max_connections: int = 4
    max_rps: float = 8


@dataclass
class PumpPortalCfg:
    enabled: bool = True


@dataclass
class StatsCfg:
    max_transactions_per_dev: int = 300
    max_tokens_per_dev: int = 40
    big_ath_usd: float = 1_000_000
    refresh_ath_every_hours: float = 24
    refresh_ath_max_age_days: float = 30
    refresh_ath_max_tokens: int = 300


@dataclass
class AlertCfg:
    top_past_tokens: int = 5
    metadata_timeout_s: float = 4


@dataclass
class Settings:
    dry_run: bool = True
    devs_file: str = "devs.yaml"
    data_dir: str = "data"
    funding: FundingCfg = field(default_factory=FundingCfg)
    helius: HeliusCfg = field(default_factory=HeliusCfg)
    pumpportal: PumpPortalCfg = field(default_factory=PumpPortalCfg)
    stats: StatsCfg = field(default_factory=StatsCfg)
    alert: AlertCfg = field(default_factory=AlertCfg)
    # Secrets (.env)
    helius_api_key: str = ""
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    base_dir: Path = Path(".")

    @property
    def db_path(self) -> Path:
        return self.base_dir / self.data_dir / "devwatch.db"

    @property
    def log_path(self) -> Path:
        return self.base_dir / self.data_dir / "devwatch.log"


def _fill(cls, data: dict | None):
    """Construit une dataclass à partir d'un dict, en refusant les clés inconnues."""
    data = data or {}
    obj = cls()
    known = {f.name: f for f in fields(cls)}
    for key, value in data.items():
        if key not in known:
            raise ValueError(f"config.yaml : clé inconnue '{key}' dans {cls.__name__}")
        current = getattr(obj, key)
        if is_dataclass(current):
            value = _fill(type(current), value)
        setattr(obj, key, value)
    return obj


def load_settings(base_dir: str | Path = ".", config_file: str = "config.yaml") -> Settings:
    base = Path(base_dir).resolve()
    load_dotenv(base / ".env")
    raw = {}
    cfg_path = base / config_file
    if cfg_path.exists():
        raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    s = _fill(Settings, raw)
    s.base_dir = base
    s.helius_api_key = os.getenv("HELIUS_API_KEY", "").strip()
    s.telegram_bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    s.telegram_chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    return s
