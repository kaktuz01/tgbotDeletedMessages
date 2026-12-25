"""Every screen opens in the new look, in the old one, and when Telegram refuses rich messages.

Run:  python tests/test_screens.py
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

    import bot.updater as Up
    from aiogram.exceptions import TelegramBadRequest

    from bot import rich, screens

    assert rich.inline("a <b>x &lt; <i>y</i></b> <code>k</code>") == [
        "a ", {"type": "bold", "text": "x < "}, {"type": "bold", "text": {"type": "italic", "text": "y"}}, " ",
        {"type": "code", "text": "k"}]

    async def remote():
        return {"version": "9999.9", "sha": "abc1234", "message": "New <feature>", "date": "x"}

    Up.remote_info = remote
    ADM = {"id": 99, "is_bot": False, "first_name": "Admin"}

    async def press(data, frm=ME):
        return await feed(callback_query={"id": "q", "from": frm, "chat_instance": "x", "data": data, "message": {
            "message_id": 3, "date": 1, "chat": {"id": frm["id"], "type": "private"}, "text": "m"}})

    EVIL = {**BOB, "first_name": "Bob <b>&"}
    await feed(business_connection={"id": "c1", "user": ME, "user_chat_id": 10, "date": 1, "rights": {}, "is_enabled": True})
    for i in range(12):
        await feed(business_message={**bmsg(300 + i, EVIL, f"t{i}"), "chat": {**CH, "first_name": "Bob <b>&"}})
    await feed(deleted_business_messages={"business_connection_id": "c1", "chat": CH, "message_ids": [300, 301]})
    await db.set_free(55, True)
    await db.add_paid(10, 30, "charge1", 30, int(time.time()))
    await db.set_source(4242, "funpay1", 1)

    USER_SCREENS = ["h", "sub", "ref", "c:0", "chat:77", "s", "il", "dlq", "ach", "top", "yrc", "m"]
    ADMIN_SCREENS = ["adm", "ul:0", "pl", "src", "nk", "upd"]

    def html_leak(node):
        """Our own tags must not leak into literal rich text (a user's name may contain anything)."""
        if isinstance(node, dict):
            return any(html_leak(v) for v in node.values())
        if isinstance(node, list):
            return any(html_leak(v) for v in node)
        return isinstance(node, str) and any(x in node.replace("Bob <b>&", "") for x in ("<b>", "</b>", "<i>", "<code>", "&lt;", "&amp;"))

    async def open_all(expect_rich):
        for data, who in [(d, ME) for d in USER_SCREENS] + [(d, ADM) for d in ADMIN_SCREENS]:
            c = await press(data, who)
            e = sent(c, "EditMessageText")
            assert len(e) >= 1, (data, c)
            last = e[-1]
            assert ("rich_message" in last) == expect_rich, (data, last)
            assert last["reply_markup"]["inline_keyboard"], data
            if expect_rich:
                blocks = last["rich_message"]["blocks"]
                assert blocks[0]["type"] == "heading" and not html_leak(blocks), (data, blocks)
            else:
                assert last["text"], data

    await open_all(True)
    print("screens: all 18 open in the new look, headings everywhere, no HTML leaks: ok")

    c = await press("chat:77")
    e = sent(c, "EditMessageText")[0]
    assert [x["text"]["text"] for x in e["rich_message"]["blocks"][1]["cells"][1]] == ["12", "2", "0"], e
    assert [len(r) for r in e["reply_markup"]["inline_keyboard"]] == [1, 2, 2]
    c = await press("h")
    e = sent(c, "EditMessageText")[0]["rich_message"]["blocks"]
    assert sum(x["type"] == "details" for x in e) == 8 and "одноразовое фото" in str(e)
    c = await press("adm", ADM)
    assert [len(r) for r in sent(c, "EditMessageText")[0]["reply_markup"]["inline_keyboard"]][:6] == [2, 2, 2, 2, 2, 1]
    c = await press("ref")
    assert "start=ref_10" in str(sent(c, "EditMessageText")[0]["reply_markup"]["inline_keyboard"][1][0]["copy_text"])
    c = await press("adm", ME)
    assert not sent(c, "EditMessageText"), "admin only"

    # ---- the subscription table is true: without access messages are still saved, but nothing is sent ----
    await db.conn.execute("UPDATE access SET trial_until=1, paid_until=0, last_nudge=0 WHERE user_id=10")
    await db.conn.commit()
    await feed(business_message=bmsg(900, BOB, "saved without a subscription"))
    c = await feed(deleted_business_messages={"business_connection_id": "c1", "chat": CH, "message_ids": [900]})
    assert (await db.get_message("c1", 77, 900))["text"] == "saved without a subscription"
    assert "saved without" not in str(c) and "🔒" in str(c)
    c = await press("x:77:all")
    assert not sent(c, "SendDocument") and "Выгрузка и бэкап" in str(c)
    c = await press("sub")
    assert "не пропадёт" in str(c)
    await db.add_paid(10, 30, "charge2", 30, int(time.time()))
    c = await press("x:77:del")
    assert sent(c, "SendDocument"), "deleted meanwhile is available after paying"
    print("screens: without a subscription messages are saved but not shown, after paying they can be exported: ok")

    real = bot.session.make_request

    async def refuse(b, method, timeout=None):
        if getattr(method, "rich_message", None):
            raise TelegramBadRequest(method=method, message="Bad Request")
        return await real(b, method, timeout)

    bot.session.make_request = refuse
    await open_all(False)
    bot.session.make_request = real
    await db.toggle_setting(10, "rich_view")
    await db.get_settings(99)
    await db.toggle_setting(99, "rich_view")
    await open_all(False)
    print("screens: ordinary text when rich is refused or turned off: ok")
    await db.close()
    print("ALL OK")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception:
        import traceback

        traceback.print_exc()
        os._exit(1)  # don't hang on the open database thread
