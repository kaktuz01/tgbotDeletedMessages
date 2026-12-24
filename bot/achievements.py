"""Achievements: tiered goals computed from the stored data, bonus days, cards and the anonymous top."""
import asyncio
import io
import logging
import re
import time
from datetime import datetime
from pathlib import Path

from aiogram import Bot
from aiogram.types import BufferedInputFile, InlineKeyboardButton, InlineKeyboardMarkup
from PIL import Image, ImageDraw

from . import rich
from .billing import ADMINS, status
from .channel import _bg
from .db import DB
from .recap import _fit, _font, _gradient_text, _panel
from .safe import safe
from .util import KeyedLocks, get_tz, plural

log = logging.getLogger("bot.achievements")
EMOJI = Path(__file__).parent / "assets" / "emoji"
INITIAL_CAP_DAYS = 7          # retroactive unlocks on the first count give at most this many days
FEATURES = ("export", "backup", "recap", "rating", "ignore", "settings")

# id, emoji file, name, what is counted, metric, thresholds
TIERED = [
    ("keeper", "Хранитель", "сохранено сообщений", "saved", [100, 500, 1000, 5000, 10000, 25000, 50000, 100000]),
    ("detective", "Детектив", "поймано удалённых сообщений", "caught_del", [1, 10, 25, 50, 100, 250, 500, 1000]),
    ("corrector", "Корректор", "поймано правок", "edits", [1, 10, 25, 50, 100, 250, 500]),
    ("photo", "Фотоархив", "поймано удалённых фото и видео", "caught_media", [1, 10, 25, 50, 100, 250]),
    ("voice", "Голос эпохи", "поймано удалённых голосовых и кружков", "caught_voice", [1, 10, 25, 50, 100]),
    ("chatter", "Болтун", "ваших сообщений сохранено", "own", [100, 500, 2000, 5000, 10000, 25000]),
    ("company", "Душа компании", "разных собеседников", "chats", [3, 5, 10, 20, 50, 100]),
    ("oldtimer", "Старожил", "дней с ботом", "days", [7, 30, 90, 180, 365, 730]),
    ("patron", "Меценат", "оплачено месяцев подписки", "paid", [1, 3, 6, 12, 24]),
    ("ambassador", "Амбассадор", "друзей подключили бота", "refs", [1, 3, 5, 10, 25, 50]),
    ("explorer", "Исследователь", "функций бота попробовано", "features", [1, 2, 4, 6]),
]
# id, emoji file, name, description, kind (seasonal / secret), event that unlocks it
SINGLE = [
    ("recap2026", "recap", "Итоги 2026", "посмотрели свои итоги 2026 года", "seasonal", "recap2026"),
    ("newyear2027", "newyear", "С Новым 2027", "бот был с вами в новогоднюю ночь", "seasonal", "ny2027"),
    ("midnight", "midnight", "Полуночник", "поймали удаление между 2:00 и 5:00", "secret", "secret_midnight"),
    ("ninja", "ninja", "Ниндзя", "собеседник удалил сообщение быстрее чем за 10 секунд", "secret", "secret_ninja"),
    ("cleanup", "cleanup", "Генеральная уборка", "собеседник удалил 20+ сообщений разом", "secret", "secret_cleanup"),
    ("mind", "mind", "Передумал", "одно сообщение изменили 3 раза", "secret", "secret_mind"),
]
ICONS = {"keeper": "💾", "detective": "🕵️", "corrector": "✏️", "photo": "📸", "voice": "🎤", "chatter": "💬",
         "company": "👥", "oldtimer": "⏳", "patron": "💎", "ambassador": "🤝", "explorer": "🧭"}
TOTAL = sum(len(t[4]) for t in TIERED) + len(SINGLE)
ROMAN = ["", "I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X"]


def reward_for_tier(tier: int) -> int:
    return 0 if tier <= 2 else (1 if tier == 3 else (2 if tier == 4 else 3))


