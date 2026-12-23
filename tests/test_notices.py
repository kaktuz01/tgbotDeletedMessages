"""How deletion / edit notifications look: rich messages, the ordinary fallback, bulk deletions.

Run:  python tests/test_notices.py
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

    from aiogram.exceptions import TelegramBadRequest

    from bot import notices as N

    ANYA = {**BOB, "first_name": "Аня", "username": "anya"}

    def dele(*ids):
        return {"deleted_business_messages": {"business_connection_id": "c1", "chat": CH, "message_ids": list(ids)}}

    def rich_of(c):
        return [d["rich_message"]["blocks"] for d in sent(c, "SendRichMessage", 10)]

    # ---- one deletion ----
    await feed(business_message=bmsg(1, ANYA, "Ладно, <b>забудь</b>\nпро пятницу"))
    c = await feed(**dele(1))
    r = rich_of(c)
    assert len(r) == 1 and not sent(c, "SendMessage"), c
    outer = r[0][0]["blocks"]
    assert [b["type"] for b in outer] == ["paragraph", "blockquote", "paragraph", "buttons"]
    assert outer[0]["text"]["text"] == "🗑 Аня: сообщение удалено" and "удалил" not in str(r), "Telegram doesn't say who deleted"
    assert [b["text"] for b in outer[1]["blocks"]] == ["Ладно, <b>забудь</b>", "про пятницу"], "literal text, lines kept"
    assert "@anya · отправлено" in str(outer[2])
    btn = outer[3]["buttons"]
    assert btn[0]["url"] == "https://t.me/anya" and btn[1]["callback_data"] == "qi:77:1"
    print("notices: one deletion as nested quotes with buttons, neutral wording: ok")

    # ---- Telegram refuses the rich message: the deletion must still arrive ----
    real = bot.session.make_request

    async def refuse(b, method, timeout=None):
        if type(method).__name__ == "SendRichMessage":
            raise TelegramBadRequest(method=method, message="Bad Request")
        return await real(b, method, timeout)

    bot.session.make_request = refuse
    c = await feed(**dele(1))
    m = sent(c, "SendMessage", 10)
    assert len(m) == 1 and "&lt;b&gt;забудь" in m[0]["text"] and "qi:77:1" in str(m[0]["reply_markup"]), c
    for i in range(20, 24):
        await feed(business_message=bmsg(i, ANYA, f"текст {i}"))
    c = await feed(**dele(20, 21, 22, 23))
    assert [f"текст {i}" in d["text"] for i, d in zip(range(20, 24), sent(c, "SendMessage", 10))] == [True] * 4, c
    bot.session.make_request = real
    print("notices: rich message refused -> ordinary messages, nothing is lost: ok")

    # ---- edits ----
    await feed(business_message=bmsg(2, ANYA, "Встретимся в 7 у метро"))
    c = await feed(edited_business_message=bmsg(2, ANYA, "Встретимся в 8 у метро"))
    tb = rich_of(c)[0][1]
    assert tb["type"] == "table" and tb["cells"][1][0]["text"] == "Встретимся в 7 у метро"
    assert tb["cells"][1][1]["text"] == ["Встретимся в ", {"type": "bold", "text": "8"}, " у метро"], tb
    c = await feed(edited_business_message=bmsg(2, ANYA, "длинно " * 80))
    assert [b["type"] for b in rich_of(c)[0]] == ["heading", "paragraph", "blockquote", "paragraph",
                                                  "expandable_blockquote", "footer", "buttons"]
    print("notices: short edits as a table with the change in bold, long ones as quotes: ok")

    # ---- bulk ----
    for i in range(100, 112):
        await feed(business_message=bmsg(i, ANYA, f"сообщение {i}"))
    await feed(business_message={**bmsg(112, ANYA), "photo": PHOTO, "caption": "море"})
    c = await feed(**dele(*range(100, 113)))
    r = rich_of(c)
    assert len(r) == 1 and "удалено 13 сообщений" in str(r[0][0]) and r[0][1]["type"] == "details"
    assert len(r[0][1]["blocks"]) == 13 and "📷 фото · море" in str(r[0][1]["blocks"][-1]), r
    ph = sent(c, "SendPhoto", 10)
    assert len(ph) == 1 and ph[0]["disable_notification"] and not sent(c, "SendMessage", 10), c
    big = [{"text": "я" * 4000, "date": 1, "from_id": 77, "from_name": "Аня", "chat_name": "Аня", "chat_id": 77,
            "media_kind": None} for _ in range(20)]
    parts = N.bulk_blocks(big, 10, 2)
    assert len(parts) == 4 and sum(len(x[1]["blocks"]) for x in parts) == 20 and str(parts).count("я") >= 80000
    assert sum(b["type"] == "buttons" for x in parts for b in x) == 1
    print("notices: bulk deletion as one collapsible list + silent media, long ones split without cuts: ok")

    # ---- setting off ----
    await db.toggle_setting(10, "rich_view")
    c = await feed(**dele(1))
    assert not rich_of(c) and "Аня: сообщение удалено" in sent(c, "SendMessage", 10)[0]["text"]
    c = await feed(edited_business_message=bmsg(2, ANYA, "коротко"))
    assert not rich_of(c) and "Стало" in sent(c, "SendMessage", 10)[0]["text"]
    c = await feed(callback_query={"id": "q", "from": ME, "chat_instance": "x", "data": "s",
                                   "message": {"message_id": 3, "date": 1, "chat": {"id": 10, "type": "private"}, "text": "m"}})
    assert "❌ Новое оформление" in str(sent(c, "EditMessageText")[0]["reply_markup"])
    assert "'bk'" in str(sent(c, "EditMessageText")[0]["reply_markup"]), "backup lives in settings"
    from bot import ui
    ui.recap_year = lambda *a: 2026
    rows = [[b.callback_data for b in r] for r in ui.main_kb(99).inline_keyboard]
    assert rows == [["yr"], ["c:0", "ach"], ["sub", "ref"], ["s", "h"], ["adm"]], rows
    assert ["adm"] not in [[b.callback_data for b in r] for r in ui.main_kb(10).inline_keyboard]
    ui.recap_year = lambda *a: None
    assert [b.callback_data for b in ui.main_kb(10, connected=False).inline_keyboard[0]] == ["chk"]
    print("menu: recap first in season, no top/backup, admin only for the admin: ok")
    print("notices: the new look can be turned off in settings: ok")
    await db.close()
    print("ALL OK")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception:
        import traceback

        traceback.print_exc()
        os._exit(1)  # don't hang on the open database thread
