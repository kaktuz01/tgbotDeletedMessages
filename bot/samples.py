"""Samples of Telegram's rich messages (Bot API 10.x), sent to an admin to choose a design. Users never see them."""
import logging

from aiogram import Bot

log = logging.getLogger("bot.samples")
PRESSED = "exb"  # callback of every button inside the samples


def _bold(text: str) -> dict:
    return {"type": "bold", "text": text}


def _p(*parts) -> dict:
    return {"type": "paragraph", "text": list(parts) if len(parts) > 1 else parts[0]}


def _h(text: str) -> dict:
    return {"type": "heading", "text": text, "size": 3}


def _buttons(*buttons: tuple[str, str | None]) -> dict:
    return {"type": "buttons", "buttons": [
        {"text": text, "callback_data": PRESSED, **({"style": style} if style else {})} for text, style in buttons
    ]}


def _table(head: list[str], rows: list[list], striped: bool = False) -> dict:
    def cell(text, header=False):
        return {"text": text, "align": "left", "valign": "top", **({"is_header": True} if header else {})}

    return {"type": "table", "is_bordered": True, "is_striped": striped,
            "cells": [[cell(t, True) for t in head]] + [[cell(t) for t in r] for r in rows]}


SAMPLES: list[tuple[str, list[dict]]] = [
    ("Две полоски и кнопки внутри", [
        {"type": "blockquote", "blocks": [
            _p(_bold("🗑 Аня удалила сообщение")),
            {"type": "blockquote", "blocks": [_p("Ладно, забудь, что я писала про пятницу…")]},
            _p({"type": "italic", "text": "Отправлено в 23:38, удалено в 23:41"}),
            _buttons(("💬 Открыть чат", "primary"), ("🔕 Не следить", None)),
        ]},
    ]),
    ("Правка таблицей", [
        _h("✏️ Аня изменила сообщение"),
        _table(["Было", "Стало"], [["Встретимся в 7 у метро", ["Встретимся в ", _bold("8"), " у метро"]]]),
        {"type": "footer", "text": "Изменено сегодня в 18:24"},
    ]),
    ("Массовое удаление", [
        _h("🗑 Аня удалила 12 сообщений"),
        {"type": "details", "summary": "Показать сообщения", "blocks": [
            _p(_bold(t), f" {text}") for t, text in (
                ("18:02", "Привет, ты где?"), ("18:03", "Я уже выхожу"), ("18:04", "Буду через 10 минут"),
                ("18:06", "Ладно, не жди меня"), ("18:07", "…и ещё 8"))
        ]},
        {"type": "details", "summary": "Фото и голосовые (3)", "blocks": [_p("📷 Фото, 18:05"), _p("🎤 Голосовое, 0:14")]},
    ]),
    ("Топ таблицей", [
        _h("🏅 Топ Сейвика"),
        _table(["Место", "Ник", "Ачивки"],
               [["🥇", "Лунный кот", "41"], ["🥈", "Тихий сыщик", "36"], ["🥉", _bold("Вы"), "29"]], striped=True),
        _buttons(("🏆 Мои ачивки", "success")),
    ]),
]


async def send_samples(bot: Bot, chat_id: int) -> list[str]:
    """Send every sample; returns the errors, one per sample that Telegram refused."""
    from aiogram.methods import SendRichMessage  # not in older aiogram: the rest of the bot must start without it
    from aiogram.types import InputRichMessage

    errors = []
    for i, (name, blocks) in enumerate(SAMPLES, 1):
        try:
            message = InputRichMessage(blocks=[{"type": "footer", "text": f"Пример {i}. {name}"}, *blocks])
            await bot(SendRichMessage(chat_id=chat_id, rich_message=message))
        except Exception as e:
            log.warning("sample %s failed: %s", i, e)
            errors.append(f"{i}. {name}: {e}"[:300])
    return errors
