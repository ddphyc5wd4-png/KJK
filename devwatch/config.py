"""Lecture de config.yaml et de .env."""
from __future__ import annotations

import os
from dataclasses import dataclass, field, fields, is_dataclass
from pathlib import Path

import yaml
from dotenv import load_dotenv


@dataclass
class FundingCfg:
    fresh_max_transactions: int = 3
    max_hops: int = 2
    link_ttl_days: float = 30
    notify_new_link: bool = True
    group_window_s: float = 45
    ignore_destinations: list[str] = field(default_factory=list)


@dataclass
class SolanaCfg:
    enabled: bool = True
    # Montant minimum (en SOL) envoyé par un dev pour suivre le wallet destinataire
    min_funding: float = 0.3
    pumpportal: bool = True
    check_declared_creator_s: float = 30
    max_credits_per_day: int = 25000
    max_subscriptions_per_connection: int = 200
    max_connections: int = 4
    max_rps: float = 8


@dataclass
class EvmChainCfg:
    enabled: bool = True
    # RPC public gratuit (ou celui d'une offre gratuite Alchemy / QuickNode… si tu en as un)
    rpc_url: str = ""
    # Montant minimum (en monnaie native, ETH) pour suivre un wallet financé
    min_funding: float = 0.02
    # Fréquence de vérification des wallets surveillés (secondes)
    poll_s: float = 5
    # Requêtes par seconde maximum vers ce RPC
    max_rps: float = 10
    # Explorateur de blocs (vide = celui par défaut ; "aucun" s'il n'en existe pas)
    explorer_url: str = ""


@dataclass
class ChainsCfg:
    solana: SolanaCfg = field(default_factory=SolanaCfg)
    ethereum: EvmChainCfg = field(default_factory=lambda: EvmChainCfg(
        rpc_url="https://ethereum-rpc.publicnode.com", min_funding=0.02, poll_s=6))
    robinhood: EvmChainCfg = field(default_factory=lambda: EvmChainCfg(
        rpc_url="https://rpc.mainnet.chain.robinhood.com", min_funding=0.02, poll_s=4, max_rps=6))


@dataclass
class StatsCfg:
    max_transactions_per_dev: int = 1000
    max_tokens_per_dev: int = 40
    big_ath_usd: float = 1_000_000
    refresh_ath_every_hours: float = 24
    refresh_ath_max_age_days: float = 30
    refresh_ath_max_tokens: int = 300


@dataclass
class FollowupCfg:
    enabled: bool = True
    track_days: float = 7
    multiples: list[float] = field(default_factory=lambda: [2, 5, 10])
    collapse_from_peak_pct: float = 80
    min_ref_mcap_usd: float = 10_000
    dev_sell_pct: list[float] = field(default_factory=lambda: [50, 95])
    price_poll_s: float = 60
    dev_balance_poll_s: float = 300


@dataclass
class DiscoveryCfg:
    enabled: bool = True
    every_hours: float = 12
    min_mcap_usd: float = 1_000_000
    pages: int = 3
    max_new_creators_per_run: int = 5
    auto_add: bool = True
    min_big_tokens: int = 2
    min_avg_ath_usd: float = 300_000
    max_tokens_created: int = 30
    recheck_after_days: float = 30


@dataclass
class AlertCfg:
    top_past_tokens: int = 5
    metadata_timeout_s: float = 4
    # true = l'alerte part tout de suite, puis est complétée (description, liens) quand ils arrivent
    instant: bool = True
    # Alarme Telegram si un flux temps réel reste coupé plus de N secondes (0 = jamais)
    stream_down_alarm_s: float = 300
    # Heure (de l'ordinateur) du récapitulatif quotidien sur Telegram ; -1 = désactivé
    daily_recap_hour: int = 21
    # Jour du bilan hebdomadaire (0 = lundi … 6 = dimanche), envoyé avec le récap du soir ; -1 = jamais
    weekly_report_day: int = 6
    # Au-delà de N alertes en 1 h pour un même dev, les suivantes sont regroupées (0 = pas de limite)
    max_alerts_per_dev_per_hour: int = 3


@dataclass
class Settings:
    dry_run: bool = True
    devs_file: str = "devs.yaml"
    data_dir: str = "data"
    funding: FundingCfg = field(default_factory=FundingCfg)
    chains: ChainsCfg = field(default_factory=ChainsCfg)
    stats: StatsCfg = field(default_factory=StatsCfg)
    followup: FollowupCfg = field(default_factory=FollowupCfg)
    discovery: DiscoveryCfg = field(default_factory=DiscoveryCfg)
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


def _fill(cls, data: dict | None, where: str = ""):
    """Construit une dataclass à partir d'un dict, en refusant les clés inconnues."""
    return _update(cls(), data, where)


def _update(obj, data: dict | None, where: str = ""):
    """Met à jour une dataclass (déjà remplie de ses valeurs par défaut) avec un dict."""
    data = data or {}
    cls = type(obj)
    known = {f.name for f in fields(cls)}
    for key, value in data.items():
        if key not in known:
            raise ValueError(f"config.yaml : clé inconnue '{where}{key}'")
        current = getattr(obj, key)
        if is_dataclass(current):
            value = _update(current, value, f"{where}{key}.")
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
