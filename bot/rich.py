"""Building blocks of Telegram's rich messages (Bot API 10.x) and safe sending.

Text inside blocks is literal: it must NOT be HTML-escaped.
"""
import html
import logging
import re

from aiogram import Bot

from .safe import safe

log = logging.getLogger("bot.rich")
MAX_LINES = 60


def bold(text) -> dict:
    return {"type": "bold", "text": text}


def italic(text) -> dict:
    return {"type": "italic", "text": text}


def p(*parts) -> dict:
    return {"type": "paragraph", "text": list(parts) if len(parts) > 1 else parts[0]}


def heading(text: str) -> dict:
    return {"type": "heading", "text": text, "size": 3}


def footer(text) -> dict:
    return {"type": "footer", "text": text}


def quote_block(blocks: list[dict], expandable: bool = False) -> dict:
    return {"type": "expandable_blockquote" if expandable else "blockquote", "blocks": blocks}


def details(summary: str, blocks: list[dict]) -> dict:
    return {"type": "details", "summary": summary, "blocks": blocks}


def buttons(*items: dict) -> dict:
    return {"type": "buttons", "buttons": list(items)}


def table(head: list, rows: list[list], striped: bool = False) -> dict:
    def cell(text, header=False):
        return {"text": text, "align": "left", "valign": "top", **({"is_header": True} if header else {})}

    return {"type": "table", "is_bordered": True, "is_striped": striped,
            "cells": [[cell(t, True) for t in head]] + [[cell(t) for t in r] for r in rows]}


def text_blocks(text: str) -> list[dict]:
    """A user's text, one paragraph per line, so that line breaks are kept."""
    lines = [x for x in (text or "").splitlines() if x.strip()]
    if len(lines) > MAX_LINES:
        lines = lines[:MAX_LINES - 1] + [" ".join(lines[MAX_LINES - 1:])]
    return [p(x) for x in lines] or [p(italic("(пусто)"))]


async def _call(bot: Bot, method: str, blocks: list[dict], **kwargs) -> bool:
    try:
        from aiogram import methods
        from aiogram.types import InputRichMessage

        request = getattr(methods, method)(rich_message=InputRichMessage(blocks=blocks), **kwargs)
    except Exception as e:  # an older aiogram or a bad block: the caller falls back to an ordinary message
        log.warning("cannot build a rich message: %s", e)
        return False
    return await safe(bot, request) is not None


async def send(bot: Bot, chat_id: int, blocks: list[dict], **kwargs) -> bool:
    """False if it was not sent; the caller must then send an ordinary message."""
    return await _call(bot, "SendRichMessage", blocks, chat_id=chat_id, **kwargs)


async def edit(bot: Bot, chat_id: int, message_id: int, blocks: list[dict], **kwargs) -> bool:
    return await _call(bot, "EditMessageText", blocks, chat_id=chat_id, message_id=message_id, parse_mode=None, **kwargs)


def inline(markup: str):
    """RichText from our own simple HTML line with <b>, <i> and <code> (user parts must already be escaped)."""
    out: list = []
    stack: list[str] = []
    names = {"b": "bold", "i": "italic", "code": "code"}
    for token in re.split(r"(</?(?:b|i|code)>)", markup):
        if not token:
            continue
        if re.fullmatch(r"<(b|i|code)>", token):
            stack.append(names[token[1:-1]])
        elif re.fullmatch(r"</(b|i|code)>", token):
            if stack:
                stack.pop()
        else:
            node = html.unescape(token)
            for kind in reversed(stack):
                node = {"type": kind, "text": node}
            out.append(node)
    return out[0] if len(out) == 1 else out or ""


def lines(markup: str) -> list[dict]:
    """One paragraph per non-empty line of our own simple HTML."""
    return [p(inline(x)) for x in markup.split("\n") if x.strip()]
