"""Channel autoposting: offline scenario test with a fake Telegram API.

Run:  python tests/test_channel.py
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
os.environ.update(MEDIA_DIR=TMP + "/media", ADMIN_IDS="99", OFFER_URL="", TZ="Europe/Moscow",
                  CHANNEL_ID="@test_channel", CHANNEL_DAYS="0,2,4", CHANNEL_TIME="19:00")

from aiogram import Bot, Dispatcher  # noqa: E402
from aiogram.client.default import DefaultBotProperties  # noqa: E402
from aiogram.client.session.base import BaseSession  # noqa: E402
from aiogram.enums import ParseMode  # noqa: E402
from aiogram.exceptions import TelegramForbiddenError  # noqa: E402
from aiogram.types import Chat, File, FSInputFile, Message, Update, User  # noqa: E402

import bot.main as M  # noqa: E402
from bot.db import DB  # noqa: E402
from bot.ui import register_middlewares  # noqa: E402
from bot.ui import router as ui_router  # noqa: E402

CALLS = []
FAIL = [False]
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
        if FAIL[0] and d.get("chat_id") == "@test_channel":
            raise TelegramForbiddenError(method, "bot is not a member of the channel chat")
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
    import json
    from datetime import datetime
    from zoneinfo import ZoneInfo

    import bot.channel as C
    from bot.ui import help_kb

    tz = ZoneInfo("Europe/Moscow")

    def at(y, mo, d, h=19, mi=5):
        return int(datetime(y, mo, d, h, mi, tzinfo=tz).timestamp())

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

    # every real post: caption fits and the cover renders
    posts = C.load_posts()
    assert len(posts) >= 10 and len({p["id"] for p in posts}) == len(posts)
    for p in posts:
        assert len(C.post_text(p, "SomeLongBotName_bot")) <= 1024, p["id"]
        assert C.render_cover(p["title"], p.get("subtitle", ""))[:4] == b"\x89PNG"
    print("channel: all posts fit a caption and render a cover: ok")

    c = await feed(**cbq("ch", USER))
    assert any("Недостаточно" in str(d) for k, d in c if k == "AnswerCallbackQuery")
    c = await feed(**cbq("ch"))
    t = str(sent(c, "EditMessageText")[0]["rich_message"])
    assert "@test_channel" in t and "Пн, Ср, Пт в 19:00" in t and posts[0]["title"] in t, t
    assert f"Посмотреть посты ({len(posts)})" in str(sent(c, "EditMessageText")[0]["reply_markup"])

    # the plan: every post has its own slot, dated posts wait for their window
    pl = C.plan(posts, at(2026, 12, 22, 11, 30))
    assert C.when_text(pl[0][0]) == "ср 23.12 в 19:00" and pl[0][1]["id"] == "welcome", pl[0]
    slots = [x for x, _ in pl]
    assert None not in slots and slots == sorted(set(slots)) and len(pl) == len(posts)
    assert C.when_text(next(x for x, p in pl if p["id"] == "newyear")) == "пт 01.01 в 19:00"
    assert C.plan([{"id": "z", "title": "Z", "text": "", "to": "2026-12-22"}], at(2026, 12, 22, 11, 30))[0][0] is None
    print("channel: publishing plan with dates and windows: ok")

    def press(data, frm=ADMIN):  # a button under the preview (a photo message)
        u = cbq(data, frm)
        u["callback_query"]["message"].pop("text")
        u["callback_query"]["message"]["photo"] = [{"file_id": "x", "file_unique_id": "y", "width": 1, "height": 1}]
        return u

    order = [p["id"] for _, p in C.plan(posts, int(time.time()))]
    c = await feed(**cbq("chp"))
    pv = sent(c, "SendPhoto", 99)
    kb = str(pv[0]["reply_markup"])
    assert len(pv) == 1 and "start=src_channel" in pv[0]["caption"], c
    assert "Выйдет" in kb and f"1 из {len(posts)}" in kb and f"cpv:{order[1]}" in kb and "'◀'" not in kb, kb
    first = int(await db.kv_get("preview_msg:99"))
    c = await feed(**cbq("chp"))   # opened again: the old preview is replaced, not duplicated
    assert len(sent(c, "SendPhoto", 99)) == 1 and sent(c, "DeleteMessage")[0]["message_id"] == first, c
    c = await feed(**press(f"cpv:{order[1]}"))   # the arrow shows ANOTHER post in the same message
    em = sent(c, "EditMessageMedia")
    title2 = next(p for p in posts if p["id"] == order[1])
    assert len(em) == 1 and not sent(c, "SendPhoto") and f"2 из {len(posts)}" in str(em[0]["reply_markup"]), c
    assert em[0]["media"]["caption"] == C.post_text(title2, (await bot.me()).username)
    c = await feed(**press(f"cpv:{order[1]}", USER))
    assert not sent(c, "EditMessageMedia"), "admin only"

    c = await feed(**press("cpp:welcome"))
    assert "cpP:welcome" in str(sent(c, "EditMessageReplyMarkup")[0]["reply_markup"]) and not sent(c, "SendPhoto")
    c = await feed(**press("cpP:welcome", USER))
    assert "welcome" not in await db.channel_done_ids(), "admin only"
    c = await feed(**press("cpP:welcome"))
    assert len(sent(c, "SendPhoto", "@test_channel")) == 1 and [1 for k, d in c if k == "PinChatMessage"], c
    assert "welcome" in await db.channel_done_ids() and sent(c, "EditMessageMedia")
    c = await feed(**press("cpP:welcome"))
    assert not sent(c, "SendPhoto", "@test_channel"), "a second tap does not publish twice"
    c = await feed(**press(f"cpd:{posts[1]['id']}"))
    assert posts[1]["id"] not in await db.channel_done_ids(), "asks first"
    c = await feed(**press(f"cpD:{posts[1]['id']}"))
    assert posts[1]["id"] in await db.channel_done_ids()
    c = await feed(**press("cpx"))
    assert sent(c, "DeleteMessage")
    print("channel: one preview with arrows and dates, publish (+pin) / remove with confirmation, admin-only: ok")

    # schedule: Mon/Wed/Fri 19:00 MSK
    CALLS.clear()
    assert not await C.channel_tick(bot, db, at(2026, 12, 21))           # first run only remembers the slot
    assert await C.channel_tick(bot, db, at(2026, 12, 23))               # Wed
    assert not await C.channel_tick(bot, db, at(2026, 12, 23, 19, 40))   # same slot: once
    assert not await C.channel_tick(bot, db, at(2026, 12, 24))           # Thu: no slot
    assert await C.channel_tick(bot, db, at(2026, 12, 25))               # Fri
    done = await db.channel_done_ids()
    assert {"tip_schedule", "howto_connect"} <= done, done
    # Mon 28.12: the New Year post is not due yet (window from 30.12) -> the next post goes out
    assert await C.channel_tick(bot, db, at(2026, 12, 28))
    assert "newyear" not in await db.channel_done_ids() and "achievements_intro" in await db.channel_done_ids()
    assert await C.channel_tick(bot, db, at(2026, 12, 30))               # Wed 30.12: New Year post
    assert "newyear" in await db.channel_done_ids()
    # a slot missed by many hours (bot was down) is not posted late
    assert not await C.channel_tick(bot, db, at(2027, 1, 1, 23, 50))
    print("channel: schedule slots, once per slot, date windows, no late posting: ok")

    # failure: not an admin of the channel -> admins are told once a day, the post stays in the queue
    FAIL[0] = True
    nxt, _ = await C.queue(db)
    CALLS.clear()
    assert not await C.channel_tick(bot, db, at(2027, 1, 4))
    assert any("Не удалось опубликовать" in d["text"] for d in sent(CALLS, "SendMessage", 99))
    assert nxt["id"] not in await db.channel_done_ids()
    CALLS.clear()
    assert not await C.channel_tick(bot, db, at(2027, 1, 4, 19, 30))
    assert not sent(CALLS, "SendMessage", 99), "error notice once a day"
    FAIL[0] = False
    assert await C.channel_tick(bot, db, at(2027, 1, 4, 19, 35)), "retried within the slot"
    print("channel: publish failure notifies admins once, retries: ok")

    # expired windows and the low-queue notice, on a small posts file
    small = [{"id": "a", "title": "A", "text": "a {link}"}, {"id": "b", "title": "B", "text": "b {link}", "to": "2026-01-01"},
             {"id": "c", "title": "C", "text": "c {link}"}, {"id": "d", "title": "D", "text": "d {link}", "from": "2030-01-01"}]
    p = os.path.join(TMP, "small.json")
    open(p, "w").write(json.dumps(small))
    C.POSTS_FILE = __import__("pathlib").Path(p)
    nxt, waiting = await C.queue(db, at(2027, 1, 6))
    assert nxt["id"] == "a" and [w["id"] for w in waiting] == ["a", "c", "d"], waiting
    assert "b" in await db.channel_done_ids(), "expired post is marked"
    CALLS.clear()
    assert await C.publish(bot, db, nxt, at(2027, 1, 6))
    assert any("осталось постов" in d["text"] for d in sent(CALLS, "SendMessage", 99))
    print("channel: expired windows skipped, future windows wait, low-queue notice: ok")

    assert "https://t.me/test_channel" in str(help_kb())
    await db.close()
    print("ALL OK")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception:
        import traceback

        traceback.print_exc()
        os._exit(1)  # don't hang on the open database thread