def tier_of(value: int, thresholds: list[int]) -> int:
    return sum(1 for t in thresholds if value >= t)


def has_access_kind(kind: str) -> bool:
    return kind in ("paid", "trial", "free", "admin")


# ---------------- counting ----------------

async def metrics(db: DB, user_id: int, now: int) -> dict:
    m = await db.ach_metrics(user_id)
    for flag, event in (("mind", "secret_mind"), ("rated", "rating"), ("ignored_any", "ignore"), ("last_backup", "backup")):
        if m.get(flag):
            await db.add_event(user_id, event, now)
    events = await db.events(user_id)
    m["days"] = int((now - m["first"]) // 86400) if m.get("first") else 0
    m["features"] = sum(1 for f in FEATURES if f in events)
    m["events"] = events
    return m


async def _record_seasonal(db: DB, user_id: int, now: int):
    """'С Новым 2027': the bot was connected on 1 January 2027."""
    d = datetime.fromtimestamp(now, get_tz())
    if d.year == 2027 and d.month == 1 and d.day == 1 and await db.has_connection(user_id, enabled_only=True):
        await db.add_event(user_id, "ny2027", now)


_eval_locks = KeyedLocks()


async def evaluate(bot: Bot, db: DB, user_id: int, now: int | None = None) -> list[dict]:
    """Unlock what the user has reached, grant bonus days and notify. Returns the unlocks."""
    async with _eval_locks(user_id):  # the hourly check and an event at the same moment must not reward twice
        return await _evaluate(bot, db, user_id, now)


async def _evaluate(bot: Bot, db: DB, user_id: int, now: int | None) -> list[dict]:
    now = now or int(time.time())
    await _record_seasonal(db, user_id, now)  # also without access: this day will not come again
    active, kind, _ = await status(db, user_id, now)
    if not active or not has_access_kind(kind):
        return []  # progress keeps counting in the data; unlocks happen when access returns
    m = await metrics(db, user_id, now)
    have = await db.ach_get(user_id)
    initial = (await db.kv_get(f"ach_init:{user_id}")) is None
    unlocked = []
    for aid, name, what, metric, steps in TIERED:
        new = tier_of(m.get(metric, 0), steps)
        old = have.get(aid, 0)
        if new > old:
            await db.ach_set(user_id, aid, new, now)
            unlocked.append({"id": aid, "name": name, "what": what, "tier": new, "old": old, "value": m.get(metric, 0),
                             "steps": steps, "days": sum(reward_for_tier(t) for t in range(old + 1, new + 1))})
    for aid, emoji, name, desc, kind_, event in SINGLE:
        if aid not in have and event in m["events"]:
            await db.ach_set(user_id, aid, 1, now)
            unlocked.append({"id": aid, "name": name, "what": desc, "tier": 1, "old": 0, "single": True,
                             "emoji": emoji, "kind": kind_, "days": 1})
    if initial:
        await db.kv_set(f"ach_init:{user_id}", now)
    if not unlocked:
        return []
    days = sum(u["days"] for u in unlocked) if kind in ("paid", "trial") else 0
    if initial:
        days = min(days, INITIAL_CAP_DAYS)
    if days:
        await db.add_bonus_days(user_id, days, now)
        await db.kv_set(f"ach_days:{user_id}", int(await db.kv_get(f"ach_days:{user_id}", "0")) + days)
    log.info("achievements for %s: %s (+%s days%s)", user_id,
             ", ".join(f"{u['id']}:{u['tier']}" for u in unlocked), days, ", initial" if initial else "")
    await notify(bot, db, user_id, unlocked, days, initial)
    return unlocked


def _kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🏆 Все ачивки", callback_data="ach", style="primary"),
         InlineKeyboardButton(text="🏅 Топ", callback_data="top")],
    ])


# Telegram's free message effects: a full-screen animation when the message arrives (private chats only)
EFFECT_PARTY = "5046509860389126442"  # 🎉
EFFECT_FIRE = "5104841245755180586"   # 🔥


