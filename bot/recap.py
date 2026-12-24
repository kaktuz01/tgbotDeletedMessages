"""Year in review ("Итоги года"): statistics from the stored messages and a shareable card image."""
import io
import os
import re
from collections import Counter
from datetime import datetime
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from .util import get_tz, plural

FONTS = Path(__file__).parent / "assets" / "fonts"
W, H = 1080, 1350

MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа",
          "сентября", "октября", "ноября", "декабря"]
EMOJI_RE = re.compile(
    "[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F000-\U0001F2FF\u2B50\u2B06\u2194-\u21AA\u3030\u303D]"
)
WORD_RE = re.compile(r"[a-zA-Zа-яА-ЯёЁ]{4,}")
STOP = set("""
это этот эта эти что чтобы как так тебя тебе меня мне если только когда есть тоже сейчас просто очень потом
будет можно нужно вообще кстати ладно давай хорошо спасибо пожалуйста почему зачем который которая которые
было были была будут может могу хочу хочешь знаю знаешь думаю тогда там тут здесь где куда ещё еще уже даже
всех всем всё все весь вся своё свой свою твой твоя моей мой моя наши наша нашим вас вам ваши будем буду
него неё нее них ними него него этого этой этом тому того чего кого кому чем нибудь какой какая какие такой
такая такие тоже тебе себя себе либо или нет нету ага угу окей хаха ахах ахаха haha that this with have just
""".split())


def recap_year(now: datetime | None = None) -> int | None:
    """The recap is shown in December and January (for the year that is ending/ended)."""
    if os.getenv("RECAP_ALWAYS") == "1":
        now = now or datetime.now(get_tz())
        return now.year if now.month >= 2 else now.year - 1
    now = now or datetime.now(get_tz())
    if now.month == 12:
        return now.year
    if now.month == 1:
        return now.year - 1
    return None


def year_bounds(year: int) -> tuple[int, int]:
    tz = get_tz()
    start = int(datetime(year, 1, 1, tzinfo=tz).timestamp())
    end = int(datetime(year + 1, 1, 1, tzinfo=tz).timestamp())
    return start, end


def compute(rows: list[dict], owner_id: int) -> dict:
    """rows: chat_id, chat_name, from_id, from_name, date, text, media_kind, deleted, edited."""
    tz = get_tz()
    s = {"total": len(rows), "mine": 0, "theirs": 0, "deleted": 0, "edited": 0,
         "deleted_mine": 0, "deleted_theirs": 0}
    hours, days, media, chats, deleters = Counter(), Counter(), Counter(), Counter(), Counter()
    emojis, words = Counter(), Counter()
    names: dict[int, str] = {}
    first = None
    for r in rows:
        own = r["from_id"] == owner_id
        s["mine" if own else "theirs"] += 1
        dt = datetime.fromtimestamp(r["date"], tz)
        first = dt if first is None or dt < first else first
        hours[dt.hour] += 1
        days[dt.date()] += 1
        chats[r["chat_id"]] += 1
        names[r["chat_id"]] = r["chat_name"] or str(r["chat_id"])
        if r["media_kind"]:
            media[r["media_kind"]] += 1
        if r["edited"]:
            s["edited"] += 1
        if r["deleted"]:
            s["deleted"] += 1
            if own:
                s["deleted_mine"] += 1
            else:
                s["deleted_theirs"] += 1
                deleters[r["from_name"] or names[r["chat_id"]]] += 1
        text = r["text"] or ""
        if text:
            emojis.update(EMOJI_RE.findall(text))
            words.update(w.lower() for w in WORD_RE.findall(text) if w.lower() not in STOP)
    s["first"] = first
    s["top_hour"] = hours.most_common(1)[0][0] if hours else None
    if days:
        d, n = days.most_common(1)[0]
        s["top_day"], s["top_day_n"] = d, n
    else:
        s["top_day"], s["top_day_n"] = None, 0
    s["media"] = media
    s["photos"] = media.get("photo", 0)
    s["videos"] = media.get("video", 0) + media.get("animation", 0)
    s["voices"] = media.get("voice", 0)
    s["circles"] = media.get("video_note", 0)
    s["top_chats"] = [(names[c], n, c) for c, n in chats.most_common(5)]
    s["top_deleter"] = deleters.most_common(1)[0] if deleters else None
    s["top_emojis"] = [e for e, _ in emojis.most_common(5)]
    s["top_words"] = [w for w, _ in words.most_common(5)]
    return s


def short_name(name: str | None) -> str:
    """'Аня (@anya)' -> 'Аня': the @username only clutters the card."""
    return re.sub(r"\s*\(@[^)]*\)\s*$", "", name or "").strip()


