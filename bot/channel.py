"""Channel autoposting: posts prepared in content/channel_posts.json are published on a schedule."""
import asyncio
import io
import json
import logging
import os
import time
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path

from aiogram import Bot
from aiogram.types import BufferedInputFile, InlineKeyboardButton, InlineKeyboardMarkup
from PIL import Image, ImageDraw, ImageFilter

from .billing import ADMINS
from .db import DB
from .recap import _fit, _font, _gradient_text, _panel
from .safe import safe
from .util import get_tz

log = logging.getLogger("bot.channel")

CHANNEL_ID = os.getenv("CHANNEL_ID", "").strip()          # e.g. @saveik_news or -100...
CHANNEL_DAYS = [int(x) for x in os.getenv("CHANNEL_DAYS", "0,2,4").replace(" ", "").split(",") if x != ""]  # Mon=0
CHANNEL_TIME = os.getenv("CHANNEL_TIME", "19:00")
POSTS_FILE = Path(os.getenv("CHANNEL_POSTS", str(Path(__file__).parent.parent / "content" / "channel_posts.json")))
LATE_LIMIT = 2 * 3600     # a slot missed by more than this (bot was down) waits for the next slot
LOW_QUEUE = 3
WEEKDAYS = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]


def enabled() -> bool:
    return bool(CHANNEL_ID)


def channel_link() -> str | None:
    if CHANNEL_ID.startswith("@"):
        return f"https://t.me/{CHANNEL_ID[1:]}"
    return None


def schedule_text() -> str:
    return ", ".join(WEEKDAYS[d] for d in sorted(CHANNEL_DAYS) if 0 <= d <= 6) + f" в {CHANNEL_TIME}"


def load_posts() -> list[dict]:
    try:
        return json.loads(POSTS_FILE.read_text(encoding="utf-8"))
    except Exception:
        log.exception("cannot read %s", POSTS_FILE)
        return []


# ---------------- schedule ----------------

def _slot_time() -> tuple[int, int]:
    h, m = CHANNEL_TIME.split(":")
    return int(h), int(m)


def last_slot(now: int) -> int | None:
    """The most recent scheduled moment at or before now."""
    tz = get_tz()
    h, m = _slot_time()
    d = datetime.fromtimestamp(now, tz)
    for back in range(0, 8):
        day = d - timedelta(days=back)
        if day.weekday() in CHANNEL_DAYS:
            slot = day.replace(hour=h, minute=m, second=0, microsecond=0)
            if slot.timestamp() <= now:
                return int(slot.timestamp())
    return None


def next_slot(now: int) -> int | None:
    tz = get_tz()
    h, m = _slot_time()
    d = datetime.fromtimestamp(now, tz)
    for fwd in range(0, 8):
        day = d + timedelta(days=fwd)
        if day.weekday() in CHANNEL_DAYS:
            slot = day.replace(hour=h, minute=m, second=0, microsecond=0)
            if slot.timestamp() > now:
                return int(slot.timestamp())
    return None


def _in_window(post: dict, now: int) -> str:
    """'ok', 'early' (not yet), 'late' (window passed)."""
    today = datetime.fromtimestamp(now, get_tz()).date()
    if post.get("from") and today < date.fromisoformat(post["from"]):
        return "early"
    if post.get("to") and today > date.fromisoformat(post["to"]):
        return "late"
    return "ok"


async def queue(db: DB, now: int | None = None) -> tuple[dict | None, list[dict]]:
    """(next post to publish, all posts still waiting). Posts whose date window passed are skipped."""
    now = now or int(time.time())
    done = await db.channel_done_ids()
    waiting, nxt = [], None
    for p in load_posts():
        if p["id"] in done:
            continue
        w = _in_window(p, now)
        if w == "late":
            await db.channel_mark(p["id"], "expired", now)
            continue
        waiting.append(p)
        if nxt is None and w == "ok":
            nxt = p
    return nxt, waiting


def plan(waiting: list[dict], now: int) -> list[tuple[int | None, dict]]:
    """When each waiting post will go out, in publishing order. None: no slot fits its date window."""
    left, out, t = list(waiting), [], now
    for _ in range(1000):
        slot = next_slot(t)
        if not left or slot is None or all(_in_window(p, slot) == "late" for p in left):
            break
        t = slot
        post = next((p for p in left if _in_window(p, slot) == "ok"), None)
        if post is not None:
            left.remove(post)
            out.append((slot, post))
    return out + [(None, p) for p in left]


def when_text(slot: int) -> str:
    d = datetime.fromtimestamp(slot, get_tz())
    return f"{WEEKDAYS[d.weekday()].lower()} {d:%d.%m} в {d:%H:%M}"


# ---------------- rendering ----------------

def _bg(w: int, h: int) -> Image.Image:
    return _bg_cached(w, h).copy()  # the caller draws on it


@lru_cache(maxsize=4)
def _bg_cached(w: int, h: int) -> Image.Image:
    base = Image.new("RGB", (2, 2))
    base.putpixel((0, 0), (49, 29, 120))
    base.putpixel((1, 0), (30, 27, 75))
    base.putpixel((0, 1), (15, 23, 42))
    base.putpixel((1, 1), (8, 70, 100))
    img = base.resize((w, h), Image.BICUBIC).convert("RGBA")
    glow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    g = ImageDraw.Draw(glow)
    g.ellipse((-200, -260, 520, 420), fill=(139, 92, 246, 120))
    g.ellipse((w - 520, h - 300, w + 260, h + 340), fill=(14, 165, 233, 90))
    return Image.alpha_composite(img, glow.filter(ImageFilter.GaussianBlur(110)))