def effect_for(unlocked: list[dict]) -> str:
    """Fire for the rare ones (secret achievements, tier V and above), confetti for the rest."""
    rare = any(u.get("kind") == "secret" or (not u.get("single") and u["tier"] >= 5) for u in unlocked)
    return EFFECT_FIRE if rare else EFFECT_PARTY


def title_of(u: dict) -> str:
    return u["name"] if u.get("single") else f"{u['name']} {ROMAN[u['tier']]}"


async def notify(bot: Bot, db: DB, user_id: int, unlocked: list[dict], days: int, initial: bool):
    me = await bot.me()
    bonus = f"\n🎁 Бонус: +{days} {plural(days, 'день', 'дня', 'дней')} доступа" if days else ""
    if len(unlocked) == 1 and not initial:
        u = unlocked[0]
        png = await asyncio.to_thread(render_unlock_card, u, me.username, days)
        what = u["what"] if u.get("single") else f"{u['what']}: {u['value']}"
        goal = ""
        if not u.get("single"):
            goal = (f"\n\n<i>До ступени {ROMAN[u['tier'] + 1]} осталось {num(u['steps'][u['tier']] - u['value'])}</i>"
                    if u["tier"] < len(u["steps"]) else "\n\n<i>Это последняя ступень, выше только гордость 👑</i>")
        cap = f"🏆 <b>Новая ачивка: {title_of(u)}</b>\n{what}{bonus}{goal}\n\nПерешлите карточку друзьям 😉"
    else:
        progress = await progress_rows(db, user_id)
        png = await asyncio.to_thread(render_profile_card, progress, me.username)
        lines = [f"• {title_of(u)}" for u in unlocked[:12]]
        if len(unlocked) > 12:
            lines.append(f"• и ещё {len(unlocked) - 12}")
        head = (f"🏆 <b>У вас уже {len(unlocked)} {plural(len(unlocked), 'ачивка', 'ачивки', 'ачивок')}!</b>"
                if initial else f"🏆 <b>Новые ачивки: {len(unlocked)}</b>")
        cap = head + "\n" + "\n".join(lines) + bonus
    async def send(**effect):
        return await safe(bot.send_photo, user_id, BufferedInputFile(png, filename="achievement.png"),
                          caption=cap[:1024], reply_markup=_kb(), **effect)

    if await send(message_effect_id=effect_for(unlocked)) is None:
        await send()  # Telegram refused the effect: the card itself matters more


# ---------------- triggers ----------------

_pending: dict[int, float] = {}  # user -> when the planned check runs
_bg_tasks: set[asyncio.Task] = set()
DEBOUNCE = 3
MESSAGE_DELAY = 60  # ordinary messages come all the time: counting once a minute is enough


def request_check(bot: Bot, db: DB, user_id: int, delay: float | None = None):
    """Check achievements soon (debounced): called after events that may unlock something."""
    delay = DEBOUNCE if delay is None else delay
    due = time.monotonic() + delay
    if _pending.get(user_id, float("inf")) <= due:
        return  # a check is already planned, not later than this one
    _pending[user_id] = due

    async def run():
        try:
            await asyncio.sleep(delay)
            if _pending.get(user_id) == due:  # otherwise an earlier check has replaced this one
                del _pending[user_id]
                await evaluate(bot, db, user_id)
        except Exception:
            log.exception("achievement check failed for %s", user_id)

    task = asyncio.create_task(run())
    _bg_tasks.add(task)
    task.add_done_callback(_bg_tasks.discard)


async def record(bot: Bot, db: DB, user_id: int, event: str):
    """Remember that the user tried a feature (or hit a secret), then check achievements."""
    if await db.add_event(user_id, event, int(time.time())):
        request_check(bot, db, user_id)


