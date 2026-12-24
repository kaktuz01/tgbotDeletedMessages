import asyncio
import html
import logging
import os
from datetime import datetime, timezone
from functools import lru_cache
from weakref import WeakValueDictionary
from zoneinfo import ZoneInfo


class KeyedLocks:
    """One asyncio.Lock per key; waiters are served in order, unused locks disappear by themselves."""

    def __init__(self):
        self._locks: WeakValueDictionary = WeakValueDictionary()

    def __call__(self, *key) -> asyncio.Lock:
        lock = self._locks.get(key)
        if lock is None:
            lock = self._locks[key] = asyncio.Lock()
        return lock


def esc(s) -> str:
    return html.escape(str(s or ""))


@lru_cache
def get_tz():
    """Time zone from the TZ env var (e.g. Europe/Moscow); UTC if unset or unknown."""
    name = os.getenv("TZ") or "UTC"
    try:
        return ZoneInfo(name)
    except Exception:
        logging.getLogger("bot").warning("unknown TZ %r, falling back to UTC", name)
        return timezone.utc


def plural(n: int, one: str, few: str, many: str) -> str:
    """Russian plural: 1 оценка, 2 оценки, 5 оценок."""
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def fmt_date(ts: int) -> str:
    return datetime.fromtimestamp(ts, get_tz()).strftime("%d.%m.%Y")


def fmt_short(ts: int) -> str:
    return datetime.fromtimestamp(ts, get_tz()).strftime("%d.%m %H:%M") if ts else "—"


def fmt_ts(ts: int) -> str:
    return datetime.fromtimestamp(ts, get_tz()).strftime("%d.%m.%Y %H:%M:%S")


def full_name(u) -> str:
    if not u:
        return "?"
    return (u.full_name or "") + (f" (@{u.username})" if u.username else "")


def tg_len(text: str) -> int:
    """Length the way Telegram counts it: most emoji take two."""
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def cut(text: str | None, limit: int) -> tuple[str, str]:
    """(beginning that fits the limit, the rest)"""
    text = text or ""
    if tg_len(text) <= limit:
        return text, ""
    used = 0
    for i, ch in enumerate(text):
        used += 2 if ord(ch) > 0xFFFF else 1
        if used > limit:
            return text[:i], text[i:]
    return text, ""


def quote(text, limit: int) -> str:
    """Escaped blockquote; truncated before escaping so HTML entities stay intact."""
    text = cut(text, limit)[0]
    return f"<blockquote>{esc(text)}</blockquote>" if text else "<i>(пусто)</i>"