def fmt_day(d) -> str:
    return f"{d.day} {MONTHS[d.month - 1]}"


def caption(s: dict, year: int, chat_name: str | None = None) -> str:
    """Short text under the card, without decorative emoji: only what the card itself does not show (HTML)."""
    from html import escape as e

    lines = [f"<b>Итоги {year} · {e(chat_name)}</b>" if chat_name else f"<b>Мои итоги {year}</b>", ""]
    if s["top_day"]:
        n = s["top_day_n"]
        lines.append(f"Самый насыщенный день — <b>{fmt_day(s['top_day'])}</b>, "
                     f"{n} {plural(n, 'сообщение', 'сообщения', 'сообщений')}")
    if chat_name:
        if s["deleted"]:
            if s["deleted_theirs"] == s["deleted_mine"]:
                lines.append(f"Удаляете поровну — по {s['deleted_mine']}")
            else:
                who = "собеседник" if s["deleted_theirs"] > s["deleted_mine"] else "вы"
                lines.append(f"Чаще удаляет <b>{who}</b>: {max(s['deleted_theirs'], s['deleted_mine'])} "
                             f"против {min(s['deleted_theirs'], s['deleted_mine'])}")
    elif s["top_deleter"]:
        name, n = s["top_deleter"]
        lines.append(f"Главный удалятор — <b>{e(name)}</b>, {n} {plural(n, 'удаление', 'удаления', 'удалений')}")
    if not chat_name and s["top_chats"]:
        lines.append("Чаще всего на связи — " + ", ".join(e(n) for n, _, _ in s["top_chats"][:3]))
    if s["top_emojis"]:
        lines.append("Любимые эмодзи — " + "".join(s["top_emojis"]))
    media = [(s["photos"], ("фото", "фото", "фото")), (s["videos"], ("видео", "видео", "видео")),
             (s["voices"], ("голосовое", "голосовых", "голосовых")), (s["circles"], ("кружок", "кружка", "кружков"))]
    media_txt = [f"{n} {plural(n, *forms)}" for n, forms in media if n]
    if media_txt:
        lines.append("")
        lines.append(" · ".join(media_txt))
    if s["first"]:
        lines.append("")
        lines.append(f"<i>С {fmt_day(s['first'])} — с момента подключения Сейвика</i>")
    return "\n".join(lines)[:1024]


# ---------------- card rendering ----------------

@lru_cache(maxsize=64)
def _font(weight: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(FONTS / f"Inter-{weight}.otf"), size)


def _fit(draw: ImageDraw.ImageDraw, text: str, font, max_w: int) -> str:
    if draw.textlength(text, font=font) <= max_w:
        return text
    while text and draw.textlength(text + "…", font=font) > max_w:
        text = text[:-1]
    return text + "…"


@lru_cache(maxsize=1)
def _background_cached() -> Image.Image:
    base = Image.new("RGB", (2, 2))
    base.putpixel((0, 0), (49, 29, 120))    # top-left violet
    base.putpixel((1, 0), (30, 27, 75))     # top-right indigo
    base.putpixel((0, 1), (15, 23, 42))     # bottom-left night
    base.putpixel((1, 1), (8, 70, 100))     # bottom-right teal
    img = base.resize((W, H), Image.BICUBIC).convert("RGBA")
    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    g = ImageDraw.Draw(glow)
    g.ellipse((-260, -260, 560, 520), fill=(139, 92, 246, 120))
    g.ellipse((640, 900, 1400, 1650), fill=(14, 165, 233, 90))
    glow = glow.filter(ImageFilter.GaussianBlur(120))
    return Image.alpha_composite(img, glow)


def _background() -> Image.Image:
    return _background_cached().copy()  # the caller draws on it


def _panel(img: Image.Image, box, radius=34, fill=(255, 255, 255, 22), outline=(255, 255, 255, 40)):
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ImageDraw.Draw(layer).rounded_rectangle(box, radius, fill=fill, outline=outline, width=2)
    img.alpha_composite(layer)


def _gradient_text(img: Image.Image, xy, text, font, c1=(196, 181, 253), c2=(103, 232, 249)):
    """Text filled with a horizontal gradient (like the brand headline)."""
    d = ImageDraw.Draw(img)
    xy = (int(xy[0]), int(xy[1]))
    bbox = tuple(int(v) for v in d.textbbox(xy, text, font=font))
    w, h = bbox[2] - bbox[0], bbox[3] - bbox[1]
    if w <= 0 or h <= 0:
        return
    grad = Image.new("RGBA", (2, 1))
    grad.putpixel((0, 0), (*c1, 255))
    grad.putpixel((1, 0), (*c2, 255))
    grad = grad.resize((w, h), Image.BILINEAR)
    mask = Image.new("L", img.size, 0)
    ImageDraw.Draw(mask).text(xy, text, font=font, fill=255)
    mask = mask.crop(bbox)
    img.paste(grad, (bbox[0], bbox[1]), mask)


