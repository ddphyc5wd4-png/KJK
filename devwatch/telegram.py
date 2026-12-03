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

# Une réponse de commande : un texte, ou (texte, boutons). Boutons = lignes de (libellé, action),
# où action = "commande|argument" (ex. "dev|7xKX…"), renvoyée au bot quand on appuie.
Buttons = list[list[tuple[str, str]]]
CommandHandler = Callable[[str, list[str]], Awaitable["str | tuple[str, Buttons] | None"]]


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

    async def send(self, text: str, force: bool = False, buttons: Buttons | None = None) -> bool:
        """Envoie une alerte. En dry-run (ou en pause), l'alerte est seulement écrite dans le log.
        Si Telegram est injoignable, le message est mis en file d'attente et renvoyé plus tard."""
        if self.dry_run or not self.configured or (self.paused and not force):
            why = "DRY-RUN" if self.dry_run else ("PAUSE" if self.paused else "TELEGRAM NON CONFIGURÉ")
            log.info("[%s] Alerte non envoyée :\n%s", why, text)
            return False
        ok = bool(await self._send_long(text, buttons))
        if not ok and self.db is not None:
            self.db.outbox_add(text)
            log.warning("Message mis en file d'attente, il sera renvoyé dès que Telegram répondra")
        return ok

    async def reply(self, text: str, buttons: Buttons | None = None) -> bool:
        """Réponse à une commande : envoyée même en dry-run."""
        if not self.configured:
            log.info("Réponse : %s", text)
            return False
        return bool(await self._send_long(text, buttons))

    async def _send_long(self, text: str, buttons: Buttons | None = None):
        """Envoie (en plusieurs morceaux si besoin). Retourne le numéro du dernier message, ou False."""
        result = True
        parts = split_message(text)
        for i, part in enumerate(parts):
            last = i == len(parts) - 1
            r = await self._send_message(part, buttons=buttons if last else None)
            result = r if (r and result) else False
        return result

    async def send_alert(self, text: str, buttons: Buttons | None = None) -> int | None:
        """Comme send(), mais retourne le numéro du message envoyé (pour le compléter ensuite)."""
        if self.dry_run or not self.configured or self.paused:
            await self.send(text, buttons=buttons)
            return None
        r = await self._send_long(text, buttons)
        if not r:
            if self.db is not None:
                self.db.outbox_add(text)
            return None
        return r if isinstance(r, int) and r is not True else None

    async def edit(self, message_id: int | None, text: str, buttons: Buttons | None = None) -> bool:
        """Remplace le texte d'un message déjà envoyé (alerte complétée avec la description, les liens…)."""
        if message_id is None or self.dry_run or not self.configured:
            log.info("[%s] Alerte complétée :\n%s", "DRY-RUN" if self.dry_run else "NON ENVOYÉE", text)
            return False
        payload = {"chat_id": self.chat_id, "message_id": message_id, "text": split_message(text)[0],
                   "parse_mode": "HTML", "disable_web_page_preview": True}
        if buttons:
            payload["reply_markup"] = {"inline_keyboard": [
                [{"text": label, "callback_data": data[:64]} for label, data in row] for row in buttons]}
        try:
            r = await self.http.post(f"{self.base}/editMessageText", json=payload, timeout=15)
            return r.status_code == 200
        except httpx.HTTPError as e:
            log.info("Impossible de compléter le message : %s", e)
            return False

    async def _send_message(self, text: str, parse_mode: str | None = "HTML",
                            buttons: Buttons | None = None) -> bool:
        for attempt in range(5):
            try:
                payload = {"chat_id": self.chat_id, "text": text[:MAX_LEN], "disable_web_page_preview": True}
                if parse_mode:
                    payload["parse_mode"] = parse_mode
                if buttons:
                    payload["reply_markup"] = {"inline_keyboard": [
                        [{"text": label, "callback_data": data[:64]} for label, data in row] for row in buttons]}
                r = await self.http.post(f"{self.base}/sendMessage", json=payload, timeout=15)
                if r.status_code == 429:
                    wait = (r.json().get("parameters") or {}).get("retry_after", 5)
                    await asyncio.sleep(wait)
                    continue
                if r.status_code == 200:
                    self.sent_count += 1
                    try:   # numéro du message (pour pouvoir le compléter ensuite)
                        return int(r.json()["result"]["message_id"]) or True
                    except Exception:
                        return True
                if r.status_code == 400 and parse_mode:
                    # HTML refusé (balise mal formée…) : on renvoie le même texte sans mise en forme
                    log.warning("Telegram refuse le HTML (%s) : envoi en texte brut", r.text[:200])
                    return await self._send_message(html_to_text(text), parse_mode=None, buttons=buttons)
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
            except Exception:
                log.exception("File d'attente Telegram")

    async def set_commands(self, commands: list[tuple[str, str]]) -> bool:
        """Déclare le menu des commandes (visible en tapant « / » dans Telegram)."""
        if not self.configured:
            return False
        try:
            r = await self.http.post(f"{self.base}/setMyCommands", json={"commands": [
                {"command": c, "description": d[:256]} for c, d in commands]}, timeout=15)
            return r.status_code == 200
        except httpx.HTTPError as e:
            log.info("Menu des commandes non enregistré : %s", e)
            return False

    def is_authorized(self, update: dict) -> bool:
        msg = update.get("message") or (update.get("callback_query") or {}).get("message") or {}
        return str((msg.get("chat") or {}).get("id")) == self.chat_id

    async def poll_commands(self, handler: CommandHandler):
        """Lit les commandes en continu (long polling)."""
        if not self.configured:
            log.info("Telegram non configuré : commandes désactivées")
            return
        offset = None
        while True:
            try:
                params = {"timeout": 30, "allowed_updates": '["message","callback_query"]'}
                if offset is not None:
                    params["offset"] = offset
                r = await self.http.get(f"{self.base}/getUpdates", params=params, timeout=40)
                r.raise_for_status()
                for upd in r.json().get("result", []):
                    offset = upd["update_id"] + 1
                    await self._dispatch(upd, handler)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("Lecture des commandes Telegram : %s", e)
                await asyncio.sleep(5)

    async def _dispatch(self, upd: dict, handler: CommandHandler):
        if not self.is_authorized(upd):
            src = upd.get("message") or (upd.get("callback_query") or {}).get("message") or {}
            log.warning("Message ignoré d'un chat non autorisé (%s)", (src.get("chat") or {}).get("id"))
            return
        cb = upd.get("callback_query")
        if cb:
            # Appui sur un bouton : "commande|argument"
            await self._answer_callback(cb.get("id"))
            cmd, _, arg = (cb.get("data") or "").partition("|")
            cmd, args = "/" + cmd, ([arg] if arg else [])
        else:
            text = ((upd.get("message") or {}).get("text") or "").strip()
            if not text.startswith("/"):
                return
            parts = text.split()
            cmd, args = parts[0].split("@")[0].lower(), parts[1:]
        try:
            answer = await handler(cmd, args)
        except Exception as e:
            log.exception("Commande %s", cmd)
            answer = f"Erreur : {e}"
        if isinstance(answer, tuple):
            await self.reply(answer[0], answer[1])
        elif answer:
            await self.reply(answer)

    async def _answer_callback(self, callback_id: str | None):
        if not callback_id:
            return
        try:
            await self.http.post(f"{self.base}/answerCallbackQuery", json={"callback_query_id": callback_id},
                                 timeout=10)
        except httpx.HTTPError:
            pass
