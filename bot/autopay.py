"""Auto-renewal: a Telegram Stars subscription that the user turns on by hand. Off by default.

Telegram itself charges the stars every 30 days and sends an ordinary payment message each time. A subscription
stopped by the bot cannot be resumed by the bot, so turning auto-renewal on again is a new purchase.
"""
import logging
import time

from aiogram import Bot
from aiogram.exceptions import AiogramError
from aiogram.types import LabeledPrice

from .billing import DAY, PLAN_DAYS, PRICE_STARS
from .db import DB
from .safe import safe
from .util import fmt_date

log = logging.getLogger("bot.autopay")
PERIOD = 30 * DAY            # the only period Telegram allows
AVAILABLE = PLAN_DAYS == 30  # another plan length cannot be charged by Telegram
PREFIX = "auto:"
SPARE = 2 * DAY              # a payment this close to the end may be the renewal itself: never refuse it


def owner_of(payload: str) -> int | None:
    """The user the invoice was made for."""
    parts = payload.split(":")
    return int(parts[1]) if payload.startswith(PREFIX) and len(parts) == 3 and parts[1].isdigit() else None


async def invoice_link(bot: Bot, user_id: int) -> str | None:
    """Subscriptions can only be bought through a link."""
    return await safe(
        bot.create_invoice_link,
        title=f"Доступ на {PLAN_DAYS} дн. с автопродлением",
        description=f"Каждые {PLAN_DAYS} дней Telegram спишет {PRICE_STARS} звёзд. Выключить можно в любой момент.",
        payload=f"{PREFIX}{user_id}:{int(time.time() * 1000)}",
        currency="XTR",
        prices=[LabeledPrice(label=f"{PLAN_DAYS} дн.", amount=PRICE_STARS)],
        subscription_period=PERIOD,
    )


async def refusal(db: DB, user_id: int, payload: str, now: int) -> str | None:
    """Why this purchase must not go through, or None."""
    if owner_of(payload) != user_id:
        return "Эта ссылка для другого человека. Откройте «💎 Подписка» в боте."
    active = await db.auto_sub(user_id, now)
    if active and active["expires"] > now + SPARE:
        return "Автопродление уже включено, второй раз платить не нужно."
    used = await db.sub_by_payload(payload)
    if used and used["expires"] > now + SPARE:
        return "Эта ссылка уже использована. Откройте «💎 Подписка» в боте."
    return None


async def stop(bot: Bot, db: DB, sub: dict) -> bool:
    """Tell Telegram not to charge this subscription any more."""
    # the docs don't say whether a renewal changes the number of the subscription, so both are tried
    for charge in dict.fromkeys((sub["first_charge"], sub["last_charge"])):
        try:
            await bot.edit_user_star_subscription(sub["user_id"], charge, is_canceled=True)
        except AiogramError as e:
            log.warning("cannot stop the subscription of %s: %s", sub["user_id"], e)
            continue
        await db.sub_state(sub["payload"], "canceled")
        log.info("auto-renewal of %s stopped", sub["user_id"])
        return True
    return False


async def stop_others(bot: Bot, db: DB, user_id: int, payload: str, now: int):
    """After a new purchase the older subscriptions must never charge again, even if the user resumes them in Telegram."""
    for sub in await db.live_subs(user_id, now):
        if sub["payload"] != payload:
            await stop(bot, db, sub)


async def stop_active(bot: Bot, db: DB, user_id: int) -> bool | None:
    """None: there was nothing to stop."""
    sub = await db.auto_sub(user_id, int(time.time()))
    return await stop(bot, db, sub) if sub else None


def next_charge(sub: dict) -> str:
    return f"{fmt_date(sub['expires'])} спишется {sub['stars']} ⭐"
