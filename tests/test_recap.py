"""Year in review: offline scenario test with a fake Telegram API.

Run:  python tests/test_recap.py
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
os.environ.update(MEDIA_DIR=TMP + "/media", ADMIN_IDS="99", OFFER_URL="", RECAP_ALWAYS="1")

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
EVE = {"id": 78, "is_bot": False, "first_name": "Eve"}


def bmsg(mid, frm, chat, text, date):
    return {"business_connection_id": "c1", "message_id": mid, "date": date,
            "chat": {"id": chat["id"], "type": "private", "first_name": chat["first_name"]}, "from": frm, "text": text}


def cbq(data, frm=ME, text="menu"):
    msg = {"message_id": 3, "date": 1, "chat": {"id": frm["id"], "type": "private"}}
    if text is not None:
        msg["text"] = text
    else:
        msg["photo"] = [{"file_id": "P", "file_unique_id": "p", "width": 9, "height": 9}]
    return {"callback_query": {"id": "q", "from": frm, "chat_instance": "x", "data": data, "message": msg}}


async def main():
    import bot.ui as U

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

    await feed(business_connection={"id": "c1", "user": ME, "user_chat_id": 10, "date": 1, "rights": {}, "is_enabled": True})
    now = int(time.time())
    mid = itertools.count(1)
    for i in range(30):
        await feed(business_message=bmsg(next(mid), BOB, BOB, "привет 😂 кино вечером", now - i * 3600))
        await feed(business_message=bmsg(next(mid), ME, BOB, "давай 🔥", now - i * 3600 + 60))
    for i in range(8):
        await feed(business_message=bmsg(next(mid), EVE, EVE, "работа завтра", now - i * 7200))
    await feed(deleted_business_messages={"business_connection_id": "c1",
                                          "chat": {"id": 77, "type": "private", "first_name": "Bob"}, "message_ids": [1, 3, 5]})

    # menu shows the recap button
    c = await feed(message={"message_id": 900, "date": 1, "chat": {"id": 10, "type": "private"}, "from": ME, "text": "/start"})
    assert "yr" in [b["callback_data"] for r in sent(c, "SendRichMessage", 10)[0]["reply_markup"]["inline_keyboard"] for b in r]

    # overall card
    c = await feed(**cbq("yr"))
    ph = sent(c, "SendPhoto", 10)
    assert ph, c
    data = ph[0]["photo"].data
    assert data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) > 20000
    cap = ph[0]["caption"]
    assert "Мои итоги" in cap and "Главный удалятор — <b>Bob</b>, 3 удаления" in cap and "Самый насыщенный день" in cap, cap
    assert "Сообщений:" not in cap and "🏆" not in cap, "no repeats of the card, no decorative emoji"
    assert "yrc" in str(ph[0]["reply_markup"])
    print("recap: overall card (PNG) + caption with totals, deletions and top deleter: ok")

    # cooldown
    c = await feed(**cbq("yr"))
    assert not sent(c, "SendPhoto") and any("готовятся" in str(d) for k, d in c if k == "AnswerCallbackQuery")
    U._recap_last.clear()

    # chats list from the photo message -> a new text message (a photo can't be edited into text)
    c = await feed(**cbq("yrc", text=None))
    lst = sent(c, "SendRichMessage", 10)
    assert lst and "yrh:77" in str(lst[0]["reply_markup"]) and "yrh:78" in str(lst[0]["reply_markup"]), c
    assert not sent(c, "EditMessageText")

    # per-chat card
    c = await feed(**cbq("yrh:77"))
    ph = sent(c, "SendPhoto", 10)
    assert ph and "Итоги" in ph[0]["caption"] and "Bob" in ph[0]["caption"] and "Чаще удаляет <b>собеседник</b>: 3 против 0" in ph[0]["caption"], c
    U._recap_last.clear()
    print("recap: cooldown, chats list from a photo, per-chat card: ok")

    # menu button from the card (photo) sends a new message
    c = await feed(**cbq("m", text=None))
    assert sent(c, "SendRichMessage", 10) and not sent(c, "EditMessageText")

    # a user without data
    NEW = {"id": 555, "is_bot": False, "first_name": "New"}
    c = await feed(**cbq("yr", frm=NEW))
    assert not sent(c, "SendPhoto") and any("мало данных" in str(d) for k, d in c if k == "AnswerCallbackQuery")
    c = await feed(**cbq("yrh:abc"))
    assert not sent(c, "SendPhoto")
    print("recap: menu from a card, no-data alert, bad input ignored: ok")
    await db.close()
    print("ALL OK")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception:
        import traceback

        traceback.print_exc()
        os._exit(1)  # don't hang on the open database thread