async def on_deletion(db: DB, owner_id: int, rows: list, now: int) -> list[str]:
    """Secret events from a deletion: night time, very fast deletion, big clean-up."""
    others = [r for r in rows if r and r["from_id"] != owner_id]
    events = []
    if not others:
        return events
    hour = datetime.fromtimestamp(now, get_tz()).hour
    if 2 <= hour < 5:
        events.append("secret_midnight")
    if any(now - r["date"] <= 10 for r in others):
        events.append("secret_ninja")
    if len(others) >= 20:
        events.append("secret_cleanup")
    for e in events:
        await db.add_event(owner_id, e, now)
    return events


async def achievements_loop(bot: Bot, db: DB):
    await asyncio.sleep(120)
    while True:
        try:
            for uid in set(await db.ach_candidates()) | ADMINS:
                try:
                    await evaluate(bot, db, uid)
                except Exception:  # one user's problem must not stop the others
                    log.exception("achievement check failed for %s", uid)
        except Exception:
            log.exception("achievements loop error")
        await asyncio.sleep(3600)


# ---------------- progress view ----------------

async def progress_rows(db: DB, user_id: int) -> dict:
    now = int(time.time())
    m = await metrics(db, user_id, now)
    have = await db.ach_get(user_id)
    rows = []
    for aid, name, what, metric, steps in TIERED:
        tier = have.get(aid, 0)
        value = m.get(metric, 0)
        nxt = steps[tier] if tier < len(steps) else None
        prev = steps[tier - 1] if tier > 0 else 0
        rows.append({"id": aid, "name": name, "what": what, "tier": tier, "max": len(steps), "value": value,
                     "next": nxt, "prev": prev})
    singles = [{"id": aid, "emoji": emoji, "name": name, "desc": desc, "kind": kind, "done": aid in have}
               for aid, emoji, name, desc, kind, _ in SINGLE]
    opened = sum(have.get(a[0], 0) for a in TIERED) + sum(1 for s in singles if s["done"])
    return {"rows": rows, "singles": singles, "opened": opened, "total": TOTAL,
            "days": int(await db.kv_get(f"ach_days:{user_id}", "0"))}


def bar(value: int, prev: int, nxt: int | None, width: int = 10) -> str:
    if nxt is None:
        return "▰" * width
    span = max(1, nxt - prev)
    filled = max(0, min(width, int(width * (value - prev) / span)))
    return "▰" * filled + "▱" * (width - filled)


def progress_text(p: dict) -> str:
    lines = ["🏆 <b>Ачивки</b>", "━━━━━━━━━━━━━━━━",
             f"Открыто: <b>{p['opened']}</b> из {p['total']}"
             + (f" · 🎁 получено бонусов: {p['days']} {plural(p['days'], 'день', 'дня', 'дней')}" if p["days"] else "")]
    for r in p["rows"]:
        title = f"{r['name']} {ROMAN[r['tier']]}" if r["tier"] else r["name"]
        if r["next"] is None:
            tail = "максимальная ступень ✅"
        else:
            tail = f"до {ROMAN[r['tier'] + 1]}: {r['value']}/{r['next']}"
        lines.append(f"\n{ICONS[r['id']]} <b>{title}</b> · {r['tier']}/{r['max']}\n<code>{bar(r['value'], r['prev'], r['next'])}</code> {tail}")
    secrets = [s for s in p["singles"] if s["kind"] == "secret"]
    seasonal = [s for s in p["singles"] if s["kind"] == "seasonal"]
    sec_open = [s["name"] for s in secrets if s["done"]]
    lines.append(f"\n🤫 <b>Секретные</b>: {len(sec_open)} из {len(secrets)}\n"
                 + " · ".join(sec_open + ["???"] * (len(secrets) - len(sec_open))))
    lines.append("🎄 <b>Сезонные</b>: " + " · ".join(f"{s['name']} {'✅' if s['done'] else '—'}" for s in seasonal))
    lines.append("\n🎁 Бонус: III ступень +1 день, IV +2, V и выше +3, секретные и сезонные +1.")
    return "\n".join(lines)


