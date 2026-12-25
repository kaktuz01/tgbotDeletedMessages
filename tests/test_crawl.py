"""A robot that presses every button in every state and sends every kind of message, and checks Telegram's limits.

Run:  python tests/test_crawl.py
"""
import asyncio
import datetime
import itertools
import logging
import os
import re
import sys
import tempfile
import time
import traceback
from html.parser import HTMLParser

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
TMP = tempfile.mkdtemp()
os.environ.update(MEDIA_DIR=TMP + "/media", ADMIN_IDS="99", OFFER_URL="https://example.com/offer", SUPPORT_CHAT_ID="0",
                  CHANNEL_ID="@test_channel", RECAP_ALWAYS="1", LOG_DIR=TMP + "/logs", TZ="Europe/Moscow")

from aiogram import Bot, Dispatcher  # noqa: E402
from aiogram.client.default import DefaultBotProperties  # noqa: E402
from aiogram.client.session.base import BaseSession  # noqa: E402
from aiogram.enums import ParseMode  # noqa: E402
from aiogram.exceptions import TelegramBadRequest  # noqa: E402
from aiogram.types import Chat, File, Message, Update, User  # noqa: E402

import bot.channel as C  # noqa: E402
import bot.main as M  # noqa: E402
import bot.updater as Up  # noqa: E402
from bot.db import DB  # noqa: E402
from bot.ui import register_middlewares  # noqa: E402
from bot.ui import router as ui_router  # noqa: E402

CALLS, MID, PROBLEMS = [], itertools.count(1000), []
TAGS = {"b", "i", "u", "s", "code", "pre", "a", "blockquote", "tg-spoiler"}
EVIL = "Bob <b>& \"x\" </i> 😈"


