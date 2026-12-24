"""Safety checks: private data stays private, payments are never lost, updates are saved in order, admin-only stays admin-only.

Run:  python tests/test_audit.py
"""
import asyncio
import datetime
import gzip
import itertools
import os
import sqlite3
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
TMP = tempfile.mkdtemp()
os.environ.update(MEDIA_DIR=TMP + "/media", ADMIN_IDS="99", OFFER_URL="", SUPPORT_CHAT_ID="0", CHANNEL_ID="@test_channel")

from aiogram import Bot, Dispatcher  # noqa: E402
from aiogram.client.default import DefaultBotProperties  # noqa: E402
from aiogram.client.session.base import BaseSession  # noqa: E402
from aiogram.enums import ParseMode  # noqa: E402
from aiogram.exceptions import TelegramBadRequest, TelegramMigrateToChat  # noqa: E402
from aiogram.types import Chat, File, Message, Update, User  # noqa: E402

import bot.backup as B  # noqa: E402
import bot.main as M  # noqa: E402
import bot.updater as Up  # noqa: E402
from bot.db import DB  # noqa: E402
from bot.safe import safe  # noqa: E402
from bot.ui import register_middlewares  # noqa: E402
from bot.ui import router as ui_router  # noqa: E402

CALLS, MID, DOCS = [], itertools.count(1000), []
FAIL = {}  # method name -> exception text


class FakeSession(BaseSession):
    async def close(self):
        pass

    async def stream_content(self, *a, **k):
        await asyncio.sleep(HOLD["download"])
        yield b"jpegdata"

    async def make_request(self, bot, method, timeout=None):
        name = type(method).__name__
        d = method.model_dump(exclude_none=True)
        CALLS.append((name, d))
        if name in FAIL:
            raise TelegramBadRequest(method=method, message=FAIL[name])
        if name == "SendDocument" and hasattr(method.document, "path"):
            DOCS.append((method.chat_id, Path(method.document.path).read_bytes()))
        if name == "GetFile":
            return File(file_id=d["file_id"], file_unique_id="u", file_size=10, file_path="photos/x.jpg")
        if name == "GetMe":
            return User(id=1, is_bot=True, first_name="Bot", username="TestBot")
        if name.startswith("Send") or name.startswith("Edit"):
            cid = d.get("chat_id") if isinstance(d.get("chat_id"), int) else 1
            return Message(message_id=next(MID), date=datetime.datetime.now(), chat=Chat(id=cid, type="private"))
        return True


HOLD = {"download": 0}
ME = {"id": 10, "is_bot": False, "first_name": "Owner", "username": "owner_nick"}
EVE = {"id": 20, "is_bot": False, "first_name": "EveSecretName", "username": "eve_secret"}
BOB = {"id": 77, "is_bot": False, "first_name": "Bob"}
CH = {"id": 77, "type": "private", "first_name": "Bob"}
PHOTO = [{"file_id": "F1", "file_unique_id": "f1", "width": 9, "height": 9, "file_size": 100}]
BIG = {"file_id": "BIG1", "file_unique_id": "b1", "width": 9, "height": 9, "duration": 9, "file_size": 50 * 1024 * 1024}


def sent(name, chat=None):
    return [d for n, d in CALLS if n == name and (chat is None or d.get("chat_id") == chat)]


def bmsg(mid, frm, text=None, cid="c1", **extra):
    m = {"business_connection_id": cid, "message_id": mid, "date": int(time.time()), "chat": CH, "from": frm}
    if text is not None:
        m["text"] = text
    return {**m, **extra}


