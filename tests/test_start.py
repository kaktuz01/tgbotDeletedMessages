"""The main screen (/start): instructions for newcomers, numbers for connected users.

Run:  python tests/test_start.py
"""
import asyncio
import datetime
import itertools
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
TMP = tempfile.mkdtemp()
os.environ.update(MEDIA_DIR=TMP + "/media", ADMIN_IDS="99", OFFER_URL="")

from aiogram import Bot, Dispatcher  # noqa: E402
from aiogram.client.default import DefaultBotProperties  # noqa: E402
from aiogram.client.session.base import BaseSession  # noqa: E402
from aiogram.enums import ParseMode  # noqa: E402
from aiogram.types import Chat, File, FSInputFile, Message, Update, User  # noqa: E402

import bot.main as M  # noqa: E402
from bot.db import DB  # noqa: E402
from bot.ui import register_middlewares  # noqa: E402
from bot.ui import router as ui_router  # noqa: E402

CALLS = []
MID = itertools.count(1000)


class FakeSession(BaseSession):
    async def close(self):
        pass

    async def stream_content(self, *a, **k):
        yield b"jpegdata"

    async def make_request(self, bot, method, timeout=None):
        name = type(method).__name__
        d = method.model_dump(exclude_none=True)
        CALLS.append((name, d))
        if name == "GetFile":
            return File(file_id=d["file_id"], file_unique_id="u", file_size=10, file_path="photos/x.jpg")
        if name == "GetMe":
            return User(id=1, is_bot=True, first_name="Bot", username="TestBot")
        if name.startswith("Send") or name.startswith("Edit"):
            cid = d.get("chat_id") if isinstance(d.get("chat_id"), int) else 1
            return Message(message_id=next(MID), date=datetime.datetime.now(), chat=Chat(id=cid, type="private"))
        return True


ME = {"id": 10, "is_bot": False, "first_name": "Owner"}
BOB = {"id": 77, "is_bot": False, "first_name": "Bob"}
CH = {"id": 77, "type": "private", "first_name": "Bob"}


def bmsg(mid, frm, text=None, **extra):
    m = {"business_connection_id": "c1", "message_id": mid, "date": int(time.time()), "chat": CH, "from": frm}
    if text is not None:
        m["text"] = text
    m.update(extra)
    return m


PHOTO = [{"file_id": "ONCE1", "file_unique_id": "o1", "width": 9, "height": 9, "file_size": 100}]


async def main():
    db = DB(TMP + "/bot.db")
    await db.open()
    bot = Bot("123:ABC", session=FakeSession(), default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher(db=db)
    dp.include_router(M.router)
    dp.include_router(ui_router)
    dp.errors.register(M.on_error)
    register_middlewares(dp)
    n = itertools.count(1)

    async def feed(**kw):
        CALLS.clear()
        await dp.feed_update(bot, Update.model_validate({"update_id": next(n), **kw}))
        return list(CALLS)

    def sent(c, kind, chat=None):
        return [d for k, d in c if k == kind and (chat is None or d.get("chat_id") == chat)]

    from aiogram.exceptions import TelegramBadRequest

    def start():
        return {"message": {"message_id": 1, "date": 1, "chat": {"id": 10, "type": "private"}, "from": ME, "text": "/start"}}

    def press(data):  # on the rich main screen
        return {"callback_query": {"id": "q", "from": ME, "chat_instance": "x", "data": data, "message": {
            "message_id": 3, "date": 1, "chat": {"id": 10, "type": "private"}, "rich_message": {"blocks": []}}}}

    # ---- a newcomer: an ordinary message with the steps ----
    c = await feed(**start())
    m = sent(c, "SendMessage", 10)
    assert len(m) == 1 and not sent(c, "SendRichMessage"), c
    assert "Впишите @" in m[0]["text"] and "Первые 3 дня бесплатно" in m[0]["text"] and "'chk'" in str(m[0]["reply_markup"]), m
    print("start: newcomer gets instructions as an ordinary message: ok")

    await feed(business_connection={"id": "c1", "user": ME, "user_chat_id": 10, "date": 1, "rights": {}, "is_enabled": True})
    c = await feed(**start())
    b = sent(c, "SendRichMessage", 10)[0]["rich_message"]["blocks"]
    assert [x["type"] for x in b] == ["heading", "paragraph", "table", "paragraph"] and "Пока тихо" in str(b[3]), b
    assert b[1]["text"][0].startswith("🎁 Пробный период до") and b[1]["text"][1]["type"] == "bold" and "<b>" not in str(b), b

    # ---- numbers ----
    for i in range(20, 32):
        await feed(business_message=bmsg(i, BOB, f"t{i}"))
    await feed(deleted_business_messages={"business_connection_id": "c1", "chat": CH, "message_ids": list(range(20, 29))})
    await feed(edited_business_message=bmsg(30, BOB, "new"))
    await db.ach_set(10, "detective", 1, 1)
    c = await feed(**start())
    d = sent(c, "SendRichMessage", 10)[0]
    b = d["rich_message"]["blocks"]
    assert [x["text"]["text"] for x in b[2]["cells"][1]] == ["12", "9", "1"], b
    assert "Детектив II" in str(b[3]) and "осталось 1" in str(b[3]) and d["reply_markup"]["inline_keyboard"], b
    c = await feed(**press("m"))
    assert sent(c, "EditMessageText")[0]["rich_message"] and not sent(c, "SendRichMessage"), c
    print("start: a user sees the numbers, access and the nearest achievement; the menu edits in place: ok")

    # ---- an open support ticket: its button closes the ticket and keeps the menu ----
    await db.ticket_open(10, int(time.time()))
    c = await feed(**start())
    assert "spm" in str(sent(c, "SendRichMessage", 10)[0]["rich_message"]["blocks"][-1])
    c = await feed(**press("spm"))
    e = sent(c, "EditMessageText")[0]
    assert not (await db.ticket(10))["is_open"] and e["reply_markup"]["inline_keyboard"] and "spm" not in str(e), c
    print("start: the ticket is closed from the main screen, the menu stays: ok")

    # ---- fallbacks ----
    real = bot.session.make_request

    async def refuse(b, method, timeout=None):
        if getattr(method, "rich_message", None):
            raise TelegramBadRequest(method=method, message="Bad Request")
        return await real(b, method, timeout)

    bot.session.make_request = refuse
    c = await feed(**start())
    t = sent(c, "SendMessage", 10)[0]["text"]
    assert "удалённых: <b>9</b>" in t and "Детектив II" in t, t
    c = await feed(**press("m"))
    assert "удалённых: <b>9</b>" in sent(c, "EditMessageText")[0]["text"]
    bot.session.make_request = real
    await db.conn.execute("UPDATE access SET trial_until=1, paid_until=0 WHERE user_id=10")
    await db.conn.commit()
    c = await feed(**start())
    assert "закрыты до оплаты" in str(c) and "До ачивки" not in str(c)
    await db.toggle_setting(10, "rich_view")
    c = await feed(**start())
    assert sent(c, "SendMessage", 10) and not sent(c, "SendRichMessage")
    print("start: ordinary text when rich is refused or turned off, a note when access has ended: ok")
    await db.close()
    print("ALL OK")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception:
        import traceback

        traceback.print_exc()
        os._exit(1)  # don't hang on the open database thread
