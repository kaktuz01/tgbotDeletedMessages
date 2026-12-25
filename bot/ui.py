import asyncio
import json
import logging
import os
import re
import time
from datetime import datetime

from aiogram import BaseMiddleware, Bot, F, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.filters import Command, CommandObject, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    ReactionTypeEmoji,
    BufferedInputFile,
    CallbackQuery,
    CopyTextButton,
    InlineKeyboardButton as Btn,
    InlineKeyboardMarkup,
    BotSubscriptionUpdated,
    InputMediaPhoto,
    LabeledPrice,
    Message,
    PreCheckoutQuery,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder

from . import achievements as ach
from . import autopay, gallery, rich, screens, updater
from .version import __version__ as BOT_VERSION
from .backup import send_backup, send_full_backup
from .channel import CHANNEL_ID, channel_link
from .channel import enabled as channel_enabled
from .channel import plan as channel_plan
from .channel import post_markup as channel_post_markup
from .channel import post_text as channel_post_text
from .channel import publish as channel_publish
from .channel import queue as channel_queue
from .channel import schedule_text as channel_schedule_text
from .channel import render_cover as channel_render_cover
from .channel import when_text
from .billing import ADMINS, PLAN_DAYS, PRICE_STARS, REF_BONUS_DAYS, REF_DAYS_TEXT, TRIAL_DAYS, classify, describe, status
from .db import DB
from .legal import OFFER_URL, terms_text
from .logsetup import log_file, only_problems, read_tail
from .recap import caption as recap_caption
from .recap import compute, recap_year, render_card, year_bounds
from .safe import safe
from .samples import PRESSED as SAMPLE_PRESSED
from .samples import send_samples
from .storage import MEDIA_RETENTION_DAYS, cleanup_media, connection_dir, disk_report, format_report, human, remove_user_files
from .util import esc, fmt_date, fmt_short, fmt_ts, get_tz, plural

log = logging.getLogger("bot.ui")
router = Router()
PAGE = 8

CONTACT_URL = "https://t.me/kaktuz_01"
LINE = "━━━━━━━━━━━━━━━━"

HELP_TEXT = (
    "🆘 <b>Помощь</b>\n"
    f"{LINE}\n"
    "<b>Как подключить</b>\n"
    "1️⃣ Настройки Telegram → <i>Telegram для бизнеса</i> → <i>Чат-боты</i>\n"
    "2️⃣ Выберите этого бота\n"
    "3️⃣ Включите право <i>читать сообщения</i>\n"
    "После этого бот напишет «Бот подключён». Нужен Telegram Premium.\n\n"
    "<b>Что важно знать</b>\n"
    "• бот видит только то, что пришло после подключения\n"
    "• работает в личных чатах (группы и секретные чаты недоступны)\n"
    "• файлы больше 20 МБ сохранить нельзя\n"
    "• 🔥 одноразовое фото или видео: ответьте на него любым сообщением (например «.») — "
    "бот сохранит его и пришлёт вам\n"
    + (f"• фото и видео хранятся {MEDIA_RETENTION_DAYS} дн., текст сообщений — пока вы его не удалите\n"
       if MEDIA_RETENTION_DAYS > 0 else "")
    + 
    "• 🔕 игнорируемый чат не сохраняется и без уведомлений\n\n"
    f"<b>Оплата</b>\nПервые {TRIAL_DAYS} дня бесплатно, дальше подписка в ⭐ Telegram Stars. "
    "Автопродление выключено, пока вы сами его не включите. "
    "После окончания срока бот продолжает сохранять переписку, но уведомления и выгрузка "
    "закрыты до оплаты. Проблемы с оплатой — /paysupport\n\n"
    "Вопросы и предложения — напишите в поддержку 👇"
)
SETTING_LABELS = {
    "notify_deleted": "Уведомлять об удалённых",
    "notify_edited": "Уведомлять об изменённых",
    "notify_rename": "Сообщать о смене имени и ника",
    "notify_photo": "Сообщать о смене аватарки",
    "notify_own": "Также про мои сообщения",
    "notify_unknown": "Удаления, которых нет в базе",
    "rich_view": "Новое оформление",
    "backup_daily": "Ежедневный бэкап базы",
}


def main_kb(user_id: int | None = None, connected: bool = True) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    layout = []
    if not connected:
        kb.button(text="🔌 Проверить подключение", callback_data="chk", style="success")
        layout.append(1)
    year = recap_year()
    if year:  # December and January
        kb.button(text=f"🎉 Итоги {year}", callback_data="yr", style="primary")
        layout.append(1)
    kb.button(text="💬 Чаты", callback_data="c:0")
    kb.button(text="🏆 Ачивки", callback_data="ach")
    kb.button(text="💎 Подписка", callback_data="sub", style="success")
    kb.button(text="🎁 Пригласить друга", callback_data="ref")
    kb.button(text="⚙️ Настройки", callback_data="s")
    kb.button(text="🆘 Помощь", callback_data="h")
    layout += [2, 2, 2]
    if OFFER_URL:  # the offer is shown only when it is configured
        kb.button(text="📄 Оферта и условия", callback_data="of")
        layout.append(1)
    if user_id in ADMINS:
        kb.button(text="👑 Админ", callback_data="adm")
        layout.append(1)
    kb.adjust(*layout)
    return kb.as_markup()


def support_button(kb: InlineKeyboardBuilder, text: str = "✉️ Поддержка", style: str | None = None) -> None:
    """In-bot support when admins are configured; otherwise a direct link as a fallback."""
    if SUPPORT_CHAT_ID or ADMINS:
        kb.button(text=text, callback_data="sp", style=style)
    else:
        kb.button(text=text, url=CONTACT_URL, style=style)


def help_kb() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    support_button(kb, style="primary")
    layout = [1]
    if OFFER_URL:  # the offer is shown only when it is configured
        kb.button(text="📄 Оферта и условия", callback_data="of")
        layout.append(1)
    if channel_link():
        kb.button(text="📢 Наш канал", url=channel_link())
    kb.button(text="🏠 Меню", callback_data="m")
    kb.adjust(*layout, 2)
    return kb.as_markup()


def terms_kb() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    if OFFER_URL:
        kb.button(text="📄 Полный текст оферты", url=OFFER_URL)
    support_button(kb)
    kb.button(text="🏠 Меню", callback_data="m")
    kb.adjust(1)
    return kb.as_markup()


def quick_ignore_kb(chat_id: int, ignored: bool) -> InlineKeyboardMarkup:
    text = "🔔 Снова следить за чатом" if ignored else "🔕 Игнорировать этот чат"
    return InlineKeyboardMarkup(
        inline_keyboard=[[Btn(text=text, callback_data=f"qi:{chat_id}:{0 if ignored else 1}")]]
    )


async def show(cb: CallbackQuery, text: str, kb: InlineKeyboardMarkup, alert: str | None = None):
    if isinstance(cb.message, Message):
        if cb.message.text is None and getattr(cb.message, "rich_message", None) is None:  # a photo (e.g. the year card): send a new message instead
            await safe(cb.message.answer, text, reply_markup=kb)
        else:
            await safe(cb.message.edit_text, text, reply_markup=kb)
    await safe(cb.answer, alert)


async def show_rich(cb: CallbackQuery, db: DB, blocks: list[dict], kb: InlineKeyboardMarkup, alert: str | None = None) -> bool:
    """Like show(), but as a rich message. False: the new look is off or Telegram refused, call show() instead."""
    if not isinstance(cb.message, Message) or not (await db.get_settings(cb.from_user.id))["rich_view"]:
        return False
    chat = cb.message.chat.id
    if cb.message.text or getattr(cb.message, "rich_message", None):
        ok = await rich.edit(cb.bot, chat, cb.message.message_id, blocks, reply_markup=kb)
    else:  # under a photo (an achievement card): a new message
        ok = await rich.send(cb.bot, chat, blocks, reply_markup=kb)
    if ok:
        await safe(cb.answer, alert)
    return ok


async def present(cb: CallbackQuery, db: DB, blocks: list[dict], text: str, kb: InlineKeyboardMarkup, alert: str | None = None):
    """Show a screen in the new look, or as an ordinary text if that is off or refused."""
    if not await show_rich(cb, db, blocks, kb, alert):
        await show(cb, text, kb, alert)


async def _newcomer_text(bot: Bot, db: DB, user_id: int, kind: str, until: int) -> str:
    """Not connected yet: what the bot is for and how to connect it. An ordinary message, so that any Telegram shows it."""
    me = await bot.me()
    text = (
        "💾 <b>Сейвик: ничего не пропадёт</b>\n\n"
        "Пришлю сообщения, фото и голосовые, которые собеседник удалил или изменил.\n\n"
        "<blockquote><b>🔌 Подключение за 30 секунд</b>\n"
        "1. Настройки Telegram → Telegram для бизнеса → Чат-боты\n"
        f"2. Впишите @{me.username}\n"
        "3. Разрешите доступ к сообщениям и сохраните</blockquote>\n"
        + (f"<i>Первые {TRIAL_DAYS} дня бесплатно. Нужен Telegram Premium</i>" if kind == "none"
           else f"{describe(kind, until)}\n<i>Нужен Telegram Premium</i>")
    )
    ref = await db.referral_of(user_id)
    if ref and not ref["rewarded"]:
        text += f"\n\n🎁 <i>Вас пригласил друг: после подключения вы оба получите +{REF_DAYS_TEXT}.</i>"
    return text


async def start_screen(bot: Bot, db: DB, user_id: int) -> tuple[str, list[dict] | None, InlineKeyboardMarkup]:
    """(ordinary text, rich blocks or None, keyboard) of the main screen: numbers for users, instructions for newcomers."""
    active, kind, until = await status(db, user_id)
    connected = await db.has_connection(user_id, enabled_only=True)
    kb = main_kb(user_id, connected)
    t = await db.ticket(user_id)
    ticket = bool(t and t["is_open"])
    ticket_html = ("\n\n✉️ <i>Открыто обращение в поддержку: ваши сообщения уходят туда. "
                   "Завершить — «✅ Вопрос решён».</i>") if ticket else ""
    if not connected:
        return await _newcomer_text(bot, db, user_id, kind, until) + ticket_html, None, kb

    p = await ach.progress_rows(db, user_id)
    value = {r["id"]: r["value"] for r in p["rows"]}
    saved, deleted, edited = (ach.num(value[k]) for k in ("keeper", "detective", "corrector"))
    access = describe(kind, until)
    note = goal = None
    if kind == "expired":
        note = "Переписка сохраняется, но уведомления закрыты до оплаты."
    elif not value["detective"] and not value["corrector"]:
        note = "Пока тихо. Пришлю, как только кто-нибудь удалит или изменит сообщение."
    elif active:
        goal = ach.nearest_goal(p)

    text = (f"💾 <b>Сейвик на страже</b>\n{access}\n\n"
            f"Сохранено сообщений: <b>{saved}</b>\nПоймано удалённых: <b>{deleted}</b>\nПоймано правок: <b>{edited}</b>")
    blocks = [
        rich.heading("💾 Сейвик на страже"),
        rich.p(*(rich.bold(x) if i % 2 else x for i, x in enumerate(re.split(r"</?b>", access)) if x)),
        rich.table(["Сохранено", "Удалено", "Изменено"], [[rich.bold(saved), rich.bold(deleted), rich.bold(edited)]]),
    ]
    if goal:
        text += f"\n\n🎯 До ачивки <b>{goal[0]}</b> осталось {goal[1]}"
        blocks.append(rich.p("🎯 До ачивки ", rich.bold(goal[0]), f" осталось {goal[1]}"))
    if note:
        text += f"\n\n<i>{note}</i>"
        blocks.append(rich.p(rich.italic(note)))
    if ticket:
        blocks.append(rich.quote_block([
            rich.p(rich.bold("✉️ Открыто обращение в поддержку")), rich.p("Ваши сообщения уходят туда"),
            rich.buttons({"text": "✅ Вопрос решён", "callback_data": "spm", "style": "success"}),
        ]))
    return text + ticket_html, blocks, kb


async def _show_start(cb: CallbackQuery, db: DB, alert: str | None = None):
    text, blocks, kb = await start_screen(cb.bot, db, cb.from_user.id)
    if not (blocks and await show_rich(cb, db, blocks, kb, alert)):
        await show(cb, text, kb, alert)


