import asyncio

from devwatch.telegram import Telegram


class RecordingTelegram(Telegram):
    def __init__(self, **kw):
        super().__init__("TOKEN", "12345", http=None, **kw)
        self.replies = []
        self.messages = []

    async def reply(self, text, buttons=None):
        self.replies.append(text)
        return True

    async def _send_message(self, text, parse_mode="HTML", buttons=None):
        self.messages.append(text)
        return True


def upd(chat_id, text):
    return {"update_id": 1, "message": {"chat": {"id": chat_id}, "text": text}}


def test_other_chats_are_ignored():
    tg = RecordingTelegram(dry_run=False)
    calls = []

    async def handler(cmd, args):
        calls.append(cmd)
        return "ok"

    asyncio.run(tg._dispatch(upd(99999, "/adddev X"), handler))
    assert calls == [] and tg.replies == []
    asyncio.run(tg._dispatch(upd(12345, "/status@monbot"), handler))
    assert calls == ["/status"] and tg.replies == ["ok"]


def test_dry_run_and_pause_do_not_send():
    tg = RecordingTelegram(dry_run=True)
    assert asyncio.run(tg.send("alerte")) is False and tg.messages == []
    tg = RecordingTelegram(dry_run=False)
    tg.paused = True
    assert asyncio.run(tg.send("alerte")) is False
    assert asyncio.run(tg.send("important", force=True)) is True
    assert tg.messages == ["important"]


def test_buttons_are_sent_and_presses_are_dispatched():
    tg = RecordingTelegram(dry_run=False)
    calls = []

    async def handler(cmd, args):
        calls.append((cmd, args))
        return ("Sûr ?", [[("Oui", "deldev|W1")]])

    press = {"update_id": 2, "callback_query": {"id": "cb1", "data": "askdel|W1",
                                                "message": {"chat": {"id": 12345}}}}

    async def no_answer(_):
        return None
    tg._answer_callback = no_answer
    asyncio.run(tg._dispatch(press, handler))
    assert calls == [("/askdel", ["W1"])] and tg.replies == ["Sûr ?"]
    # appui venant d'un autre chat : ignoré
    press["callback_query"]["message"]["chat"]["id"] = 999
    asyncio.run(tg._dispatch(press, handler))
    assert len(calls) == 1


def test_inline_keyboard_payload():
    class H:
        def __init__(self):
            self.payloads = []

        async def post(self, url, json=None, timeout=None):
            self.payloads.append(json)

            class R:
                status_code = 200
            return R()
    from devwatch.telegram import Telegram
    h = H()
    tg = Telegram("T", "1", h, dry_run=False)
    asyncio.run(tg.send("alerte", buttons=[[("📋 Fiche", "dev|W1")]]))
    kb = h.payloads[0]["reply_markup"]["inline_keyboard"]
    assert kb == [[{"text": "📋 Fiche", "callback_data": "dev|W1"}]]
