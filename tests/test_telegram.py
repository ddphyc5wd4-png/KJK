import asyncio

from devwatch.telegram import Telegram


class RecordingTelegram(Telegram):
    def __init__(self, **kw):
        super().__init__("TOKEN", "12345", http=None, **kw)
        self.replies = []
        self.messages = []

    async def reply(self, text):
        self.replies.append(text)
        return True

    async def _send_message(self, text):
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
