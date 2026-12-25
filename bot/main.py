import asyncio
import logging
import os
import tempfile
import time
from pathlib import Path

from aiogram import Bot, Dispatcher, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import (
    BotCommand,
    BotCommandScopeChat,
    BufferedInputFile,
    BusinessConnection,
    BusinessMessagesDeleted,
    ErrorEvent,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from dotenv import load_dotenv

from . import achievements as ach
from . import autopay, notices, people, rich, updater
from .backup import backup_loop
from .channel import channel_loop
from .reminders import reminder_loop
from .billing import ADMINS, REF_BONUS_DAYS, REF_DAYS_TEXT, TRIAL_DAYS, describe, status
from .db import DB
from .legal import OFFER_URL
from .logsetup import log_startup, setup_logging
from .safe import safe
from .storage import connection_dir
from .ui import quick_ignore_kb, sub_kb
from .ui import register_middlewares
from .ui import router as ui_router
from .util import KeyedLocks, esc, fmt_date, fmt_ts, full_name

load_dotenv()
log = logging.getLogger("bot")
router = Router()
MEDIA_DIR = Path(os.getenv("MEDIA_DIR", "data/media"))

MEDIA = {
    "photo": "send_photo",
    "video": "send_video",
    "voice": "send_voice",
    "video_note": "send_video_note",
    "audio": "send_audio",
    "animation": "send_animation",
    "sticker": "send_sticker",
    "document": "send_document",
}
DEFAULT_EXT = {
    "video": ".mp4", "voice": ".ogg", "video_note": ".mp4",
    "audio": ".mp3", "animation": ".mp4", "sticker": ".webp",
}


DOWNLOAD_LIMIT = 20 * 1024 * 1024  # Bot API cannot download bigger files
_downloads = asyncio.Semaphore(3)
_bg_tasks: set[asyncio.Task] = set()
# Updates are handled in parallel tasks. Saving, editing and marking as deleted go strictly in order within a chat,
# otherwise a message deleted right after it was sent (or while the bot was restarting) could stay "not deleted".
_chat_locks = KeyedLocks()


def extract_media(msg: Message):
    """(kind, file_id, extension, size) of the attached media, or Nones."""
    if msg.photo:
        p = msg.photo[-1]
        return "photo", p.file_id, ".jpg", p.file_size
    for kind in ("video", "voice", "video_note", "audio", "animation", "sticker", "document"):
        obj = getattr(msg, kind)
        if obj:
            name = getattr(obj, "file_name", None)
            ext = Path(name).suffix[:12] if name else DEFAULT_EXT.get(kind, "")  # a very long one is not a valid file name
            return kind, obj.file_id, ext, getattr(obj, "file_size", None)
    return None, None, None, None


def message_text(msg: Message) -> str | None:
    """The text to keep. Messages without a text or a file are described, otherwise a deletion would show "(пусто)"."""
    if msg.text or msg.caption:
        return msg.text or msg.caption
    if msg.contact:
        c = msg.contact
        return f"👤 Контакт: {' '.join(x for x in (c.first_name, c.last_name) if x)}, {c.phone_number}"
    if msg.venue:
        return f"📍 Место: {msg.venue.title}, {msg.venue.address}"
    if msg.location:
        return f"📍 Геопозиция: {msg.location.latitude:.6f}, {msg.location.longitude:.6f}"
    if msg.poll:
        return "\n".join([f"📊 Опрос: {msg.poll.question}"] + [f"• {o.text}" for o in msg.poll.options])
    if msg.checklist:
        return "\n".join([f"☑️ Список: {msg.checklist.title}"] + [f"• {t.text}" for t in msg.checklist.tasks])
    if msg.dice:
        return f"{msg.dice.emoji} Выпало: {msg.dice.value}"
    if msg.story:
        return "📖 История"
    return None


async def download_media(bot: Bot, db: DB, key: tuple, file_id: str, dest: Path):
    """Background download; never blocks saving the message itself."""
    async with _downloads:
        for attempt in range(3):
            try:
                dest.parent.mkdir(parents=True, exist_ok=True)
                await bot.download(file_id, destination=dest, timeout=120)
                if not await db.set_media_path(*key, str(dest)):
                    dest.unlink(missing_ok=True)  # the user deleted their data during the download
                return
            except TelegramBadRequest as e:  # too big / expired: retrying is pointless
                log.warning("media download skipped: %s", e)
                return
            except Exception as e:
                log.warning("media download failed (attempt %s/3): %s", attempt + 1, e)
                await asyncio.sleep(2 ** attempt)


async def store(bot: Bot, db: DB, msg: Message):
    kind, file_id, ext, size = extract_media(msg)
    cid, chat_id, mid = msg.business_connection_id, msg.chat.id, msg.message_id
    old = await db.get_message(cid, chat_id, mid) if file_id else None
    # the message goes to the DB FIRST: a quick deletion must always find it
    await db.save_message(
        connection_id=cid,
        chat_id=chat_id,
        message_id=mid,
        chat_name=msg.chat.full_name or msg.chat.title or str(chat_id),
        from_id=msg.from_user.id if msg.from_user else None,
        from_name=full_name(msg.from_user),
        date=int(msg.date.timestamp()),
        text=message_text(msg),
        media_kind=kind,
        media_path=None,
        media_file_id=file_id,
    )
    if not file_id:
        return
    if size and size > DOWNLOAD_LIMIT:
        log.info("media too big to download (%s bytes); will resend by file_id", size)
        return
    if old and old["media_file_id"] == file_id and old["media_path"] and Path(old["media_path"]).exists():
        return  # already downloaded (e.g. text edit of a media message)
    dest = connection_dir(MEDIA_DIR, cid) / str(chat_id) / f"{mid}{ext}"
    task = asyncio.create_task(download_media(bot, db, (cid, chat_id, mid), file_id, dest))
    _bg_tasks.add(task)
    task.add_done_callback(_bg_tasks.discard)


async def get_conn(bot: Bot, db: DB, cid: str):
    """Connection row; fetched from Telegram if the connect event was missed."""
    conn = await db.get_connection(cid)
    if conn is None:
        bc = await safe(bot.get_business_connection, cid)
        if bc is None:
            return None
        await db.upsert_connection(bc.id, bc.user.id, bc.user_chat_id, bc.is_enabled)
        conn = await db.get_connection(cid)
    return conn if conn and conn["is_enabled"] else None


# ---------- business updates ----------

@router.business_connection()
async def on_connection(conn: BusinessConnection, bot: Bot, db: DB):
    await db.upsert_connection(conn.id, conn.user.id, conn.user_chat_id, conn.is_enabled)
    if conn.is_enabled:
        await db.start_trial(conn.user.id, TRIAL_DAYS, int(time.time()))
        ach.request_check(bot, db, conn.user.id)
        bonus = await reward_referral(bot, db, conn.user.id)
        _, kind, until = await status(db, conn.user.id)
        text = (
            "✅ <b>Бот подключён!</b>\n"
            "Теперь я сохраняю переписку и пришлю всё, что удалят или изменят.\n\n"
            f"{describe(kind, until)}\n"
            + (f"🎉 Бонус за приглашение: +{REF_DAYS_TEXT}\n" if bonus else "")
            + "Меню, история и настройки — /start"
        )
    else:
        text = "⛔ Бот отключён от вашего аккаунта."
        sub = await db.auto_sub(conn.user.id, int(time.time()))
        if sub:  # paying for a bot that is not connected makes no sense
            await safe(bot.send_message, conn.user_chat_id,
                       f"{text}\n\n🔁 Автопродление ещё включено: {autopay.next_charge(sub)}. Если бот больше не нужен, выключите его.",
                       reply_markup=sub_kb("paid", True))
            return
    await safe(bot.send_message, conn.user_chat_id, text)




async def reward_referral(bot: Bot, db: DB, user_id: int) -> bool:
    """The invited user connected the bot: +N days to both, once."""
    referrer = await db.take_referral_reward(user_id)
    if referrer is None:
        return False
    now = int(time.time())
    await db.add_bonus_days(user_id, REF_BONUS_DAYS, now)
    until = await db.add_bonus_days(referrer, REF_BONUS_DAYS, now)
    ach.request_check(bot, db, referrer)
    await safe(
        bot.send_message, referrer,
        f"🎉 <b>Ваш друг подключил бота!</b>\nВам начислено +{REF_DAYS_TEXT}, доступ до {fmt_date(until)}. "
        "Спасибо, что рассказываете о боте 🙌",
    )
    log.info("referral reward: %s invited %s, +%s days each", referrer, user_id, REF_BONUS_DAYS)
    return True


async def nudge(bot: Bot, db: DB, conn, hidden: int):
    """Tell an expired user (at most once a day) that something was deleted but is locked."""
    uid, now = conn["user_id"], int(time.time())
    a = await db.get_access(uid)
    if a is not None and now - a["last_nudge"] < 86400:
        return
    await db.touch_nudge(uid, now)
    await safe(
        bot.send_message,
        conn["user_chat_id"],
        f"🔒 <b>Удалено сообщений: {hidden}</b>\n"
        "Доступ закончился, поэтому показать их я не могу, но всё сохранено. "
        "Оформите подписку, и уведомления вернутся.",
        reply_markup=sub_kb("expired"),
    )


@router.business_message()
async def on_business_message(msg: Message, bot: Bot, db: DB):
    async with _chat_locks(msg.business_connection_id, msg.chat.id):
        conn = await get_conn(bot, db, msg.business_connection_id)
        if conn is None or await db.is_ignored(conn["user_id"], msg.chat.id):
            return
        await store(bot, db, msg)
        renamed = await people.note_name(db, conn["user_id"], msg.chat)
        await people.another_chance(db, msg.chat.id)
    ach.request_check(bot, db, conn["user_id"], ach.MESSAGE_DELAY)
    if renamed:
        await people.tell_renamed(bot, db, conn["user_id"], conn["user_chat_id"], msg.chat, renamed)
    try:
        await capture_reply_media(bot, db, msg, conn)
    except Exception:
        log.exception("failed to save media from a reply")


async def capture_reply_media(bot: Bot, db: DB, msg: Message, conn) -> bool:
    """The owner replied to a message with media: save that media and send it to the owner.

    This is the way to keep view-once photos/videos: Telegram does not hand them to the bot
    directly, but a reply carries the original message (with its file) in reply_to_message.
    """
    r = msg.reply_to_message
    owner = conn["user_id"]
    if r is None or msg.from_user is None or msg.from_user.id != owner:
        return False
    if r.from_user is not None and r.from_user.id == owner:
        return False  # replying to own message
    kind, file_id, ext, size = extract_media(r)
    if not file_id:
        return False
    cid, chat_id, mid = msg.business_connection_id, msg.chat.id, r.message_id
    row = await db.get_message(cid, chat_id, mid)
    if row and row["media_file_id"]:
        return False  # an ordinary media message, or a view-once one that is already saved
    await db.save_message(
        connection_id=cid, chat_id=chat_id, message_id=mid,
        chat_name=msg.chat.full_name or msg.chat.title or str(chat_id),
        from_id=r.from_user.id if r.from_user else None,
        from_name=full_name(r.from_user),
        date=int(r.date.timestamp()) if r.date else int(time.time()),
        text=r.caption or (row["text"] if row else None),
        media_kind=kind, media_path=None, media_file_id=file_id,
    )
    path = None
    if not (size and size > DOWNLOAD_LIMIT):
        dest = connection_dir(MEDIA_DIR, cid) / str(chat_id) / f"{mid}{ext}"
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            await bot.download(file_id, destination=dest, timeout=60)
            path = str(dest)
            await db.set_media_path(cid, chat_id, mid, path)
        except Exception as e:
            log.warning("reply media download failed: %s", e)
    log.info("saved media from a reply: chat=%s msg=%s kind=%s file=%s", chat_id, mid, kind, bool(path))
    if not (await status(db, owner))[0]:
        await nudge(bot, db, conn, 1)
        return True
    src = FSInputFile(path) if path else file_id
    header = (
        "🔥 <b>Медиа сохранено</b>\n"
        f"✍️ Автор: {esc(full_name(r.from_user))}\n"
        f"🕒 Отправлено: {fmt_ts(int(r.date.timestamp())) if r.date else '—'}"
    )
    sender = getattr(bot, MEDIA[kind])
    if kind in ("video_note", "sticker"):
        await safe(bot.send_message, conn["user_chat_id"], header)
        await safe(sender, conn["user_chat_id"], src)
    else:
        sent = await safe(sender, conn["user_chat_id"], src, caption=header)
        if sent is None and path is None:
            await db.forget_media(cid, chat_id, mid)
            await safe(bot.send_message, conn["user_chat_id"], header + "\n⚠️ Telegram не отдал файл.")
    return True


@router.edited_business_message()
async def on_edited(msg: Message, bot: Bot, db: DB):
    cid, new_text = msg.business_connection_id, message_text(msg)
    async with _chat_locks(cid, msg.chat.id):
        conn = await get_conn(bot, db, cid)
        if conn is None or await db.is_ignored(conn["user_id"], msg.chat.id):
            return
        old = await db.get_message(cid, msg.chat.id, msg.message_id)
        changed = old is not None and old["text"] != new_text
        if msg.location or (old is not None and old["text"] is None and not (msg.text or msg.caption)):
            changed = False  # a live location just moves; the other case was saved before such messages were described
        if changed:
            await db.mark_edited(cid, msg.chat.id, msg.message_id, old["text"], int(msg.date.timestamp()))
        await store(bot, db, msg)
    ach.request_check(bot, db, conn["user_id"])
    if not changed:
        return
    s = await db.get_settings(conn["user_id"])
    own = old["from_id"] == conn["user_id"]
    if not s["notify_edited"] or (own and not s["notify_own"]):
        return
    if not (await status(db, conn["user_id"]))[0]:
        await nudge(bot, db, conn, 1)
        return
    now, chat = int(time.time()), conn["user_chat_id"]
    if not (s["rich_view"] and await rich.send(bot, chat, notices.edited_blocks(old, new_text, own, now))):
        await send_parts(bot, chat, notices.edited_parts(old, new_text, own, now), notices.keyboard(old, own))


async def send_parts(bot: Bot, chat: int, parts: list[str], markup):
    """Ordinary messages one after another, the buttons are under the last one."""
    for i, text in enumerate(parts, 1):
        await safe(bot.send_message, chat, text, reply_markup=markup if i == len(parts) else None)


def _media_source(row):
    """(bot method name, file) to resend the media of a saved message, or Nones."""
    sender, path = MEDIA.get(row["media_kind"]), row["media_path"]
    # prefer the local copy; if it is not downloaded (yet), resend by Telegram file_id
    src = FSInputFile(path) if path and Path(path).exists() else row["media_file_id"]
    return (sender, src) if sender and src else (None, None)


async def notify_deleted(bot: Bot, chat: int, row, own: bool, rich_view: bool, now: int):
    markup = notices.keyboard(row, own)
    kind = row["media_kind"]
    sender, src = _media_source(row)
    if sender:
        if kind in ("video_note", "sticker"):  # these can't have a caption
            await safe(bot.send_message, chat, notices.deleted_html(row, own, now), reply_markup=markup)
            if await safe(getattr(bot, sender), chat, src) is None:
                await safe(bot.send_message, chat, "⚠️ Не удалось отправить файл.")
            return
        caption, *rest = notices.deleted_parts(row, own, now, limit=700)
        if await safe(getattr(bot, sender), chat, src, caption=caption, reply_markup=None if rest else markup):
            await send_parts(bot, chat, rest, markup)
            return
    if rich_view and row["text"] and not kind and await rich.send(bot, chat, notices.deleted_blocks(row, own, now)):
        return
    parts = notices.deleted_parts(row, own, now)
    if kind:
        parts[-1] += "\n⚠️ Не удалось отправить файл."
    await send_parts(bot, chat, parts, markup)


async def notify_deleted_many(bot: Bot, chat: int, rows: list, owner: int, rich_view: bool, now: int):
    """Many deletions at once: one collapsible list, then the media files without a sound."""
    if rich_view and len(rows) >= notices.BULK_FROM:
        parts = notices.bulk_blocks(rows, owner, now)
        shown = 0
        for i, blocks in enumerate(parts):
            if not await rich.send(bot, chat, blocks, disable_notification=i > 0):
                break
            shown += 1
        if shown == len(parts):
            for row in rows:
                sender, src = _media_source(row)
                if not sender:
                    continue
                stamp = notices.when(row["date"], now)
                extra = {} if row["media_kind"] in ("video_note", "sticker") else {"caption": f"🗑 Отправлено {stamp}"}
                if await safe(getattr(bot, sender), chat, src, disable_notification=True, **extra) is None:
                    await safe(bot.send_message, chat, f"⚠️ Не удалось отправить файл, отправленный {stamp}.",
                               disable_notification=True)
            return
    for row in rows:
        try:
            await notify_deleted(bot, chat, row, row["from_id"] == owner, rich_view, now)
        except Exception:
            log.exception("failed to notify about deleted message %s", row["message_id"])


CLEAR_WAIT = 5       # seconds: a big chat is deleted by several updates in a row
CLEAR_FROM = 3       # fewer messages are an ordinary deletion
OLD_FROM = 10        # this many messages from before the connection are worth mentioning
_clearing: dict[tuple, dict] = {}


def note_clearing(bot: Bot, db: DB, cid: str, chat, rows: list):
    """Collect the deletions of a chat; once they stop, see whether the whole chat is gone."""
    key = (cid, chat.id)
    c = _clearing.get(key)
    if c is None:
        c = _clearing[key] = {"total": 0, "missing": 0}
        task = asyncio.create_task(_after_clearing(bot, db, key, chat))
        _bg_tasks.add(task)
        task.add_done_callback(_bg_tasks.discard)
    c["total"] += len(rows)
    c["missing"] += sum(r is None for r in rows)
    c["at"] = time.monotonic()


async def _after_clearing(bot: Bot, db: DB, key: tuple, chat):
    cid, chat_id = key
    try:
        while (left := _clearing[key]["at"] + CLEAR_WAIT - time.monotonic()) > 0:
            await asyncio.sleep(left)
        c = _clearing.pop(key)
        await tell_cleared(bot, db, cid, chat, c["total"], c["missing"])
    except Exception:
        log.exception("cannot tell about a cleared chat %s", chat_id)
    finally:
        _clearing.pop(key, None)


async def tell_cleared(bot: Bot, db: DB, cid: str, chat, total: int, missing: int):
    """Also when only the owner's own or unknown messages are gone, which ordinary notifications don't mention."""
    known = total - missing
    if total < CLEAR_FROM or (not known and missing < OLD_FROM):
        return
    conn = await db.get_connection(cid)
    if conn is None:
        return
    owner, to, now = conn["user_id"], conn["user_chat_id"], int(time.time())
    s = await db.get_settings(owner)
    if not s["notify_deleted"] or not (await status(db, owner))[0]:
        return
    name = chat.full_name or await db.chat_name(owner, chat.id) or str(chat.id)
    if not known:
        if not s["notify_unknown"]:  # otherwise it has been said already
            await safe(bot.send_message, to, notices.old_deleted_html(name, missing, now))
        return
    if await db.live_messages(cid, chat.id):
        return  # only a part of the chat: the ordinary notification is enough
    rows = await db.history(owner, chat.id)
    log.info("chat %s cleared: %s messages, %s unknown", chat.id, total, missing)
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="👤 Открыть карточку чата", callback_data=f"chat:{chat.id}")]])
    text = notices.cleared_html(name, total, missing, now)
    data = await asyncio.to_thread(notices.transcript, rows)
    if await safe(bot.send_document, to, BufferedInputFile(data, filename=f"chat_{chat.id}.txt"), caption=text, reply_markup=kb) is None:
        await safe(bot.send_message, to, text.replace("в этом файле", "в карточке чата"), reply_markup=kb)


