"""New names and profile photos are noticed without any message, once, and only by those who should know.

Run:  python tests/test_people.py
"""
import asyncio
import datetime
import io
import itertools
import os
import sys
import tempfile
import time
import traceback
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
TMP = tempfile.mkdtemp()
os.environ.update(MEDIA_DIR=TMP + "/media", ADMIN_IDS="99", OFFER_URL="", SUPPORT_CHAT_ID="0")

from aiogram import Bot, Dispatcher  # noqa: E402
from aiogram.client.default import DefaultBotProperties  # noqa: E402
from aiogram.client.session.base import BaseSession  # noqa: E402
from aiogram.enums import ParseMode  # noqa: E402
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter  # noqa: E402
from aiogram.types import Chat, ChatFullInfo, ChatPhoto, File, Message, PhotoSize, Update, User, UserProfilePhotos  # noqa: E402
from PIL import Image  # noqa: E402

import bot.main as M  # noqa: E402
from bot import people  # noqa: E402
from bot.db import DB  # noqa: E402
from bot.storage import cleanup_media  # noqa: E402
from bot.ui import register_middlewares  # noqa: E402
from bot.ui import router as ui_router  # noqa: E402

CALLS, MID, FAIL, WORLD = [], itertools.count(1000), {}, {}
DAY = 86400


def jpeg(color):
    buf = io.BytesIO()
    Image.new("RGB", (640, 640), color).save(buf, "JPEG")
    return buf.getvalue()


class FakeSession(BaseSession):
    async def close(self):
        pass

    async def stream_content(self, url, *a, **k):
        if "download" in FAIL:
            raise OSError("network")
        yield jpeg(url.rsplit("/", 1)[1])

    async def make_request(self, bot, method, timeout=None):
        name, d = type(method).__name__, method.model_dump(exclude_none=True)
        CALLS.append((name, d))
        if name in FAIL:
            raise FAIL[name](method)
        if name == "GetChat":
            p = WORLD[d["chat_id"]]
            photo = ChatPhoto(small_file_id="s", small_file_unique_id="s", big_file_id=p["photo"], big_file_unique_id="u" + p["photo"]) if p.get("photo") else None
            return ChatFullInfo(id=d["chat_id"], type="private", first_name=p["name"], username=p.get("username"), photo=photo, accent_color_id=1,
                                max_reaction_count=1, accepted_gift_types={"unlimited_gifts": True, "limited_gifts": True, "unique_gifts": True,
                                                                          "premium_subscription": True, "gifts_from_channels": True})
        if name == "GetUserProfilePhotos":
            p = WORLD[d["user_id"]]
            if p.get("unhide"):
                FAIL.pop("GetChat", None)
            ph = [[PhotoSize(file_id=p["photo"], file_unique_id="x" + p["photo"], width=9, height=9)]] if p.get("photo") else []
            return UserProfilePhotos(total_count=len(ph), photos=ph)
        if name == "GetFile":
            return File(file_id=d["file_id"], file_unique_id="u", file_size=10, file_path=d["file_id"])
        if name == "GetMe":
            return User(id=1, is_bot=True, first_name="Bot", username="TestBot")
        if name.startswith("Send") or name.startswith("Edit"):
            return Message(message_id=next(MID), date=datetime.datetime.now(), chat=Chat(id=1, type="private"))
        return True


def calls(name):
    return [d for n, d in CALLS if n == name]


