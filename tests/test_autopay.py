"""Auto-renewal (off by default, no double charges, no surprises) and notices about a new name.

Run:  python tests/test_autopay.py
"""
import asyncio
import datetime
import gzip
import itertools
import os
import sqlite3
import sys
import tempfile
import time
import traceback

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
TMP = tempfile.mkdtemp()
os.environ.update(MEDIA_DIR=TMP + "/media", ADMIN_IDS="99", OFFER_URL="", SUPPORT_CHAT_ID="0", PRICE_STARS="30", PLAN_DAYS="30")

from aiogram import Bot, Dispatcher  # noqa: E402
from aiogram.client.default import DefaultBotProperties  # noqa: E402
from aiogram.client.session.base import BaseSession  # noqa: E402
from aiogram.enums import ParseMode  # noqa: E402
from aiogram.exceptions import TelegramBadRequest  # noqa: E402
from aiogram.types import Chat, Message, Update, User  # noqa: E402

import bot.main as M  # noqa: E402
from bot import autopay, backup, reminders  # noqa: E402
from bot.billing import status  # noqa: E402
from bot.db import DB  # noqa: E402
from bot.ui import register_middlewares  # noqa: E402
from bot.ui import router as ui_router  # noqa: E402

CALLS, MID = [], itertools.count(1000)
BAD_CHARGES, REFUSE = set(), set()
DAY = 86400


class FakeSession(BaseSession):
    async def close(self):
        pass

    async def stream_content(self, *a, **k):
        yield b""

    async def make_request(self, bot, method, timeout=None):
        name, d = type(method).__name__, method.model_dump(exclude_none=True)
        CALLS.append((name, d))
        if name in REFUSE or (name == "EditUserStarSubscription" and d["telegram_payment_charge_id"] in BAD_CHARGES):
            raise TelegramBadRequest(method=method, message="Bad Request: CHARGE_ID_INVALID")
        if name == "CreateInvoiceLink":
            return "https://t.me/$invoice"
        if name == "GetMe":
            return User(id=1, is_bot=True, first_name="Bot", username="TestBot")
        if name == "EditUserStarSubscription":
            return True
        if name.startswith("Send") or name.startswith("Edit"):
            return Message(message_id=next(MID), date=datetime.datetime.now(), chat=Chat(id=1, type="private"))
        return True


def calls(name):
    return [d for n, d in CALLS if n == name]