@router.deleted_business_messages()
async def on_deleted(event: BusinessMessagesDeleted, bot: Bot, db: DB):
    cid = event.business_connection_id
    # Telegram does not say WHO deleted the messages, so log everything we know
    log.info("deleted_business_messages chat=%s ids=%s", event.chat.id, list(event.message_ids))
    async with _chat_locks(cid, event.chat.id):
        conn = await get_conn(bot, db, cid)
        if conn is None:
            log.info("  skipped: unknown or disabled business connection")
            return
        if await db.is_ignored(conn["user_id"], event.chat.id):
            log.info("  skipped: chat is ignored")
            return
        await db.mark_deleted(cid, event.chat.id, event.message_ids)
        deleted_rows = [await db.get_message(cid, event.chat.id, mid) for mid in event.message_ids]
    note_clearing(bot, db, cid, event.chat, deleted_rows)
    now_ts = int(time.time())
    await ach.on_deletion(db, conn["user_id"], deleted_rows, now_ts)
    ach.request_check(bot, db, conn["user_id"])
    s = await db.get_settings(conn["user_id"])
    if not s["notify_deleted"]:
        log.info("  skipped: deletion notifications are off")
        return
    active = (await status(db, conn["user_id"]))[0]
    missing = hidden = 0
    found, to_show = [], []
    for mid, row in zip(event.message_ids, deleted_rows):
        if row is None:
            missing += 1
            continue
        found.append((mid, row["from_id"] == conn["user_id"]))
        if row["from_id"] != conn["user_id"] or s["notify_own"]:
            if active:
                to_show.append(row)
            else:
                hidden += 1
    if to_show:
        await notify_deleted_many(bot, conn["user_chat_id"], to_show, conn["user_id"], bool(s["rich_view"]), now_ts)
    log.info(
        "  in db: %s (id, own)=%s; not in db: %s; shown_notification=%s",
        len(found), found, missing, bool(active and s["notify_unknown"]) if missing else "n/a",
    )
    if hidden:
        await nudge(bot, db, conn, hidden)
    if missing and active and s["notify_unknown"]:
        await safe(
            bot.send_message,
            conn["user_chat_id"],
            f"🗑 <b>Удалено сообщений: {missing}</b>\n"
            f"💬 В чате с {esc(event.chat.full_name)}\n"
            "<i>Кто их удалил, Telegram не сообщает. В базе бота их нет: они могли прийти "
            "до подключения, пока бот был выключен или чат не входил в список доступных боту.</i>",
            reply_markup=quick_ignore_kb(event.chat.id, False),
        )