def num(n: int) -> str:
    return f"{n:,}".replace(",", "\u00a0")  # 3 900, never broken across lines


def _done_share(r: dict) -> float:
    return (r["value"] - r["prev"]) / max(1, r["next"] - r["prev"])


def nearest_goal(p: dict) -> tuple[str, str] | None:
    """('Детектив V', '6'): the started tier that is closest to being reached."""
    rows = [r for r in p["rows"] if r["next"] is not None and 0 < _done_share(r) < 1]  # 1: earned, about to be awarded
    if not rows:
        return None
    r = max(rows, key=_done_share)
    return f"{r['name']} {ROMAN[r['tier'] + 1]}", num(r["next"] - r["value"])


def progress_blocks(p: dict) -> list[dict]:
    """The achievements screen as a rich message: the nearest goals first, everything else collapsed."""
    b = rich.bold
    summary = ["Открыто ", b(f"{p['opened']} из {p['total']}")]
    if p["days"]:
        summary += [" · бонусом получено ", b(f"{p['days']}\u00a0{plural(p['days'], 'день', 'дня', 'дней')}")]
    blocks = [rich.heading("🏆 Мои ачивки"), rich.p(*summary)]

    goals = sorted((r for r in p["rows"] if r["next"] is not None), key=_done_share, reverse=True)
    started = [r for r in goals if 0 < _done_share(r) < 1]
    near = (started or goals)[:3]
    if near:
        inner = [rich.p(b("🎯 Совсем скоро" if started else "🎯 С чего начать"))]
        for r in near:
            inner.append(rich.p(f"{ICONS[r['id']]} ", b(r["name"]), f" → ступень {ROMAN[r['tier'] + 1]}"))
            inner.append(rich.p(f"{bar(r['value'], r['prev'], r['next'])} {num(r['value'])} из {num(r['next'])}"))
        blocks.append(rich.quote_block(inner))

    table = [[f"{ICONS[r['id']]} {r['name']}", f"{ROMAN[r['tier']] or '—'} из {ROMAN[r['max']]}",
              "✅" if r["next"] is None else f"{num(r['value'])}\u00a0/\u00a0{num(r['next'])}"] for r in p["rows"]]
    blocks.append(rich.details("Все ачивки", [rich.table(["Ачивка", "Ступень", "Дальше"], table)]))
    for kind, title in (("secret", "🤫 Секретные"), ("seasonal", "🎄 Сезонные")):
        items = [x for x in p["singles"] if x["kind"] == kind]
        lines = []
        for x in sorted(items, key=lambda x: not x["done"]):
            if x["done"]:
                lines.append(rich.p("✅ ", b(x["name"]), f": {x['desc']}"))
            else:  # a secret one must not be given away
                lines.append(rich.p("🔒 ???" if kind == "secret" else f"🔒 {x['name']}"))
        blocks.append(rich.details(f"{title}: {sum(x['done'] for x in items)} из {len(items)}", lines))
    blocks.append(rich.footer("Бонус: ступень III +1 день, IV +2, V и выше +3, секретные и сезонные +1"))
    return blocks


# ---------------- cards ----------------

def _emoji(name: str, size: int, dim: bool = False) -> Image.Image:
    im = Image.open(EMOJI / f"{name}.png").convert("RGBA").resize((size, size), Image.LANCZOS)
    if dim:
        gray = im.convert("LA").convert("RGBA")
        alpha = gray.getchannel("A").point(lambda a: a * 0.35)
        gray.putalpha(alpha)
        return gray
    return im


def _footer(img: Image.Image, bot_username: str, h: int, pad: int):
    d = ImageDraw.Draw(img)
    d.text((pad, h - 92), "Сейвик — ничего не пропадёт", font=_font("Regular", 28), fill=(148, 163, 184))
    d.text((pad, h - 56), f"@{bot_username}", font=_font("SemiBold", 30), fill=(196, 181, 253))


def _png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="PNG", compress_level=3)
    return buf.getvalue()


