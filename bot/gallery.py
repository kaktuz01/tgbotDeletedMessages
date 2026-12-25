"""Saved photos, videos, voice messages and files of one chat, newest first, page by page."""
import logging
import os

from aiogram import Bot
from aiogram.types import FSInputFile, InputMediaAudio, InputMediaDocument, InputMediaPhoto, InputMediaVideo

from .notices import KINDS, split_name, when
from .safe import safe
from .util import cut, esc

log = logging.getLogger("bot.gallery")
PAGE = 20
ALBUM = 10                     # Telegram's limit
ALBUM_BYTES = 45 * 1024 * 1024  # one request with ten big videos would time out
TOGETHER = {"photo": "visual", "video": "visual", "document": "document", "audio": "audio"}  # what may share an album
INPUT = {"photo": InputMediaPhoto, "video": InputMediaVideo, "document": InputMediaDocument, "audio": InputMediaAudio}


def _local(row) -> bool:
    return bool(row["media_path"]) and os.path.exists(row["media_path"])


def _source(row):
    return FSInputFile(row["media_path"]) if _local(row) else row["media_file_id"]


def caption(row, owner: int, now: int) -> str:
    who = "Вы" if row["from_id"] == owner else cut(split_name(row["from_name"])[0], 60)[0]
    text = cut(row["text"], 800)[0]
    return (f"<b>{esc(who)}</b> · {esc(when(row['date'], now))}" + (" · 🗑 удалено" if row["deleted"] else "")
            + (f"\n{esc(text)}" if text else ""))


def albums(rows: list[dict]) -> list[list[dict]]:
    """Photos and videos together, then files, then music; voices, circles and GIFs can only go one by one."""
    out: list[list[dict]] = []
    for group in ("visual", "document", "audio"):
        part, size = [], 0
        for row in (r for r in rows if TOGETHER.get(r["media_kind"]) == group):
            n = os.path.getsize(row["media_path"]) if _local(row) else 0
            if part and (len(part) == ALBUM or size + n > ALBUM_BYTES):
                out.append(part)
                part, size = [], 0
            part.append(row)
            size += n
        if part:
            out.append(part)
    return out + [[r] for r in rows if r["media_kind"] not in TOGETHER]


async def _send_one(bot: Bot, chat: int, row, owner: int, now: int) -> bool:
    src, kind = _source(row), row["media_kind"]
    if not src:
        return False
    extra = {"caption": caption(row, owner, now)}
    if kind == "video_note":  # a circle cannot have a caption
        await safe(bot.send_message, chat, f"{KINDS[kind][0]} {caption(row, owner, now)}", disable_notification=True)
        extra = {}
    return await safe(getattr(bot, f"send_{kind}"), chat, src, disable_notification=True, **extra) is not None


async def send_page(bot: Bot, chat: int, rows: list[dict], owner: int, now: int) -> int:
    """Returns how many files could not be sent."""
    failed = 0
    for part in albums(rows):
        if len(part) > 1:
            media = [INPUT[r["media_kind"]](media=_source(r), caption=caption(r, owner, now)) for r in part]
            if await safe(bot.send_media_group, chat, media, disable_notification=True) is not None:
                continue
            log.info("an album was refused, sending %s files one by one", len(part))  # one bad file spoils all of it
        for row in part:
            failed += not await _send_one(bot, chat, row, owner, now)
    return failed