async def on_error(event: ErrorEvent):
    log.error("Unhandled error in handler", exc_info=event.exception)
    return True


def build_dispatcher(db: DB) -> Dispatcher:
    dp = Dispatcher(db=db)
    dp.include_router(router)
    dp.include_router(ui_router)
    dp.errors.register(on_error)
    register_middlewares(dp)
    return dp


async def selfcheck():
    """Run by the updater in a separate process before the new code replaces the old one (no network, no real data)."""
    with tempfile.TemporaryDirectory() as d:
        db = DB(str(Path(d) / "check.db"))
        await db.open()
        try:
            build_dispatcher(db).resolve_used_update_types()
            await db.get_settings(1)
            await db.ach_metrics(1)
            await db.people_due(1)
            await db.person_owners(1)
        finally:
            await db.close()


async def main():
    setup_logging()
    token = os.getenv("BOT_TOKEN")
    if not token:
        raise SystemExit("Задайте BOT_TOKEN в .env")
    db_path = os.getenv("DB_PATH", "data/bot.db")
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    db = DB(db_path)
    await db.open()
    bot = Bot(token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    await log_startup(bot, db, MEDIA_DIR)
    dp = build_dispatcher(db)
    terms_cmd = [BotCommand(command="terms", description="Оферта и условия")] if OFFER_URL else []
    await safe(
        bot.set_my_commands,
        [
            BotCommand(command="start", description="Меню"),
            BotCommand(command="paysupport", description="Поддержка по оплате"),
            BotCommand(command="support", description="Написать в поддержку"),
        ] + terms_cmd,
    )
    for admin in ADMINS:
        await safe(
            bot.set_my_commands,
            [
                BotCommand(command="start", description="Меню"),
                BotCommand(command="addfriend", description="Добавить друга: /addfriend @ник"),
                BotCommand(command="delfriend", description="Снять доступ: /delfriend @ник"),
                BotCommand(command="friends", description="Список друзей"),
                BotCommand(command="refund", description="Возврат звёзд: /refund ID"),
                BotCommand(command="src", description="Ссылка для рекламы: /src название"),
                BotCommand(command="paysupport", description="Поддержка по оплате"),
                BotCommand(command="support", description="Написать в поддержку"),
            ] + terms_cmd,
            scope=BotCommandScopeChat(chat_id=admin),
        )
    task = asyncio.create_task(backup_loop(bot, db))
    task2 = asyncio.create_task(reminder_loop(bot, db))
    task3 = asyncio.create_task(channel_loop(bot, db))
    task4 = asyncio.create_task(ach.achievements_loop(bot, db))
    task5 = asyncio.create_task(updater.after_start(bot, db, ADMINS))
    task6 = asyncio.create_task(updater.auto_loop(bot, db, ADMINS))
    task7 = asyncio.create_task(people.people_loop(bot, db))
    updater.attach(dp)
    try:
        await dp.start_polling(
            bot, allowed_updates=dp.resolve_used_update_types(),
            tasks_shutdown_timeout=20,  # finish the updates already taken before the database is closed
        )
    finally:
        for t in (task, task2, task3, task4, task5, task6, task7):
            t.cancel()
        await db.close()
        await bot.session.close()
    if updater.restart_requested:  # self-update: start the new code in this same process
        updater.exec_restart()


if __name__ == "__main__":
    asyncio.run(main())
