"""How notifications about deleted and edited messages look.

Each one has a rich version and an ordinary HTML version: the latter is used when the user turned the new look off
or Telegram refused the rich message. Telegram does not say WHO deleted a message, so the wording stays neutral.
"""
import difflib
import re
from datetime import datetime

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from . import rich
from .util import cut, esc, fmt_ts, get_tz, plural, quote, tg_len

BULK_FROM = 3             # this many deletions at once are shown as one message
BULK_CHARS = 25_000       # Telegram's limit is 32 768 characters in a rich message
BULK_ROWS = 100
TABLE_CHARS = 150         # longer edits don't fit two narrow columns on a phone
KINDS = {
    "photo": ("📷", "фото"), "video": ("🎬", "видео"), "voice": ("🎤", "голосовое"), "video_note": ("⭕", "кружок"),
    "audio": ("🎵", "аудио"), "animation": ("🎞", "GIF"), "sticker": ("🏷", "стикер"), "document": ("📎", "файл"),
}


def split_name(full: str | None) -> tuple[str, str | None]:
    """'Аня (@anya)' -> ('Аня', '@anya')"""
    full = full or "?"
    m = re.fullmatch(r"(.*?)\s*\((@\w+)\)", full, re.S)
    return ((m.group(1) or m.group(2)), m.group(2)) if m else (full, None)


def _short(name: str, limit: int = 40) -> str:
    return name if len(name) <= limit else name[:limit - 1] + "…"


def when(ts: int, ref: int) -> str:
    """'в 21:14' on the same day as ref, otherwise with the date."""
    d, r = datetime.fromtimestamp(ts, get_tz()), datetime.fromtimestamp(ref, get_tz())
    if d.date() == r.date():
        return f"в {d:%H:%M}"
    return f"{d:%d.%m} в {d:%H:%M}" if d.year == r.year else f"{d:%d.%m.%Y} в {d:%H:%M}"


def _who(row, own: bool) -> str:
    return f"Вы, чат «{_short(row['chat_name'] or '?')}»" if own else _short(split_name(row["from_name"])[0])


def _footer(row, own: bool, now: int, verb: str) -> str:
    user = None if own else split_name(row["from_name"])[1]
    return (f"{user} · " if user else "") + f"отправлено {when(row['date'], now)}, {verb} {when(now, now)}"


def _chat_url(row, own: bool) -> str | None:
    user = None if own else split_name(row["from_name"])[1]
    return f"https://t.me/{user[1:]}" if user else None


def keyboard(row, own: bool) -> InlineKeyboardMarkup:
    """Buttons under an ordinary (not rich) notification."""
    url = _chat_url(row, own)
    line = [InlineKeyboardButton(text="💬 Открыть чат", url=url, style="primary")] if url else []
    line.append(InlineKeyboardButton(text="🔕 Не следить", callback_data=f"qi:{row['chat_id']}:1"))
    return InlineKeyboardMarkup(inline_keyboard=[line])


def _buttons(row, own: bool) -> dict:
    url = _chat_url(row, own)
    items = [{"text": "💬 Открыть чат", "url": url, "style": "primary"}] if url else []
    items.append({"text": "🔕 Не следить", "callback_data": f"qi:{row['chat_id']}:1"})
    return rich.buttons(*items)


# ---------------- one deleted message ----------------

def _deleted_title(row, own: bool) -> str:
    kind = KINDS.get(row["media_kind"])
    what = f"{kind[1]} — удалено" if kind else "сообщение удалено"
    return f"🗑 {_who(row, own)}: {what}"


def deleted_blocks(row, own: bool, now: int) -> list[dict]:
    return [rich.quote_block([
        rich.p(rich.bold(_deleted_title(row, own))),
        rich.quote_block(rich.text_blocks(row["text"])),
        rich.p(rich.italic(_footer(row, own, now, "удалено"))),
        _buttons(row, own),
    ])]


def deleted_html(row, own: bool, now: int, limit: int = 3000) -> str:
    body = quote(row["text"], limit) + "\n" if row["text"] or not row["media_kind"] else ""
    return f"<b>{esc(_deleted_title(row, own))}</b>\n{body}<i>{esc(_footer(row, own, now, 'удалено'))}</i>"


