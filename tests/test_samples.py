"""Design samples (rich messages) for the admin.

Run:  python tests/test_samples.py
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


ADMIN = {"id": 99, "is_bot": False, "first_name": "Admin"}
USER = {"id": 10, "is_bot": False, "first_name": "User"}


def cbq(data, frm=ADMIN):
    return {"callback_query": {"id": "q", "from": frm, "chat_instance": "x", "data": data,
                               "message": {"message_id": 3, "date": 1, "chat": {"id": frm["id"], "type": "private"}, "text": "m"}}}


async def main():
    from aiogram.exceptions import TelegramBadRequest

    from bot.samples import SAMPLES

    db = DB(TMP + "/bot.db")
    await db.open()
    bot = Bot("123:ABC", session=FakeSession(), default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher(db=db)
    dp.include_router(M.router)
    dp.include_router(ui_router)
    register_middlewares(dp)
    n = itertools.count(1)

    async def feed(**kw):
        CALLS.clear()
        await dp.feed_update(bot, Update.model_validate({"update_id": next(n), **kw}))
        return list(CALLS)

    def sent(c, kind):
        return [d for k, d in c if k == kind]

    c = await feed(**cbq("adm"))
    assert "'ex'" in str(sent(c, "EditMessageText")[0]["reply_markup"])
    c = await feed(**cbq("ex", USER))
    assert not sent(c, "SendRichMessage"), "admin only"
    c = await feed(**cbq("ex"))
    r = sent(c, "SendRichMessage")
    assert len(r) == len(SAMPLES) == 4 and all(d["chat_id"] == 99 for d in r) and not sent(c, "SendMessage"), c
    outer = r[0]["rich_message"]["blocks"][1]
    assert outer["type"] == "blockquote" and [b["type"] for b in outer["blocks"]] == [
        "paragraph", "blockquote", "paragraph", "buttons"], outer
    assert r[1]["rich_message"]["blocks"][2]["cells"][1][1]["text"][1] == {"type": "bold", "text": "8"}
    c = await feed(**cbq("exb"))
    assert sent(c, "AnswerCallbackQuery")[0]["show_alert"]
    print("samples: 4 rich messages with the right structure, admin-only, buttons answer: ok")

    real = bot.session.make_request

    async def refuse(b, method, timeout=None):
        if type(method).__name__ == "SendRichMessage" and "Топ" in str(method.rich_message):
            raise TelegramBadRequest(method=method, message="Bad Request: no <rich> here")
        return await real(b, method, timeout)

    bot.session.make_request = refuse
    c = await feed(**cbq("ex"))
    assert len(sent(c, "SendRichMessage")) == 3 and "&lt;rich&gt;" in sent(c, "SendMessage")[0]["text"], c
    await db.close()
    print("samples: a refused sample is reported, the others still arrive: ok")
    print("ALL OK")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception:
        import traceback

        traceback.print_exc()
        os._exit(1)  # don't hang on the open database thread
