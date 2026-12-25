"""Notices about a new name, username or profile photo.

Telegram does not tell bots about such changes, so every person is looked up regularly. Names are also compared on
each message. The current photo is kept on disk: once it is replaced, Telegram no longer gives the old one.
"""
import asyncio
import io
import logging
import os
import time
from pathlib import Path

from aiogram import Bot
from aiogram.exceptions import AiogramError, TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import BufferedInputFile, Chat
from PIL import Image, ImageDraw, ImageOps

from . import notices, rich
from .billing import DAY, status
from .channel import _bg
from .db import DB
from .recap import _font
from .safe import safe
from .storage import connection_dir
from .util import KeyedLocks

log = logging.getLogger("bot.people")
CHECK_EVERY = 30 * 60  # seconds between two looks at the same person
PAUSE = 1.5            # seconds between requests: Telegram must have room for the notifications
A_DAY = 3              # a clock in the name or in the photo changes every minute: only the first few are reported

_locks = KeyedLocks()
_rounds = {"seen": 0, "photo only": 0, "no access": 0}  # for the log
_retried: dict[int, float] = {}                       # when a person without access was given another chance
_no_photo_once: set[tuple[int, int]] = set()          # the photo was missing at the last look; reported if it stays so
_photo_notices: dict[tuple[int, int], list[int]] = {}  # when the changes of a photo were noticed


# ---------------- names ----------------

async def note_name(db: DB, owner: int, chat) -> dict | None:
    """The previous name of the person, if it has changed since the last look."""
    name = (chat.full_name or "").strip()
    if chat.type != "private" or chat.id == owner or not name:
        return None
    async with _locks(owner, chat.id):  # a message and the regular look may come at the same moment
        return await db.person_seen(owner, chat.id, name, chat.username, int(time.time()))


async def tell_renamed(bot: Bot, db: DB, owner: int, to: int, chat, old: dict):
    s = await db.get_settings(owner)
    if old["today"] > A_DAY or not s["notify_rename"] or not (await status(db, owner))[0]:
        return  # the history of names is kept anyway
    name, now = chat.full_name.strip(), int(time.time())
    if not (s["rich_view"] and await rich.send(bot, to, notices.renamed_blocks(chat.id, old, name, chat.username, now))):
        await safe(bot.send_message, to, notices.renamed_html(old, name, chat.username, now),
                   reply_markup=notices.renamed_keyboard(chat.id, name, chat.username))


# ---------------- photos ----------------

def render_change(old: bytes, new: bytes) -> bytes:
    """Both photos side by side."""
    w, h, side = 1280, 760, 540
    img = _bg(w, h)
    mask = Image.new("L", (side, side), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, side - 1, side - 1), 60, fill=255)
    for x, data, label in ((70, old, "Было"), (w - 70 - side, new, "Стало")):
        photo = ImageOps.fit(Image.open(io.BytesIO(data)).convert("RGB"), (side, side), Image.LANCZOS)
        img.paste(photo, (x, 150), mask)
        d, font = ImageDraw.Draw(img), _font("ExtraBold", 56)
        d.text((x + (side - d.textlength(label, font=font)) / 2, 50), label, font=font, fill=(255, 255, 255))
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def _read(path: str | None) -> bytes | None:
    try:
        return Path(path).read_bytes() if path else None
    except OSError:
        return None


def _keep(path: str | None) -> bool:
    """A fresh date protects the file from the cleanup of old media. False: the file is gone."""
    try:
        os.utime(path)
        return True
    except (OSError, TypeError):
        return False


