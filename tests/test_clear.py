"""A cleared chat is always reported, once, with the saved correspondence attached.

Run:  python tests/test_clear.py
"""
import asyncio
import datetime
import itertools
import os
import sys
import tempfile
import time
import traceback

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
TMP = tempfile.mkdtemp()
os.environ.update(MEDIA_DIR=TMP + "/media", ADMIN_IDS="99", OFFER_URL="", SUPPORT_CHAT_ID="0")

from aiogram import Bot, Dispatcher  # noqa: E402
from aiogram.client.default import DefaultBotProperties  # noqa: E402
from aiogram.client.session.base import BaseSession  # noqa: E402
from aiogram.enums import ParseMode  # noqa: E402
from aiogram.types import Chat, Message, Update, User  # noqa: E402

import bot.main as M  # noqa: E402
from bot.db import DB  # noqa: E402
from bot.ui import register_middlewares  # noqa: E402
from bot.ui import router as ui_router  # noqa: E402

CALLS, MID = [], itertools.count(1000)


class FakeSession(BaseSession):
    async def close(self):
        pass

    async def stream_content(self, *a, **k):
        yield b""

    async def make_request(self, bot, method, timeout=None):
        name = type(method).__name__
        CALLS.append((name, method))
        if name == "GetMe":
            return User(id=1, is_bot=True, first_name="Bot", username="TestBot")
        return Message(message_id=next(MID), date=datetime.datetime.now(), chat=Chat(id=1, type="private")) if name.startswith("Send") else True


async def main():
    db = DB(TMP + "/bot.db")
    await db.open()
    bot = Bot("123:ABC", session=FakeSession(), default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher(db=db)
    dp.include_router(M.router)
    dp.include_router(ui_router)
    register_middlewares(dp)
    M.ach.DEBOUNCE = 9999
    M.CLEAR_WAIT = 0.1
    n, now = itertools.count(1), int(time.time())
    await db.upsert_connection("c", 10, 10, True)
    await db.start_trial(10, 3, now)

    async def save(chat, mids, own=False, text="привет"):
        for i in mids:
            await db.save_message(connection_id="c", chat_id=chat, message_id=i, chat_name="Аня", from_id=10 if own else chat,
                                  from_name="Я" if own else "Аня", date=now + i, text=f"{text} {i}", media_kind=None, media_path=None)

    async def delete(chat, *batches):
        CALLS.clear()
        for ids in batches:
            await dp.feed_update(bot, Update(update_id=next(n), deleted_business_messages={
                "business_connection_id": "c", "chat": {"id": chat, "type": "private", "first_name": "Аня <b>"}, "message_ids": list(ids)}))
        await asyncio.gather(*M._bg_tasks)
        return [m for k, m in CALLS if k == "SendDocument"], [m for k, m in CALLS if k in ("SendMessage", "SendRichMessage")]

    async def only_own_messages():
        await save(1, range(1, 6), own=True)
        docs, texts = await delete(1, range(1, 6))
        assert len(docs) == 1 and not texts, "nothing was said about it before"
        body = docs[0].document.data.decode()
        assert body.count("[удалено]") == 5 and "привет 5" in body and "Аня &lt;b&gt;: чат очищен" in docs[0].caption
        assert docs[0].reply_markup.inline_keyboard[0][0].callback_data == "chat:1"

    async def big_chat_in_several_updates():
        await save(2, range(1, 251))
        docs, texts = await delete(2, range(1, 101), range(101, 201), range(201, 301))
        assert len(docs) == 1 and "Удалено 300 сообщений" in docs[0].caption and "50 мне неизвестны" in docs[0].caption, docs
        assert docs[0].document.data.decode().count("\n") == 249

    async def part_of_a_chat_is_not_a_clearing():
        await save(3, range(1, 11))
        docs, texts = await delete(3, range(1, 9))
        assert not docs and len(texts) == 1
        docs, _ = await delete(3, [9, 10])
        assert not docs, "two messages are an ordinary deletion"

    async def everything_before_the_connection():
        docs, texts = await delete(4, range(1, 101), range(101, 151))
        assert not docs and len(texts) == 1 and "удалено 150 сообщений" in texts[0].text
        assert (await delete(4, range(200, 205))) == ([], []), "a few unknown ones are not worth it"

    async def settings_and_access():
        await save(5, range(1, 6))
        await db.toggle_setting(10, "notify_deleted")
        assert await delete(5, range(1, 6)) == ([], [])
        await db.toggle_setting(10, "notify_deleted")
        await db.set_ignored(10, 5, "x", True)
        assert await delete(5, range(1, 6)) == ([], [])
        await db.conn.execute("UPDATE access SET trial_until=1")
        await db.conn.commit()
        await save(6, range(1, 6))
        docs, texts = await delete(6, range(1, 6))
        assert not docs and len(texts) == 1 and "🔒" in texts[0].text
        assert not M._clearing

    failed = 0
    for check in (only_own_messages, big_chat_in_several_updates, part_of_a_chat_is_not_a_clearing, everything_before_the_connection, settings_and_access):
        try:
            await check()
            print(f"clear: {check.__name__}: ok", flush=True)
        except Exception as e:
            failed += 1
            print(f"clear: {check.__name__}: FAILED {type(e).__name__}: {str(e)[:400]}", flush=True)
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