def render_card(s: dict, year: int, subtitle: str, bot_username: str, chat_mode: bool = False) -> bytes:
    img = _background()
    d = ImageDraw.Draw(img)
    white, soft, dim = (255, 255, 255), (203, 213, 225), (148, 163, 184)
    pad = 72

    # header
    tag_font = _font("SemiBold", 26)
    tag = "СЕЙВИК · ИТОГИ ГОДА"
    tw = d.textlength(tag, font=tag_font)
    _panel(img, (pad, 70, pad + tw + 44, 70 + 52), radius=26, fill=(139, 92, 246, 60), outline=(196, 181, 253, 110))
    d = ImageDraw.Draw(img)
    d.text((pad + 22, 80), tag, font=tag_font, fill=(221, 214, 254))
    d.text((pad, 150), "Итоги", font=_font("ExtraBold", 120), fill=white)
    _gradient_text(img, (pad, 280), str(year), _font("ExtraBold", 120))
    d = ImageDraw.Draw(img)
    d.text((pad, 430), _fit(d, subtitle, _font("Regular", 40), W - 2 * pad), font=_font("Regular", 40), fill=soft)

    # big number
    _panel(img, (pad, 510, W - pad, 700))
    d = ImageDraw.Draw(img)
    total = f"{s['total']:,}".replace(",", " ")
    d.text((pad + 40, 530), total, font=_font("ExtraBold", 104), fill=white)
    word = plural(s["total"], "сообщение", "сообщения", "сообщений")
    d.text((pad + 44, 650), _fit(d, f"{word} · вы {s['mine']} · вам {s['theirs']}", _font("SemiBold", 30), W - 2 * pad - 80),
           font=_font("SemiBold", 30), fill=soft)

    # tiles 2x2
    tile_w = (W - 2 * pad - 30) // 2
    tiles = [
        ("Удалено", str(s["deleted"])),
        ("Изменено", str(s["edited"])),
        ("Активное время", f"{s['top_hour']:02d}:00" if s["top_hour"] is not None else "—"),
        ("Фото и видео", str(s["photos"] + s["videos"])),
    ]
    for i, (label, value) in enumerate(tiles):
        x = pad + (i % 2) * (tile_w + 30)
        y = 730 + (i // 2) * 175
        _panel(img, (x, y, x + tile_w, y + 150))
        d = ImageDraw.Draw(img)
        d.text((x + 32, y + 22), label, font=_font("SemiBold", 28), fill=dim)
        d.text((x + 32, y + 60), _fit(d, value, _font("ExtraBold", 64), tile_w - 64), font=_font("ExtraBold", 64), fill=white)

    # highlight row
    y = 1085
    _panel(img, (pad, y, W - pad, y + 130), fill=(124, 58, 237, 70), outline=(196, 181, 253, 90))
    d = ImageDraw.Draw(img)
    if chat_mode:
        share = round(100 * s["mine"] / s["total"]) if s["total"] else 0
        d.text((pad + 32, y + 20), "Кто пишет больше", font=_font("SemiBold", 28), fill=(221, 214, 254))
        bar_x, bar_y, bar_w = pad + 32, y + 64, W - 2 * pad - 64
        _panel(img, (bar_x, bar_y, bar_x + bar_w, bar_y + 26), radius=13, fill=(255, 255, 255, 50), outline=None)
        d = ImageDraw.Draw(img)
        d.rounded_rectangle((bar_x, bar_y, bar_x + max(26, bar_w * share // 100), bar_y + 26), 13, fill=(103, 232, 249))
        d.text((bar_x, bar_y + 34), f"вы {share}%  ·  собеседник {100 - share}%", font=_font("Regular", 24), fill=soft)
    else:
        title = "Главный удалятор года"
        if s["top_deleter"]:
            name, n = s["top_deleter"]
            value = f"{name} · {n}"
        else:
            value = "никто ничего не удалял"
        d.text((pad + 32, y + 18), title, font=_font("SemiBold", 28), fill=(221, 214, 254))
        d.text((pad + 32, y + 58), _fit(d, value, _font("ExtraBold", 48), W - 2 * pad - 64), font=_font("ExtraBold", 48), fill=white)

    # footer
    d.text((pad, H - 100), "Сохраняю удалённые и изменённые сообщения", font=_font("Regular", 28), fill=dim)
    d.text((pad, H - 62), f"@{bot_username}", font=_font("SemiBold", 30), fill=(196, 181, 253))

    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="PNG", compress_level=3)
    return buf.getvalue()