def person(uid):
    return {"id": uid, "is_bot": False, "first_name": f"U{uid}"}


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
        return await feed(callback_query={"id": "q", "from": person(uid), "chat_instance": "x", "data": data, "message": {
            "message_id": 3, "date": 1, "chat": {"id": uid, "type": "private"}, "text": "m"}})

    async def checkout(uid, payload):
        await feed(pre_checkout_query={"id": "p", "from": person(uid), "currency": "XTR", "total_amount": 30, "invoice_payload": payload})
        return calls("AnswerPreCheckoutQuery")[0]["ok"]

    async def pay(uid, payload, charge, until=None, first=False):
        extra = {"subscription_expiration_date": until, "is_recurring": True, **({"is_first_recurring": True} if first else {})} if until else {}
        return await feed(message={"message_id": next(mids), "date": now, "chat": {"id": uid, "type": "private"}, "from": person(uid),
                                   "successful_payment": {"currency": "XTR", "total_amount": 30, "invoice_payload": payload,
                                                          "telegram_payment_charge_id": charge, "provider_payment_charge_id": "x", **extra}})

    async def new_link(uid):
        await press("ar", uid)
        return calls("CreateInvoiceLink")[0]

    async def paid_until(uid):
        return (await db.get_access(uid))["paid_until"]

    async def changed(uid, payload, state):
        return await feed(subscription={"user": person(uid), "invoice_payload": payload, "state": state})

    async def off_by_default():
        assert "subscription" in dp.resolve_used_update_types()
        out = await press("sub", 1)
        assert "'pay'" in out and "'ar'" in out and "выключено" in out, out
        await press("pay", 1)
        inv = calls("SendInvoice")[0]
        assert "subscription_period" not in inv and inv["payload"] == "sub:30"
        assert await checkout(1, "sub:30")
        await pay(1, "sub:30", "once")
        assert await db.auto_sub(1, now) is None and abs(await paid_until(1) - now - 30 * DAY) < 5

    async def turned_on_by_hand_and_renewed():
        link = await new_link(2)
        assert link["subscription_period"] == 2592000 and link["currency"] == "XTR" and link["prices"][0]["amount"] == 30
        assert await db.auto_sub(2, now) is None  # only looking changes nothing
        p = link["payload"]
        assert await checkout(2, p)
        assert "автопродление включено" in await pay(2, p, "c1", now + 30 * DAY, True)
        assert not calls("EditUserStarSubscription")
        await pay(2, p, "c1", now + 30 * DAY, True)  # the same update once more
        assert abs(await paid_until(2) - now - 30 * DAY) < 5
        out = await press("sub", 2)
        assert "'arx'" in out and "'pay'" not in out and "'ar'" not in out and "включено" in out
        assert "продлена" in await pay(2, p, "c2", now + 60 * DAY)
        assert abs(await paid_until(2) - now - 60 * DAY) < 5
        s = await db.auto_sub(2, now)
        assert (s["first_charge"], s["last_charge"]) == ("c1", "c2")
        await pay(2, p, "c2", now + 90 * DAY)  # in case Telegram repeats the old number for a new charge
        await pay(2, p, "c2", now + 90 * DAY)
        assert abs(await paid_until(2) - now - 90 * DAY) < 5

    async def no_double_purchase():
        p = (await db.auto_sub(2, now))["payload"]
        assert not await checkout(2, p) and not await checkout(2, "auto:2:777")
        assert not await checkout(3, "auto:2:777") and not await checkout(3, "auto:x:1") and not await checkout(3, "gift:1")
        assert await autopay.refusal(db, 2, p, now + 89 * DAY) is None  # it may be the renewal itself
        await press("ar", 2)
        assert not calls("CreateInvoiceLink")

    async def turning_off():
        BAD_CHARGES.add("c1")  # Telegram knows only the latest number
        out = await press("arx", 2)
        assert [d["telegram_payment_charge_id"] for d in calls("EditUserStarSubscription")] == ["c1", "c2"]
        assert all(d["is_canceled"] for d in calls("EditUserStarSubscription")) and "больше не спишутся" in out
        assert await db.auto_sub(2, now) is None and abs(await paid_until(2) - now - 90 * DAY) < 5, "paid days must stay"
        p = (await new_link(2))["payload"]
        await pay(2, p, "c3", now + 30 * DAY, True)
        assert calls("EditUserStarSubscription"), "the old subscription must be closed for good"
        BAD_CHARGES.update(("c3",))
        out = await press("arx", 2)
        assert "Не получилось" in out and await db.auto_sub(2, now), "must not pretend that it is off"
        BAD_CHARGES.clear()

    async def changes_made_in_telegram():
        p = (await db.auto_sub(2, now))["payload"]
        assert "Автопродление выключено" in await changed(2, p, "canceled") and not await db.auto_sub(2, now)
        assert not calls("SendMessage") == [] and "SendMessage" not in await changed(2, p, "canceled")
        assert "снова включено" in await changed(2, p, "active")
        out = await changed(2, p, "failed")
        assert "не сработало" in out and "'pay'" in out
        assert "SendMessage" not in await changed(2, "auto:2:unknown", "failed")

    async def late_renewal_keeps_access():
        p = (await new_link(4))["payload"]
        await pay(4, p, "d1", now + 30 * DAY, True)
        end = await paid_until(4)
        assert (await status(db, 4, end + 3600))[0] and not (await status(db, 4, end + 2 * DAY))[0]
        assert not (await status(db, 1, await paid_until(1) + 60))[0], "no extra time without auto-renewal"
        await db.sub_state(p, "failed")
        assert not (await status(db, 4, end + 3600))[0]
        await db.sub_state(p, "active")

    async def reminder_before_a_charge():
        for uid in (1, 4):
            await db.upsert_connection(f"k{uid}", uid, uid, True)
        CALLS.clear()
        for _ in range(3):
            await reminders.reminder_tick(bot, db, now + 28 * DAY)
        got = {d["chat_id"]: d["text"] for d in calls("SendMessage")}
        assert len(calls("SendMessage")) == 2 and "Скоро автопродление" in got[4] and "Подписка закончится" in got[1], got

    async def refund_and_friends_stop_it():
        pid = await db.last_refundable_payment(4)
        await press(f"ry:{pid}", 99)
        assert calls("RefundStarPayment") and calls("EditUserStarSubscription") and not await db.auto_sub(4, now)
        p = (await new_link(5))["payload"]
        await pay(5, p, "e1", now + 30 * DAY, True)
        assert "ещё включено" in await feed(business_connection={"id": "k5", "user": person(5), "user_chat_id": 5, "date": 1, "rights": {}, "is_enabled": False})
        await db.touch_user(5, "friend5", "F", now)
        out = await feed(message={"message_id": 1, "date": now, "chat": {"id": 99, "type": "private"}, "from": person(99), "text": "/addfriend @friend5",
                                  "entities": [{"type": "bot_command", "offset": 0, "length": 10}]})
        assert calls("EditUserStarSubscription") and "больше не спишутся" in out and not await db.auto_sub(5, now)

    # ---------- a new name ----------
    def chat(name, username=None, last=None):
        return {"id": 77, "type": "private", "first_name": name, **({"last_name": last} if last else {}), **({"username": username} if username else {})}

    async def says(c, uid=10, cid="c10", own=False):
        return await feed(business_message={"business_connection_id": cid, "message_id": next(mids), "date": now, "chat": c, "text": "hi",
                                            "from": person(uid) if own else {**c, "is_bot": False, "type": None}})

    async def connect(uid):
        await feed(business_connection={"id": f"c{uid}", "user": person(uid), "user_chat_id": uid, "date": 1, "rights": {}, "is_enabled": True})

    async def new_name_is_reported_once():
        await connect(10)
        assert "Send" not in await says(chat("Аня", "anya"))
        assert "Send" not in await says(chat("Аня", "anya"))
        out = await says(chat("Анна <b>", "anna_k"))
        assert "Аня теперь Анна <b>" in out and "@anya" in out and "@anna_k" in out and len(calls("SendRichMessage")) == 1, out
        assert "Send" not in await says(chat("Анна <b>", "anna_k"), own=True)
        assert "ника больше нет" in await says(chat("Анна <b>"))
        REFUSE.add("SendRichMessage")
        out = await says(chat("Анна <b>", "new_nick"), own=True)
        REFUSE.clear()
        assert "Анна &lt;b&gt;: появился ник" in out and calls("SendMessage"), out
        assert "Send" not in await says(chat("12:01", "new_nick")), "at most three a day"
        for i in range(80):
            await db.person_seen(10, 77, f"clock {i}", None, now)
        assert len(await db.renames(10, 77, 1000)) == 50
        out = await press("chat:77", 10)
        assert "Прошлые имена" in out and "clock 78" in out

    async def rename_switch_access_and_privacy():
        await connect(11)
        await says(chat("Ира"), 11, "c11")
        await press("t:notify_rename", 11)
        assert "Send" not in await says(chat("Ирина"), 11, "c11")
        await press("t:notify_rename", 11)
        await db.conn.execute("UPDATE access SET trial_until=1 WHERE user_id=11")
        await db.conn.commit()
        assert "Send" not in await says(chat("Ирма"), 11, "c11"), "closed without a subscription"
        assert [r["old_name"] for r in await db.renames(11, 77)] == ["Ирина", "Ира"]
        me = {"id": 11, "type": "private", "first_name": "U11"}
        await says(me, 11, "c11", own=True)
        assert "Send" not in await says({**me, "first_name": "Новое"}, 11, "c11", own=True), "own Saved Messages"
        path = await asyncio.to_thread(backup._make_user_backup, db.path, 11, tempfile.mkdtemp())
        raw = path[:-3]
        open(raw, "wb").write(gzip.open(path).read())
        c = sqlite3.connect(raw)
        assert {r[0] for r in c.execute("SELECT user_id FROM renames")} == {11}
        assert not c.execute("SELECT name FROM sqlite_master WHERE name='star_subs'").fetchall()
        await press("dly", 11)
        assert not await db.renames(11, 77) and await db.renames(10, 77)

    failed = 0
    for check in (off_by_default, turned_on_by_hand_and_renewed, no_double_purchase, turning_off, changes_made_in_telegram,
                  late_renewal_keeps_access, reminder_before_a_charge, refund_and_friends_stop_it,
                  new_name_is_reported_once, rename_switch_access_and_privacy):
        try:
            await check()
            print(f"autopay: {check.__name__}: ok", flush=True)
        except Exception as e:
            failed += 1
            print(f"autopay: {check.__name__}: FAILED {type(e).__name__}: {str(e)[:600]}", flush=True)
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