def _write(path: Path, data: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


async def note_photo(db: DB, row: dict, uid: str, load) -> tuple[bytes | None, bytes | None] | None:
    """(old photo, new photo) if it has changed. uid: the photo now, '' without one; load() downloads it."""
    owner, chat_id, known = row["user_id"], row["chat_id"], row["photo_uid"]
    if uid:
        _no_photo_once.discard((owner, chat_id))
    if known and uid and known.startswith("p:") != uid.startswith("p:"):
        known = None  # the two ways to look at a person number the same photo differently: nothing to compare
    if known == uid and (not uid or await asyncio.to_thread(_keep, row["photo_path"])):
        return None
    if known and not uid and (owner, chat_id) not in _no_photo_once:
        _no_photo_once.add((owner, chat_id))
        return None
    new = await load() if uid else None
    if uid and new is None:
        return None  # could not be downloaded: tried again at the next look
    old = await asyncio.to_thread(_read, row["photo_path"])
    path = connection_dir(os.getenv("MEDIA_DIR", "data/media"), row["connection_id"]) / "avatars" / f"{chat_id}.jpg"
    if new:
        await asyncio.to_thread(_write, path, new)
    else:
        path.unlink(missing_ok=True)
    _no_photo_once.discard((owner, chat_id))
    if not await db.set_photo(owner, chat_id, uid, str(path) if new else None):
        path.unlink(missing_ok=True)  # the user has deleted their data meanwhile
        return None
    return None if known is None or known == uid else (old, new)


async def tell_photo(bot: Bot, db: DB, row: dict, chat, old: bytes | None, new: bytes | None):
    key, now = (row["user_id"], row["chat_id"]), int(time.time())
    recent = [t for t in _photo_notices.get(key, []) if t > now - DAY] + [now]
    _photo_notices[key] = recent[-A_DAY - 1:]
    if len(recent) > A_DAY or not (await db.get_settings(row["user_id"]))["notify_photo"]:
        return
    name = chat.full_name.strip()
    text = notices.photo_html(name, bool(row["photo_uid"]), bool(new), now)
    kb = notices.renamed_keyboard(chat.id, name, chat.username)
    picture = new or old
    if old and new:
        try:
            picture = await asyncio.to_thread(render_change, old, new)
        except Exception as e:  # a damaged file: the new photo alone is better than nothing
            log.warning("cannot draw the change of a photo: %s", e)
    if picture and await safe(bot.send_photo, row["user_chat_id"], BufferedInputFile(picture, filename="avatar.jpg"),
                              caption=text, reply_markup=kb) is not None:
        return
    await safe(bot.send_message, row["user_chat_id"], text, reply_markup=kb)


# ---------------- regular look ----------------

async def look_at(bot: Bot, chat_id: int):
    """(chat or None, photo: its number, '' without one, None if unknown; file id).

    Telegram shows a bot only people it has "met". Asking for the photos makes the server look for the person,
    which may help where the simple request is refused.
    """
    def full(chat):
        return chat, *((chat.photo.big_file_unique_id, chat.photo.big_file_id) if chat.photo else ("", None))

    try:
        return full(await bot.get_chat(chat_id))
    except (TelegramBadRequest, TelegramForbiddenError):
        pass
    try:
        photos = (await bot.get_user_profile_photos(chat_id, limit=1)).photos
    except (TelegramBadRequest, TelegramForbiddenError):
        return None, None, None
    try:
        return full(await bot.get_chat(chat_id))
    except (TelegramBadRequest, TelegramForbiddenError):
        # an empty answer may also mean "not shown to the bot", so it is not taken for a removed photo
        return (None, f"p:{photos[0][-1].file_unique_id}", photos[0][-1].file_id) if photos else (None, None, None)


async def another_chance(db: DB, chat_id: int):
    """A person who could not be looked at has just written: Telegram may show them now."""
    now = time.monotonic()
    if now - _retried.get(chat_id, -CHECK_EVERY) >= CHECK_EVERY and await db.person_put_off(chat_id, int(time.time())):
        _retried[chat_id] = now
        await db.people_checked(chat_id, 0)


async def check_person(bot: Bot, db: DB, chat_id: int) -> bool:
    """Look at one person for everybody who talks to them. False: no request was needed."""
    now = int(time.time())
    rows = [r for r in await db.person_owners(chat_id) if (await status(db, r["user_id"], now))[0]]
    await db.people_checked(chat_id, now)  # first: a failure must not repeat the same person at once
    if not rows:
        return False
    try:
        chat, uid, file_id = await look_at(bot, chat_id)
    except TelegramRetryAfter:
        await db.people_checked(chat_id, 0)
        raise
    _rounds["seen" if chat else "photo only" if uid else "no access"] += 1
    if chat is None and uid is None:
        await db.people_checked(chat_id, now + DAY)
        return True
    if chat is None:  # the name is known from the messages
        known = next((r for r in rows if r["name"]), None)
        if known is None:
            return True
        chat = Chat(id=chat_id, type="private", first_name=known["name"], username=known["username"])
    elif not (chat.full_name or "").strip():
        return True  # a deleted account has neither a name nor a photo
    loaded: list[bytes | None] = []

    async def load() -> bytes | None:
        if not loaded:  # the same photo for all the owners
            try:
                loaded.append((await bot.download(file_id, timeout=30)).read() or None)
            except (AiogramError, OSError, asyncio.TimeoutError) as e:
                log.info("cannot download the photo of %s: %s", chat_id, e)
                loaded.append(None)
        return loaded[0]

    for row in rows:
        try:
            renamed = await note_name(db, row["user_id"], chat)
            if renamed:
                await tell_renamed(bot, db, row["user_id"], row["user_chat_id"], chat, renamed)
            photos = await note_photo(db, row, uid, load)
            if photos:
                await tell_photo(bot, db, row, chat, *photos)
        except Exception:
            log.exception("cannot compare %s for %s", chat_id, row["user_id"])
    return True


async def people_tick(bot: Bot, db: DB, pause: float = PAUSE) -> int:
    """Everybody whose turn has come. Returns how many were looked at."""
    done = 0
    for chat_id in await db.people_due(int(time.time()) - CHECK_EVERY):
        if await check_person(bot, db, chat_id):
            done += 1
            await asyncio.sleep(pause)
    if _rounds["no access"] or _rounds["photo only"]:
        log.info("looked at people: %s", ", ".join(f"{k} {v}" for k, v in _rounds.items()))
    _rounds.update(dict.fromkeys(_rounds, 0))
    return done


async def people_loop(bot: Bot, db: DB):
    await asyncio.sleep(60)
    if not await db.kv_get("people_seeded"):  # people who have written before this feature appeared
        try:
            await db.seed_people(int(time.time()) - 30 * DAY)
            await db.kv_set("people_seeded", 1)
        except Exception:
            log.exception("cannot collect the people")
    while True:
        wait = 60
        try:
            await people_tick(bot, db)
        except TelegramRetryAfter as e:
            wait = e.retry_after + 5
            log.warning("Telegram asked to look at people less often, waiting %s s", wait)
        except Exception as e:
            log.warning("people loop: %s", e) if isinstance(e, AiogramError) else log.exception("people loop error")
        await asyncio.sleep(wait)