def render_unlock_card(u: dict, bot_username: str, days: int = 0) -> bytes:
    w, h, pad = 1080, 1080, 72
    img = _bg(w, h)
    d = ImageDraw.Draw(img)
    tag = "СЕЙВИК · НОВАЯ АЧИВКА"
    tf = _font("SemiBold", 26)
    tw = d.textlength(tag, font=tf)
    _panel(img, (pad, 64, pad + tw + 44, 116), radius=26, fill=(139, 92, 246, 60), outline=(196, 181, 253, 110))
    d = ImageDraw.Draw(img)
    d.text((pad + 22, 74), tag, font=tf, fill=(221, 214, 254))
    # badge
    cx, cy, r = w // 2, 330, 170
    _panel(img, (cx - r, cy - r, cx + r, cy + r), radius=r, fill=(255, 255, 255, 26), outline=(196, 181, 253, 120))
    em = _emoji(u.get("emoji") or u["id"], 220)
    img.alpha_composite(em, (cx - 110, cy - 110))
    d = ImageDraw.Draw(img)
    title = title_of(u)
    big = _font("ExtraBold", 84)
    title = _fit(d, title, big, w - 2 * pad)
    tw = d.textlength(title, font=big)
    _gradient_text(img, ((w - tw) // 2, 530), title, big)
    d = ImageDraw.Draw(img)
    what = u["what"] if u.get("single") else f"{u['what'][:1].upper()}{u['what'][1:]}: {u['value']}"
    sub = _font("Regular", 38)
    what = _fit(d, what, sub, w - 2 * pad)
    d.text(((w - d.textlength(what, font=sub)) // 2, 650), what, font=sub, fill=(203, 213, 225))
    # progress to the next tier
    _panel(img, (pad, 730, w - pad, 880))
    d = ImageDraw.Draw(img)
    if u.get("single") or u["tier"] >= len(u.get("steps", [])):
        d.text((pad + 36, 770), "Максимальная ступень!" if not u.get("single") else "Ачивка открыта!",
               font=_font("ExtraBold", 52), fill=(255, 255, 255))
    else:
        nxt = u["steps"][u["tier"]]
        prev = u["steps"][u["tier"] - 1] if u["tier"] > 0 else 0
        d.text((pad + 36, 752), f"До ступени {ROMAN[u['tier'] + 1]}: {u['value']} / {nxt}", font=_font("SemiBold", 34), fill=(221, 214, 254))
        bx, by, bw = pad + 36, 812, w - 2 * pad - 72
        _panel(img, (bx, by, bx + bw, by + 30), radius=15, fill=(255, 255, 255, 50), outline=None)
        d = ImageDraw.Draw(img)
        frac = max(0.04, min(1.0, (u["value"] - prev) / max(1, nxt - prev)))
        d.rounded_rectangle((bx, by, bx + int(bw * frac), by + 30), 15, fill=(103, 232, 249))
    if days:
        d.text((pad, 910), f"+{days} {plural(days, 'день', 'дня', 'дней')} доступа в подарок",
               font=_font("SemiBold", 34), fill=(134, 239, 172))
    _footer(img, bot_username, h, pad)
    return _png(img)


def render_profile_card(p: dict, bot_username: str) -> bytes:
    w, h, pad = 1080, 1350, 60
    img = _bg(w, h)
    d = ImageDraw.Draw(img)
    d.text((pad, 60), "Мои ачивки", font=_font("ExtraBold", 92), fill=(255, 255, 255))
    _gradient_text(img, (pad, 170), f"{p['opened']} из {p['total']}", _font("ExtraBold", 64))
    cols, gap = 3, 22
    tile_w = (w - 2 * pad - gap * (cols - 1)) // cols
    tile_h, y0 = 212, 290
    tiles = list(p["rows"])
    sec = [s for s in p["singles"] if s["kind"] == "secret"]
    for i, r in enumerate(tiles + [None]):
        x = pad + (i % cols) * (tile_w + gap)
        y = y0 + (i // cols) * (tile_h + gap)
        _panel(img, (x, y, x + tile_w, y + tile_h), radius=28)
        d = ImageDraw.Draw(img)
        if r is None:  # secrets tile
            opened = sum(1 for s in sec if s["done"])
            img.alpha_composite(_emoji("secret", 76, dim=opened == 0), (x + 22, y + 20))
            d = ImageDraw.Draw(img)
            d.text((x + 22, y + 108), "Секретные", font=_font("SemiBold", 28), fill=(255, 255, 255))
            d.text((x + 22, y + 146), f"{opened} из {len(sec)}", font=_font("Regular", 26), fill=(203, 213, 225))
            continue
        img.alpha_composite(_emoji(r["id"], 76, dim=r["tier"] == 0), (x + 22, y + 20))
        d = ImageDraw.Draw(img)
        if r["tier"]:
            badge = ROMAN[r["tier"]]
            bf = _font("ExtraBold", 40)
            d.text((x + tile_w - 22 - d.textlength(badge, font=bf), y + 34), badge, font=bf, fill=(196, 181, 253))
        d.text((x + 22, y + 108), _fit(d, r["name"], _font("SemiBold", 28), tile_w - 44), font=_font("SemiBold", 28), fill=(255, 255, 255))
        bx, by, bw = x + 22, y + 160, tile_w - 44
        _panel(img, (bx, by, bx + bw, by + 16), radius=8, fill=(255, 255, 255, 45), outline=None)
        d = ImageDraw.Draw(img)
        if r["next"] is None:
            frac = 1.0
        else:
            frac = max(0.0, min(1.0, (r["value"] - r["prev"]) / max(1, r["next"] - r["prev"])))
        if frac > 0:
            d.rounded_rectangle((bx, by, bx + max(16, int(bw * frac)), by + 16), 8, fill=(103, 232, 249))
        d.text((bx, by + 22), f"{r['tier']} из {r['max']}", font=_font("Regular", 20), fill=(148, 163, 184))
    _footer(img, bot_username, h, pad)
    return _png(img)


# ---------------- nicknames for the anonymous top ----------------

_LAT2CYR = str.maketrans({"a": "а", "e": "е", "o": "о", "p": "р", "c": "с", "x": "х", "y": "у", "k": "к",
                          "m": "м", "t": "т", "h": "н", "b": "в", "3": "з", "0": "о", "6": "б", "u": "и"})
_BAD = [r"ху[йяеёию]", r"пизд", r"(^|[^а-я])[её]б(а|у|ал|ан|ат|л|ну|ло)", r"бля", r"(^|[^а-я])сук[аи]", r"муда",
        r"пид[оа]р", r"пидр", r"шлюх", r"гандон", r"залуп", r"дроч", r"нахуй", r"хер(?!сон)"]
_RESERVED = ["админ", "admin", "поддержк", "support", "сейвик", "saveik", "модератор", "moderator", "telegram", "телеграм"]
NICK_RE = re.compile(r"^[A-Za-zА-Яа-яЁё0-9 _.\-]{3,16}$")


def nick_error(nick: str) -> str | None:
    """Automatic moderation. Returns a reason to reject or None."""
    n = nick.strip()
    if not NICK_RE.match(n):
        return "3–16 символов: буквы, цифры, пробел, _ . -"
    low = n.lower()
    if any(x in low for x in ("http", "www", "t.me", ".ru", ".com")):
        return "ссылки нельзя"
    if any(r in low for r in _RESERVED):
        return "этот ник зарезервирован"
    norm = re.sub(r"[^а-яё]", "", low.translate(_LAT2CYR))
    spaced = re.sub(r"[^а-яё ]", "", low.translate(_LAT2CYR))
    if any(re.search(p, norm) or re.search(p, spaced) for p in _BAD):
        return "без грубых слов, пожалуйста"
    return None
