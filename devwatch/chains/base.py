"""Interface commune à toutes les chaînes.

Le cœur du bot (core.py) ne connaît aucune chaîne en particulier : il parle à des
adaptateurs. Pour ajouter une chaîne, on écrit une classe qui hérite de ChainAdapter.

Ce que l'adaptateur doit faire :
  - surveiller en direct les wallets qu'on lui donne (watch / unwatch) ;
  - quand un wallet surveillé envoie de l'argent : appeler core.on_funding(...) ;
  - quand un wallet surveillé crée un token : appeler core.on_creation(...) ;
  - savoir dire si un wallet est neuf, retrouver les tokens créés par un wallet,
    lire le solde d'un token (pour le suivi après alerte).
"""
from __future__ import annotations

import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..core import DevWatch


@dataclass
class StreamHealth:
    """État d'un flux temps réel, pour l'alarme « flux coupé »."""
    name: str
    connected: bool = False
    last_ok: float = field(default_factory=time.time)   # dernier signe de vie

    def ok(self):
        self.connected = True
        self.last_ok = time.time()

    def down(self):
        self.connected = False


class ChainAdapter(ABC):
    name: str = ""               # identifiant interne : "solana", "ethereum", "robinhood"
    label: str = ""              # nom affiché : "Solana", "Ethereum"…
    family: str = ""             # "solana" ou "evm" (format des adresses)
    native: str = ""             # monnaie native : "SOL", "ETH"
    min_funding: float = 0.0     # montant minimum (en monnaie native) pour suivre un wallet financé
    dexscreener_id: str | None = None
    geckoterminal_id: str | None = None

    def __init__(self):
        self.core: DevWatch | None = None

    def bind(self, core: "DevWatch"):
        self.core = core

    # ---- surveillance en direct ----
    @abstractmethod
    async def start(self):
        """Démarre les flux temps réel (tâches de fond)."""

    async def stop(self):
        pass

    @abstractmethod
    async def watch(self, wallet: str) -> bool: ...

    @abstractmethod
    async def unwatch(self, wallet: str): ...

    @property
    @abstractmethod
    def watching(self) -> set[str]: ...

    # ---- requêtes ----
    @abstractmethod
    async def is_fresh(self, wallet: str, max_transactions: int) -> bool | None:
        """True si le wallet a au plus `max_transactions` transactions. None si on ne sait pas."""

    async def find_created_tokens(self, wallet: str, max_tx: int) -> list[tuple[str, float | None]]:
        """Tokens créés par ce wallet : [(adresse, timestamp)]. Vide si non supporté."""
        return []

    async def token_balance(self, owner: str, token: str) -> float | None:
        """Quantité de `token` détenue par `owner`. None si inconnue."""
        return None

    def health(self) -> list[StreamHealth]:
        """Flux temps réel de cette chaîne (pour l'alarme « flux coupé »)."""
        return []

    def status(self) -> str:
        """Une ligne pour la commande /status."""
        return f"{self.label} : {len(self.watching)} wallets surveillés"

    # ---- liens ----
    def token_links(self, token: str) -> list[tuple[str, str]]:
        links = []
        if self.dexscreener_id:
            links.append(("DexScreener", f"https://dexscreener.com/{self.dexscreener_id}/{token}"))
        return links

    def address_url(self, address: str) -> str | None:
        return None

    def tx_url(self, tx_id: str) -> str | None:
        return None
