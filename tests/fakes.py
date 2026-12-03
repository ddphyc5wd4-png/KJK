"""Fausses API pour les tests (aucun appel réseau)."""
import asyncio

from devwatch.chains.base import ChainAdapter
from devwatch.chains.solana_tx import CreditBudgetExceeded


class FakeTelegram:
    def __init__(self):
        self.sent: list[str] = []
        self.replies: list[str] = []
        self.buttons: list = []
        self.edits: list = []
        self.paused = False

    async def send(self, text, force=False, buttons=None):
        self.sent.append(text)
        self.buttons.append(buttons)
        return True

    async def reply(self, text, buttons=None):
        self.replies.append(text)
        return True

    async def send_alert(self, text, buttons=None):
        await self.send(text, buttons=buttons)
        return len(self.sent)          # « numéro » du message

    async def edit(self, message_id, text, buttons=None):
        self.edits.append((message_id, text))
        self.sent[message_id - 1] = text    # le message affiché est remplacé
        return True


class FakeRPC:
    """Imite SolanaRPC."""
    def __init__(self, txs=None, sig_counts=None, budget_exceeded=False, balances=None):
        self.txs = txs or {}
        self.sig_counts = sig_counts or {}
        self.budget_exceeded = budget_exceeded
        self.balances = balances or {}
        self.accounts = {}
        self.calls = []
        self.ws_url = "wss://fake"
        self.on_credits = None
        self.max_credits_per_day = None

    async def get_transaction(self, sig, wait_s=6):
        self.calls.append(("tx", sig))
        if self.budget_exceeded:
            raise CreditBudgetExceeded("plafond journalier Helius atteint")
        return self.txs.get(sig)

    async def get_signatures(self, address, limit=1000, before=None):
        self.calls.append(("sigs", address))
        if self.budget_exceeded:
            raise CreditBudgetExceeded("plafond journalier Helius atteint")
        return [{"signature": f"s{i}"} for i in range(self.sig_counts.get(address, 1))][:limit]

    async def get_asset(self, mint):
        return {"content": {"metadata": {"name": "Via RPC", "symbol": "VR"}, "json_uri": ""}}

    async def call(self, method, params):
        self.calls.append((method, len(params[0]) if params and isinstance(params[0], list) else None))
        if method == "getMultipleAccounts":
            return {"value": [self.accounts.get(k) for k in params[0]]}
        raise NotImplementedError(method)

    async def get_token_balance(self, owner, mint):
        v = self.balances.get((owner, mint))
        return v() if callable(v) else (v or 0.0)


class FakeWatcher:
    def __init__(self):
        self.wallets = set()

    async def add(self, w):
        self.wallets.add(w)
        return True

    async def remove(self, w):
        self.wallets.discard(w)

    def start(self):
        pass

    async def stop(self):
        pass


class FakeEvmAdapter(ChainAdapter):
    """Adaptateur minimal, pour vérifier que le cœur ne dépend pas de Solana."""
    name = "ethereum"
    label = "Ethereum"
    family = "evm"
    native = "ETH"
    min_funding = 0.05
    dexscreener_id = "ethereum"

    def __init__(self, fresh=True):
        super().__init__()
        self._watching = set()
        self.fresh = fresh

    async def start(self):
        pass

    async def watch(self, wallet):
        self._watching.add(wallet)
        return True

    async def unwatch(self, wallet):
        self._watching.discard(wallet)

    @property
    def watching(self):
        return self._watching

    async def is_fresh(self, wallet, max_transactions):
        return self.fresh


def drain(app):
    async def _wait():
        while app._tasks:
            await asyncio.gather(*list(app._tasks))
    return _wait()


def quick_settings():
    """Réglages par défaut, mais notifications de financement immédiates (pas d'attente de 45 s)."""
    from devwatch.config import Settings
    s = Settings()
    s.funding.group_window_s = 0
    return s