def _rest(text: str) -> list[str]:
    """What did not fit into the first message, as further messages."""
    out = []
    while text:
        head, text = cut(text, 3500)
        out.append(quote(head, 3500))
    return out


def deleted_parts(row, own: bool, now: int, limit: int = 3000) -> list[str]:
    """The notification as ordinary messages: the text is never cut, the end of a long one goes to the next message."""
    return [deleted_html(row, own, now, limit)] + _rest(cut(row["text"], limit)[1])


# ---------------- the whole chat is gone ----------------

def transcript(rows) -> bytes:
    """The saved correspondence as a text file."""
    out = []
    for r in rows:
        flags = (" [удалено]" if r["deleted"] else "") + (" [изменено]" if r["edited"] else "")
        content = r["text"] or ""
        if r["media_kind"]:
            content = f"[{r['media_kind']}] {content}".strip()
        out.append(f"[{fmt_ts(r['date'])}] {r['from_name']}{flags}: {content}")
    return "\n".join(out).encode()


def cleared_html(name: str, total: int, missing: int, now: int) -> str:
    n = f"{total} {plural(total, 'сообщение', 'сообщения', 'сообщений')}"
    old = f"\nИз них {missing} мне неизвестны: скорее всего, они отправлены до подключения бота." if missing else ""
    return (f"<b>🧹 {esc(_short(name))}: чат очищен</b>\nУдалено {n}.{old}\n"
            f"Всё, что я успел сохранить, в этом файле.\n<i>Удалено {when(now, now)}</i>")


def old_deleted_html(name: str, missing: int, now: int) -> str:
    n = f"{missing} {plural(missing, 'сообщение', 'сообщения', 'сообщений')}"
    return (f"<b>🧹 {esc(_short(name))}: удалено {n}</b>\nСкорее всего, они отправлены до подключения бота, поэтому их текста у меня нет."
            f"\n<i>Удалено {when(now, now)}</i>")


# ---------------- a new name ----------------

def _rename_row(chat_id: int, name: str, username: str | None) -> dict:
    return {"chat_id": chat_id, "from_name": f"{name} (@{username})" if username else name}


def _rename_title(old: dict, name: str, username: str | None) -> str:
    if old["name"] != name:
        return f"🪪 {_short(old['name'])} теперь {_short(name)}"
    what = "сменился ник" if old["username"] and username else ("появился ник" if username else "ника больше нет")
    return f"🪪 {_short(name)}: {what}"


def _rename_changes(old: dict, name: str, username: str | None) -> list[list[str]]:
    rows = [["Имя", old["name"], name]] if old["name"] != name else []
    if old["username"] != username:
        rows.append(["Ник", *(f"@{x}" if x else "нет" for x in (old["username"], username))])
    return rows


def renamed_blocks(chat_id: int, old: dict, name: str, username: str | None, now: int) -> list[dict]:
    return [rich.heading(_rename_title(old, name, username)),
            rich.table(["Что", "Было", "Стало"], _rename_changes(old, name, username)),
            rich.footer(f"Заметил {when(now, now)}"), _buttons(_rename_row(chat_id, name, username), False)]


def renamed_html(old: dict, name: str, username: str | None, now: int) -> str:
    lines = [f"{what}: {esc(was)} → <b>{esc(new)}</b>" for what, was, new in _rename_changes(old, name, username)]
    return f"<b>{esc(_rename_title(old, name, username))}</b>\n" + "\n".join(lines) + f"\n<i>Заметил {when(now, now)}</i>"


def photo_html(name: str, had: bool, has: bool, now: int) -> str:
    what = "новая аватарка" if had and has else ("появилась аватарка" if has else "аватарки больше нет")
    return f"<b>🖼 {esc(_short(name))}: {what}</b>\n<i>Заметил {when(now, now)}</i>"


def renamed_keyboard(chat_id: int, name: str, username: str | None) -> InlineKeyboardMarkup:
    return keyboard(_rename_row(chat_id, name, username), False)


# ---------------- many deleted at once ----------------