@router.message(CommandStart(), F.chat.type == "private")
async def start(msg: Message, db: DB, state: FSMContext | None = None, command: CommandObject | None = None):
    if state is not None:
        await state.clear()  # /start always leaves the support dialog
    args = command.args if command else None
    if args and args.startswith("ref_"):
        await _apply_referral(db, msg.from_user.id, args[4:])
    elif args and args.startswith("src_"):
        src = re.sub(r"[^A-Za-z0-9_-]", "", args[4:])[:40]
        if src and await db.set_source(msg.from_user.id, src, int(time.time())):
            log.info("new user %s from source %s", msg.from_user.id, src)
    uid = msg.from_user.id
    text, blocks, kb = await start_screen(msg.bot, db, uid)
    if not (blocks and (await db.get_settings(uid))["rich_view"]
            and await rich.send(msg.bot, msg.chat.id, blocks, reply_markup=kb)):
        await safe(msg.answer, text, reply_markup=kb)


async def _apply_referral(db: DB, user_id: int, raw: str):
    """Only a brand-new user (never connected, no access record) can be invited, and not by themselves."""
    try:
        referrer = int(raw)
    except ValueError:
        return
    if referrer == user_id or await db.has_connection(user_id) or await db.get_access(user_id):
        return
    if not (await db.get_access(referrer) or await db.has_connection(referrer)):
        return  # unknown referrer
    if await db.set_referrer(user_id, referrer, int(time.time())):
        await db.set_source(user_id, "ref", int(time.time()))
        log.info("referral: %s invited by %s", user_id, referrer)


@router.callback_query(F.data == "noop")
async def noop(cb: CallbackQuery):
    await safe(cb.answer)


@router.callback_query(F.data == "m")
async def menu(cb: CallbackQuery, db: DB):
    await _show_start(cb, db)


@router.callback_query(F.data == "chk")
async def check_connection(cb: CallbackQuery, db: DB):
    uid = cb.from_user.id
    if await db.has_connection(uid, enabled_only=True):
        await _show_start(cb, db, "✅ Бот подключён и работает!")
    else:
        await safe(
            cb.answer,
            "Пока не вижу подключения. Проверьте: Настройки → Telegram для бизнеса → Чат-боты → "
            "выбран этот бот и разрешён доступ к сообщениям. Нужен Telegram Premium.",
            show_alert=True,
        )


# ---------- year in review ----------

RECAP_COOLDOWN = 10
_recap_last: dict[int, float] = {}


def _recap_busy(user_id: int) -> bool:
    now = time.time()
    if now - _recap_last.get(user_id, 0) < RECAP_COOLDOWN:
        return True
    _recap_last[user_id] = now
    return False


async def _send_recap(cb: CallbackQuery, bot: Bot, db: DB, chat_id: int | None):
    year = recap_year() or datetime.now(get_tz()).year
    start, end = year_bounds(year)
    uid = cb.from_user.id
    rows = await db.recap_rows(uid, start, end, chat_id)
    if len(rows) < 10:
        await safe(cb.answer, "Пока мало данных: итоги появятся, когда бот сохранит побольше переписки.", show_alert=True)
        return
    if _recap_busy(uid):
        await safe(cb.answer, "Секунду, итоги уже готовятся…")
        return
    await safe(cb.answer, "Готовлю итоги…")
    me = await bot.me()
    stats = await asyncio.to_thread(compute, rows, uid)
    chat_name = max(rows, key=lambda r: r["date"])["chat_name"] if chat_id is not None else None
    subtitle = f"чат: {chat_name}" if chat_name else "мой год в Telegram"
    png = await asyncio.to_thread(render_card, stats, year, subtitle, me.username, chat_id is not None)
    kb = InlineKeyboardBuilder()
    kb.button(text="💬 Итоги по чатам", callback_data="yrc")
    kb.button(text="🎁 Пригласить друга", callback_data="ref")
    kb.button(text="🏠 Меню", callback_data="m")
    kb.adjust(1)
    if isinstance(cb.message, Message):
        await safe(
            cb.message.answer_photo,
            BufferedInputFile(png, filename=f"itogi_{year}.png"),
            caption=recap_caption(stats, year, chat_name),
            reply_markup=kb.as_markup(),
        )
    log.info("year recap for %s (chat=%s): %s messages", uid, chat_id, stats["total"])
    await ach.record(bot, db, uid, "recap")
    if year == 2026:
        await ach.record(bot, db, uid, "recap2026")


@router.callback_query(F.data == "yr")
async def recap_all(cb: CallbackQuery, bot: Bot, db: DB):
    await _send_recap(cb, bot, db, None)


@router.callback_query(F.data == "yrc")
async def recap_chats(cb: CallbackQuery, db: DB):
    year = recap_year() or datetime.now(get_tz()).year
    start, end = year_bounds(year)
    top = await db.recap_chats(cb.from_user.id, start, end)
    kb = InlineKeyboardBuilder()
    for r in top:
        kb.button(text=f"{(r['chat_name'] or str(r['chat_id']))[:28]} · {r['n']}", callback_data=f"yrh:{r['chat_id']}")
    kb.button(text="🏠 Меню", callback_data="m")
    kb.adjust(1)
    text = (
        f"💬 <b>Итоги {year} по чатам</b>\n{LINE}\nВыберите чат, чтобы получить его карточку 👇"
        if top else "Пока нет сохранённых чатов за этот год."
    )
    await present(cb, db, screens.recap_chats_blocks(year, len(top)), text, kb.as_markup())


@router.callback_query(F.data.startswith("yrh:"))
async def recap_chat(cb: CallbackQuery, bot: Bot, db: DB):
    try:
        chat_id = int(cb.data[4:])
    except ValueError:
        await safe(cb.answer)
        return
    await _send_recap(cb, bot, db, chat_id)


# ---------- achievements & anonymous top ----------

class NickState(StatesGroup):
    wait = State()


async def _ach_access(cb: CallbackQuery, db: DB) -> bool:
    active, kind, _ = await status(db, cb.from_user.id)
    if active and ach.has_access_kind(kind):
        return True
    await render_sub(cb, db, "🔒 Ачивки и топ доступны с подпиской")
    return False


def _ach_kb() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text="🖼 Моя карточка", callback_data="achc", style="primary")
    kb.button(text="🏅 Топ", callback_data="top")
    kb.button(text="🏠 Меню", callback_data="m")
    kb.adjust(2, 1)
    return kb.as_markup()


@router.callback_query(F.data == "ach")
async def achievements_view(cb: CallbackQuery, db: DB):
    if not await _ach_access(cb, db):
        return
    p = await ach.progress_rows(db, cb.from_user.id)
    if not await show_rich(cb, db, ach.progress_blocks(p), _ach_kb()):
        await show(cb, ach.progress_text(p), _ach_kb())


@router.callback_query(F.data == "achc")
async def achievements_card(cb: CallbackQuery, bot: Bot, db: DB):
    if not await _ach_access(cb, db):
        return
    if _recap_busy(cb.from_user.id):
        await safe(cb.answer, "Секунду, карточка уже готовится…")
        return
    await safe(cb.answer, "Рисую карточку…")
    p = await ach.progress_rows(db, cb.from_user.id)
    me = await bot.me()
    png = await asyncio.to_thread(ach.render_profile_card, p, me.username)
    if isinstance(cb.message, Message):
        await safe(cb.message.answer_photo, BufferedInputFile(png, filename="achievements.png"),
                   caption=f"🏆 Мои ачивки: {p['opened']} из {p['total']}\nПерешлите друзьям 😉", reply_markup=_ach_kb())


async def _render_top(cb: CallbackQuery, db: DB, alert: str | None = None):
    uid = cb.from_user.id
    board = await db.top_board()
    nick = await db.top_nick(uid)
    medals = ["🥇", "🥈", "🥉"]
    lines = []
    for i, r in enumerate(board[:10]):
        mark = medals[i] if i < 3 else f"{i + 1}."
        me = " ← вы" if r["user_id"] == uid else ""
        lines.append(f"{mark} {esc(r['nick'])} — <b>{r['pts']}</b>{me}")
    kb = InlineKeyboardBuilder()
    if nick:
        place = next((i + 1 for i, r in enumerate(board) if r["user_id"] == uid), None)
        pts = next((r["pts"] for r in board if r["user_id"] == uid), 0)
        you = f"\n\nВы: <b>{place}-е место</b> · {pts} {plural(pts, 'ачивка', 'ачивки', 'ачивок')} · ник «{esc(nick)}»"
        kb.button(text="✏️ Сменить ник", callback_data="topj")
        kb.button(text="🚪 Выйти из топа", callback_data="topl")
    else:
        you = ("\n\nВы пока не в топе. Участие анонимное: видны только ваш ник и число ачивок.")
        kb.button(text="🏅 Участвовать", callback_data="topj", style="success")
    kb.button(text="🏆 Мои ачивки", callback_data="ach")
    kb.button(text="🏠 Меню", callback_data="m")
    kb.adjust(1)
    text = (f"🏅 <b>Топ Сейвика</b>\n{LINE}\n" + ("\n".join(lines) if lines else "Пока никого — станьте первым!")
            + you + "\n\n<i>Очки = число открытых ачивок (каждая ступень считается). При равенстве выше тот, кто набрал раньше.</i>")
    rows = []
    for i, r in enumerate(board[:10]):
        mine = r["user_id"] == uid
        label = f"{r['nick']} (вы)" if mine else r["nick"]
        rows.append([medals[i] if i < 3 else str(i + 1),
                     rich.bold(label) if mine else label, rich.bold(str(r["pts"])) if mine else str(r["pts"])])
    blocks = [rich.heading("🏅 Топ Сейвика"), rich.table(["Место", "Ник", "Ачивки"], rows, striped=True) if rows
              else rich.p("Пока никого, станьте первым!")]
    blocks.append(rich.p("Вы: ", rich.bold(f"{place}-е место"), f" · {pts} {plural(pts, 'ачивка', 'ачивки', 'ачивок')}")
                  if nick else rich.p("Вы пока не в топе. Участие анонимное: видны только ник и число ачивок."))
    blocks.append(rich.footer("Каждая ступень считается. При равенстве выше тот, кто набрал раньше."))
    await present(cb, db, blocks, text, kb.as_markup(), alert)


@router.callback_query(F.data == "top")
async def top_view(cb: CallbackQuery, db: DB):
    if not await _ach_access(cb, db):
        return
    await _render_top(cb, db)


@router.callback_query(F.data == "topj")
async def top_join_ask(cb: CallbackQuery, db: DB, state: FSMContext):
    if not await _ach_access(cb, db):
        return
    await state.set_state(NickState.wait)
    kb = InlineKeyboardBuilder()
    kb.button(text="✖️ Отмена", callback_data="topx")
    if isinstance(cb.message, Message):
        await safe(cb.message.answer, "🏅 Придумайте ник для топа (3–16 символов: буквы, цифры, пробел, _ . -).\n"
                   "Без ссылок, @ и грубых слов.", reply_markup=kb.as_markup())
    await safe(cb.answer)


