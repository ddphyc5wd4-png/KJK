"""Bot Telegram minimal (API HTTP officielle). Ne répond qu'au chat ID configuré."""
from __future__ import annotations

import asyncio
import html
import logging
import re
import time
from typing import Awaitable, Callable

import httpx

log = logging.getLogger(__name__)

CommandHandler = Callable[[str, list[str]], Awaitable[str]]


MAX_LEN = 4096
_TAG_RE = re.compile(r"<[^>]+>")


def split_message(text: str, limit: int = MAX_LEN) -> list[str]:
    """Découpe un long message aux retours à la ligne, sans couper une balise HTML.
    (Une ligne seule plus longue que la limite est coupée sans ses balises.)"""
    parts: list[str] = []
    cur = ""
    for line in text.split("\n"):
        if len(line) > limit:
            line = html.unescape(_TAG_RE.sub("", line))
            line = html.escape(line[:limit - 10], quote=False)
        if cur and len(cur) + 1 + len(line) > limit:
            parts.append(cur)
            cur = line
        else:
            cur = f"{cur}\n{line}" if cur else line
    if cur:
        parts.append(cur)
    return parts


def html_to_text(text: str) -> str:
    return html.unescape(_TAG_RE.sub("", text))


class Telegram:
    def __init__(self, token: str, chat_id: str, http: httpx.AsyncClient, dry_run: bool, db=None):
        self.token = token
        self.chat_id = str(chat_id)
        self.http = http
        self.dry_run = dry_run
        self.base = f"https://api.telegram.org/bot{token}"
        self.paused = False
        self.db = db            # pour la file d'attente des messages non envoyés
        self.sent_count = 0

    @property
    def configured(self) -> bool:
        return bool(self.token and self.chat_id)

    async def send(self, text: str, force: bool = False) -> bool:
        """Envoie une alerte. En dry-run (ou en pause), l'alerte est seulement écrite dans le log.
        Si Telegram est injoignable, le message est mis en file d'attente et renvoyé plus tard."""
        if self.dry_run or not self.configured or (self.paused and not force):
            why = "DRY-RUN" if self.dry_run else ("PAUSE" if self.paused else "TELEGRAM NON CONFIGURÉ")
            log.info("[%s] Alerte non envoyée :\n%s", why, text)
            return False
        ok = await self._send_long(text)
        if not ok and self.db is not None:
            self.db.outbox_add(text)
            log.warning("Message mis en file d'attente, il sera renvoyé dès que Telegram répondra")
        return ok

    async def reply(self, text: str) -> bool:
        """Réponse à une commande : envoyée même en dry-run."""
        if not self.configured:
            log.info("Réponse : %s", text)
            return False
        return await self._send_long(text)

    async def _send_long(self, text: str) -> bool:
        ok = True
        for part in split_message(text):
            ok = await self._send_message(part) and ok
        return ok

    async def _send_message(self, text: str, parse_mode: str | None = "HTML") -> bool:
        for attempt in range(5):
            try:
                payload = {"chat_id": self.chat_id, "text": text[:MAX_LEN], "disable_web_page_preview": True}
                if parse_mode:
                    payload["parse_mode"] = parse_mode
                r = await self.http.post(f"{self.base}/sendMessage", json=payload, timeout=15)
                if r.status_code == 429:
                    wait = (r.json().get("parameters") or {}).get("retry_after", 5)
                    await asyncio.sleep(wait)
                    continue
                if r.status_code == 200:
                    self.sent_count += 1
                    return True
                if r.status_code == 400 and parse_mode:
                    # HTML refusé (balise mal formée…) : on renvoie le même texte sans mise en forme
                    log.warning("Telegram refuse le HTML (%s) : envoi en texte brut", r.text[:200])
                    return await self._send_message(html_to_text(text), parse_mode=None)
                log.error("Telegram a refusé le message (%s) : %s", r.status_code, r.text[:300])
                return False
            except httpx.HTTPError as e:
                log.warning("Telegram injoignable : %s", e)
                await asyncio.sleep(2 * (attempt + 1))
        return False

    async def flush_outbox_once(self) -> int:
        """Renvoie les messages en attente (dans l'ordre). S'arrête au premier échec."""
        if self.db is None or not self.configured or self.dry_run:
            return 0
        n = 0
        for msg_id, created_at, text in self.db.outbox_list():
            if time.time() - created_at > 86400:
                log.warning("Message en attente depuis plus de 24 h abandonné")
                self.db.outbox_delete(msg_id)
                continue
            if not await self._send_long(text):
                break
            self.db.outbox_delete(msg_id)
            n += 1
        if n:
            log.info("%d message(s) en attente envoyé(s)", n)
        return n

    async def outbox_loop(self, every_s: float = 60):
        while True:
            await asyncio.sleep(every_s)
            try:
                await self.flush_outbox_once()
            except Exception:  # noqa: BLE001
                log.exception("File d'attente Telegram")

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