def _wrap(draw, text: str, font, max_w: int, max_lines: int) -> list[str]:
    words, lines, cur = text.split(), [], ""
    for w in words:
        trial = (cur + " " + w).strip()
        if draw.textlength(trial, font=font) <= max_w:
            cur = trial
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = _fit(draw, lines[-1] + "…", font, max_w)
    return lines


@lru_cache(maxsize=32)
def render_cover(title: str, subtitle: str = "", tag: str = "СЕЙВИК | ФИШКИ TELEGRAM") -> bytes:
    w, h, pad = 1280, 720, 80
    img = _bg(w, h)
    d = ImageDraw.Draw(img)
    tag_font = _font("SemiBold", 26)
    tw = d.textlength(tag, font=tag_font)
    _panel(img, (pad, 70, pad + tw + 44, 122), radius=26, fill=(139, 92, 246, 60), outline=(196, 181, 253, 110))
    d = ImageDraw.Draw(img)
    d.text((pad + 22, 80), tag, font=tag_font, fill=(221, 214, 254))
    big = _font("ExtraBold", 82)
    lines = _wrap(d, title, big, w - 2 * pad, 3)
    y = 170
    for i, line in enumerate(lines):
        if i == len(lines) - 1 and len(lines) > 1:
            _gradient_text(img, (pad, y), line, big)  # the last line in the brand gradient
            d = ImageDraw.Draw(img)
        else:
            d.text((pad, y), line, font=big, fill=(255, 255, 255))
        y += 100
    if subtitle:
        sub = _font("Regular", 36)
        for line in _wrap(d, subtitle, sub, w - 2 * pad, 2):
            d.text((pad, y + 16), line, font=sub, fill=(203, 213, 225))
            y += 48
    d.text((pad, h - 80), "Сейвик — ничего не пропадёт", font=_font("SemiBold", 30), fill=(196, 181, 253))
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="PNG", compress_level=3)
    return buf.getvalue()


# ---------------- publishing ----------------

def post_text(post: dict, bot_username: str) -> str:
    link = f"https://t.me/{bot_username}?start=src_channel"
    return post["text"].replace("{link}", link).replace("{bot}", f"@{bot_username}")


def post_markup(post: dict, bot_username: str) -> InlineKeyboardMarkup | None:
    label = post.get("button")
    if not label:
        return None
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=label, url=f"https://t.me/{bot_username}?start=src_channel", style="primary")
    ]])


async def send_post(bot: Bot, chat_id, post: dict):
    me = await bot.me()
    text = post_text(post, me.username)
    markup = post_markup(post, me.username)
    if post.get("cover", True):
        png = await asyncio.to_thread(render_cover, post.get("title", ""), post.get("subtitle", ""))
        return await bot.send_photo(chat_id, BufferedInputFile(png, filename="cover.png"), caption=text, reply_markup=markup)
    return await bot.send_message(chat_id, text, reply_markup=markup)


async def publish(bot: Bot, db: DB, post: dict, now: int | None = None) -> bool:
    now = now or int(time.time())
    try:
        msg = await send_post(bot, CHANNEL_ID, post)
    except Exception as e:
        log.warning("channel post %s failed: %s", post["id"], e)
        await _notify_error(bot, db, str(e), now)
        return False
    await db.channel_mark(post["id"], "published", now, msg.message_id)
    if post.get("pin"):
        await safe(bot.pin_chat_message, CHANNEL_ID, msg.message_id, disable_notification=True)
    log.info("channel post published: %s (message %s)", post["id"], msg.message_id)
    _, waiting = await queue(db, now)
    if len(waiting) <= LOW_QUEUE:
        for admin in ADMINS:
            await safe(bot.send_message, admin,
                       f"📢 В очереди канала осталось постов: <b>{len(waiting)}</b>. "
                       "Попросите Claude написать новые посты.")
    return True


async def _notify_error(bot: Bot, db: DB, error: str, now: int):
    last = int(await db.kv_get("channel_error_at", "0"))
    if now - last < 86400:
        return
    await db.kv_set("channel_error_at", now)
    for admin in ADMINS:
        await safe(bot.send_message, admin,
                   f"⚠️ Не удалось опубликовать пост в канал {CHANNEL_ID}: {error[:200]}\n"
                   "Проверьте, что бот — администратор канала с правом публикации.")


async def channel_tick(bot: Bot, db: DB, now: int | None = None) -> bool:
    """Publish the next post if a scheduled slot has come. Returns True if something was posted."""
    if not enabled():
        return False
    now = now or int(time.time())
    slot = last_slot(now)
    if slot is None:
        return False
    done_slot = int(await db.kv_get("channel_last_slot", "0"))
    if done_slot == 0:  # first run: start from the next slot, don't post right away
        await db.kv_set("channel_last_slot", slot)
        return False
    if slot <= done_slot or now - slot > LATE_LIMIT:
        if slot > done_slot:
            await db.kv_set("channel_last_slot", slot)  # missed while the bot was down
        return False
    post, _ = await queue(db, now)
    if post is None:
        await db.kv_set("channel_last_slot", slot)
        return False
    if await publish(bot, db, post, now):
        await db.kv_set("channel_last_slot", slot)
        return True
    return False  # retried on the next tick


async def channel_loop(bot: Bot, db: DB):
    await asyncio.sleep(30)
    while True:
        try:
            await channel_tick(bot, db)
        except Exception:
            log.exception("channel loop error")
        await asyncio.sleep(300)
