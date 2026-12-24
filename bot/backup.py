import asyncio
import gzip
import logging
import os
import shutil
import sqlite3
import tempfile
import time
from datetime import datetime
from pathlib import Path

from aiogram import Bot
from aiogram.types import FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup

from .billing import ADMINS, status
from .logsetup import log_file
from .storage import MEDIA_RETENTION_DAYS, cleanup_media, disk_level, disk_report, human
from .db import DB
from .safe import safe
from .util import get_tz

log = logging.getLogger("bot.backup")
TG_LIMIT = 49 * 1024 * 1024
DAY = 86400
OK, TOO_BIG, FAILED = "ok", "too big", "failed"


async def _may_try(db: DB, who, now: int) -> bool:
    """False while an automatic backup that did not work out is put off."""
    return now >= int(await db.kv_get(f"backup_retry:{who}", "0"))


async def _put_off(db: DB, who, result: str, now: int):
    """Too big: tell once a day, not every hour. Not delivered: try again in a few hours."""
    if result != OK:
        await db.kv_set(f"backup_retry:{who}", now + (DAY if result == TOO_BIG else 6 * 3600))


# The only tables that go into a personal backup, and which rows of them belong to the user (:u).
# A new table is NOT included until it is added here: other people's data must never leak into the file.
_MINE = "connection_id IN (SELECT id FROM src.connections WHERE user_id = :u)"
PERSONAL_TABLES = {
    "connections": "user_id = :u",
    "messages": _MINE,
    "edits": _MINE,
    "settings": "user_id = :u",
    "ignored": "user_id = :u",
    "users": "user_id = :u",
    "access": "user_id = :u",
    "payments": "user_id = :u",
    "user_achievements": "user_id = :u",
    "top_nicks": "user_id = :u",
    "people": "user_id = :u",
    "renames": "user_id = :u",
}


