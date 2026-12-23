"""Offline scenario test with a fake Telegram API.

Run:  python tests/test_view_once.py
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

    await feed(business_connection={"id": "c1", "user": ME, "user_chat_id": 10, "date": 1, "rights": {}, "is_enabled": True})

    # 1) a view-once photo arrives without media (Telegram does not give it to the bot)
    await feed(business_message=bmsg(500, BOB))
    row = await db.get_message("c1", 77, 500)
    assert row is not None and row["media_file_id"] is None

    # 2) the owner replies to it: the reply carries the photo -> saved and sent to the owner
    reply_to = {"message_id": 500, "date": int(time.time()) - 60, "chat": CH, "from": BOB, "photo": PHOTO}
    c = await feed(business_message=bmsg(501, ME, ".", reply_to_message=reply_to))
    ph = sent(c, "SendPhoto", 10)
    assert ph and isinstance(ph[0]["photo"], FSInputFile) and "Медиа сохранено" in ph[0]["caption"], c
    row = await db.get_message("c1", 77, 500)
    assert row["media_file_id"] == "ONCE1" and row["media_path"] and os.path.exists(row["media_path"])
    print("view-once: reply saves the photo, downloads it and sends it to the owner: ok")

    # 3) deleting it later shows the saved photo
    c = await feed(deleted_business_messages={"business_connection_id": "c1", "chat": CH, "message_ids": [500]})
    assert sent(c, "SendPhoto", 10), c
    print("view-once: later deletion notification includes the saved photo: ok")

    # 4) replying again to an already saved media message does nothing
    c = await feed(business_message=bmsg(502, ME, "ещё", reply_to_message=reply_to))
    assert not sent(c, "SendPhoto", 10)
    # 5) the other side replying to something is not a trigger
    c = await feed(business_message=bmsg(503, BOB, "ответ",
                                         reply_to_message={"message_id": 501, "date": 1, "chat": CH, "from": ME, "photo": PHOTO}))
    assert not sent(c, "SendPhoto", 10)
    # 6) replying to own media is not a trigger
    c = await feed(business_message=bmsg(504, ME, "x",
                                         reply_to_message={"message_id": 600, "date": 1, "chat": CH, "from": ME, "photo": PHOTO}))
    assert not sent(c, "SendPhoto", 10)
    # 7) reply to a text message: nothing
    c = await feed(business_message=bmsg(505, ME, "y", reply_to_message={"message_id": 601, "date": 1, "chat": CH, "from": BOB, "text": "hi"}))
    assert not sent(c, "SendPhoto", 10)
    # 8) view-once video note
    vn = {"message_id": 700, "date": 1, "chat": CH, "from": BOB,
          "video_note": {"file_id": "VN1", "file_unique_id": "v1", "length": 240, "duration": 3}}
    c = await feed(business_message=bmsg(701, ME, ".", reply_to_message=vn))
    assert sent(c, "SendVideoNote", 10) and any("Медиа сохранено" in d["text"] for d in sent(c, "SendMessage", 10))
    print("view-once: no duplicates, partner/own/text replies ignored, video notes work: ok")

    # 9) expired access: saved, but only a nudge instead of the media
    await db.conn.execute("UPDATE access SET trial_until=1, paid_until=0, last_nudge=0 WHERE user_id=10")
    await db.conn.commit()
    reply2 = {"message_id": 800, "date": 1, "chat": CH, "from": BOB,
              "photo": [{"file_id": "ONCE2", "file_unique_id": "o2", "width": 9, "height": 9}]}
    c = await feed(business_message=bmsg(801, ME, ".", reply_to_message=reply2))
    assert not sent(c, "SendPhoto", 10) and any("🔒" in d["text"] for d in sent(c, "SendMessage", 10))
    assert (await db.get_message("c1", 77, 800))["media_file_id"] == "ONCE2"
    print("view-once: without access the media is stored, the user gets the subscription nudge: ok")

    # help text mentions the feature
    c = await feed(callback_query={"id": "q", "from": ME, "chat_instance": "x", "data": "h",
                                   "message": {"message_id": 3, "date": 1, "chat": {"id": 10, "type": "private"}, "text": "m"}})
    assert "одноразовое фото" in str(sent(c, "EditMessageText")[0]["rich_message"])
    await db.close()
    print("ALL OK")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception:
        import traceback

        traceback.print_exc()
        os._exit(1)  # don't hang on the open database thread
