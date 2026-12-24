"""Reminders before the subscription or the trial ends."""
import asyncio
import logging
import time

from aiogram import Bot
from aiogram.utils.keyboard import InlineKeyboardBuilder

from . import autopay
from .billing import PLAN_DAYS, PRICE_STARS, REF_DAYS_TEXT, classify
from .db import DB
from .safe import safe
from .util import fmt_date, plural

log = logging.getLogger("bot.reminders")
DAY = 86400


def _kb():
    kb = InlineKeyboardBuilder()
    kb.button(text=f"⭐ Продлить на {PLAN_DAYS} дн. · {PRICE_STARS} ⭐", callback_data="pay", style="success")
    kb.button(text=f"🎁 Пригласить друга (+{REF_DAYS_TEXT})", callback_data="ref", style="primary")
    kb.adjust(1)
    return kb.as_markup()


def _text(kind: str, until: int, now: int) -> str:
    days = max(1, round((until - now) / DAY))
    when = f"через {days} {plural(days, 'день', 'дня', 'дней')} ({fmt_date(until)})"
    if kind == "trial":
        return (
            f"🎁 <b>Пробный период закончится {when}</b>\n"
            "Чтобы не пропустить удалённые сообщения, оформите подписку "
            f"— {PRICE_STARS} ⭐ за {PLAN_DAYS} дней. Или пригласите друга, и вы оба получите +{REF_DAYS_TEXT}."
        )
    return (
        f"⏳ <b>Подписка закончится {when}</b>\n"
        f"Продлите заранее — {PRICE_STARS} ⭐ за {PLAN_DAYS} дней, дни прибавятся к текущему сроку."
    )


async def renewal_tick(bot: Bot, db: DB, now: int) -> int:
    """3 days before an automatic charge: nobody should be surprised by it."""
    sent = 0
    for sub in await db.subs_to_remind(now, 3 * DAY):
        await db.sub_reminded(sub["payload"], sub["expires"])
        kb = InlineKeyboardBuilder()
        kb.button(text="⏹ Выключить автопродление", callback_data="arx")
        text = (f"🔁 <b>Скоро автопродление: {autopay.next_charge(sub)}</b>\n"
                "Проверьте, что на балансе хватает звёзд. Если передумали, выключите до этой даты, и ничего не спишется.")
        if await safe(bot.send_message, sub["user_id"], text, reply_markup=kb.as_markup()) is not None:
            sent += 1
    return sent


async def reminder_tick(bot: Bot, db: DB, now: int | None = None) -> int:
    """Paid: reminders 3 days and 1 day before the end. Trial: 1 day before. Returns how many were sent."""
    now = now or int(time.time())
    sent = await renewal_tick(bot, db, now)
    for a in await db.reminder_candidates():
        if not a.get("chat_id"):
            continue  # bot is not connected: nothing to lose, don't bother the user
        active, kind, until = classify(a["user_id"], a["free"], a["paid_until"], a["trial_until"], now)
        if not active or kind not in ("paid", "trial"):
            continue
        stage = a["remind_stage"] if a["remind_until"] == until else 0
        left = until - now
        need = 0
        if left <= DAY:
            need = 2
        elif kind == "paid" and left <= 3 * DAY:
            need = 1
        if need > stage and not await db.auto_sub(a["user_id"], now):  # auto-renewal has its own reminder
            await db.set_reminded(a["user_id"], until, need)  # first: a failure must not repeat the reminder every hour
            if await safe(bot.send_message, a["chat_id"], _text(kind, until, now), reply_markup=_kb()) is not None:
                sent += 1
                log.info("reminder to %s: %s ends %s (stage %s)", a["user_id"], kind, fmt_date(until), need)
    return sent


async def reminder_loop(bot: Bot, db: DB):
    await asyncio.sleep(90)
    while True:
        try:
            await reminder_tick(bot, db)
        except Exception:
            log.exception("reminder loop error")
        await asyncio.sleep(3600)