def _make_user_backup(db_path: str, user_id: int, out_dir: str) -> str:
    """A new database with the user's own rows only (nothing else is ever written to the file)."""
    tmp = Path(out_dir) / "copy.db"
    c = sqlite3.connect(tmp, timeout=30)
    try:
        c.execute("ATTACH DATABASE ? AS src", (str(db_path),))
        for table, where in PERSONAL_TABLES.items():
            ddl = c.execute("SELECT sql FROM src.sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
            if ddl is None:
                continue
            c.execute(ddl[0])
            c.execute(f"INSERT INTO main.{table} SELECT * FROM src.{table} WHERE {where}", {"u": user_id})
        c.commit()
    finally:
        c.close()
    out = Path(out_dir) / f"backup_{datetime.now(get_tz()):%Y%m%d_%H%M}.db.gz"
    with open(tmp, "rb") as f_in, gzip.open(out, "wb") as f_out:
        shutil.copyfileobj(f_in, f_out)
    tmp.unlink()
    return str(out)


async def send_backup(bot: Bot, db: DB, user_id: int) -> bool:
    return await _send_user_backup(bot, db, user_id) == OK


async def _send_user_backup(bot: Bot, db: DB, user_id: int) -> str:
    conns = await db.connections_of_user(user_id)
    chat_id = conns[0]["user_chat_id"] if conns else user_id
    with tempfile.TemporaryDirectory() as d:
        try:
            path = await asyncio.to_thread(_make_user_backup, db.path, user_id, d)
        except Exception:
            log.exception("backup failed for %s", user_id)
            return FAILED
        if Path(path).stat().st_size > TG_LIMIT:
            await safe(bot.send_message, chat_id, "⚠️ Бэкап больше 49 МБ, Telegram его не примет.")
            return TOO_BIG
        r = await safe(
            bot.send_document,
            chat_id,
            FSInputFile(path),
            caption="📦 Бэкап ваших данных (SQLite, gzip). Медиафайлы в него не входят.",
        )
    if r is not None:
        await db.set_last_backup(user_id, int(time.time()))
        return OK
    return FAILED


def _make_full_backup(db_path: str, out_dir: str) -> str:
    tmp = Path(out_dir) / "full.db"
    src = sqlite3.connect(db_path)
    try:
        src.execute("VACUUM INTO ?", (str(tmp),))
    finally:
        src.close()
    out = Path(out_dir) / f"full_backup_{datetime.now(get_tz()):%Y%m%d_%H%M}.db.gz"
    with open(tmp, "rb") as f_in, gzip.open(out, "wb") as f_out:
        shutil.copyfileobj(f_in, f_out)
    tmp.unlink()
    return str(out)


async def send_full_backup(bot: Bot, db: DB, chat_id: int) -> bool:
    return await _send_full(bot, db, chat_id) == OK


async def _send_full(bot: Bot, db: DB, chat_id: int) -> str:
    """The whole database (all users) for an admin. Media files are not included."""
    with tempfile.TemporaryDirectory() as d:
        try:
            path = await asyncio.to_thread(_make_full_backup, db.path, d)
        except Exception:
            log.exception("full backup failed")
            return FAILED
        size = Path(path).stat().st_size
        if size > TG_LIMIT:
            await safe(bot.send_message, chat_id, "⚠️ Полный бэкап больше 49 МБ, Telegram его не примет. "
                       "Скачайте через «Файлы» на хостинге data/bot.db и, если он есть, data/bot.db-wal.")
            return TOO_BIG
        c = await db.counts()
        r = await safe(
            bot.send_document, chat_id, FSInputFile(path),
            caption=f"💾 Полный бэкап базы (все пользователи)\n"
                    f"сообщений: {c['messages']}, подключений: {c['connections']}, платежей: {c['payments']}\n"
                    "Медиафайлы не входят. Храните файл в надёжном месте: в нём чужая переписка.",
        )
    log.info("full backup to %s: %s (%s bytes)", chat_id, "sent" if r else "failed", size)
    return OK if r is not None else FAILED


async def full_backup_tick(bot: Bot, db: DB, now: int | None = None):
    now = now or int(time.time())
    last = int(await db.kv_get("last_full_backup", "0"))
    if not ADMINS or now - last < DAY or not await _may_try(db, "full", now):
        return
    results = [await _send_full(bot, db, admin) for admin in ADMINS]
    if OK in results:
        await db.kv_set("last_full_backup", now)
    else:
        await _put_off(db, "full", TOO_BIG if TOO_BIG in results else FAILED, now)


async def backup_tick(bot: Bot, db: DB, now: int | None = None):
    now = now or int(time.time())
    for uid in await db.due_backups(now):
        try:
            if (await status(db, uid))[0] and await _may_try(db, uid, now):
                await _put_off(db, uid, await _send_user_backup(bot, db, uid), now)
        except Exception:  # one user's problem must not stop the others
            log.exception("daily backup failed for %s", uid)
    await full_backup_tick(bot, db, now)


async def disk_tick(bot: Bot, db: DB, now: int | None = None, report: dict | None = None) -> bool:
    """Tell admins that the disk is running out: once a day, and at once when it becomes critical."""
    now = now or int(time.time())
    s = report or await asyncio.to_thread(
        disk_report, db.path, os.getenv("MEDIA_DIR", "data/media"), str(log_file().parent))
    level, left = disk_level(s)
    told_level, told_at = (int(x) for x in (await db.kv_get("disk_alert", "0:0")).split(":"))
    if level == 0:
        if told_level:
            await db.kv_set("disk_alert", "0:0")  # space is back: the next time is news again
        return False
    if level <= told_level and now - told_at < DAY:
        return False
    log.warning("disk space: level %s, %s left", level, human(left))
    head = ("🚨 <b>Место на диске почти закончилось</b>\nЕсли оно закончится совсем, бот перестанет сохранять сообщения."
            if level == 2 else "💾 <b>Заканчивается место на диске</b>")
    text = (f"{head}\n\nОсталось: <b>{human(left)}</b>\n"
            f"Занимает бот: {human(s['bot'])} (медиа {human(s['media'])}, база {human(s['db'])})\n\n"
            "Что можно сделать:\n• увеличить диск или тариф на хостинге\n"
            + (f"• хранить фото и видео меньше {MEDIA_RETENTION_DAYS} дн.: переменная <code>MEDIA_RETENTION_DAYS</code>"
               if MEDIA_RETENTION_DAYS > 0 else
               "• включить автоочистку фото и видео: переменная <code>MEDIA_RETENTION_DAYS</code>, например 30"))
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="👑 Админ", callback_data="adm")]])
    results = [await safe(bot.send_message, admin, text, reply_markup=kb) for admin in ADMINS]
    if not any(r is not None for r in results):
        return False
    await db.kv_set("disk_alert", f"{level}:{now}")
    return True


async def backup_loop(bot: Bot, db: DB):
    await asyncio.sleep(60)
    while True:
        for job in (backup_tick(bot, db), cleanup_media(db), disk_tick(bot, db)):
            try:
                await job
            except Exception:
                log.exception("backup loop error")
        await asyncio.sleep(3600)