@router.callback_query(F.data == "topx")
async def top_join_cancel(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    if isinstance(cb.message, Message):
        await safe(cb.message.delete)
    await safe(cb.answer)


@router.message(StateFilter(NickState.wait), F.chat.type == "private")
async def top_join_nick(msg: Message, db: DB, state: FSMContext):
    text = (msg.text or "").strip()
    if not text or text.startswith("/"):
        await state.clear()
        raise SkipHandler()
    err = ach.nick_error(text)
    if err:
        await safe(msg.reply, f"⚠️ Не подходит: {err}. Попробуйте другой ник.")
        return
    if not await db.top_join(msg.from_user.id, text, int(time.time())):
        await safe(msg.reply, "⚠️ Такой ник уже занят. Попробуйте другой.")
        return
    await state.clear()
    log.info("top: %s joined as %r", msg.from_user.id, text)
    kb = InlineKeyboardBuilder()
    kb.button(text="🏅 Открыть топ", callback_data="top")
    await safe(msg.answer, f"✅ Вы в топе под ником «{esc(text)}»", reply_markup=kb.as_markup())


@router.callback_query(F.data == "topl")
async def top_leave(cb: CallbackQuery, db: DB):
    await db.top_leave(cb.from_user.id)
    await _render_top(cb, db, "Вы вышли из топа")


@router.callback_query(F.data.startswith("nk"))
async def nick_moderation(cb: CallbackQuery, bot: Bot, db: DB):
    if cb.from_user.id not in ADMINS:
        await safe(cb.answer, "Недостаточно прав", show_alert=True)
        return
    alert = None
    if cb.data.startswith("nkr:"):
        uid = int(cb.data[4:])
        nick = await db.top_nick(uid)
        if await db.top_leave(uid):
            alert = f"Ник «{nick}» удалён"
            log.info("top: admin %s removed nick %r of %s", cb.from_user.id, nick, uid)
            await safe(bot.send_message, uid, "🏅 Модератор удалил ваш ник из топа. Вы можете вернуться с другим ником: "
                                              "«🏆 Ачивки» → «🏅 Топ» → «Участвовать».")
    board = await db.top_board()
    kb = InlineKeyboardBuilder()
    for r in board[:40]:
        kb.button(text=f"❌ {r['nick']} · {r['pts']}", callback_data=f"nkr:{r['user_id']}")
    kb.button(text="◀ Админ", callback_data="adm")
    kb.adjust(1)
    text = (f"🏅 <b>Ники в топе</b>: {len(board)}\n{LINE}\nАвтофильтр не пускает ссылки, @, мат и слова вроде «админ», "
            "«поддержка», «Сейвик». Если что-то проскочило — нажмите на ник, чтобы убрать его из топа "
            "(пользователь получит уведомление).")
    await present(cb, db, screens.nicks_blocks(len(board)), text, kb.as_markup(), alert)


# ---------- referral program ----------

@router.callback_query(F.data == "ref")
async def referral_view(cb: CallbackQuery, bot: Bot, db: DB):
    from urllib.parse import quote as urlquote

    uid = cb.from_user.id
    me = await bot.me()
    link = f"https://t.me/{me.username}?start=ref_{uid}"
    invited, rewarded = await db.ref_stats(uid)
    share_text = (
        "Сейвик сохраняет удалённые и изменённые сообщения в Telegram. "
        f"По моей ссылке +{REF_DAYS_TEXT} бесплатно 👇"
    )
    kb = InlineKeyboardBuilder()
    kb.button(text="📤 Поделиться ссылкой", url=f"https://t.me/share/url?url={urlquote(link)}&text={urlquote(share_text)}", style="primary")
    kb.button(text="📋 Скопировать", copy_text=CopyTextButton(text=link))
    kb.button(text="🏠 Меню", callback_data="m")
    kb.adjust(1, 2)
    text = (
        "🎁 <b>Пригласите друга</b>\n"
        f"{LINE}\n"
        f"Отправьте другу ссылку. Когда он подключит бота, <b>вы оба получите +{REF_DAYS_TEXT}</b> доступа.\n\n"
        f"🔗 <code>{link}</code>\n\n"
        f"👥 Перешли по ссылке: <b>{invited}</b> · подключили: <b>{rewarded}</b>\n"
        f"🎉 Получено бонусов: <b>{rewarded * REF_BONUS_DAYS}</b> {plural(rewarded * REF_BONUS_DAYS, 'день', 'дня', 'дней')}"
    )
    await present(cb, db, screens.referral_blocks(link, invited, rewarded, rewarded * REF_BONUS_DAYS), text, kb.as_markup())


@router.callback_query(F.data == "h")
async def help_view(cb: CallbackQuery, db: DB):
    await present(cb, db, screens.help_blocks((await cb.bot.me()).username), HELP_TEXT, help_kb())


# ---------- chats ----------

@router.callback_query(F.data.startswith("c:"))
async def chats(cb: CallbackQuery, db: DB):
    rows = await db.chats(cb.from_user.id)
    kb = InlineKeyboardBuilder()
    if not rows:
        kb.button(text="🏠 Меню", callback_data="m")
        text = "Пока ничего не сохранено. Проверьте подключение бота в настройках бизнеса."
        await present(cb, db, [rich.heading("💬 Сохранённые чаты"), rich.p(text)], text, kb.as_markup())
        return
    pages = (len(rows) + PAGE - 1) // PAGE
    page = min(max(int(cb.data[2:]), 0), pages - 1)
    for r in rows[page * PAGE:(page + 1) * PAGE]:
        name = (r["chat_name"] or str(r["chat_id"]))[:24]
        extra = f" · 🗑{r['d']}" if r["d"] else ""
        kb.button(text=f"{name} · {r['n']}{extra}", callback_data=f"chat:{r['chat_id']}")
    kb.adjust(1)
    nav = []
    if page > 0:
        nav.append(Btn(text="◀", callback_data=f"c:{page - 1}"))
    nav.append(Btn(text=f"{page + 1}/{pages}", callback_data="noop"))
    if page < pages - 1:
        nav.append(Btn(text="▶", callback_data=f"c:{page + 1}"))
    kb.row(*nav)
    kb.row(Btn(text="🏠 Меню", callback_data="m"))
    await present(cb, db, screens.chats_blocks(len(rows)),
                  f"💬 <b>Сохранённые чаты</b>\n{LINE}\nВыберите чат 👇", kb.as_markup())


async def render_chat(cb: CallbackQuery, db: DB, chat_id: int, alert: str | None = None):
    uid = cb.from_user.id
    st = await db.chat_stats(uid, chat_id)
    name = await db.chat_name(uid, chat_id)
    ignored = await db.is_ignored(uid, chat_id)
    kb = InlineKeyboardBuilder()
    kb.button(text="📚 Вся история", callback_data=f"x:{chat_id}:all", style="primary")
    kb.button(text="📄 Последние 100", callback_data=f"x:{chat_id}:100")
    kb.button(text="🗑 Удалённые", callback_data=f"x:{chat_id}:del")
    if st["f"]:
        kb.button(text=f"🖼 Фото и файлы · {st['f']}", callback_data=f"md:{chat_id}")
    kb.button(
        text="🔔 Снова следить" if ignored else "🔕 Не следить",
        callback_data=f"ci:{chat_id}:{0 if ignored else 1}",
    )
    kb.button(text="◀ К чатам", callback_data="c:0")
    kb.adjust(1, 2, *([1] if st["f"] else []), 2)
    past = [f"{r['old_name']}{', @' + r['old_username'] if r['old_username'] else ''} – до {fmt_date(r['ts'])}"
            for r in await db.renames(uid, chat_id)]
    text = (
        f"👤 <b>{esc(name)}</b>\n{LINE}\n"
        f"💬 Сообщений: <b>{st['n']}</b>\n🗑 Удалено: <b>{st['d']}</b>\n✏️ Изменено: <b>{st['e']}</b>"
        + ("\n\n🪪 <b>Прошлые имена</b>\n" + "\n".join(esc(x) for x in past) if past else "")
        + ("\n\n🔕 <i>Чат игнорируется: не сохраняется и без уведомлений</i>" if ignored else "")
    )
    await present(cb, db, screens.chat_blocks(name or str(chat_id), st, ignored, past), text, kb.as_markup(), alert)


@router.callback_query(F.data.startswith("chat:"))
async def chat_view(cb: CallbackQuery, db: DB):
    await render_chat(cb, db, int(cb.data[5:]))


@router.callback_query(F.data.startswith("ci:"))
async def chat_ignore(cb: CallbackQuery, db: DB):
    _, cid, flag = cb.data.split(":")
    uid, chat_id = cb.from_user.id, int(cid)
    name = await db.chat_name(uid, chat_id)
    await db.set_ignored(uid, chat_id, name, flag == "1")
    if flag == "1":
        await ach.record(cb.bot, db, uid, "ignore")
    await render_chat(cb, db, chat_id, "Чат игнорируется" if flag == "1" else "Слежка включена")


@router.callback_query(F.data.startswith("qi:"))
async def quick_ignore(cb: CallbackQuery, db: DB):
    """Button under a deletion notification."""
    _, cid, flag = cb.data.split(":")
    uid, chat_id = cb.from_user.id, int(cid)
    name = await db.chat_name(uid, chat_id)
    ignored = flag == "1"
    await db.set_ignored(uid, chat_id, name, ignored)
    if ignored:
        await ach.record(cb.bot, db, uid, "ignore")
    if isinstance(cb.message, Message):
        await safe(cb.message.edit_reply_markup, reply_markup=quick_ignore_kb(chat_id, ignored))
    await safe(cb.answer, "Чат игнорируется" if ignored else "Слежка включена")


@router.callback_query(F.data.startswith("x:"))
async def export(cb: CallbackQuery, db: DB):
    if not (await status(db, cb.from_user.id))[0]:
        await render_sub(cb, db, "🔒 Выгрузка доступна по подписке")
        return
    _, cid, mode = cb.data.split(":")
    chat_id = int(cid)
    rows = await db.history(
        cb.from_user.id, chat_id, 100 if mode == "100" else None, deleted_only=mode == "del"
    )
    if not rows:
        await safe(cb.answer, "Ничего не найдено", show_alert=True)
        return
    await ach.record(cb.bot, db, cb.from_user.id, "export")
    out = []
    for r in rows:
        flags = (" [удалено]" if r["deleted"] else "") + (" [изменено]" if r["edited"] else "")
        content = r["text"] or ""
        if r["media_kind"]:
            content = f"[{r['media_kind']}] {content}".strip()
        out.append(f"[{fmt_ts(r['date'])}] {r['from_name']}{flags}: {content}")
    if isinstance(cb.message, Message):
        await safe(
            cb.message.answer_document,
            BufferedInputFile("\n".join(out).encode(), filename=f"chat_{chat_id}_{mode}.txt"),
        )
    await safe(cb.answer)


_files_busy: set[int] = set()


@router.callback_query(F.data.startswith("md:"))
async def chat_files(cb: CallbackQuery, bot: Bot, db: DB):
    """md:<chat> – the newest files, md:<chat>:<date>:<message> – the ones before that message."""
    uid = cb.from_user.id
    try:
        chat_id, *before = (int(x) for x in cb.data[3:].split(":"))
    except ValueError:
        await safe(cb.answer)
        return
    if not (await status(db, uid))[0]:
        await render_sub(cb, db, "🔒 Фото и файлы доступны по подписке")
        return
    if uid in _files_busy:
        await safe(cb.answer, "Секунду, файлы уже отправляются…")
        return
    _files_busy.add(uid)
    try:
        rows, left = await db.chat_files(uid, chat_id, gallery.PAGE, before if len(before) == 2 else None)
        if not rows:
            await safe(cb.answer, "Здесь больше нет сохранённых файлов", show_alert=True)
            return
        await safe(cb.answer, "Отправляю…")
        if before and isinstance(cb.message, Message):
            await safe(cb.message.edit_reply_markup, reply_markup=None)  # this page must not be asked for twice
        failed = await gallery.send_page(bot, uid, rows, uid, int(time.time()))
    finally:
        _files_busy.discard(uid)
    kb = InlineKeyboardBuilder()
    if left:
        kb.button(text=f"⬇️ Показать ещё {min(left, gallery.PAGE)}", style="primary",
                  callback_data=f"md:{chat_id}:{rows[0]['date']}:{rows[0]['message_id']}")
    kb.button(text="◀ К чату", callback_data=f"chat:{chat_id}")
    kb.adjust(1)
    text = f"🖼 Отправлено файлов: <b>{len(rows) - failed}</b>" + (f", более старых осталось: <b>{left}</b>" if left else ", это все")
    if failed:
        text += f"\n⚠️ Не удалось отправить: {failed}. Обычно это старые файлы, которые уже удалены с сервера."
    await safe(bot.send_message, uid, text, reply_markup=kb.as_markup())


# ---------- settings ----------

async def render_settings(cb: CallbackQuery, db: DB, alert: str | None = None):
    uid = cb.from_user.id
    s = await db.get_settings(uid)
    kb = InlineKeyboardBuilder()
    for field, label in SETTING_LABELS.items():
        kb.button(text=f"{'✅' if s[field] else '❌'} {label}", callback_data=f"t:{field}")
    n = len(await db.ignored_list(uid))
    kb.button(text="📦 Скачать бэкап сейчас", callback_data="bk")
    kb.button(text=f"🚫 Игнорируемые чаты ({n})", callback_data="il")
    kb.button(text="🗑 Удалить мои данные", callback_data="dlq", style="danger")
    kb.button(text="🏠 Меню", callback_data="m")
    kb.adjust(1)
    await present(
        cb, db, screens.settings_blocks(),
        f"⚙️ <b>Настройки</b>\n{LINE}\nНажмите на пункт, чтобы включить или выключить.\n"
        "📦 Бэкап приходит файлом раз в сутки и содержит только ваши данные.\n"
        "✨ Если вместо уведомлений Telegram просит обновиться, обновите приложение или выключите «Новое оформление».",
        kb.as_markup(),
        alert,
    )


@router.callback_query(F.data == "dlq")
async def delete_data_ask(cb: CallbackQuery, db: DB):
    kb = InlineKeyboardBuilder()
    kb.button(text="🗑 Да, удалить всё", callback_data="dly", style="danger")
    kb.button(text="◀ Отмена", callback_data="s")
    kb.adjust(1)
    await present(
        cb, db, screens.delete_blocks(),
        "🗑 <b>Удалить мои данные?</b>\n"
        f"{LINE}\n"
        "Будут удалены <b>без возможности восстановления</b>:\n"
        "• все сохранённые сообщения и медиафайлы\n"
        "• история правок\n"
        "• список игнорируемых чатов и настройки\n\n"
        "Подписка и история оплат сохранятся.\n\n"
        "⚠️ Пока бот подключён, он продолжит сохранять новые сообщения. Чтобы остановить, отключите его: "
        "Настройки → Telegram для бизнеса → Чат-боты.",
        kb.as_markup(),
    )


@router.callback_query(F.data == "dly")
async def delete_data_do(cb: CallbackQuery, db: DB):
    uid = cb.from_user.id
    media_dir = os.getenv("MEDIA_DIR", "data/media")
    folders = [connection_dir(media_dir, c["id"]) for c in await db.connections_of_user(uid)]
    n, paths = await db.delete_user_data(uid)
    removed = await asyncio.to_thread(remove_user_files, paths, folders)
    log.info("user %s deleted their data: %s messages, %s files", uid, n, removed)
    kb = InlineKeyboardBuilder()
    kb.button(text="🏠 Меню", callback_data="m")
    await show(
        cb,
        "✅ <b>Данные удалены</b>\n"
        f"Сообщений: {n} · файлов: {removed}",
        kb.as_markup(),
    )


@router.callback_query(F.data == "s")
async def settings(cb: CallbackQuery, db: DB):
    await render_settings(cb, db)


@router.callback_query(F.data.startswith("t:"))
async def toggle(cb: CallbackQuery, db: DB):
    try:
        await db.toggle_setting(cb.from_user.id, cb.data[2:])
    except ValueError:
        await safe(cb.answer)
        return
    await ach.record(cb.bot, db, cb.from_user.id, "settings")
    await render_settings(cb, db)


async def render_ignored(cb: CallbackQuery, db: DB):
    rows = await db.ignored_list(cb.from_user.id)
    kb = InlineKeyboardBuilder()
    for r in rows:
        kb.button(text=f"🔔 {(r['chat_name'] or str(r['chat_id']))[:30]}", callback_data=f"iu:{r['chat_id']}")
    kb.button(text="◀ Настройки", callback_data="s")
    kb.adjust(1)
    text = (
        f"🚫 <b>Игнорируемые чаты</b>\n{LINE}\nНажмите на чат, чтобы снова следить за ним:"
        if rows
        else "Игнорируемых чатов нет."
    )
    await present(cb, db, screens.ignored_blocks(len(rows)), text, kb.as_markup())


@router.callback_query(F.data == "il")
async def ignored_view(cb: CallbackQuery, db: DB):
    await render_ignored(cb, db)


@router.callback_query(F.data.startswith("iu:"))
async def unignore(cb: CallbackQuery, db: DB):
    await db.set_ignored(cb.from_user.id, int(cb.data[3:]), None, False)
    await render_ignored(cb, db)


@router.callback_query(F.data == "bk")
async def backup_now(cb: CallbackQuery, bot: Bot, db: DB):
    if not (await status(db, cb.from_user.id))[0]:
        await render_sub(cb, db, "🔒 Бэкап доступен по подписке")
        return
    await safe(cb.answer, "Готовлю бэкап…")
    ok = await send_backup(bot, db, cb.from_user.id)
    if ok:
        await ach.record(bot, db, cb.from_user.id, "backup")
    if not ok and isinstance(cb.message, Message):
        await safe(cb.message.answer, "⚠️ Не удалось создать бэкап. Подробности в логах бота.")


# ---------- subscription (Telegram Stars) ----------

def sub_kb(kind: str = "none", auto: bool = False) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    if auto:
        kb.button(text="⏹ Выключить автопродление", callback_data="arx")
    elif kind not in ("admin", "free"):
        kb.button(
            text=f"⭐ {'Продлить' if kind == 'paid' else 'Оплатить'} на {PLAN_DAYS} дн. · {PRICE_STARS} ⭐",
            callback_data="pay",
            style="success",
        )
        if autopay.AVAILABLE:
            kb.button(text="🔁 Включить автопродление", callback_data="ar")
    if OFFER_URL:  # the offer is shown only when it is configured
        kb.button(text="📄 Оферта и условия", callback_data="of")
    kb.button(text="🏠 Меню", callback_data="m")
    kb.adjust(1)
    return kb.as_markup()


async def render_sub(cb: CallbackQuery, db: DB, alert: str | None = None):
    active, kind, until = await status(db, cb.from_user.id)
    sub = await db.auto_sub(cb.from_user.id, int(time.time()))
    auto = autopay.next_charge(sub) if sub else None
    text = (
        f"💎 <b>Подписка</b>\n{LINE}\n{describe(kind, until)}\n\n"
        f"Доступ на {PLAN_DAYS} дн.: <b>{PRICE_STARS} ⭐</b>\n"
        "Оплата прямо в Telegram, дни добавляются к текущему сроку.\n"
        + (f"🔁 Автопродление включено: <b>{auto}</b>\n\n" if auto else "🔁 Автопродление выключено, само ничего не спишется.\n\n") +
        "Без подписки бот продолжает сохранять переписку, но уведомления "
        "и выгрузка закрыты до оплаты.\n\n"
        f"🆔 Ваш ID: <code>{cb.from_user.id}</code>"
    )
    await present(cb, db, screens.sub_blocks(describe(kind, until), kind, cb.from_user.id, auto), text, sub_kb(kind, bool(sub)), alert)


@router.callback_query(F.data == "sub")
async def sub_view(cb: CallbackQuery, db: DB):
    await render_sub(cb, db)


@router.callback_query(F.data == "pay")
async def pay(cb: CallbackQuery, bot: Bot):
    await safe(
        bot.send_invoice,
        cb.from_user.id,
        title=f"Доступ на {PLAN_DAYS} дн.",
        description="Уведомления об удалённых и изменённых сообщениях, история и бэкапы.",
        payload=f"sub:{PLAN_DAYS}",
        currency="XTR",
        prices=[LabeledPrice(label=f"{PLAN_DAYS} дн.", amount=PRICE_STARS)],
    )
    await safe(cb.answer)


@router.callback_query(F.data == "ar")
async def autopay_view(cb: CallbackQuery, bot: Bot, db: DB):
    """Auto-renewal is turned on only here, by paying a special invoice."""
    if not autopay.AVAILABLE or await db.auto_sub(cb.from_user.id, int(time.time())):
        await render_sub(cb, db)
        return
    link = await autopay.invoice_link(bot, cb.from_user.id)
    if not link:
        await safe(cb.answer, "Telegram сейчас не отвечает, попробуйте через минуту.", show_alert=True)
        return
    kb = InlineKeyboardBuilder()
    kb.button(text=f"🔁 Включить за {PRICE_STARS} ⭐", url=link, style="success")
    kb.button(text="◀ Назад", callback_data="sub")
    kb.adjust(1)
    text = (
        f"🔁 <b>Автопродление</b>\n{LINE}\n"
        f"Сейчас спишется <b>{PRICE_STARS} ⭐</b> и сразу добавится {PLAN_DAYS} дней. "
        f"Дальше Telegram сам будет списывать {PRICE_STARS} ⭐ каждые {PLAN_DAYS} дней.\n\n"
        "За 3 дня до списания бот напомнит. Выключить можно в любой момент в «💎 Подписка», оплаченные дни останутся."
    )
    await present(cb, db, screens.autopay_blocks(), text, kb.as_markup())


@router.callback_query(F.data == "arx")
async def autopay_off(cb: CallbackQuery, bot: Bot, db: DB):
    done = await autopay.stop_active(bot, db, cb.from_user.id)
    if done is False:
        await safe(cb.answer, "Не получилось выключить. Попробуйте ещё раз или выключите в Telegram: "
                              "Настройки → Мои звёзды.", show_alert=True)
        return
    await render_sub(cb, db, "Автопродление выключено, звёзды больше не спишутся" if done else "Автопродление уже выключено")


@router.subscription()
async def autopay_changed(event: BotSubscriptionUpdated, bot: Bot, db: DB):
    """The user changed the subscription in Telegram itself, or Telegram could not charge the stars."""
    sub = await db.sub_by_payload(event.invoice_payload)
    if not sub or event.state not in ("active", "canceled", "failed") or not await db.sub_state(sub["payload"], event.state):
        return
    uid = sub["user_id"]
    log.info("auto-renewal of %s: %s", uid, event.state)
    _, kind, until = await status(db, uid)
    if event.state == "active":
        text = f"🔁 <b>Автопродление снова включено</b>\n{autopay.next_charge(sub)}"
    elif event.state == "canceled":
        text = f"⏹ <b>Автопродление выключено</b>\nЗвёзды больше не спишутся.\n{describe(kind, until)}"
    else:
        text = (f"⚠️ <b>Автопродление не сработало</b>\nTelegram не смог списать {sub['stars']} ⭐, скорее всего, "
                f"не хватило звёзд.\n{describe(kind, until)}\n\nПродлить можно вручную 👇")
    await safe(bot.send_message, uid, text, reply_markup=sub_kb(kind, event.state == "active"))


@router.pre_checkout_query()
async def pre_checkout(q: PreCheckoutQuery, db: DB):
    problem = None if q.currency == "XTR" else "Неизвестный товар"
    if not problem and q.invoice_payload.startswith(autopay.PREFIX):
        problem = await autopay.refusal(db, q.from_user.id, q.invoice_payload, int(time.time()))
    elif not q.invoice_payload.startswith("sub:"):
        problem = "Неизвестный товар"
    await safe(q.answer, ok=not problem, error_message=problem)


@router.message(F.successful_payment)
async def paid(msg: Message, db: DB):
    sp = msg.successful_payment
    owner = autopay.owner_of(sp.invoice_payload)
    uid, charge = owner or msg.from_user.id, sp.telegram_payment_charge_id
    sub = None
    if owner:
        next_at = sp.subscription_expiration_date or int(time.time()) + autopay.PERIOD
        sub = (sp.invoice_payload, next_at, bool(sp.is_first_recurring))
    for attempt in range(3):
        try:
            until = await db.add_paid(uid, PLAN_DAYS, charge, sp.total_amount, int(time.time()), sub)
            break
        except Exception:
            log.exception("payment %s of %s not saved (attempt %s/3)", charge, uid, attempt + 1)
            await asyncio.sleep(attempt)
    else:  # the money is taken but the days are not added: a person has to step in
        for admin in ADMINS:
            await safe(msg.bot.send_message, admin,
                       f"🚨 <b>Оплата не записалась в базу</b>\n🆔 <code>{uid}</code> · {sp.total_amount} ⭐\n"
                       f"Номер платежа: <code>{esc(charge)}</code>\nПроверьте логи и место на диске.")
        await safe(msg.answer, "⚠️ Оплата прошла, но доступ пока не включился. Мы уже знаем об этом. "
                               "Если он не появится в ближайшее время, напишите в поддержку: /paysupport")
        return
    if until is None:  # duplicate delivery of the same payment
        return
    ach.request_check(msg.bot, db, uid)
    if sub:
        await autopay.stop_others(msg.bot, db, uid, sub[0], int(time.time()))
        head = "✅ <b>Оплата получена, автопродление включено!</b>" if sub[2] else f"🔁 <b>Подписка продлена, списано {sp.total_amount} ⭐</b>"
        await safe(msg.answer, f"{head}\n{describe('paid', until)}\nСледующее списание: {fmt_date(sub[1])}. "
                               "Выключить можно в «💎 Подписка».", reply_markup=main_kb(uid))
        return
    await safe(
        msg.answer,
        f"✅ <b>Оплата получена, спасибо!</b>\n{describe('paid', until)}",
        reply_markup=main_kb(msg.from_user.id),
    )


@router.message(F.refunded_payment)
async def refunded(msg: Message, db: DB):
    rp = msg.refunded_payment
    if await db.mark_refunded(rp.telegram_payment_charge_id, int(time.time()), PLAN_DAYS):
        log.info("payment %s refunded outside the bot, access reduced", rp.telegram_payment_charge_id)
        await _stop_refunded(msg.bot, db, rp.telegram_payment_charge_id)


async def _stop_refunded(bot: Bot, db: DB, charge_id: str) -> bool:
    """A refunded subscription must not charge the user again. False: it could not be stopped."""
    sub = await db.sub_by_charge(charge_id)
    return not sub or sub["state"] != "active" or await autopay.stop(bot, db, sub)


@router.callback_query(F.data == "of")
async def terms_view(cb: CallbackQuery):
    if not OFFER_URL:
        await safe(cb.answer)
        return
    await show(cb, terms_text(esc), terms_kb())


@router.message(Command("terms"))
async def terms_cmd(msg: Message):
    if not OFFER_URL:
        raise SkipHandler()  # not configured: behave like any other text (menu)
    await safe(msg.answer, terms_text(esc), reply_markup=terms_kb())


@router.message(Command("paysupport"))
async def paysupport(msg: Message):
    kb = InlineKeyboardBuilder()
    support_button(kb, "✉️ Написать в поддержку")
    await safe(
        msg.answer,
        "💬 <b>Поддержка по оплате</b>\nЕсли списали звёзды, а доступ не появился, "
        "или нужен возврат — напишите в поддержку, укажите время платежа.",
        reply_markup=kb.as_markup(),
    )


# ---------- admin: friends with free access ----------

async def render_admin(cb: CallbackQuery, db: DB):
    import time

    st = await db.stats(int(time.time()))
    refunds_note = f", возвратов: {st['refunds']}" if st["refunds"] else ""
    rating_n, rating_avg = await db.rating_stats()
    friends = await db.free_list()
    try:
        disk = format_report(await asyncio.to_thread(
            disk_report, db.path, os.getenv("MEDIA_DIR", "data/media"), str(log_file().parent)
        ))
    except Exception:
        log.exception("disk report failed")
        disk = "💾 Место на диске: не удалось посчитать"
    kb = InlineKeyboardBuilder()
    kb.button(text="👥 Пользователи", callback_data="ul:0")
    kb.button(text="↩️ Платежи", callback_data="pl")
    kb.button(text="📢 Канал", callback_data="ch")
    kb.button(text="📊 Источники рекламы", callback_data="src")
    kb.button(text="🏅 Модерация ников", callback_data="nk")
    kb.button(text="🧪 Примеры", callback_data="ex")
    kb.button(text="💾 Бэкап базы", callback_data="fbk")
    kb.button(text="🧹 Очистить медиа", callback_data="mcl")
    kb.button(text="📜 Логи", callback_data="lg:300")
    kb.button(text="⚠️ Ошибки", callback_data="lg:err")
    kb.button(text="🔄 Обновить бота", callback_data="upd", style="primary")
    for f in friends:
        kb.button(text=f"❌ {(f['name'] or str(f['user_id']))[:30]}", callback_data=f"fd:{f['user_id']}")
    kb.button(text="🏠 Меню", callback_data="m")
    kb.adjust(2, 2, 2, 2, 2, 1)
    text = (
        f"👑 <b>Админ</b>\n{LINE}\n"
        f"👥 Пользователей: <b>{st['users']}</b>\n"
        f"🎁 На пробном периоде: <b>{st['trial']}</b>\n"
        f"💎 С активной подпиской: <b>{st['paid']}</b>\n"
        f"🤝 Друзей (бесплатно): <b>{st['friends']}</b>\n"
        f"⭐ Получено звёзд: <b>{st['stars']}</b> ({st['payments']} {plural(st['payments'], 'платёж', 'платежа', 'платежей')}{refunds_note})\n"
        + (f"🏅 Оценка поддержки: <b>{rating_avg:.1f}</b>/5 ({rating_n} {plural(rating_n, 'оценка', 'оценки', 'оценок')})\n" if rating_n else "")
        + "\n" + disk + "\n"
        + "\n<b>Друзья</b> (бесплатный доступ)"
        + ("\nНажмите на друга, чтобы снять доступ:" if friends else "\nПока никого.")
        + "\n\nКоманды: /addfriend @ник · /delfriend @ник · /friends"
    )
    await present(cb, db, screens.admin_blocks(st, (rating_n, rating_avg), disk, len(friends)), text, kb.as_markup())


@router.callback_query(F.data == "fbk")
async def full_backup_now(cb: CallbackQuery, bot: Bot, db: DB):
    if cb.from_user.id not in ADMINS:
        await safe(cb.answer, "Недостаточно прав", show_alert=True)
        return
    await safe(cb.answer, "Готовлю полный бэкап…")
    if not await send_full_backup(bot, db, cb.from_user.id):
        await safe(bot.send_message, cb.from_user.id, "⚠️ Не удалось сделать полный бэкап, подробности в логах.")


def _payer(p: dict) -> str:
    who = esc(p.get("name") or str(p["user_id"]))
    return who + (f" (@{esc(p['username'])})" if p.get("username") else "")


@router.callback_query(F.data == "pl")
async def payments_view(cb: CallbackQuery, db: DB):
    if cb.from_user.id not in ADMINS:
        await safe(cb.answer, "Недостаточно прав", show_alert=True)
        return
    rows = await db.recent_payments(10)
    kb = InlineKeyboardBuilder()
    lines, table = [], []
    for i, p in enumerate(rows, 1):
        state = f"↩️ возвращён {fmt_short(p['refunded_at'])}" if p["refunded_at"] else "✅"
        lines.append(f"<b>{i}.</b> {_payer(p)} · {p['stars']} ⭐ · {fmt_short(p['ts'])} · {state}")
        who = (p.get("name") or str(p["user_id"])) + (f" (@{p['username']})" if p.get("username") else "")
        table.append([str(i), who, str(p["stars"]), fmt_short(p["ts"]) + (" ↩️ возвращён" if p["refunded_at"] else "")])
        if not p["refunded_at"]:
            kb.button(text=f"↩️ Вернуть #{i} · {p['stars']} ⭐", callback_data=f"rq:{p['id']}")
    kb.button(text="◀ Админ", callback_data="adm")
    kb.adjust(1)
    text = (
        f"↩️ <b>Платежи и возвраты</b>\n{LINE}\n"
        + ("\n".join(lines) if lines else "Платежей пока нет.")
        + "\n\n<i>Возврат вернёт звёзды пользователю и уберёт купленные дни. "
        "Можно и командой: /refund ID_пользователя</i>"
    )
    await present(cb, db, screens.payments_blocks(table), text, kb.as_markup())


def _refund_confirm(p: dict):
    kb = InlineKeyboardBuilder()
    kb.button(text=f"↩️ Да, вернуть {p['stars']} ⭐", callback_data=f"ry:{p['id']}", style="danger")
    kb.button(text="◀ Отмена", callback_data="pl")
    kb.adjust(1)
    text = (
        "↩️ <b>Вернуть платёж?</b>\n"
        f"👤 {_payer(p)}\n🆔 <code>{p['user_id']}</code>\n"
        f"⭐ {p['stars']} · {fmt_ts(p['ts'])}\n\n"
        f"Звёзды вернутся пользователю, а его доступ уменьшится на {PLAN_DAYS} дней."
    )
    return text, kb.as_markup()


@router.callback_query(F.data.startswith("rq:"))
async def refund_ask(cb: CallbackQuery, db: DB):
    if cb.from_user.id not in ADMINS:
        await safe(cb.answer, "Недостаточно прав", show_alert=True)
        return
    p = await db.payment_by_id(int(cb.data[3:]))
    if not p or p["refunded_at"]:
        await safe(cb.answer, "Платёж не найден или уже возвращён", show_alert=True)
        return
    text, kb = _refund_confirm(p)
    await show(cb, text, kb)


@router.message(Command("refund"))
async def refund_cmd(msg: Message, command: CommandObject, db: DB):
    if not _is_admin(msg):
        return
    arg = (command.args or "").strip()
    if not arg.isdigit():
        await safe(msg.answer, "Укажите ID пользователя: <code>/refund 123456789</code> (ID есть в обращении в поддержку)")
        return
    pid = await db.last_refundable_payment(int(arg))
    if pid is None:
        await safe(msg.answer, "У этого пользователя нет платежей, которые можно вернуть.")
        return
    text, kb = _refund_confirm(await db.payment_by_id(pid))
    await safe(msg.answer, text, reply_markup=kb)


@router.callback_query(F.data.startswith("ry:"))
async def refund_do(cb: CallbackQuery, bot: Bot, db: DB):
    if cb.from_user.id not in ADMINS:
        await safe(cb.answer, "Недостаточно прав", show_alert=True)
        return
    p = await db.payment_by_id(int(cb.data[3:]))
    if not p or p["refunded_at"]:
        await safe(cb.answer, "Платёж не найден или уже возвращён", show_alert=True)
        return
    try:
        await bot.refund_star_payment(p["user_id"], p["charge_id"].split("#")[0])
    except Exception as e:  # too old, network...
        log.warning("refund of %s failed: %s", p["charge_id"], e)
        if "ALREADY_REFUNDED" not in str(e):  # already refunded: only our database has to catch up
            await safe(cb.answer, f"Telegram отклонил возврат: {e}"[:190], show_alert=True)
            return
    await db.mark_refunded(p["charge_id"], int(time.time()), PLAN_DAYS)
    log.info("refunded %s stars to %s (charge %s) by admin %s", p["stars"], p["user_id"], p["charge_id"], cb.from_user.id)
    await safe(
        bot.send_message, p["user_id"],
        f"↩️ <b>Возврат выполнен:</b> {p['stars']} ⭐ вернулись на ваш баланс. "
        f"Срок доступа уменьшен на {PLAN_DAYS} дней.",
    )
    if not await _stop_refunded(bot, db, p["charge_id"]):
        await safe(cb.answer, "Звёзды возвращены, но автопродление выключить не удалось. Попросите пользователя выключить его "
                              "в Telegram: Настройки → Мои звёзды.", show_alert=True)
    else:
        await safe(cb.answer, "Возврат выполнен")
    await payments_view(cb, db)


@router.callback_query(F.data == "mcl")
async def media_cleanup_now(cb: CallbackQuery, db: DB):
    if cb.from_user.id not in ADMINS:
        await safe(cb.answer, "Недостаточно прав", show_alert=True)
        return
    if MEDIA_RETENTION_DAYS <= 0:
        await safe(cb.answer, "Автоочистка выключена (MEDIA_RETENTION_DAYS=0)", show_alert=True)
        return
    files, freed = await cleanup_media(db)
    await safe(cb.answer, f"Удалено файлов: {files}, освобождено: {human(freed)}", show_alert=True)
    await render_admin(cb, db)


@router.callback_query(F.data == "src")
async def sources_view(cb: CallbackQuery, bot: Bot, db: DB):
    if cb.from_user.id not in ADMINS:
        await safe(cb.answer, "Недостаточно прав", show_alert=True)
        return
    rows = await db.source_stats()
    me = await bot.me()
    lines, table = [], []
    for r in rows:
        name = "🎁 рефералы" if r["source"] == "ref" else f"<code>{esc(r['source'])}</code>"
        conv = f"{100 * r['connected'] / r['came']:.0f}%" if r["came"] else "—"
        table.append(["🎁 рефералы" if r["source"] == "ref" else r["source"], str(r["came"]), f"{r['connected']} ({conv})",
                      f"{r['paid']} · {r['stars']} ⭐"])
        lines.append(
            f"{name}\n    пришли: <b>{r['came']}</b> · подключили: <b>{r['connected']}</b> ({conv})"
            f" · оплатили: <b>{r['paid']}</b> · ⭐ {r['stars']}"
        )
    kb = InlineKeyboardBuilder()
    kb.button(text="◀ Админ", callback_data="adm")
    text = (
        f"📊 <b>Источники рекламы</b>\n{LINE}\n"
        + ("\n".join(lines) if lines else "Пока никто не пришёл по меткам.")
        + "\n\n<b>Новая ссылка:</b> отправьте <code>/src название</code>, например <code>/src funpay1</code>.\n"
        f"Ссылка будет вида <code>https://t.me/{esc(me.username)}?start=src_funpay1</code>.\n"
        "<i>Считаются только новые пользователи; «подключили» — подключили бота в Telegram для бизнеса.</i>"
    )
    await present(cb, db, screens.sources_blocks(table, me.username), text, kb.as_markup())


@router.message(Command("src"))
async def source_link_cmd(msg: Message, command: CommandObject, bot: Bot):
    if not _is_admin(msg):
        return
    name = re.sub(r"[^A-Za-z0-9_-]", "", (command.args or "").strip())[:40]
    if not name:
        await safe(msg.answer, "Укажите название латиницей: <code>/src funpay1</code>")
        return
    me = await bot.me()
    link = f"https://t.me/{me.username}?start=src_{name}"
    await safe(
        msg.answer,
        f"🔗 Ссылка для источника <b>{esc(name)}</b>:\n<code>{link}</code>\n\n"
        "Вставьте её в рекламу. Статистика — «👑 Админ → 📊 Источники рекламы».",
    )


async def _channel_screen(cb: CallbackQuery, db: DB, alert: str | None = None):
    kb = InlineKeyboardBuilder()
    if not channel_enabled():
        kb.button(text="◀ Админ", callback_data="adm")
        await show(
            cb,
            f"📢 <b>Канал</b>\n{LINE}\nАвтопостинг выключен. Добавьте на хостинге переменную "
            "<code>CHANNEL_ID</code> (например <code>@saveik_news</code>), сделайте бота администратором "
            "канала с правом публикации и перезапустите бота.",
            kb.as_markup(), alert,
        )
        return
    now = int(time.time())
    _, waiting = await channel_queue(db, now)
    items = channel_plan(waiting, now)
    counts = await db.channel_counts()
    if items:
        kb.button(text=f"👁 Посмотреть посты ({len(items)})", callback_data="chp", style="primary")
    kb.button(text="◀ Админ", callback_data="adm")
    kb.adjust(1)
    lines = [f"{when_text(slot) if slot else 'без даты'} — <b>{esc(p['title'])}</b>" for slot, p in items[:5]]
    dated = [slot for slot, _ in items if slot]
    if len(items) > 5 and dated:
        lines.append(f"…и ещё {len(items) - 5}, последний выйдет {when_text(dated[-1])}")
    more = ""
    if len(items) > 5 and dated:
        more = f"И ещё {len(items) - 5}, последний выйдет {when_text(dated[-1])}"
    blocks = screens.channel_blocks(
        CHANNEL_ID, channel_schedule_text(), counts.get("published", 0), counts.get("skipped", 0) + counts.get("expired", 0),
        [[when_text(slot) if slot else "без даты", p["title"]] for slot, p in items[:5]], more)
    text = (
        f"📢 <b>Канал {esc(CHANNEL_ID)}</b>\n{LINE}\n"
        f"Расписание: {channel_schedule_text()}\n"
        f"Опубликовано: <b>{counts.get('published', 0)}</b> · убрано: {counts.get('skipped', 0) + counts.get('expired', 0)}\n\n"
        "🗓 <b>Ближайшие посты</b>\n" + ("\n".join(lines) if lines else "Очередь пуста — попросите Claude написать новые.")
    )
    await present(cb, db, blocks, text, kb.as_markup(), alert)


def _admin_only(cb: CallbackQuery) -> bool:
    return cb.from_user.id in ADMINS


@router.callback_query(F.data == "ch")
async def channel_view(cb: CallbackQuery, db: DB):
    if not _admin_only(cb):
        await safe(cb.answer, "Недостаточно прав", show_alert=True)
        return
    await _channel_screen(cb, db)


_preview_lock = asyncio.Lock()


def _preview_kb(post: dict, slot: int | None, i: int, items: list, username: str) -> InlineKeyboardMarkup:
    own = channel_post_markup(post, username)
    rows = list(own.inline_keyboard) if own else []  # the button subscribers will see
    when = f"🗓 Выйдет {when_text(slot)}" if slot else "⚠️ Не успеет выйти в свои даты"
    rows.append([Btn(text=when, callback_data="noop")])
    nav = []
    if i > 0:
        nav.append(Btn(text="◀", callback_data=f"cpv:{items[i - 1][1]['id']}"))
    nav.append(Btn(text=f"{i + 1} из {len(items)}", callback_data="noop"))
    if i < len(items) - 1:
        nav.append(Btn(text="▶", callback_data=f"cpv:{items[i + 1][1]['id']}"))
    rows.append(nav)
    rows.append([Btn(text="🚀 Опубликовать", callback_data=f"cpp:{post['id']}", style="success"),
                 Btn(text="🗑 Убрать", callback_data=f"cpd:{post['id']}", style="danger")])
    rows.append([Btn(text="✖️ Закрыть", callback_data="cpx")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _show_preview(cb: CallbackQuery, bot: Bot, db: DB, post_id: str | None = None, index: int = 0):
    """Show one queued post. There is a single preview message: arrows edit it, reopening replaces it."""
    uid = cb.from_user.id
    async with _preview_lock:
        now = int(time.time())
        items = channel_plan((await channel_queue(db, now))[1], now)
        old = int(await db.kv_get(f"preview_msg:{uid}", "0") or 0)
        editing = isinstance(cb.message, Message) and bool(cb.message.photo)
        if not items:
            for mid in {old, cb.message.message_id if editing else 0} - {0}:
                await safe(bot.delete_message, uid, mid)
            await db.kv_set(f"preview_msg:{uid}", 0)
            await safe(bot.send_message, uid, "Очередь канала пуста.")
            return
        i = next((k for k, (_, p) in enumerate(items) if p["id"] == post_id), min(index, len(items) - 1))
        slot, post = items[i]
        username = (await bot.me()).username
        png = await asyncio.to_thread(channel_render_cover, post.get("title", ""), post.get("subtitle", ""))
        photo = BufferedInputFile(png, filename="cover.png")
        caption, kb = channel_post_text(post, username), _preview_kb(post, slot, i, items, username)
        if editing:
            media = InputMediaPhoto(media=photo, caption=caption, parse_mode="HTML")
            await safe(cb.message.edit_media, media, reply_markup=kb)
            return
        if old:
            await safe(bot.delete_message, uid, old)
        sent = await safe(bot.send_photo, uid, photo, caption=caption, reply_markup=kb)
        await db.kv_set(f"preview_msg:{uid}", sent.message_id if sent else 0)


# chn / chy / chs: buttons of channel screens sent by older versions
@router.callback_query(F.data.in_({"chp", "chn", "chy", "chs"}) | F.data.startswith("cpv:"))
async def channel_preview(cb: CallbackQuery, bot: Bot, db: DB):
    await safe(cb.answer)
    if _admin_only(cb) and channel_enabled():
        await _show_preview(cb, bot, db, cb.data[4:] if cb.data.startswith("cpv:") else None)


@router.callback_query(F.data.startswith("cpp:") | F.data.startswith("cpd:"))
async def channel_post_ask(cb: CallbackQuery):
    await safe(cb.answer)
    if not _admin_only(cb) or not isinstance(cb.message, Message):
        return
    pid = cb.data[4:]
    yes = (Btn(text="🚀 Да, опубликовать в канал сейчас", callback_data=f"cpP:{pid}", style="success") if cb.data.startswith("cpp:")
           else Btn(text="🗑 Да, убрать из очереди навсегда", callback_data=f"cpD:{pid}", style="danger"))
    await safe(cb.message.edit_reply_markup, reply_markup=InlineKeyboardMarkup(
        inline_keyboard=[[yes], [Btn(text="◀ Отмена", callback_data=f"cpv:{pid}")]]))


@router.callback_query(F.data.startswith("cpP:") | F.data.startswith("cpD:"))
async def channel_post_do(cb: CallbackQuery, bot: Bot, db: DB):
    if not _admin_only(cb) or not channel_enabled():
        await safe(cb.answer)
        return
    pid = cb.data[4:]
    async with _preview_lock:  # a double tap must not publish twice
        now = int(time.time())
        items = channel_plan((await channel_queue(db, now))[1], now)
        i = next((k for k, (_, p) in enumerate(items) if p["id"] == pid), None)
        if i is None:
            note = "Этого поста уже нет в очереди"
        elif cb.data.startswith("cpD:"):
            await db.channel_mark(pid, "skipped", now)
            note = "Убрано из очереди"
        else:
            note = "✅ Опубликовано" if await channel_publish(bot, db, items[i][1]) else (
                "⚠️ Не получилось. Проверьте, что бот — админ канала с правом публикации")
    await safe(cb.answer, note, show_alert=note.startswith("⚠️"))
    await _show_preview(cb, bot, db, pid, i or 0)


@router.callback_query(F.data == "cpx")
async def channel_preview_close(cb: CallbackQuery, db: DB):
    await safe(cb.answer)
    if isinstance(cb.message, Message):
        await safe(cb.message.delete)
    await db.kv_set(f"preview_msg:{cb.from_user.id}", 0)


@router.callback_query(F.data == "ex")
async def design_samples(cb: CallbackQuery, bot: Bot):
    if not _admin_only(cb):
        await safe(cb.answer, "Недостаточно прав", show_alert=True)
        return
    await safe(cb.answer, "Отправляю примеры…")
    try:
        errors = await send_samples(bot, cb.from_user.id)
    except ImportError:
        errors = ["на хостинге старая версия aiogram — нужна пересборка на Bothost"]
    if errors:
        await safe(bot.send_message, cb.from_user.id,
                   "⚠️ Не все примеры отправились:\n" + "\n".join(esc(e) for e in errors))


@router.callback_query(F.data == SAMPLE_PRESSED)
async def design_sample_button(cb: CallbackQuery):
    await safe(cb.answer, "Это пример: кнопка внутри сообщения работает 👍", show_alert=True)


@router.callback_query(F.data == "upd")
async def update_view(cb: CallbackQuery, db: DB):
    if cb.from_user.id not in ADMINS:
        await safe(cb.answer, "Недостаточно прав", show_alert=True)
        return
    await safe(cb.answer, "Проверяю GitHub…")
    info = await updater.remote_info()
    remote = info.get("version")
    kb = InlineKeyboardBuilder()
    if remote and remote == BOT_VERSION:
        state = "✅ Уже последняя версия."
        kb.button(text="🔁 Переустановить", callback_data="updy")
    else:
        state = "🆕 Есть обновление." if remote else "⚠️ Не удалось узнать версию на GitHub — можно попробовать обновиться."
        kb.button(text="🔄 Обновить сейчас", callback_data="updy", style="success")
    auto = await updater.auto_enabled(db)
    kb.button(text=f"{'✅' if auto else '❌'} Автообновление", callback_data="upa")
    kb.button(text="◀ Админ", callback_data="adm")
    kb.adjust(1)
    commit = ""
    if info.get("sha"):
        commit = f"\nПоследний коммит: <code>{info['sha']}</code> — {esc(info.get('message') or '')}"
    text = (
        f"🔄 <b>Обновление бота</b>\n{LINE}\n"
        f"Сейчас работает: <b>{BOT_VERSION}</b>\n"
        f"На GitHub: <b>{esc(remote or '—')}</b>{commit}\n\n{state}\n\n"
        "<i>Бот скачает код своей ветки с GitHub, проверит, что он запускается, заменит файлы и перезапустится "
        "(10–30 секунд). База, медиа и переменные не трогаются. Если код не запустится — бот останется на старой версии.\n"
        f"Автообновление {'включено: новая версия ставится сама, проверка раз в 10 минут' if auto else 'выключено'}.</i>"
    )
    change = f"{info['sha']} – {info.get('message') or ''}" if info.get("sha") else ""
    await present(cb, db, screens.update_blocks(BOT_VERSION, remote, state, change, auto), text, kb.as_markup())


@router.callback_query(F.data == "upa")
async def update_auto_toggle(cb: CallbackQuery, db: DB):
    if cb.from_user.id not in ADMINS:
        await safe(cb.answer, "Недостаточно прав", show_alert=True)
        return
    await db.kv_set("auto_update", "0" if await updater.auto_enabled(db) else "1")
    await update_view(cb, db)


@router.callback_query(F.data == "updy")
async def update_now(cb: CallbackQuery, db: DB):
    if cb.from_user.id not in ADMINS:
        await safe(cb.answer, "Недостаточно прав", show_alert=True)
        return
    await safe(cb.answer, "Обновляю…")
    if isinstance(cb.message, Message):
        await safe(cb.message.edit_text, "⏳ Скачиваю и проверяю новую версию…")
    try:
        version = await updater.download_and_apply()
    except updater.UpdateError as e:
        log.warning("self-update failed: %s", e)
        await safe(cb.bot.send_message, cb.from_user.id, f"⚠️ Обновление не применено: {esc(str(e))}\nБот работает на старой версии.")
        return
    except Exception as e:
        log.exception("self-update failed")
        await safe(cb.bot.send_message, cb.from_user.id, f"⚠️ Обновление не применено: {esc(str(e))[:300]}\nБот работает на старой версии.")
        return
    await db.kv_set("update_pending", json.dumps({"admin": cb.from_user.id, "version": version}))
    log.info("self-update to %s by admin %s, restarting", version, cb.from_user.id)
    await safe(cb.bot.send_message, cb.from_user.id,
               f"✅ Код обновлён до <b>{esc(version)}</b>. Перезапускаюсь — через 10–30 секунд пришлю подтверждение.")
    await updater.request_restart()


@router.callback_query(F.data == "adm")
async def admin_view(cb: CallbackQuery, db: DB):
    if cb.from_user.id not in ADMINS:
        await safe(cb.answer, "Недостаточно прав", show_alert=True)
        return
    await render_admin(cb, db)


USERS_PAGE = 8


def _short_status(user_id: int, row: dict, now: int) -> str:
    _, kind, until = classify(user_id, row["free"], row["paid_until"], row["trial_until"], now)
    d = fmt_date(until) if until else ""
    return {
        "admin": "👑 админ",
        "free": "🤝 друг",
        "paid": f"💎 до {d}",
        "trial": f"🎁 пробный до {d}",
        "expired": f"⏳ истёк {d}",
        "none": "➖ без доступа",
    }[kind]


@router.callback_query(F.data.startswith("ul:"))
async def users_list(cb: CallbackQuery, db: DB):
    import time

    if cb.from_user.id not in ADMINS:
        await safe(cb.answer, "Недостаточно прав", show_alert=True)
        return
    rows = await db.users_overview()
    pages = max(1, (len(rows) + USERS_PAGE - 1) // USERS_PAGE)
    try:
        page = min(max(int(cb.data[3:]), 0), pages - 1)
    except ValueError:
        page = 0
    now = int(time.time())
    lines, users = [], []
    for i, r in enumerate(rows[page * USERS_PAGE:(page + 1) * USERS_PAGE], page * USERS_PAGE + 1):
        who = esc(r["name"] or "без имени") + (f" (@{esc(r['username'])})" if r["username"] else "")
        access = _short_status(r["user_id"], r, now)
        users.append((
            f"{i}. {r['name'] or 'без имени'} · {access}",
            f"ID: <code>{r['user_id']}</code>\n" + (f"Ник: @{esc(r['username'])}\n" if r["username"] else "")
            + f"{'🔌 Бот подключён' if r['connected'] else '🔌 Бот не подключён'}\nБыл(а): {fmt_short(r['last_seen'])}",
        ))
        lines.append(
            f"<b>{i}.</b> {who}\n"
            f"    🆔 <code>{r['user_id']}</code> · {_short_status(r['user_id'], r, now)}\n"
            f"    {'🔌 подключён' if r['connected'] else '🔌 не подключён'} · был(а): {fmt_short(r['last_seen'])}"
        )
    kb = InlineKeyboardBuilder()
    nav = []
    if page > 0:
        nav.append(Btn(text="◀", callback_data=f"ul:{page - 1}"))
    nav.append(Btn(text=f"{page + 1}/{pages}", callback_data="noop"))
    if page < pages - 1:
        nav.append(Btn(text="▶", callback_data=f"ul:{page + 1}"))
    kb.row(*nav)
    kb.row(Btn(text="◀ Админ", callback_data="adm"))
    connected = sum(1 for r in rows if r["connected"])
    text = (
        f"👥 <b>Пользователи бота</b>: {len(rows)} · подключили: {connected}\n{LINE}\n"
        + ("\n\n".join(lines) if lines else "Пока никого.")
    )
    await present(cb, db, screens.users_blocks(len(rows), connected, users), text, kb.as_markup())


@router.callback_query(F.data.startswith("lg:"))
async def send_logs(cb: CallbackQuery):
    if cb.from_user.id not in ADMINS:  # admin-only, checked again on every press
        await safe(cb.answer, "Недостаточно прав", show_alert=True)
        return
    mode = cb.data[3:]
    if mode == "err":
        lines, name = only_problems(read_tail(3000))[-300:], "bot_errors.txt"
    elif mode in ("100", "300", "1000"):
        lines, name = read_tail(int(mode)), f"bot_log_{mode}.txt"
    else:
        await safe(cb.answer)
        return
    if not lines or not isinstance(cb.message, Message):
        await safe(cb.answer, "В логе пока ничего нет" if not lines else None, show_alert=bool(not lines))
        return
    await safe(cb.message.answer_document, BufferedInputFile("\n".join(lines).encode(), filename=name))
    await safe(cb.answer)


@router.callback_query(F.data.startswith("fd:"))
async def friend_delete(cb: CallbackQuery, db: DB):
    if cb.from_user.id not in ADMINS:
        await safe(cb.answer, "Недостаточно прав", show_alert=True)
        return
    await db.set_free(int(cb.data[3:]), False)
    await render_admin(cb, db)


USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{4,32}$")


def _usernames(command: CommandObject) -> list[str]:
    return [t.lstrip("@") for t in (command.args or "").split() if USERNAME_RE.match(t.lstrip("@"))]


def _is_admin(msg: Message) -> bool:
    return bool(msg.from_user) and msg.from_user.id in ADMINS


@router.message(Command("addfriend"))
async def add_friend(msg: Message, command: CommandObject, bot: Bot, db: DB):
    if not _is_admin(msg):
        return
    names = _usernames(command)
    if not names:
        await safe(msg.answer, "Укажите ник: <code>/addfriend @username</code> (можно несколько через пробел)")
        return
    lines = []
    for u in names:
        uid = await db.user_id_by_username(u)
        if uid:
            await db.set_free(uid, True)
            lines.append(f"✅ @{esc(u)}: бесплатный доступ включён")
            stopped = await autopay.stop_active(bot, db, uid)
            if stopped is False:
                lines.append(f"⚠️ @{esc(u)}: автопродление выключить не удалось, пусть выключит его сам в «💎 Подписка»")
            await safe(bot.send_message, uid, "🤝 <b>Автор выдал вам бесплатный доступ!</b>"
                       + ("\nАвтопродление выключено, звёзды больше не спишутся." if stopped else ""),
                       reply_markup=main_kb(uid))
        else:
            await db.add_pending(u)
            lines.append(f"⏳ @{esc(u)}: бот его ещё не видел. Доступ включится сам, когда он нажмёт /start или подключит бота")
    await safe(msg.answer, "\n".join(lines))


@router.message(Command("delfriend"))
async def del_friend(msg: Message, command: CommandObject, db: DB):
    if not _is_admin(msg):
        return
    names = _usernames(command)
    if not names:
        await safe(msg.answer, "Укажите ник: <code>/delfriend @username</code>")
        return
    lines = []
    for u in names:
        uid = await db.user_id_by_username(u)
        removed = await db.del_pending(u)
        if uid:
            await db.set_free(uid, False)
            removed = True
        lines.append(f"{'🗑' if removed else '❔'} @{esc(u)}: {'доступ снят' if removed else 'в списке не найден'}")
    await safe(msg.answer, "\n".join(lines))


@router.message(Command("friends"))
async def friends(msg: Message, db: DB):
    if not _is_admin(msg):
        return
    rows, pending = await db.free_list(), await db.pending_list()
    lines = [f"🤝 {esc(r['name'] or r['user_id'])}" + (f" (@{esc(r['username'])})" if r["username"] else "") for r in rows]
    lines += [f"⏳ @{esc(u)} (ждёт первого входа)" for u in pending]
    await safe(msg.answer, "<b>Друзья с бесплатным доступом</b>\n" + ("\n".join(lines) if lines else "Пока никого."))


# ---------- tracking users (needed to resolve @username) ----------

class UserTracker(BaseMiddleware):
    EVENTS = {"message", "callback_query", "business_connection", "pre_checkout_query"}

    async def __call__(self, handler, event, data):
        user = data.get("event_from_user")
        if user and not user.is_bot and getattr(event, "event_type", None) in self.EVENTS:
            db: DB = data["db"]
            if await db.touch_user(user.id, user.username, user.full_name, int(time.time())):
                await safe(
                    data["bot"].send_message, user.id,
                    "🤝 <b>Автор выдал вам бесплатный доступ!</b>", reply_markup=main_kb(user.id),
                )
        return await handler(event, data)


def register_middlewares(dp) -> None:
    dp.update.outer_middleware(UserTracker())


# ---------- support through the bot ----------
#
# Two back-ends:
#  * SUPPORT_CHAT_ID set: a private supergroup with Topics; every user gets their own topic,
#    whatever staff write in that topic is delivered to the user.
#  * otherwise: tickets are copied to ADMIN_IDS in private chat (reply or "Ответить" button).
# For the user it is a dialog: while a ticket is open, everything they write goes to support.

SUPPORT_CHAT_ID = int(os.getenv("SUPPORT_CHAT_ID", "0") or 0)
ACK_EMOJI = "👌"                       # reaction instead of "message sent" messages
RATE_LIMIT, RATE_WINDOW = 8, 60         # at most 8 messages per minute to support
_rate: dict[int, list[float]] = {}


class Support(StatesGroup):
    answer = State()  # DM back-end: an admin is writing an answer (data: to_user)


def support_enabled() -> bool:
    return bool(SUPPORT_CHAT_ID or ADMINS)


def support_mode() -> str:
    return "topics" if SUPPORT_CHAT_ID else ("admins_dm" if ADMINS else "link")


def _close_kb() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text="✅ Вопрос решён", callback_data="spc", style="success")
    return kb.as_markup()


async def _ack(bot: Bot, msg: Message) -> bool:
    """Put a small reaction on the message instead of sending a confirmation."""
    return await safe(
        bot.set_message_reaction, msg.chat.id, msg.message_id, reaction=[ReactionTypeEmoji(emoji=ACK_EMOJI)]
    ) is not None


def _rate_ok(user_id: int) -> bool:
    now = time.time()
    hits = [t for t in _rate.get(user_id, []) if now - t < RATE_WINDOW]
    if len(hits) >= RATE_LIMIT:
        _rate[user_id] = hits
        return False
    hits.append(now)
    _rate[user_id] = hits
    return True


async def _user_card(db: DB, u) -> str:
    _, kind, until = await status(db, u.id)
    who = esc(u.full_name) + (f" (@{esc(u.username)})" if u.username else "")
    return f"👤 {who}\n🆔 <code>{u.id}</code>\n{describe(kind, until)}"


async def _open_ticket(target: Message, db: DB, user_id: int):
    await db.ticket_open(user_id, int(time.time()))
    prompt = await safe(
        target.answer,
        "✉️ <b>Поддержка</b>\nНапишите вопрос, можно со скриншотом. "
        "Пока обращение открыто, всё, что вы пишете сюда, получает поддержка.",
        reply_markup=_close_kb(),
    )
    if prompt is not None:
        await db.ticket_set_prompt(user_id, prompt.message_id)
        await _move_close_button(target.bot, db, user_id, prompt.message_id)


async def _move_close_button(bot: Bot, db: DB, user_id: int, new_msg_id: int | None):
    """Keep "✅ Вопрос решён" only under the latest support message."""
    t = await db.ticket(user_id)
    old = t["kb_msg_id"] if t else None
    if old and old != new_msg_id:
        await safe(bot.edit_message_reply_markup, chat_id=user_id, message_id=old, reply_markup=None)
    await db.ticket_set_kb(user_id, new_msg_id)


def _rating_kb() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for n in range(1, 6):
        kb.button(text=f"{n} ⭐", callback_data=f"rt:{n}")
    kb.adjust(5)
    return kb.as_markup()


def _duration(sec: int) -> str:
    m = max(1, sec // 60)
    return f"{m} мин" if m < 60 else f"{m // 60} ч {m % 60} мин"


def _report(t: dict, by_user: bool) -> str:
    head = "✅ <b>Обращение закрыто</b>" if by_user else "✅ <b>Поддержка закрыла обращение</b>"
    dur = _duration(int(time.time()) - t["opened_at"]) if t.get("opened_at") else "—"
    return (
        f"{head}\n"
        f"⏱ Длительность: {dur}\n"
        f"💬 Ваших сообщений: {t.get('msgs_in', 0)} · ответов поддержки: {t.get('msgs_out', 0)}\n\n"
        "Оцените, пожалуйста, поддержку:"
    )


@router.callback_query(F.data == "sp")
async def support_start(cb: CallbackQuery, db: DB):
    if not support_enabled():
        await safe(cb.answer, "Поддержка пока не настроена", show_alert=True)
        return
    if isinstance(cb.message, Message):
        await _open_ticket(cb.message, db, cb.from_user.id)
    await safe(cb.answer)


@router.message(Command("support"), F.chat.type == "private")
async def support_cmd(msg: Message, db: DB):
    if not support_enabled():
        kb = InlineKeyboardBuilder()
        kb.button(text="✉️ Написать автору", url=CONTACT_URL)
        await safe(msg.answer, "Поддержка через бота пока не настроена.", reply_markup=kb.as_markup())
        return
    await _open_ticket(msg, db, msg.from_user.id)


async def _close_ticket(bot: Bot, db: DB, user_id: int, by_user: bool):
    t = await db.ticket(user_id)
    if not t or not t["is_open"]:
        return None
    if t["kb_msg_id"]:
        await safe(bot.edit_message_reply_markup, chat_id=user_id, message_id=t["kb_msg_id"], reply_markup=None)
    await db.ticket_close(user_id, int(time.time()))
    note = "✅ Пользователь закрыл обращение" if by_user else "✅ Обращение закрыто поддержкой"
    if SUPPORT_CHAT_ID and t["thread_id"]:
        await safe(bot.send_message, SUPPORT_CHAT_ID, note, message_thread_id=t["thread_id"])
        await safe(bot.close_forum_topic, SUPPORT_CHAT_ID, t["thread_id"])
    elif by_user:
        for admin in ADMINS:
            await safe(bot.send_message, admin, f"{note} <code>{user_id}</code>")
    log.info("support ticket of %s closed by %s", user_id, "user" if by_user else "support")
    await safe(bot.send_message, user_id, _report(t, by_user), reply_markup=_rating_kb())
    return t


@router.callback_query(F.data == "spm")
async def support_close_from_menu(cb: CallbackQuery, bot: Bot, db: DB):
    """The button inside the main screen: unlike "spc", the menu under the message must stay."""
    closed = await _close_ticket(bot, db, cb.from_user.id, by_user=True)
    await _show_start(cb, db, "Обращение закрыто" if closed else "Обращение уже закрыто")


@router.callback_query(F.data == "spc")
async def support_close(cb: CallbackQuery, bot: Bot, db: DB):
    closed = await _close_ticket(bot, db, cb.from_user.id, by_user=True)
    if isinstance(cb.message, Message) and cb.message.reply_markup:
        await safe(cb.message.edit_reply_markup, reply_markup=None)  # an old button, if any
    await safe(cb.answer, None if closed else "Обращение уже закрыто")


@router.callback_query(F.data.startswith("rt:"))
async def support_rate(cb: CallbackQuery, bot: Bot, db: DB):
    try:
        n = int(cb.data[3:])
    except ValueError:
        n = 0
    if not 1 <= n <= 5:
        await safe(cb.answer)
        return
    uid = cb.from_user.id
    if not await db.rate_ticket(uid, n, int(time.time())):
        if isinstance(cb.message, Message):
            await safe(cb.message.edit_reply_markup, reply_markup=None)
        await safe(cb.answer, "Оценка уже учтена")
        return
    stars = "★" * n + "☆" * (5 - n)
    if isinstance(cb.message, Message):
        body = (cb.message.html_text or "").replace("Оцените, пожалуйста, поддержку:", "").rstrip()
        await safe(cb.message.edit_text, f"{body}\n\nВаша оценка: {stars}\nСпасибо! 🙌", reply_markup=None)
    await safe(cb.answer, "Спасибо за оценку!")
    t = await db.ticket(uid)
    note = f"⭐ Оценка поддержки: <b>{n}/5</b> {stars}"
    if SUPPORT_CHAT_ID and t and t["thread_id"]:
        await safe(bot.send_message, SUPPORT_CHAT_ID, note, message_thread_id=t["thread_id"])
    else:
        for admin in ADMINS:
            await safe(bot.send_message, admin, f"{note} от <code>{uid}</code>")
    log.info("support rating from %s: %s", uid, n)
    await ach.record(bot, db, uid, "rating")


# legacy button from older answers
@router.callback_query(F.data == "spx")
async def support_cancel(cb: CallbackQuery, bot: Bot, db: DB):
    await support_close(cb, bot, db)


async def _ensure_topic(bot: Bot, db: DB, u, t, recreate: bool = False) -> int | None:
    """Topic of this user in the support group; created (or reopened) when needed."""
    thread_id = None if recreate else (t["thread_id"] if t else None)
    if thread_id:
        if t and t["was_closed"]:
            await safe(bot.reopen_forum_topic, SUPPORT_CHAT_ID, thread_id)
            await safe(bot.send_message, SUPPORT_CHAT_ID, "🔓 Новое обращение", message_thread_id=thread_id)
        return thread_id
    name = (u.full_name or str(u.id))[:100] + f" · {u.id}"
    topic = await safe(bot.create_forum_topic, SUPPORT_CHAT_ID, name)
    if topic is None:
        return None
    await db.ticket_set_thread(u.id, topic.message_thread_id)
    await safe(
        bot.send_message, SUPPORT_CHAT_ID,
        "📨 <b>Новый пользователь в поддержке</b>\n" + await _user_card(db, u)
        + "\n<i>Пишите в эту тему — бот передаст сообщение пользователю. Закрыть: /close</i>",
        message_thread_id=topic.message_thread_id,
    )
    return topic.message_thread_id


async def _to_support(bot: Bot, db: DB, msg: Message) -> bool:
    u = msg.from_user
    t = await db.ticket(u.id)
    if SUPPORT_CHAT_ID:
        thread_id = await _ensure_topic(bot, db, u, t)
        cp = None
        if thread_id:
            cp = await safe(bot.copy_message, SUPPORT_CHAT_ID, msg.chat.id, msg.message_id, message_thread_id=thread_id)
        if cp is None:  # topic deleted by staff? create a new one once
            thread_id = await _ensure_topic(bot, db, u, t, recreate=True)
            if thread_id:
                cp = await safe(bot.copy_message, SUPPORT_CHAT_ID, msg.chat.id, msg.message_id, message_thread_id=thread_id)
        await db.ticket_mark_seen(u.id)
        return cp is not None
    # DM back-end: a card once per ticket, then plain copies
    delivered = False
    for admin in ADMINS:
        if not t or not t["notified"]:
            kb = InlineKeyboardBuilder()
            kb.button(text="✍️ Ответить", callback_data=f"spa:{u.id}", style="primary")
            card = await safe(
                bot.send_message, admin,
                "📨 <b>Обращение в поддержку</b>\n" + await _user_card(db, u)
                + "\n<i>Ответьте кнопкой или ответом (reply) на сообщение пользователя.</i>",
                reply_markup=kb.as_markup(),
            )
            if card is not None:
                await db.support_link(admin, card.message_id, u.id, int(time.time()))
        cp = await safe(bot.copy_message, admin, msg.chat.id, msg.message_id)
        if cp is not None:
            await db.support_link(admin, cp.message_id, u.id, int(time.time()))
            delivered = True
    await db.ticket_mark_seen(u.id)
    return delivered


CAPTION_KINDS = ("photo", "video", "document", "audio", "animation", "voice")


async def _deliver_answer(bot: Bot, db: DB, msg: Message, user_id: int) -> bool:
    """One message for the user: '💬 Поддержка: …' with a 'question solved' button."""
    await db.ticket_open(user_id, int(time.time()), keep_thread=True)  # the dialog continues
    head = "💬 <b>Поддержка:</b>"
    if msg.text:
        r = await safe(bot.send_message, user_id, f"{head}\n{msg.html_text}", reply_markup=_close_kb())
    elif any(getattr(msg, k) for k in CAPTION_KINDS):
        caption = head + (f"\n{msg.html_text}" if msg.caption else "")
        r = await safe(bot.copy_message, user_id, msg.chat.id, msg.message_id, caption=caption, reply_markup=_close_kb())
    else:  # stickers, video notes: no caption possible
        r = await safe(bot.copy_message, user_id, msg.chat.id, msg.message_id, reply_markup=_close_kb())
    ok = r is not None
    log.info("support answer to %s: %s", user_id, "delivered" if ok else "failed")
    if ok:
        await db.ticket_count(user_id, "msgs_out")
        await _move_close_button(bot, db, user_id, r.message_id)
        await _ack(bot, msg)
    else:
        await safe(msg.reply, "⚠️ Не доставлено: пользователь мог заблокировать бота.")
    return ok


# --- staff side: topics in the support group ---

def _in_support_chat(m: Message) -> bool:
    return bool(SUPPORT_CHAT_ID) and m.chat.id == SUPPORT_CHAT_ID


@router.message(Command("close"), F.func(_in_support_chat))
async def support_close_topic(msg: Message, bot: Bot, db: DB):
    uid = await db.user_by_thread(msg.message_thread_id) if msg.message_thread_id else None
    if uid is None:
        return
    await _close_ticket(bot, db, uid, by_user=False)  # the user gets the report and the rating


@router.message(F.func(_in_support_chat))
async def support_group_message(msg: Message, bot: Bot, db: DB):
    if msg.text and msg.text.startswith("/"):
        raise SkipHandler()  # commands such as /chatid are handled below
    if (
        not msg.message_thread_id or msg.from_user is None or msg.from_user.is_bot
        or msg.forum_topic_created or msg.forum_topic_closed or msg.forum_topic_reopened
        or msg.forum_topic_edited or msg.pinned_message
    ):
        return
    uid = await db.user_by_thread(msg.message_thread_id)
    if uid is not None:
        await _deliver_answer(bot, db, msg, uid)


# --- staff side: admins in private chat (no support group configured) ---

@router.callback_query(F.data.startswith("spa:"))
async def support_answer_start(cb: CallbackQuery, state: FSMContext):
    if cb.from_user.id not in ADMINS:
        await safe(cb.answer, "Недостаточно прав", show_alert=True)
        return
    uid = int(cb.data[4:])
    await state.set_state(Support.answer)
    await state.update_data(to_user=uid)
    kb = InlineKeyboardBuilder()
    kb.button(text="✖️ Отмена", callback_data="sax")
    if isinstance(cb.message, Message):
        await safe(cb.message.answer, f"✍️ Ответ пользователю <code>{uid}</code>:", reply_markup=kb.as_markup())
    await safe(cb.answer)


@router.callback_query(F.data == "sax")
async def support_answer_cancel(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    if isinstance(cb.message, Message):
        await safe(cb.message.delete)
    await safe(cb.answer)


@router.message(StateFilter(Support.answer), F.chat.type == "private")
async def support_answer_send(msg: Message, bot: Bot, db: DB, state: FSMContext):
    if msg.from_user.id not in ADMINS or (msg.text and msg.text.startswith("/")):
        await state.clear()
        raise SkipHandler()
    uid = (await state.get_data()).get("to_user")
    await state.clear()
    if uid:
        await _deliver_answer(bot, db, msg, int(uid))


@router.message(F.reply_to_message, F.chat.type == "private")
async def support_answer_by_reply(msg: Message, bot: Bot, db: DB):
    """An admin can simply reply (swipe) to a forwarded message."""
    if msg.from_user.id not in ADMINS or (msg.text and msg.text.startswith("/")):
        raise SkipHandler()
    uid = await db.support_user(msg.chat.id, msg.reply_to_message.message_id)
    if uid is None:
        raise SkipHandler()
    await _deliver_answer(bot, db, msg, uid)


# --- user side: dialog mode ---

@router.message(F.chat.type == "private")
async def support_user_message(msg: Message, bot: Bot, db: DB):
    if msg.from_user is None or (msg.text and msg.text.startswith("/")):
        raise SkipHandler()
    t = await db.ticket(msg.from_user.id)
    if not t or not t["is_open"] or not support_enabled():
        raise SkipHandler()
    if not _rate_ok(msg.from_user.id):
        await safe(msg.reply, "⏳ Слишком много сообщений, подождите минуту.")
        return
    ok = await _to_support(bot, db, msg)
    if not ok:
        await safe(msg.reply, "⚠️ Не удалось отправить в поддержку, попробуйте позже.")
        return
    if not await _ack(bot, msg):
        await safe(msg.reply, "✅ Отправлено")
    await db.ticket_count(msg.from_user.id, "msgs_in")
    if t["prompt_msg_id"]:  # shrink the long invitation into one line
        holder = t["kb_msg_id"] == t["prompt_msg_id"]
        await safe(
            bot.edit_message_text, "✉️ Вы пишете в поддержку. Ответ придёт сюда.",
            chat_id=msg.chat.id, message_id=t["prompt_msg_id"], reply_markup=_close_kb() if holder else None,
        )
        await db.ticket_set_prompt(msg.from_user.id, None)


@router.message(Command("chatid"))
async def chat_id_cmd(msg: Message):
    """Helps to set SUPPORT_CHAT_ID: shows the id of the chat (admins only)."""
    if msg.from_user is None or msg.from_user.id not in ADMINS:
        return
    forum = "включены ✅" if msg.chat.is_forum else "выключены ❌ (включите в настройках группы)"
    await safe(msg.reply, f"ID этого чата: <code>{msg.chat.id}</code>\nТемы: {forum}")


# must stay the LAST message handler: anything else typed to the bot opens the menu
@router.message(F.text, F.chat.type == "private")
async def fallback(msg: Message, db: DB, state: FSMContext):
    await start(msg, db, state)
