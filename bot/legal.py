"""Seller info and terms shown in the bot (required by payment providers).

All personal data comes from environment variables, never from the repository.
"""
import os

from .billing import PLAN_DAYS, PRICE_STARS, TRIAL_DAYS

PRICE_RUB = int(os.getenv("PRICE_RUB", "50"))
OFFER_URL = os.getenv("OFFER_URL", "").strip()
SELLER_NAME = os.getenv("SELLER_NAME", "").strip()
SELLER_INN = os.getenv("SELLER_INN", "").strip()
SUPPORT_EMAIL = os.getenv("SUPPORT_EMAIL", "").strip()
SUPPORT_TG = os.getenv("SUPPORT_TG", "").strip().lstrip("@")


def missing_settings() -> list[str]:
    return [n for n, v in (("OFFER_URL", OFFER_URL), ("SELLER_NAME", SELLER_NAME), ("SELLER_INN", SELLER_INN)) if not v]


def terms_text(esc) -> str:
    seller = ""
    if SELLER_NAME or SELLER_INN:
        seller = (
            f"👤 <b>Исполнитель:</b> {esc(SELLER_NAME or '—')}, самозанятый (плательщик НПД)"
            + (f", ИНН {esc(SELLER_INN)}" if SELLER_INN else "")
            + "\n"
        )
    contacts = "кнопка «✉️ Поддержка» в боте (или /support)"
    if SUPPORT_EMAIL:
        contacts += f", {esc(SUPPORT_EMAIL)}"
    if SUPPORT_TG:
        contacts += f", Telegram @{esc(SUPPORT_TG)}"
    return (
        "📄 <b>Оферта и условия</b>\n"
        "━━━━━━━━━━━━━━━━\n"
        f"<b>Услуга:</b> доступ к функциям бота на {PLAN_DAYS} дней: сохранение переписки "
        "из ваших личных чатов (через «Telegram для бизнеса»), уведомления об удалённых "
        "и изменённых сообщениях, выгрузка истории, резервные копии.\n\n"
        f"💰 <b>Стоимость:</b> {PRICE_RUB} ₽ или {PRICE_STARS} ⭐ за {PLAN_DAYS} дней. "
        f"Первые {TRIAL_DAYS} дня бесплатно.\n"
        "✅ <b>Получение:</b> доступ включается автоматически сразу после оплаты, "
        "срок прибавляется к текущему.\n"
        "🔁 <b>Автопродление:</b> выключено, пока вы сами его не включите; тогда звёзды списываются каждые "
        f"{PLAN_DAYS} дней. Выключить можно в любой момент в «💎 Подписка».\n"
        "📋 <b>Требования:</b> Telegram Premium и подключение бота в разделе "
        "«Telegram для бизнеса → Чат-боты».\n"
        "↩️ <b>Возврат и отказ:</b> можно отказаться в любой момент; деньги за неиспользованные "
        "дни возвращаются по обращению в поддержку в течение 10 дней тем же способом, "
        "которым была оплата. Подробности в оферте.\n\n"
        f"{seller}"
        f"✉️ <b>Контакты:</b> {contacts}"
    )
