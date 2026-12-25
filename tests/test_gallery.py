"""'Photos and files' of a chat: everything arrives once, in albums, page by page, only to the owner.

Run:  python tests/test_gallery.py
"""
import asyncio
import datetime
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
from aiogram.exceptions import TelegramBadRequest  # noqa: E402
from aiogram.types import Chat, FSInputFile, Message, Update, User  # noqa: E402

import bot.main as M  # noqa: E402
from bot import gallery  # noqa: E402
from bot.db import DB  # noqa: E402
from bot.ui import register_middlewares  # noqa: E402
from bot.ui import router as ui_router  # noqa: E402

CALLS, MID, BAD = [], itertools.count(1000), set()
now = int(time.time())


def ident(x):
    return Path(x.path).name if isinstance(x, FSInputFile) else x


class FakeSession(BaseSession):
    async def close(self):
        pass

    async def stream_content(self, *a, **k):
        yield b""

    async def make_request(self, bot, method, timeout=None):
        name = type(method).__name__
        if name == "SendMediaGroup":
            got = [ident(m.media) for m in method.media]
            assert 2 <= len(got) <= 10 and all(len(m.caption) <= 1024 for m in method.media)
        elif name.startswith("Send") and name != "SendMessage":
            got = [ident(getattr(method, name[4:].lower() if name != "SendVideoNote" else "video_note"))]
        else:
            got = []
        if BAD & set(got):
            CALLS.append(("refused", got, method))
            raise TelegramBadRequest(method=method, message="wrong file identifier")
        CALLS.append((name, got, method))
        if name == "GetMe":
            return User(id=1, is_bot=True, first_name="Bot", username="TestBot")
        m = Message(message_id=next(MID), date=datetime.datetime.now(), chat=Chat(id=1, type="private"))
        return [m] if name == "SendMediaGroup" else m if name.startswith(("Send", "Edit")) else True


async def main():
    db = DB(TMP + "/bot.db")
    await db.open()
    bot = Bot("123:ABC", session=FakeSession(), default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher(db=db)
    dp.include_router(M.router)
    dp.include_router(ui_router)
    register_middlewares(dp)
    M.ach.DEBOUNCE = 9999
    n = itertools.count(1)

    async def press(data, uid=10):
        CALLS.clear()
        await dp.feed_update(bot, Update(update_id=next(n), callback_query={
            "id": "q", "from": {"id": uid, "is_bot": False, "first_name": "U"}, "chat_instance": "x", "data": data,
            "message": {"message_id": 3, "date": 1, "chat": {"id": uid, "type": "private"}, "text": "m"}}))
        return [f for k, got, _ in CALLS if k.startswith("Send") for f in got]

    def next_button():
        kb = [m for k, _, m in CALLS if k == "SendMessage"][-1].reply_markup.inline_keyboard
        return next((b.callback_data for row in kb for b in row if b.callback_data.startswith("md:")), None)

    async def add(mid, kind, text=None, path=None, file_id="id", uid=10, own=False, date=None):
        await db.save_message(connection_id=f"c{uid}", chat_id=77, message_id=mid, chat_name="Аня", from_id=uid if own else 77,
                              from_name="Аня <b> (@anya)", date=date or now - 5000 + mid, text=text, media_kind=kind, media_path=path,
                              media_file_id=f"{file_id}{mid}" if file_id else None)

    for uid in (10, 11):
        await db.upsert_connection(f"c{uid}", uid, uid, True)
        await db.start_trial(uid, 3, now)

    async def no_button_without_files():
        await add(1, None, "hi")
        await add(2, "sticker")
        await press("chat:77")
        assert "md:77" not in str(CALLS)
        assert not await press("md:77") and "больше нет" in str(CALLS)

    async def everything_once_in_pages():
        kinds = ["photo", "video", "document", "audio", "voice", "video_note", "animation"]
        want = []
        for i in range(47):  # several files have the same second
            await add(100 + i, kinds[i % 7] if i % 2 else "photo", "подпись <i>" if i % 5 == 0 else None, date=now - 1000 + i // 3)
            want.append(f"id{100 + i}")
        await add(900, "photo", uid=11, file_id="FOREIGN")
        await press("chat:77")
        assert "Фото и файлы · 47" in str(CALLS) and "md:77" in str(CALLS)
        got, data, pages = [], "md:77", []
        while data:
            page = await press(data)
            assert any(k == "AnswerCallbackQuery" for k, *_ in CALLS)
            got += page
            pages.append(len(page))
            data = next_button()
        assert pages == [20, 20, 7] and sorted(got) == sorted(want), (pages, len(got))
        assert "FOREIGN" not in str(got) and set(want[-20:]) == set(await press("md:77")), "the newest go first"
        assert [k for k, *_ in CALLS].count("SendMediaGroup") >= 1
        assert "<b>Аня &lt;b&gt;</b> · " in str(CALLS) and "&lt;i&gt;" in str(CALLS)

    async def captions():
        await add(500, "photo", "ж" * 1000, own=True)
        await db.mark_deleted("c10", 77, [500])
        r = await db.get_message("c10", 77, 500)
        c = gallery.caption(r, 10, now)
        assert c.startswith("<b>Вы</b>") and "🗑 удалено" in c and len(c) < 1024

    async def one_bad_file_does_not_spoil_the_rest():
        BAD.add("id146")
        got = await press("md:77")
        BAD.clear()
        assert len(got) == 19 and len(set(got)) == 19 and "Не удалось отправить: 1" in str(CALLS), got

    async def local_copy_first_and_size_limit():
        big = []
        for i in range(4):
            p = Path(TMP, f"big{i}.mp4")
            with open(p, "wb") as f:
                f.truncate(20 * 1024 * 1024)
            big.append({"media_kind": "video", "media_path": str(p), "media_file_id": "x"})
        assert [len(a) for a in gallery.albums(big)] == [2, 2]
        await add(600, "photo", path=TMP + "/big0.mp4", date=now)
        await add(601, "photo", path=TMP + "/deleted-by-retention.jpg", date=now)
        got = await press("md:77")
        assert "big0.mp4" in got and "id601" in got

    async def only_with_access_and_no_double_press():
        await asyncio.gather(*(dp.feed_update(bot, Update(update_id=next(n), callback_query={
            "id": "q", "from": {"id": 10, "is_bot": False, "first_name": "U"}, "chat_instance": "x", "data": "md:77",
            "message": {"message_id": 3, "date": 1, "chat": {"id": 10, "type": "private"}, "text": "m"}})) for _ in range(2)))
        assert "уже отправляются" in str(CALLS)
        for bad in ("md:", "md:x", "md:77:1", "md:77:1:2:3"):
            await press(bad)
        assert not await press("md:77", 12)
        await db.conn.execute("UPDATE access SET trial_until=1")
        await db.conn.commit()
        assert not await press("md:77") and "доступны по подписке" in str(CALLS)

    failed = 0
    for check in (no_button_without_files, everything_once_in_pages, captions, one_bad_file_does_not_spoil_the_rest,
                  local_copy_first_and_size_limit, only_with_access_and_no_double_press):
        try:
            await check()
            print(f"gallery: {check.__name__}: ok", flush=True)
        except Exception as e:
            failed += 1
            print(f"gallery: {check.__name__}: FAILED {type(e).__name__}: {str(e)[:500]}", flush=True)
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