class Html(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack, self.text = [], ""

    def handle_starttag(self, tag, attrs):
        assert tag in TAGS, f"unknown tag <{tag}>"
        self.stack.append(tag)

    def handle_endtag(self, tag):
        assert self.stack and self.stack.pop() == tag, f"unbalanced </{tag}>"

    def handle_data(self, data):
        self.text += data


def u16(s):
    return len(s.encode("utf-16-le")) // 2


def rich_text(node):
    if isinstance(node, str):
        return node
    if isinstance(node, list):
        return "".join(map(rich_text, node))
    return "".join(rich_text(v) for k, v in node.items() if k in ("text", "summary", "blocks", "cells", "buttons")) if isinstance(node, dict) else ""


def check(name, d):
    """What Telegram would refuse."""
    for field, limit in (("text", 4096), ("caption", 1024)):
        if d.get(field) and name != "AnswerCallbackQuery":
            h = Html()
            h.feed(d[field])
            h.close()
            assert not h.stack, f"{field}: not closed {h.stack}"
            assert 0 < u16(h.text) <= limit, f"{field}: {u16(h.text)} characters"
    if name == "AnswerCallbackQuery":
        assert len(d.get("text") or "") <= 200, "alert is too long"
    if d.get("rich_message"):
        blocks = d["rich_message"]["blocks"]
        assert blocks and u16(rich_text(blocks)) <= 32768, "rich message is too long"
        assert "None" not in rich_text(blocks), "None in a text"
    for row in (d.get("reply_markup") or {}).get("inline_keyboard", []):
        assert 1 <= len(row) <= 8
        for b in row:
            assert b["text"].strip(), "empty button"
            assert len((b.get("callback_data") or "x").encode()) <= 64, f"callback_data: {b}"
            assert sum(k in b for k in ("callback_data", "url", "copy_text")) == 1, b


class FakeSession(BaseSession):
    refuse_rich = False

    async def close(self):
        pass

    async def stream_content(self, *a, **k):
        yield b"jpegdata"

    async def make_request(self, bot, method, timeout=None):
        name, d = type(method).__name__, method.model_dump(exclude_none=True)
        refused = self.refuse_rich and bool(d.get("rich_message"))
        if not refused:
            CALLS.append((name, d))
        try:
            check(name, d)
        except AssertionError as e:
            PROBLEMS.append(f"{name}: {e} | {str(d)[:300]}")
        if refused:
            raise TelegramBadRequest(method=method, message="Bad Request: rich messages are off")
        if name == "GetFile":
            return File(file_id=d["file_id"], file_unique_id="u", file_size=10, file_path="photos/x.jpg")
        if name == "CreateInvoiceLink":
            return "https://t.me/$invoice"
        if name == "GetMe":
            return User(id=1, is_bot=True, first_name="Bot", username="TestBot")
        if name.startswith("Send") or name.startswith("Edit") or name == "CopyMessage":
            cid = d.get("chat_id") if isinstance(d.get("chat_id"), int) else 1
            return Message(message_id=next(MID), date=datetime.datetime.now(), chat=Chat(id=cid, type="private"))
        return True


class Errors(logging.Handler):
    def emit(self, r):
        if r.levelno >= logging.ERROR:
            exc = "".join(traceback.format_exception(*r.exc_info)[-3:]) if r.exc_info else ""
            PROBLEMS.append(f"log: {r.getMessage()} {exc}")


def person(uid, name=EVIL):
    return {"id": uid, "is_bot": False, "first_name": name, "username": f"user{uid}"}


BOB = person(77)
F = {"file_id": "F", "file_unique_id": "f", "file_size": 100}
WH = {"width": 9, "height": 9}
KINDS = {
    "text": {"text": "привет <b>&"}, "long text": {"text": "ж" * 4096}, "emoji only": {"text": "😈" * 2040 + "конец"}, "many lines": {"text": "\n".join(f"строка {i}" for i in range(500))},
    "photo": {"photo": [{**F, **WH}]}, "photo, long caption": {"photo": [{**F, **WH}], "caption": "подпись <i> " * 80 + "КОНЕЦ"},
    "video": {"video": {**F, **WH, "duration": 1}}, "voice": {"voice": {**F, "duration": 1}},
    "video_note": {"video_note": {**F, "length": 9, "duration": 1}}, "audio": {"audio": {**F, "duration": 1, "file_name": "a/../b.mp3"}},
    "animation": {"animation": {**F, **WH, "duration": 1}}, "sticker": {"sticker": {**F, **WH, "type": "regular", "is_animated": False, "is_video": False}},
    "document": {"document": {**F, "file_name": "x." + "я" * 300}},
    "contact": {"contact": {"phone_number": "+7900", "first_name": "Иван <b>"}}, "location": {"location": {"latitude": 55.75, "longitude": 37.61}},
    "venue": {"venue": {"location": {"latitude": 1, "longitude": 2}, "title": "Кафе", "address": "Улица"}},
    "poll": {"poll": {"id": "1", "question": "Идём?", "options": [{"persistent_id": "a", "text": "Да", "voter_count": 0},
                      {"persistent_id": "b", "text": "Нет", "voter_count": 0}], "total_voter_count": 0, "is_closed": False, "is_anonymous": True,
                      "type": "regular", "allows_multiple_answers": False, "allows_revoting": False, "members_only": False}},
    "dice": {"dice": {"emoji": "🎲", "value": 4}}, "nothing": {},
}


async def main():
    logging.getLogger().addHandler(Errors())
    db = DB(TMP + "/bot.db")
    await db.open()
    session = FakeSession()
    bot = Bot("123:ABC", session=session, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher(db=db)
    dp.include_router(M.router)
    dp.include_router(ui_router)
    dp.errors.register(M.on_error)
    register_middlewares(dp)
    n, mids = itertools.count(1), itertools.count(1)
    now = int(time.time())
    M.ach.DEBOUNCE, M.CLEAR_WAIT = 9999, 0

    async def remote():
        return "9999.1"

    async def nothing(*a, **k):
        raise Up.UpdateError("тест <b>")

    Up.remote_version, Up.download_and_apply = remote, nothing

    async def feed(**kw):
        CALLS.clear()
        await dp.feed_update(bot, Update(update_id=next(n), **kw))
        return list(CALLS)

    async def press(data, uid, photo=False):
        body = {"photo": [{**F, **WH}]} if photo else {"text": "m"}
        return await feed(callback_query={"id": "q", "from": person(uid), "chat_instance": "x", "data": data, "message": {
            "message_id": 3, "date": 1, "chat": {"id": uid, "type": "private"}, **body}})

    def said(uid, text):
        ent = {"entities": [{"type": "bot_command", "offset": 0, "length": len(text.split()[0])}]} if text.startswith("/") else {}
        return feed(message={"message_id": next(MID), "date": now, "chat": {"id": uid, "type": "private", "first_name": EVIL},
                             "from": person(uid), "text": text, **ent})

    async def connect(uid):
        await feed(business_connection={"id": f"c{uid}", "user": person(uid), "user_chat_id": uid, "date": 1, "rights": {}, "is_enabled": True})

    def bmsg(uid, mid, frm, **body):
        return {"business_connection_id": f"c{uid}", "message_id": mid, "date": int(time.time()), "chat": {"id": 77, "type": "private", "first_name": EVIL, "username": "user77"},
                "from": frm, **body}

    def problems(where):
        found, PROBLEMS[:] = list(dict.fromkeys(PROBLEMS)), []
        return [f"[{where}] {x}" for x in found]

    all_problems = []

    # ---- every kind of message: saved, edited, deleted ----
    await connect(10)
    for label, body in KINDS.items():
        for rich_on in (True, False):
            session.refuse_rich = not rich_on
            mid = next(mids)
            await feed(business_message=bmsg(10, mid, BOB, **body))
            for t in list(M._bg_tasks):
                await t
            if body.get("text") or body.get("caption"):
                key = "text" if "text" in body else "caption"
                await feed(edited_business_message=bmsg(10, mid, BOB, **{**body, key: body[key][:-9] + "изменил"}))
            else:
                c = await feed(edited_business_message=bmsg(10, mid, BOB, **body))
                assert not [x for x in c if x[0].startswith("Send")], f"{label}: nothing has changed"
            if "location" in body:  # a live location moves all the time
                c = await feed(edited_business_message=bmsg(10, mid, BOB, location={"latitude": 1.5, "longitude": 2.5}))
                assert not [x for x in c if x[0].startswith("Send")], "a moving live location is not an edit"
                await feed(edited_business_message=bmsg(10, mid, BOB, **body))
            c = await feed(deleted_business_messages={"business_connection_id": "c10", "chat": {"id": 77, "type": "private", "first_name": EVIL}, "message_ids": [mid]})
            out = [d for k, d in c if k.startswith("Send")]
            if not out:
                PROBLEMS.append(f"{label}: no notification")
            seen = " ".join(str(d.get("text") or "") + str(d.get("caption") or "") + rich_text((d.get("rich_message") or {}).get("blocks", [])) for d in out)
            if label not in ("nothing",) and "(пусто)" in seen:
                PROBLEMS.append(f"{label}: shown as empty")
            want = {"long text": "жизменил", "many lines": "строка 400", "photo, long caption": "изменил", "contact": "+7900", "poll": "Идём?", "venue": "Кафе"}.get(label)
            if want and want not in seen:
                PROBLEMS.append(f"{label}: the text is cut or lost, no {want!r} (rich={rich_on})")
            if label == "emoji only" and seen.count("😈") < 2030:
                PROBLEMS.append(f"{label}: cut to {seen.count('😈')} (rich={rich_on})")
            if label == "long text" and seen.count("ж") < 4080:
                PROBLEMS.append(f"{label}: cut to {seen.count('ж')} (rich={rich_on})")
            all_problems += problems(f"message: {label}, rich={rich_on}")
    session.refuse_rich = False
    ids = []
    for label, body in KINDS.items():
        ids.append(next(mids))
        await feed(business_message=bmsg(10, ids[-1], BOB, **body))
    await feed(deleted_business_messages={"business_connection_id": "c10", "chat": {"id": 77, "type": "private", "first_name": EVIL}, "message_ids": ids + [999999]})
    all_problems += problems("many deleted at once")

    # ---- a renamed person stays one chat ----
    for i, name in enumerate(["Старое имя"] * 12 + ["Новое имя"] * 12):
        await db.save_message(connection_id="c10", chat_id=555, message_id=5000 + i, chat_name=name, from_id=555, from_name=name,
                              date=now - 1000 + i, text="слово", media_kind=None, media_path=None)
    c = await press("yrc", 10)
    if str(c).count("yrh:555") != 1 or "Новое имя" not in str(c):
        PROBLEMS.append("a renamed person is listed twice or under the old name")
    if "Новое имя" not in str(await press("chat:555", 10)) or "Новое имя" not in str(await press("c:0", 10)):
        PROBLEMS.append("the chat screen shows the old name")
    all_problems += problems("renamed person")

    # ---- every button, starting from /start ----
    await db.set_referrer(4000, 10, now)
    await db.add_paid(10, 30, "ch<1>", 30, now)
    await db.set_free(55, True, EVIL)
    await db.top_join(10, "Ник один", now)
    await db.set_source(4242, "vk", now)
    await said(10, "/support")
    await said(10, "помогите")
    async with db.conn.execute("SELECT status FROM channel_posts") as cur:
        assert not await cur.fetchall()
    C.CHANNEL_DAYS[:] = [0, 2, 4]

    async def crawl(uid, state):
        seen, queue = set(), []

        def collect(calls):
            for _, d in calls:
                found = re.findall(r"'callback_data': '([^']*)'", str(d))
                queue.extend(x for x in found if x not in seen and x not in queue)

        collect(await said(uid, "/start"))
        queue += ["m", "chk", "exb", "spx", "chn", "topx", "sax", "noop"]
        while queue:
            data = queue.pop(0)
            if data in seen or data == "dly" or len(seen) > 400:
                continue
            seen.add(data)
            if data.startswith(("yr", "ach")):
                import bot.ui as U
                U._recap_last.clear()
            collect(await press(data, uid))
            all_problems.extend(problems(f"{state}: button {data}"))
            if data[:3] in ("s", "ach", "top", "sub", "yrc", "m", "ref", "h"):
                await press(data, uid, photo=True)
                all_problems.extend(problems(f"{state}: button {data} under a photo"))
        return seen

    await connect(99)
    for i in range(15):
        await feed(business_message=bmsg(99, 100 + i, BOB, text="слово 😈"))
    everything = set()
    for uid, state in ((20, "newcomer"), (10, "paid"), (99, "admin")):
        for rich_on in (True, False):
            session.refuse_rich = not rich_on
            got = await crawl(uid, f"{state}, rich={rich_on}")
            everything |= got
            print(f"crawl: {state}, rich={rich_on}: {len(got)} buttons", flush=True)
    session.refuse_rich = False
    await db.conn.execute("UPDATE access SET trial_until=1, paid_until=0 WHERE user_id=10")
    await db.conn.commit()
    await db.add_paid(10, 30, "auto1", 30, now, ("auto:10:1", now + 30 * 86400, True))
    everything |= await crawl(10, "auto-renewal")
    print(f"crawl: expired: {len(await crawl(10, 'expired'))} buttons")
    await press("dlq", 10)
    await press("dly", 10)
    await crawl(10, "after deleting the data")

    for text in ("/start", "/start ref_10", "/start ref_x", "/start src_a%20b", "/start " + "z" * 60, "/terms", "/paysupport", "/support", "/unknown", "просто текст",
                 "/addfriend", "/addfriend @someone @other", "/delfriend @someone", "/friends", "/refund", "/refund 10", "/refund 5", "/src", "/src vk", "/chatid"):
        for uid in (30, 99):
            await said(uid, text)
            all_problems.extend(problems(f"text {text!r} from {uid}"))
    for data in ("chat:abc", "x:1", "c:zz", "ci:1", "qi:", "iu:x", "yrh:x", "rt:9", "t:bad", "rq:x", "spa:x", "ul:x", "fd:x", "unknown", "cpP:nope"):
        await press(data, 99)
        all_problems.extend(p for p in problems(f"bad button {data}") if "ValueError" not in p)

    await db.close()
    must = {"adm", "ul:0", "pl", "src", "nk", "upd", "ch", "chp", "ex", "ach", "achc", "top", "topj", "yr", "yrc", "sub", "pay", "ar", "arx", "ref", "s", "il", "bk", "h", "sp", "of"}
    if must - everything:
        all_problems.append(f"no button leads to: {must - everything}")
    for x in all_problems:
        print("PROBLEM", x[:700])
    return len(all_problems)


if __name__ == "__main__":
    code = 1
    try:
        code = 1 if asyncio.run(main()) else 0
        print("ALL OK" if code == 0 else "FAILED")
    except BaseException:
        traceback.print_exc()
    finally:
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(code)
