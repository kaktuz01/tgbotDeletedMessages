"""Achievements and the anonymous top: offline scenario test with a fake Telegram API.

Run:  python tests/test_achievements.py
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
os.environ.update(MEDIA_DIR=TMP + "/media", ADMIN_IDS="99", OFFER_URL="", TZ="Europe/Moscow")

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
ADMIN = {"id": 99, "is_bot": False, "first_name": "Admin"}
CH = {"id": 77, "type": "private", "first_name": "Bob"}


def cbq(data, frm=ME):
    return {"callback_query": {"id": "q", "from": frm, "chat_instance": "x", "data": data,
                               "message": {"message_id": 3, "date": 1, "chat": {"id": frm["id"], "type": "private"}, "text": "m"}}}


def txt(i, frm, text):
    return {"message": {"message_id": i, "date": 1, "chat": {"id": frm["id"], "type": "private"}, "from": frm, "text": text}}


async def main():
    import bot.achievements as A

    A.request_check = lambda *a, **k: None   # the test drives evaluation explicitly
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
    for i in range(1, 201):  # 120 from Bob, 80 mine
        frm = BOB if i <= 120 else ME
        await db.save_message(connection_id="c1", chat_id=77, message_id=i, chat_name="Bob", from_id=frm["id"],
                              from_name=frm["first_name"], date=now - 3600 * 24 * 10 + i, text=f"m{i}", media_kind=None, media_path=None)
    for cid in (78, 79):
        await db.save_message(connection_id="c1", chat_id=cid, message_id=1, chat_name=f"C{cid}", from_id=cid,
                              from_name="x", date=now - 100, text="hi", media_kind=None, media_path=None)
    await db.mark_deleted("c1", 77, list(range(1, 61)))          # 60 caught deletions
    for _ in range(3):                                             # one message edited 3 times -> secret "Передумал"
        await db.mark_edited("c1", 77, 100, "old", now)
    acc0 = await db.get_access(10)

    # ---- first count: retroactive, one summary, days capped at 7 ----
    CALLS.clear()
    unlocked = await A.evaluate(bot, db, 10, now)
    ids = {u["id"]: u["tier"] for u in unlocked}
    assert ids.get("keeper") == 1 and ids.get("detective") == 4 and ids.get("corrector") == 1, ids
    assert ids.get("company") == 1 and ids.get("oldtimer") == 1 and ids.get("mind") == 1, ids
    ph = sent(CALLS, "SendPhoto", 10)
    assert len(ph) == 1 and "У вас уже" in ph[0]["caption"], CALLS
    gained = (await db.get_access(10))["paid_until"] - max(acc0["paid_until"], acc0["trial_until"], now)
    assert 0 < gained <= 7 * 86400, gained          # detective IV (+3) + mind (+1) = 4 days, within the cap
    assert await A.evaluate(bot, db, 10, now) == [], "nothing twice"
    print("achievements: retroactive first count, one summary card, bonus days capped: ok")

    # ---- a single new achievement: own card ----
    await db.save_message(connection_id="c1", chat_id=77, message_id=500, chat_name="Bob", from_id=77,
                          from_name="Bob", date=int(time.time()), text="oops", media_kind=None, media_path=None)
    c = await feed(deleted_business_messages={"business_connection_id": "c1", "chat": CH, "message_ids": [500]})
    assert "secret_ninja" in await db.events(10)
    before = (await db.get_access(10))["paid_until"]
    CALLS.clear()
    u = await A.evaluate(bot, db, 10)
    assert [x["id"] for x in u] == ["ninja"], u
    ph = sent(CALLS, "SendPhoto", 10)
    assert ph and "Новая ачивка: Ниндзя" in ph[0]["caption"] and "+1 день" in ph[0]["caption"], ph
    assert ph[0]["photo"].data[:4] == b"\x89PNG"
    assert (await db.get_access(10))["paid_until"] == before + 86400
    print("achievements: single unlock -> own card with the bonus: ok")

    # ---- message effects: fire for rare ones, confetti otherwise; a refused effect must not lose the card ----
    assert ph[0]["message_effect_id"] == A.EFFECT_FIRE
    assert A.effect_for([{"id": "keeper", "tier": 1}]) == A.EFFECT_PARTY
    assert A.effect_for([{"id": "keeper", "tier": 5}]) == A.EFFECT_FIRE
    from aiogram.exceptions import TelegramBadRequest
    real = bot.session.make_request

    async def refuse(b, method, timeout=None):
        if getattr(method, "message_effect_id", None):
            raise TelegramBadRequest(method=method, message="Bad Request: EFFECT_ID_INVALID")
        return await real(b, method, timeout)

    bot.session.make_request = refuse
    CALLS.clear()
    await A.notify(bot, db, 10, u, 1, False)
    bot.session.make_request = real
    ph = sent(CALLS, "SendPhoto", 10)
    assert len(ph) == 1 and "message_effect_id" not in ph[0] and "Ниндзя" in ph[0]["caption"], CALLS
    print("achievements: effects, and the card still arrives if Telegram refuses one: ok")

    # ---- coloured buttons ----
    from bot import ui, reminders
    def styles(kb):
        return {b.callback_data: getattr(b, "style", None) for r in kb.inline_keyboard for b in r}
    assert styles(ui.sub_kb("paid"))["pay"] == "success" and styles(reminders._kb())["pay"] == "success"
    assert styles(ui.main_kb(10))["sub"] == "success" and styles(ui.main_kb(10))["c:0"] is None
    c = await feed(**cbq("dlq"))
    assert "'style': 'danger'" in str(sent(c, "EditMessageText")[0]["reply_markup"])
    print("buttons: green for paying, red for deleting, plain for the rest: ok")

    # ---- secrets from the clock and from big clean-ups ----
    from datetime import datetime
    from zoneinfo import ZoneInfo
    night = int(datetime(2026, 12, 20, 3, 0, tzinfo=ZoneInfo("Europe/Moscow")).timestamp())
    rows = [{"from_id": 77, "date": night - 3600}] * 25
    ev = await A.on_deletion(db, 10, rows, night)
    assert "secret_midnight" in ev and "secret_cleanup" in ev and "secret_ninja" not in ev, ev
    assert await A.on_deletion(db, 10, [{"from_id": 10, "date": night}], night) == [], "own deletions don't count"
    print("achievements: secret events (midnight, clean-up), own deletions ignored: ok")

    # ---- explorer: features used in the bot ----
    await feed(**cbq("x:77:all"))
    await feed(**cbq("t:notify_own"))
    ev = await db.events(10)
    assert {"export", "settings"} <= ev, ev
    CALLS.clear()
    u = {x["id"]: x["tier"] for x in await A.evaluate(bot, db, 10)}
    assert u.get("explorer") == 2 and u.get("midnight") == 1 and u.get("cleanup") == 1, u
    print("achievements: explorer counts features used: ok")

    # ---- screens ----
    c = await feed(**cbq("ach"))
    bl = sent(c, "EditMessageText")[0]["rich_message"]["blocks"]
    assert [b["type"] for b in bl] == ["heading", "paragraph", "blockquote", "details", "details", "details", "footer"], bl
    assert "Совсем скоро" in str(bl[2]) and len(bl[2]["blocks"]) == 7, "three nearest goals: a title and a bar each"
    assert len(bl[3]["blocks"][0]["cells"]) == 1 + len(A.TIERED) and bl[3]["blocks"][0]["cells"][2][2]["text"] == "61\u00a0/\u00a0100"
    assert "Ниндзя" in str(bl[4]) and "4 из 4" in bl[4]["summary"]
    # under a photo card the screen comes as a new message
    u = cbq("ach")
    u["callback_query"]["message"].pop("text")
    u["callback_query"]["message"]["photo"] = [{"file_id": "x", "file_unique_id": "y", "width": 1, "height": 1}]
    c = await feed(**u)
    assert sent(c, "SendRichMessage", 10) and not sent(c, "EditMessageText"), c
    # a new user: secrets are not given away, goals to start with
    fresh = await A.progress_rows(db, 4242)
    fb = str(A.progress_blocks(fresh))
    assert "С чего начать" in fb and "🔒 ???" in fb and "Ниндзя" not in fb and "быстрее чем" not in fb, fb
    # the caption of a new tier says how far the next one is
    async def cap_of(tier, value):
        CALLS.clear()
        a = next(x for x in A.TIERED if x[0] == "detective")
        await A.notify(bot, db, 10, [{"id": "detective", "name": a[1], "what": a[2], "tier": tier, "old": tier - 1,
                                      "value": value, "steps": a[4], "days": 3}], 3, False)
        return sent(CALLS, "SendPhoto", 10)[0]["caption"]
    assert "До ступени VI осталось 150" in await cap_of(5, 100)
    assert "последняя ступень" in await cap_of(8, 1000)
    await db.toggle_setting(10, "rich_view")       # the old look
    c = await feed(**cbq("ach"))
    await db.toggle_setting(10, "rich_view")
    t = sent(c, "EditMessageText")[0]["text"]
    assert "Открыто:" in t and "Детектив IV" in t and "до V: 61/100" in t and "Ниндзя" in t and "Секретные</b>: 4 из 4" in t, t
    c = await feed(**cbq("achc"))
    assert sent(c, "SendPhoto", 10)
    print("achievements: progress screen with bars and next goals, profile card: ok")

    # ---- access: expired -> locked, friends -> no bonus days ----
    await db.conn.execute("UPDATE access SET trial_until=1, paid_until=0 WHERE user_id=10")
    await db.conn.commit()
    c = await feed(**cbq("ach"))
    assert "💎" in str(sent(c, "EditMessageText")[0]["rich_message"]), "subscription screen instead"
    await db.mark_deleted("c1", 77, list(range(61, 101)))     # would reach Detective V
    assert await A.evaluate(bot, db, 10) == [], "no unlocks without access"
    await db.set_free(10, True)
    paid_before = (await db.get_access(10))["paid_until"]
    u = await A.evaluate(bot, db, 10)
    assert any(x["id"] == "detective" and x["tier"] == 5 for x in u), u
    assert (await db.get_access(10))["paid_until"] == paid_before, "friends get no bonus days"
    print("achievements: locked without access, unlocked on return, no days for friends: ok")

    # ---- anonymous top and nickname moderation ----
    bad = ["ab", "admin", "Поддержка 1", "http x", "@nick", "хуйло", "Xуй", "Сейвик"]
    for b in bad:
        assert A.nick_error(b), b
    for good in ("Агент Смит", "Neo_007", "Хлеб с маслом", "Ёжик"):
        assert A.nick_error(good) is None, good
    await feed(**cbq("topj"))
    c = await feed(**txt(50, ME, "admin"))
    assert "Не подходит" in sent(c, "SendMessage", 10)[0]["text"]
    c = await feed(**txt(51, ME, "Агент Смит"))
    assert "Вы в топе" in sent(c, "SendMessage", 10)[0]["text"]
    await db.set_free(99, True)
    await feed(**cbq("topj", ADMIN))
    c = await feed(**txt(52, ADMIN, "агент смит"))
    assert "занят" in sent(c, "SendMessage", 99)[0]["text"], "nicknames are unique, case-insensitive"
    await feed(**txt(53, ADMIN, "Morpheus"))
    c = await feed(**cbq("top"))
    rm = sent(c, "EditMessageText")[0]["rich_message"]["blocks"]
    cells = rm[1]["cells"]
    assert rm[1]["type"] == "table" and "Агент Смит (вы)" in str(cells[1]) and "Morpheus" in str(cells[2]) and "1-е место" in str(rm), rm
    await db.toggle_setting(10, "rich_view")       # the old look
    c = await feed(**cbq("top"))
    t = sent(c, "EditMessageText")[0]["text"]
    assert "🥇 Агент Смит" in t and "Morpheus" in t and "1-е место" in t, t
    await db.toggle_setting(10, "rich_view")
    c = await feed(**cbq("nk"))
    assert any("Недостаточно" in str(d) for k, d in c if k == "AnswerCallbackQuery")
    c = await feed(**cbq("nk", ADMIN))
    assert "nkr:10" in str(sent(c, "EditMessageText")[0]["reply_markup"])
    c = await feed(**cbq("nkr:10", ADMIN))
    assert await db.top_nick(10) is None and any("удалил ваш ник" in d["text"] for d in sent(c, "SendMessage", 10))
    c = await feed(**cbq("topl", ADMIN))
    assert await db.top_nick(99) is None
    print("top: join, moderation filter, unique nicks, board with places, admin removal, leave: ok")

    c = await feed(**txt(60, ME, "/start"))
    kb = [b["callback_data"] for r in sent(c, "SendRichMessage", 10)[0]["reply_markup"]["inline_keyboard"] for b in r]
    assert "ach" in kb and "top" not in kb and "top" in str(ui._ach_kb()), "the top opens from achievements"
    await db.close()
    print("ALL OK")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception:
        import traceback

        traceback.print_exc()
        os._exit(1)  # don't hang on the open database thread