def bulk_blocks(rows: list, owner_id: int, now: int) -> list[list[dict]]:
    """Rich messages listing all the deleted rows; several if they don't fit into one. Texts are never cut."""
    parts, cur, size = [], [], 0
    for r in rows:
        n = len(r["text"] or "") + 60
        if cur and (size + n > BULK_CHARS or len(cur) >= BULK_ROWS):
            parts.append(cur)
            cur, size = [], 0
        cur.append(r)
        size += n
    parts.append(cur)
    partner = next((r for r in rows if r["from_id"] != owner_id), None)
    ref = partner or rows[0]
    n = len(rows)
    title = f"🗑 {_who(ref, partner is None)}: удалено {n} {plural(n, 'сообщение', 'сообщения', 'сообщений')}"
    out = []
    for i, part in enumerate(parts, 1):
        lines = []
        for r in part:
            icon, kind = KINDS.get(r["media_kind"], ("", ""))
            media = f"{icon} {kind}" if kind else ""
            text = " ".join((r["text"] or "").splitlines())
            me = "Вы: " if partner is not None and r["from_id"] == owner_id else ""
            stamp = when(r["date"], now).removeprefix("в ")
            lines.append(rich.p(rich.bold(stamp), f" {me}{' · '.join(x for x in (media, text) if x) or '(пусто)'}"))
        summary = "Показать сообщения" + (f" · часть {i} из {len(parts)}" if len(parts) > 1 else "")
        blocks = [rich.heading(title), rich.details(summary, lines)]
        if i == len(parts):
            blocks += [rich.footer(f"Удалено {when(now, now)}"), _buttons(ref, partner is None)]
        out.append(blocks)
    return out


# ---------------- edits ----------------

def _marked(old: str, new: str):
    """The new text with changed words in bold (plain if nearly everything changed)."""
    a, b = re.findall(r"\S+|\s+", old), re.findall(r"\S+|\s+", new)
    m = difflib.SequenceMatcher(None, a, b, autojunk=False)
    if m.ratio() < 0.4:
        return new
    out = []
    for op, _, _, j1, j2 in m.get_opcodes():
        piece = "".join(b[j1:j2])
        if piece:
            out.append(piece if op == "equal" or not piece.strip() else rich.bold(piece))
    return out or new


def edited_blocks(row, new_text: str | None, own: bool, now: int) -> list[dict]:
    old, new = row["text"] or "", new_text or ""
    if old and new and max(len(old), len(new)) <= TABLE_CHARS and "\n" not in old + new:
        body = [rich.table(["Было", "Стало"], [[old, _marked(old, new)]])]
    else:
        body = [rich.p(rich.bold("Было")), rich.quote_block(rich.text_blocks(old), expandable=len(old) > 300),
                rich.p(rich.bold("Стало")), rich.quote_block(rich.text_blocks(new), expandable=len(new) > 300)]
    return [rich.heading(f"✏️ {_who(row, own)}: сообщение изменено"), *body,
            rich.footer(_footer(row, own, now, "изменено")), _buttons(row, own)]


def edited_html(row, new_text: str | None, own: bool, now: int) -> str:
    return (f"<b>✏️ {esc(_who(row, own))}: сообщение изменено</b>\n"
            f"<b>Было:</b>\n{quote(row['text'], 1500)}\n<b>Стало:</b>\n{quote(new_text, 1500)}\n"
            f"<i>{esc(_footer(row, own, now, 'изменено'))}</i>")


def edited_parts(row, new_text: str | None, own: bool, now: int) -> list[str]:
    """Like deleted_parts: both versions in full."""
    old, new = row["text"] or "", new_text or ""
    if tg_len(old) <= 1500 and tg_len(new) <= 1500:
        return [edited_html(row, new_text, own, now)]
    first, rest = cut(old, 3000)
    parts = [f"<b>✏️ {esc(_who(row, own))}: сообщение изменено</b>\n<b>Было:</b>\n{quote(first, 3000)}", *_rest(rest)]
    first, rest = cut(new, 3000)
    parts += [f"<b>Стало:</b>\n{quote(first, 3000)}", *_rest(rest)]
    parts[-1] += f"\n<i>{esc(_footer(row, own, now, 'изменено'))}</i>"
    return parts
