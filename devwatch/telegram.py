"""Bot Telegram minimal (API HTTP officielle). Ne répond qu'au chat ID configuré."""
from __future__ import annotations

import asyncio
import logging
from typing import Awaitable, Callable

import httpx

log = logging.getLogger(__name__)

CommandHandler = Callable[[str, list[str]], Awaitable[str]]


class Telegram:
    def __init__(self, token: str, chat_id: str, http: httpx.AsyncClient, dry_run: bool):
        self.token = token
        self.chat_id = str(chat_id)
        self.http = http
        self.dry_run = dry_run
        self.base = f"https://api.telegram.org/bot{token}"
        self.paused = False

    @property
    def configured(self) -> bool:
        return bool(self.token and self.chat_id)

    async def send(self, text: str, force: bool = False) -> bool:
        """Envoie une alerte. En dry-run (ou en pause), l'alerte est seulement écrite dans le log."""
        if self.dry_run or not self.configured or (self.paused and not force):
            why = "DRY-RUN" if self.dry_run else ("PAUSE" if self.paused else "TELEGRAM NON CONFIGURÉ")
            log.info("[%s] Alerte non envoyée :\n%s", why, text)
            return False
        return await self._send_message(text)

    async def reply(self, text: str) -> bool:
        """Réponse à une commande : envoyée même en dry-run."""
        if not self.configured:
            log.info("Réponse : %s", text)
            return False
        return await self._send_message(text)

    async def _send_message(self, text: str) -> bool:
        for attempt in range(5):
            try:
                r = await self.http.post(f"{self.base}/sendMessage", json={
                    "chat_id": self.chat_id, "text": text[:4096], "parse_mode": "HTML",
                    "disable_web_page_preview": True}, timeout=15)
                if r.status_code == 429:
                    wait = (r.json().get("parameters") or {}).get("retry_after", 5)
                    await asyncio.sleep(wait)
                    continue
                if r.status_code == 200:
                    return True
                log.error("Telegram a refusé le message (%s) : %s", r.status_code, r.text[:300])
                return False
            except httpx.HTTPError as e:
                log.warning("Telegram injoignable : %s", e)
                await asyncio.sleep(2 * (attempt + 1))
        return False

    def is_authorized(self, update: dict) -> bool:
        msg = update.get("message") or {}
        return str((msg.get("chat") or {}).get("id")) == self.chat_id

    async def poll_commands(self, handler: CommandHandler):
        """Lit les commandes en continu (long polling)."""
        if not self.configured:
            log.info("Telegram non configuré : commandes désactivées")
            return
        offset = None
        while True:
            try:
                params = {"timeout": 30, "allowed_updates": '["message"]'}
                if offset is not None:
                    params["offset"] = offset
                r = await self.http.get(f"{self.base}/getUpdates", params=params, timeout=40)
                r.raise_for_status()
                for upd in r.json().get("result", []):
                    offset = upd["update_id"] + 1
                    await self._dispatch(upd, handler)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                log.warning("Lecture des commandes Telegram : %s", e)
                await asyncio.sleep(5)

    async def _dispatch(self, upd: dict, handler: CommandHandler):
        if not self.is_authorized(upd):
            chat = ((upd.get("message") or {}).get("chat") or {}).get("id")
            log.warning("Message ignoré d'un chat non autorisé (%s)", chat)
            return
        text = ((upd.get("message") or {}).get("text") or "").strip()
        if not text.startswith("/"):
            return
        parts = text.split()
        cmd = parts[0].split("@")[0].lower()
        try:
            answer = await handler(cmd, parts[1:])
        except Exception as e:  # noqa: BLE001
            log.exception("Commande %s", cmd)
            answer = f"Erreur : {e}"
        if answer:
            await self.reply(answer)