async def main():
    db = DB(TMP + "/bot.db")
    await db.open()
    bot = Bot("123:ABC", session=FakeSession(), default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher(db=db)
    dp.include_router(M.router)
    dp.include_router(ui_router)
    dp.errors.register(M.on_error)
    register_middlewares(dp)
    M.ach.DEBOUNCE = 9999  # achievement cards arrive in the background and would mix with the checks
    n = itertools.count(1)
    now = int(time.time())

    async def feed(**kw):
        CALLS.clear()
        await dp.feed_update(bot, Update(update_id=next(n), **kw))

    async def feed_batch(*updates):
        """Like polling after a restart: every update of the batch is handled in its own task."""
        CALLS.clear()
        await asyncio.gather(*[asyncio.create_task(dp.feed_update(bot, Update(update_id=next(n), **kw))) for kw in updates])

    async def press(data, frm=ME):
        await feed(callback_query={"id": "q", "from": frm, "chat_instance": "x", "data": data, "message": {
            "message_id": 3, "date": 1, "chat": {"id": frm["id"], "type": "private"}, "text": "m"}})

    def private(frm, **extra):
        return {"message_id": next(MID), "date": now, "chat": {"id": frm["id"], "type": "private", "first_name": "x"}, "from": frm, **extra}

    def pay(charge):
        return private(ME, successful_payment={"currency": "XTR", "total_amount": 30, "invoice_payload": "sub:30",
                                               "telegram_payment_charge_id": charge, "provider_payment_charge_id": ""})

    for cid, u in (("c1", ME), ("c2", EVE)):
        await feed(business_connection={"id": cid, "user": u, "user_chat_id": u["id"], "date": 1, "rights": {}, "is_enabled": True})
        await feed(business_message=bmsg(1, BOB, f"text of {cid}", cid=cid))

    async def backup_is_private():
        await db.add_paid(20, 30, "charge_eve_secret", 30, now)
        await db.top_join(20, "EveSecretTop", now)
        await db.top_join(10, "MyTopNick", now)
        await db.set_referrer(20, 10, now)
        await db.set_source(4242, "secret_ad", now)
        await db.ticket_open(20, now)
        await db.add_pending("friend_secret")
        await db.kv_set("some_secret_key", "1")
        await db.set_ignored(10, 555, "MyIgnored", True)
        await db.set_ignored(20, 556, "EveSecretIgnored", True)
        with tempfile.TemporaryDirectory() as d:
            raw = gzip.decompress(Path(B._make_user_backup(db.path, 10, d)).read_bytes())
        for mine in (b"text of c1", b"MyTopNick", b"MyIgnored", b"owner_nick"):
            assert mine in raw, f"own data is missing: {mine}"
        for other in (b"text of c2", b"EveSecret", b"eve_secret", b"secret_ad", b"friend_secret", b"some_secret_key"):
            assert other not in raw, f"someone else's data in a personal backup: {other}"
        p = Path(TMP) / "check.db"
        p.write_bytes(raw)
        c = sqlite3.connect(p)
        assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        for (t,) in c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
            cols = [r[1] for r in c.execute(f"PRAGMA table_info({t})")]
            if "user_id" in cols:
                assert {r[0] for r in c.execute(f"SELECT DISTINCT user_id FROM {t}")} <= {10}, t
        c.close()

    async def payment_while_entering_a_nick():
        before = (await db.get_access(10))["paid_until"]
        await press("topj")
        await feed(message=pay("nick_state"))
        assert (await db.get_access(10))["paid_until"] > before, "the payment was swallowed by the nickname dialog"
        after = (await db.get_access(10))["paid_until"]
        await feed(message=pay("nick_state"))
        assert (await db.get_access(10))["paid_until"] == after, "a repeated update must not add days twice"
        await press("topx")

    async def paid_days_are_added_to_the_trial():
        await db.start_trial(31, 3, now)
        until = await db.add_paid(31, 30, "trial_pay", 30, now)
        assert until == now + 33 * 86400, (until - now) / 86400

    async def failed_payment_is_reported():
        real = db.add_paid

        async def broken(*a, **k):
            raise sqlite3.OperationalError("database is locked")

        db.add_paid = broken
        try:
            await feed(message=pay("lost_charge"))
        finally:
            db.add_paid = real
        assert any("lost_charge" in str(d) for d in sent("SendMessage", 99)), "the admin must learn about a payment that failed to save"

    async def refund_already_done_in_telegram():
        await db.add_paid(10, 30, "refund_me", 30, now)
        pid = next(p["id"] for p in await db.recent_payments(50) if p["charge_id"] == "refund_me")
        FAIL["RefundStarPayment"] = "Bad Request: CHARGE_ALREADY_REFUNDED"
        try:
            await press(f"ry:{pid}", {"id": 99, "is_bot": False, "first_name": "Admin"})
        finally:
            FAIL.clear()
        assert (await db.payment_by_id(pid))["refunded_at"], "stays 'not refunded' forever"

    async def order_after_restart():
        for i in range(20):
            a, b = 100 + 2 * i, 101 + 2 * i
            await feed_batch(
                {"business_message": bmsg(a, BOB, photo=PHOTO, caption="first")},
                {"deleted_business_messages": {"business_connection_id": "c1", "chat": CH, "message_ids": [a]}},
                {"business_message": bmsg(b, BOB, photo=PHOTO, caption="before")},
                {"edited_business_message": bmsg(b, BOB, photo=PHOTO, caption="after")})
            row = await db.get_message("c1", 77, a)
            assert row and row["deleted"] == 1, "a message deleted right after sending is not marked as deleted"
            row = await db.get_message("c1", 77, b)
            assert row["text"] == "after" and row["edited"] == 1, dict(row)

    async def reply_to_an_ordinary_big_video():
        await feed(business_message=bmsg(200, BOB, video=BIG))
        await feed(business_message=bmsg(201, ME, "ok", reply_to_message={
            "message_id": 200, "date": now, "chat": CH, "from": BOB, "video": BIG}))
        assert not sent("SendVideo", 10), "an ordinary video must not come back on every reply"

    async def delete_data_removes_files_too():
        HOLD["download"] = 0.3
        try:
            await feed(business_message=bmsg(300, EVE, photo=PHOTO, cid="c2"))
            await press("dly", EVE)
            await asyncio.sleep(0.6)
        finally:
            HOLD["download"] = 0
        left = [str(p) for p in Path(TMP, "media", "c2").rglob("*") if p.is_file()]
        assert not left, f"files left after deleting the data: {left}"
        assert await db.get_message("c1", 77, 1), "another user's data must stay"

    async def big_backup_warns_once_a_day():
        B.TG_LIMIT, limit = 1, B.TG_LIMIT
        try:
            await db.toggle_setting(10, "backup_daily")
            CALLS.clear()
            for hour in range(3):
                await B.backup_tick(bot, db, now + 90000 + hour * 3600) if hasattr(B, "backup_tick") else await _old_tick(hour)
            assert len(sent("SendMessage", 10)) == 1 and len(sent("SendMessage", 99)) == 1, (len(sent("SendMessage", 10)), len(sent("SendMessage", 99)))
            await B.backup_tick(bot, db, now + 90000 + 86400)
            assert len(sent("SendMessage", 10)) == 2
        finally:
            B.TG_LIMIT = limit

    async def _old_tick(hour):
        t = now + 90000 + hour * 3600
        for uid in await db.due_backups(t):
            await B.send_backup(bot, db, uid)
        await B.full_backup_tick(bot, db, t)

    async def saving_works_during_a_backup():
        """A long read of the database (a backup) must not make the bot lose messages."""
        started, stop = threading.Event(), threading.Event()

        def reader():
            c = sqlite3.connect(db.path)
            cur = c.execute("BEGIN")
            cur = c.execute("SELECT * FROM messages")
            cur.fetchone()
            started.set()
            stop.wait(20)
            c.close()

        th = threading.Thread(target=reader)
        th.start()
        started.wait()
        t = time.time()
        try:
            await asyncio.wait_for(feed(business_message=bmsg(400, BOB, "during a backup")), 15)
        finally:
            stop.set()
            th.join()
        assert await db.get_message("c1", 77, 400), "the message was lost: database is locked"
        assert time.time() - t < 2, f"waited {time.time() - t:.1f}s"

    async def nick_conflict_keeps_other_writes():
        await db.conn.execute("INSERT INTO kv VALUES ('half_done', '1')")  # someone else's write, not committed yet
        assert not await db.top_join(55, "EveSecretTop", now)
        assert await db.kv_get("half_done") == "1", "a taken nickname rolled back another user's write"

    async def safe_never_raises():
        async def migrate():
            raise TelegramMigrateToChat(method=None, message="upgraded", migrate_to_chat_id=5)

        assert await safe(migrate) is None

    async def admin_only():
        async def remote():
            return {"version": "SECRETVER", "sha": None, "message": None, "date": None}

        async def forbidden(*a, **k):
            raise AssertionError("self-update started by a stranger")

        Up.remote_info, Up.download_and_apply = remote, forbidden
        for data in ("adm", "ul:0", "pl", "src", "nk", "nkr:20", "fbk", "mcl", "lg:300", "lg:err", "upd", "updy", "upa", "ch", "chp", "cpv:0",
                     "cpp:x", "cpd:x", "cpP:x", "cpD:x", "ex", "exb", "fd:20", "rq:1", "ry:1", "spa:20"):
            await press(data)
            bad = [c for c in CALLS if c[0] not in ("AnswerCallbackQuery",) and c[0] != "GetMe"]
            assert not bad, (data, bad)
        assert await db.top_nick(20) == "EveSecretTop"
        for text in ("/addfriend @owner_nick", "/refund 20", "/friends", "/src x"):
            await feed(message=private(ME, text=text, entities=[{"type": "bot_command", "offset": 0, "length": len(text.split()[0])}]))
            assert not (await db.get_access(10))["free"] and "EveSecret" not in str(CALLS) and "src_x" not in str(CALLS), (text, CALLS)

    async def only_own_chats():
        await feed(business_message=bmsg(900, BOB, "private of eve", cid="c2", chat={"id": 888, "type": "private", "first_name": "EveFriend"}))
        for data in ("chat:888", "x:888:all", "x:888:del", "ci:888:1", "qi:888:0", "yrh:888"):
            await press(data)
            assert "private of eve" not in str(CALLS) and "EveFriend" not in str(CALLS), (data, CALLS)

    async def achievement_numbers():
        rows = [("c9", 1, i, "x", 90 if i % 3 == 0 else 5, "x", 1000 + i, "t", k, int(i % 2 == 0), int(i % 4 == 0))
                for i, k in enumerate([None, "photo", "voice", "video", "video_note", "sticker", "document", None, "photo", "photo", "voice", "video"])]
        await db.upsert_connection("c9", 90, 90, True)
        await db.conn.executemany("INSERT INTO messages (connection_id,chat_id,message_id,chat_name,from_id,from_name,date,text,media_kind,"
                                  "deleted,edited) VALUES (?,?,?,?,?,?,?,?,?,?,?)", rows)
        for mid in (1, 1, 1, 3):  # 3 is the user's own message
            await db.mark_edited("c9", 1, mid, "old", now)
        m = await db.ach_metrics(90)
        theirs = [r for r in rows if r[4] != 90 and r[9]]
        assert m["saved"] == 12 and m["own"] == 4 and m["chats"] == 1 and m["first"] == 1000, m
        assert m["caught_del"] == len(theirs) and m["edits"] == 3 and m["mind"] == 1, m
        assert m["caught_media"] == sum(r[8] in ("photo", "video", "document", "animation") for r in theirs), m
        assert m["caught_voice"] == sum(r[8] in ("voice", "video_note") for r in theirs), m
        empty = await db.ach_metrics(12345)
        assert empty["saved"] == empty["own"] == empty["caught_del"] == empty["chats"] == 0 and empty["first"] is None, empty

    async def a_deletion_is_checked_sooner_than_messages():
        seen, real = [], M.ach.evaluate

        async def fake(bot_, db_, uid, now_=None):
            seen.append(uid)

        M.ach.evaluate = fake
        try:
            M.ach.request_check(bot, db, 1234, 0.6)
            M.ach.request_check(bot, db, 1234, 0.1)
            M.ach.request_check(bot, db, 1234, 0.3)
            await asyncio.sleep(0.3)
            assert seen == [1234], seen
            await asyncio.sleep(0.6)
            assert seen == [1234], "one check, not three"
            M.ach.request_check(bot, db, 1234, 0.05)
            await asyncio.sleep(0.2)
            assert seen == [1234, 1234], "the next event is checked again"
        finally:
            M.ach.evaluate = real

    async def disk_alert():
        from bot.storage import disk_level

        G, M_ = 1024 ** 3, 1024 ** 2

        def rep(free=50 * G, used=0, quota=0):
            r = {"bot": used, "db": 0, "media": used, "logs": 0, "disk_free": free, "disk_used": 0, "disk_total": 100 * G}
            return {**r, "quota": quota} if quota else r

        assert disk_level(rep()) == (0, 50 * G) and disk_level(rep(free=900 * M_))[0] == 1 and disk_level(rep(free=100 * M_))[0] == 2
        assert disk_level(rep(used=8 * G, quota=10 * G))[0] == 0
        assert disk_level(rep(used=int(9.2 * G), quota=10 * G))[0] == 1 and disk_level(rep(used=11 * G, quota=10 * G)) == (2, 0)

        async def tick(hours, **kw):
            CALLS.clear()
            told = await B.disk_tick(bot, db, now + hours * 3600, rep(**kw))
            assert told == bool(sent("SendMessage", 99)) and not sent("SendMessage", 10), CALLS
            return told

        assert not await tick(0) and await tick(1, free=900 * M_) and not await tick(2, free=900 * M_), "once a day"
        assert await tick(3, free=100 * M_) and "🚨" in sent("SendMessage", 99)[0]["text"], "critical: at once"
        assert not await tick(4, free=900 * M_) and await tick(28, free=100 * M_)
        assert not await tick(29) and await tick(30, free=900 * M_), "news again after the space was back"
        await B.disk_tick(bot, db)  # the real disk: must not fail

    async def new_year_without_a_subscription():
        eve = int(datetime.datetime(2027, 1, 1, 12, tzinfo=datetime.timezone.utc).timestamp())
        await db.upsert_connection("c60", 60, 60, True)
        await db.start_trial(60, 3, now - 90 * 86400)  # ended long ago
        assert await M.ach.evaluate(bot, db, 60, eve) == []
        await db.add_paid(60, 30, "later", 30, eve + 9 * 86400)
        got = await M.ach.evaluate(bot, db, 60, eve + 9 * 86400)
        assert "newyear2027" in [u["id"] for u in got], got

    async def heavy_queries_do_not_block_saving():
        assert db.reader is not db.conn
        slow = asyncio.create_task(db.reader.execute_fetchall(
            "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i < 6000000) SELECT COUNT(*) FROM n"))
        await asyncio.sleep(0.05)
        t = time.time()
        await feed(business_message=bmsg(777, BOB, "quick"))
        assert await db.get_message("c1", 77, 777) and not slow.done() and time.time() - t < 0.5, (slow.done(), time.time() - t)
        await slow

    failed = 0
    for check in (new_year_without_a_subscription, heavy_queries_do_not_block_saving, disk_alert, achievement_numbers, a_deletion_is_checked_sooner_than_messages, backup_is_private, payment_while_entering_a_nick, paid_days_are_added_to_the_trial, failed_payment_is_reported,
                  refund_already_done_in_telegram, order_after_restart, reply_to_an_ordinary_big_video, big_backup_warns_once_a_day,
                  saving_works_during_a_backup, nick_conflict_keeps_other_writes, safe_never_raises, admin_only, only_own_chats,
                  delete_data_removes_files_too):
        try:
            await check()
            print(f"audit: {check.__name__}: ok", flush=True)
        except Exception as e:
            failed += 1
            print(f"audit: {check.__name__}: FAILED {type(e).__name__}: {str(e)[:300]}", flush=True)
            if not isinstance(e, AssertionError):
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