async def main():
    db = DB(TMP + "/bot.db")
    await db.open()
    bot = Bot("123:ABC", session=FakeSession(), default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher(db=db)
    dp.include_router(M.router)
    dp.include_router(ui_router)
    register_middlewares(dp)
    M.ach.DEBOUNCE = 9999
    n, mids = itertools.count(1), itertools.count(1)
    now = int(time.time())

    async def feed(**kw):
        CALLS.clear()
        await dp.feed_update(bot, Update(update_id=next(n), **kw))
        return str(CALLS)

    async def press(data, uid):
        return await feed(callback_query={"id": "q", "from": {"id": uid, "is_bot": False, "first_name": "U"}, "chat_instance": "x", "data": data,
                                          "message": {"message_id": 3, "date": 1, "chat": {"id": uid, "type": "private"}, "text": "m"}})

    async def says(uid, chat_id):
        p = WORLD[chat_id]
        who = {"id": chat_id, "first_name": p["name"], **({"username": p["username"]} if p.get("username") else {})}
        return await feed(business_message={"business_connection_id": f"c{uid}", "message_id": next(mids), "date": now, "text": "hi",
                                            "chat": {**who, "type": "private"}, "from": {**who, "is_bot": False}})

    async def look():
        """Half an hour later."""
        await db.conn.execute("UPDATE people SET checked=0")
        await db.conn.commit()
        CALLS.clear()
        await people.people_tick(bot, db, 0)
        return [(k, d) for k, d in CALLS if k.startswith("Send")]

    async def new_day():
        people._photo_notices.clear()
        await db.conn.execute("UPDATE renames SET ts=ts-90000")
        await db.conn.commit()

    for uid in (10, 11):
        await feed(business_connection={"id": f"c{uid}", "user": {"id": uid, "is_bot": False, "first_name": "U"}, "user_chat_id": uid, "date": 1,
                                        "rights": {}, "is_enabled": True})
    WORLD[77] = {"name": "Аня <b>", "username": "anya", "photo": "red"}

    async def first_look_is_silent():
        await says(10, 77)
        await says(11, 77)
        assert not await look() and len(calls("GetChat")) == 1, "one request for both owners"
        assert len(calls("GetFile")) == 1
        assert not await look() and not calls("GetFile")

    async def new_name_without_a_message():
        WORLD[77]["name"] = "Анна"
        out = await look()
        assert sorted(d["chat_id"] for _, d in out) == [10, 11] and "Аня <b> теперь Анна" in str(out), out
        assert not await look()
        assert "Send" not in await says(10, 77), "the message must not repeat it"

    async def new_photo():
        WORLD[77]["photo"] = "blue"
        out = await look()
        assert [k for k, _ in out] == ["SendPhoto"] * 2 and "Анна: новая аватарка" in out[0][1]["caption"], out
        pic = Image.open(io.BytesIO(out[0][1]["photo"].data if hasattr(out[0][1]["photo"], "data") else out[0][1]["photo"]["data"]))
        r, b = pic.getpixel((340, 420)), pic.getpixel((940, 420))
        assert pic.size == (1280, 760) and r[0] > 200 and r[2] < 50 and b[2] > 200 and b[0] < 50, (r, b)
        assert not await look()

    async def download_failure_is_tried_again():
        await new_day()
        WORLD[77]["photo"] = "green"
        FAIL["download"] = 1
        assert not await look()
        del FAIL["download"]
        assert len(await look()) == 2

    async def photo_removed_and_returned():
        await new_day()
        WORLD[77]["photo"] = None
        assert not await look(), "once may be a hiccup"
        WORLD[77]["photo"] = "green"
        assert not await look()
        WORLD[77]["photo"] = None
        assert not await look()
        out = await look()
        assert len(out) == 2 and "аватарки больше нет" in str(out) and out[0][0] == "SendPhoto", "with the old photo"
        assert not await look()
        WORLD[77]["photo"] = "white"
        assert "появилась аватарка" in str(await look())

    async def at_most_three_a_day():
        await new_day()
        total = 0
        for c in ("red", "blue", "green", "white", "red", "blue"):
            WORLD[77]["photo"] = c
            total += len(await look())
        assert total == 6, total  # 3 for each of the two

    async def switched_off_ignored_or_unpaid():
        await new_day()
        await press("t:notify_photo", 10)
        WORLD[77]["photo"] = "white"
        assert [d["chat_id"] for _, d in await look()] == [11]
        await press("t:notify_photo", 10)
        await db.set_ignored(11, 77, "x", True)
        WORLD[77]["photo"] = "red"
        assert [d["chat_id"] for _, d in await look()] == [10]
        await db.conn.execute("UPDATE access SET trial_until=1")
        await db.conn.commit()
        WORLD[77]["photo"] = "blue"
        assert not await look() and not calls("GetChat"), "nobody to tell: no request"
        await db.conn.execute("UPDATE access SET trial_until=?", (now + 9 * DAY,))
        await db.conn.commit()
        await db.set_ignored(11, 77, "x", False)
        await look()

    async def careful_with_telegram():
        assert await people.people_tick(bot, db, 0) == 0, "not more often than every half an hour"
        await db.conn.execute("UPDATE people SET checked=0")
        FAIL["GetChat"] = lambda m: TelegramRetryAfter(method=m, message="flood", retry_after=30)
        try:
            await people.people_tick(bot, db, 0)
            raise RuntimeError("must stop")
        except TelegramRetryAfter:
            pass
        assert await db.people_due(now - 1) == [77], "not forgotten"
        no = lambda m: TelegramBadRequest(method=m, message="chat not found")  # noqa: E731
        FAIL.update(GetChat=no, GetUserProfilePhotos=no)
        assert not await look()
        assert await db.people_due(now + 3600) == [], "tomorrow"
        await says(10, 77)
        assert await db.people_due(now + 3600) == [77], "has written: another chance"
        await look()
        await says(10, 77)
        assert await db.people_due(now + 3600) == [], "but not on every message"
        FAIL.clear()

    async def people_shown_only_by_photos():
        await new_day()
        await look()
        no = lambda m: TelegramBadRequest(method=m, message="chat not found")  # noqa: E731
        FAIL["GetChat"] = no
        assert not await look(), "another numbering is not a new photo"
        WORLD[77]["photo"] = "red" if WORLD[77]["photo"] != "red" else "blue"
        out = await look()
        assert len(out) == 2 and "новая аватарка" in out[0][1]["caption"], out
        photo, WORLD[77]["photo"] = WORLD[77]["photo"], None
        assert not await look() and not await look(), "an empty answer proves nothing"
        WORLD[77].update(photo=photo, unhide=True, name="Анюта")
        assert "теперь Анюта" in str(await look()) and "GetChat" not in FAIL, "the photos request opened the person"
        WORLD[77].update(unhide=False, name="Анна")
        await look()

    async def deleted_account():
        WORLD[77].update(name="", photo=None)
        assert not await look() and not await look(), "a deleted account"
        WORLD[77].update(name="Анна", photo="blue")

    async def files():
        saved = Path(TMP, "media/c10/avatars/77.jpg")
        os.utime(saved, (1, 1))
        await look()
        await cleanup_media(db)
        assert saved.exists(), "the cleanup of old media must leave current photos"
        await press("dly", 10)
        assert not saved.exists() and Path(TMP, "media/c11/avatars/77.jpg").exists()
        assert [r["user_id"] for r in await db.person_owners(77)] == [11]

    async def people_from_old_messages():
        WORLD[78] = {"name": "Старый", "username": "old", "photo": "red"}
        await says(10, 78)
        await db.conn.execute("DELETE FROM people")
        await db.conn.commit()
        await db.seed_people(now - 30 * DAY)
        assert not await look(), "nothing to compare with yet"
        WORLD[78]["username"] = "new"
        out = await look()
        assert [d["chat_id"] for _, d in out] == [10] and "сменился ник" in str(out), out

    failed = 0
    for check in (first_look_is_silent, new_name_without_a_message, new_photo, download_failure_is_tried_again, photo_removed_and_returned,
                  at_most_three_a_day, switched_off_ignored_or_unpaid, careful_with_telegram, people_shown_only_by_photos, deleted_account, files, people_from_old_messages):
        try:
            await check()
            print(f"people: {check.__name__}: ok", flush=True)
        except Exception as e:
            failed += 1
            print(f"people: {check.__name__}: FAILED {type(e).__name__}: {str(e)[:500]}", flush=True)
            traceback.print_exc()
    await db.close()
    return failed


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
