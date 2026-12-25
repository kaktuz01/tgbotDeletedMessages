"""Rich versions of the bot's screens in one style: a heading, numbers in a table, long texts collapsed,
small print at the bottom. Every screen also has an ordinary text in ui.py, which is used as the fallback."""
from . import rich
from .billing import PLAN_DAYS, PRICE_STARS, REF_DAYS_TEXT, TRIAL_DAYS
from .storage import MEDIA_RETENTION_DAYS
from .util import plural

b = rich.bold


def num(n: int) -> str:
    return f"{n:,}".replace(",", "\u00a0")


def help_blocks(username: str) -> list[dict]:
    keep = (f"Фото, видео и голосовые – {MEDIA_RETENTION_DAYS} дн., потом удаляются." if MEDIA_RETENTION_DAYS > 0
            else "Фото, видео и голосовые – без ограничения по времени.")
    faq = [
        ("🔌 Как подключить бота",
         "1. Откройте Настройки Telegram → <b>Telegram для бизнеса</b> → <b>Чат-боты</b>\n"
         f"2. Впишите @{username}\n"
         "3. Разрешите доступ к сообщениям и сохраните\n"
         "Бот напишет «Бот подключён». Нужен Telegram Premium."),
        ("👀 Что бот видит, а что нет",
         "✅ Личные чаты, всё, что пришло после подключения\n"
         "❌ Группы и секретные чаты\n"
         "❌ Переписку до подключения\n"
         "❌ Файлы больше 20 МБ\n"
         "🔕 Чаты, за которыми вы попросили не следить: они не сохраняются"),
        ("🔥 Как сохранить одноразовое фото",
         "Ответьте на него любым сообщением, например точкой. Бот сохранит фото или видео и пришлёт вам."),
        ("🧹 Собеседник удалил весь чат",
         "Переписка осталась у бота: откройте «💬 Чаты», выберите человека и нажмите «📚 Вся история».\n"
         "Telegram не всегда сообщает боту, что удалён целый чат, поэтому уведомление может не прийти."),
        ("🗄 Сколько всё хранится",
         f"Тексты – пока вы их не удалите.\n{keep}\n"
         "Удалить всё можно в «⚙️ Настройки» → «🗑 Удалить мои данные»."),
        ("💎 Сколько стоит и что без оплаты",
         f"Первые {TRIAL_DAYS} дня бесплатно, потом {PRICE_STARS} ⭐ за {PLAN_DAYS} дней.\n"
         "Без оплаты бот продолжает сохранять переписку, но не присылает уведомления и не выгружает историю."),
        ("🔁 Списываются ли звёзды сами",
         "Нет, пока вы сами не включите автопродление в «💎 Подписка». Выключить его можно там же, "
         "а бот предупредит за 3 дня до списания."),
        ("↩️ Звёзды списались, а доступа нет",
         "Напишите в поддержку кнопкой ниже и укажите время платежа. Там же можно попросить возврат."),
    ]
    return [rich.heading("🆘 Помощь"), rich.p("Нажмите на вопрос, чтобы увидеть ответ"),
            *(rich.details(q, rich.lines(a)) for q, a in faq),
            rich.footer("Не нашли ответ? Напишите в поддержку")]


def sub_blocks(access: str, kind: str, user_id: int, auto: str | None = None) -> list[dict]:
    yes, no = "✅", "—"
    out = [
        rich.heading("💎 Подписка"), rich.p(rich.inline(access)),
        rich.table(["Возможность", "Без неё", "С ней"], [
            ["Сохранять переписку", yes, yes],
            ["Итоги года", yes, yes],
            ["Уведомления", no, yes],
            ["Выгрузка и бэкап", no, yes],
            ["Ачивки и топ", no, yes],
        ]),
    ]
    if kind == "expired":
        out.append(rich.p("Удалённое за это время не пропадёт: после оплаты его можно выгрузить в «💬 Чаты»."))
    if kind not in ("admin", "free"):
        out.append(rich.p(b(f"{PLAN_DAYS} дней – {PRICE_STARS} ⭐"), ", дни добавляются к текущему сроку"))
    if auto:
        out.append(rich.p(b("🔁 Автопродление включено: "), auto))
    elif kind not in ("admin", "free"):
        out.append(rich.p("🔁 Автопродление выключено, само ничего не спишется"))
    out.append(rich.footer(["Ваш ID: ", {"type": "code", "text": str(user_id)}]))
    return out


def autopay_blocks() -> list[dict]:
    return [rich.heading("🔁 Автопродление"),
            rich.p("Telegram сам спишет ", b(f"{PRICE_STARS} ⭐"), f" каждые {PLAN_DAYS} дней, и подписка не прервётся."),
            rich.table(["Когда", "Сколько"], [["Сейчас", f"{PRICE_STARS} ⭐, сразу +{PLAN_DAYS} дней"],
                                              [f"Дальше каждые {PLAN_DAYS} дней", f"{PRICE_STARS} ⭐"]]),
            rich.p("За 3 дня до списания бот напомнит. Выключить можно в любой момент в «💎 Подписка», оплаченные дни останутся."),
            rich.footer("Дни, которые у вас уже есть, не сгорят")]


def chats_blocks(total: int) -> list[dict]:
    return [rich.heading("💬 Сохранённые чаты"),
            rich.p("Всего: ", b(num(total)), ". Выберите чат, чтобы посмотреть или выгрузить историю"),
            rich.footer("Число на кнопке – сколько сообщений сохранено, 🗑 – сколько из них удалили")]


def chat_blocks(name: str, st, ignored: bool, past: list[str] = ()) -> list[dict]:
    out = [rich.heading(f"👤 {name}"),
           rich.table(["Сообщений", "Удалено", "Изменено"], [[b(num(st["n"])), b(num(st["d"])), b(num(st["e"]))]])]
    if past:
        out.append(rich.details("🪪 Прошлые имена", [rich.p(x) for x in past]))
    if ignored:
        out.append(rich.p(rich.italic("🔕 Бот не следит за чатом: не сохраняет его и не присылает уведомления")))
    return out


def referral_blocks(link: str, invited: int, rewarded: int, days: int) -> list[dict]:
    return [rich.heading("🎁 Пригласите друга"),
            rich.p("Отправьте другу ссылку. Когда он подключит бота, ", b(f"вы оба получите +{REF_DAYS_TEXT}")),
            rich.table(["Перешли", "Подключили", "Ваш бонус"],
                       [[b(num(invited)), b(num(rewarded)), b(f"{num(days)} {plural(days, 'день', 'дня', 'дней')}")]]),
            rich.quote_block([rich.p({"type": "code", "text": link})]),
            rich.footer("Нажмите на ссылку, чтобы скопировать")]


def settings_blocks() -> list[dict]:
    return [rich.heading("⚙️ Настройки"), rich.p("Нажмите на пункт, чтобы включить или выключить"),
            rich.details("Что значат пункты", rich.lines(
                "<b>Уведомлять об удалённых / изменённых</b> – присылать, когда собеседник что-то удалил или исправил\n"
                "<b>Также про мои сообщения</b> – и когда удалены или изменены ваши\n"
                "<b>О смене имени, ника и аватарки</b> – имя и ник бот сверяет при каждом новом сообщении. "
                "Аватарку Telegram показывает боту не у всех\n"
                "<b>Удаления, которых нет в базе</b> – сообщать, что удалили то, чего бот не видел\n"
                "<b>Новое оформление</b> – таблицы и раскрывающиеся списки. Если Telegram вместо уведомлений просит "
                "обновиться, обновите приложение или выключите этот пункт\n"
                "<b>Ежедневный бэкап базы</b> – раз в сутки файл только с вашими данными"))]


def ignored_blocks(n: int) -> list[dict]:
    return [rich.heading("🚫 Игнорируемые чаты"),
            rich.p("Нажмите на чат, чтобы снова следить за ним" if n else "Таких чатов нет, бот следит за всеми")]


def delete_blocks() -> list[dict]:
    return [rich.heading("🗑 Удалить мои данные?"),
            rich.quote_block([rich.p(b("Удалится без возможности восстановления")),
                              rich.p("• все сохранённые сообщения и медиафайлы"), rich.p("• история правок"),
                              rich.p("• игнорируемые чаты и настройки")]),
            rich.p("Подписка и история оплат сохранятся."),
            rich.p("⚠️ Пока бот подключён, он продолжит сохранять новые сообщения. Чтобы остановить, отключите его: "
                   "Настройки → Telegram для бизнеса → Чат-боты")]


def recap_chats_blocks(year: int, n: int) -> list[dict]:
    return [rich.heading(f"💬 Итоги {year} по чатам"),
            rich.p("Выберите чат, чтобы получить его карточку" if n else "Пока нет сохранённых чатов за этот год")]


# ---------------- admin ----------------

def admin_blocks(st: dict, rating: tuple, disk_html: str, friends: int) -> list[dict]:
    pays = f"{st['payments']} {plural(st['payments'], 'платёж', 'платежа', 'платежей')}"
    rows = [["👥 Пользователи", b(num(st["users"]))], ["🎁 Пробный период", b(num(st["trial"]))],
            ["💎 С подпиской", b(num(st["paid"]))], ["🤝 Друзья", b(num(st["friends"]))],
            ["⭐ Звёзды", [b(num(st["stars"])), f" · {pays}" + (f", возвратов: {st['refunds']}" if st["refunds"] else "")]]]
    if rating[0]:
        rows.append(["🏅 Поддержка", [b(f"{rating[1]:.1f}"), f" из 5 · оценок: {rating[0]}"]])
    return [rich.heading("👑 Админ"), rich.table(["Показатель", "Сейчас"], rows),
            rich.details("💾 Место на диске", rich.lines(disk_html)),
            rich.details(f"🤝 Друзья с бесплатным доступом: {friends}", rich.lines(
                ("Нажмите на ❌ с именем внизу, чтобы снять доступ\n" if friends else "Пока никого\n")
                + "Добавить: /addfriend @ник\nУбрать: /delfriend @ник\nСписок: /friends"))]


def nicks_blocks(n: int) -> list[dict]:
    return [rich.heading("🏅 Ники в топе"), rich.p("Сейчас в топе: ", b(str(n))),
            rich.p("Нажмите на ник, чтобы убрать его. Человек получит уведомление"),
            rich.footer("Ссылки, @, мат и слова вроде «админ», «поддержка», «Сейвик» фильтр не пропускает сам")]


def payments_blocks(rows: list[list]) -> list[dict]:
    body = (rich.table(["№", "Кто", "⭐", "Когда"], rows) if rows else rich.p("Платежей пока нет"))
    return [rich.heading("↩️ Платежи и возвраты"), body,
            rich.footer("Возврат вернёт звёзды и уберёт купленные дни. Можно и командой: /refund ID")]


def sources_blocks(rows: list[list], username: str) -> list[dict]:
    body = (rich.table(["Источник", "Пришли", "Подкл.", "Оплата"], rows) if rows
            else rich.p("Пока никто не пришёл по меткам"))
    return [rich.heading("📊 Источники рекламы"), body,
            rich.details("Как сделать новую ссылку", rich.lines(
                "Отправьте боту <code>/src название</code>, например <code>/src funpay1</code>\n"
                f"Получится <code>https://t.me/{username}?start=src_funpay1</code>")),
            rich.footer("Считаются только новые пользователи. «Подкл.» – подключили бота в Telegram для бизнеса")]


def channel_blocks(channel: str, schedule: str, published: int, removed: int, rows: list[list], more: str) -> list[dict]:
    out = [rich.heading(f"📢 Канал {channel}"), rich.p("Расписание: ", b(schedule)),
           rich.p("Опубликовано: ", b(str(published)), f" · убрано: {removed}"),
           rich.table(["Когда", "Пост"], rows) if rows else rich.p("Очередь пуста: попросите Claude написать новые посты")]
    return out + ([rich.footer(more)] if more else [])


def update_blocks(current: str, remote: str | None, state: str, commit: str, auto: bool) -> list[dict]:
    out = [rich.heading("🔄 Обновление бота"), rich.table(["Где", "Версия"], [["Работает сейчас", b(current)],
                                                                           ["На GitHub", b(remote or "—")]]),
           rich.p(b(state))]
    if commit:
        out.append(rich.p(rich.italic(f"Последнее изменение: {commit}")))
    out.append(rich.p("Автообновление: ", b("включено"), ", проверка раз в 10 минут") if auto
               else rich.p("Автообновление: ", b("выключено"), ", обновляйте кнопкой"))
    out.append(rich.details("Что произойдёт при обновлении", rich.lines(
        "Бот скачает код с GitHub, проверит, что он запускается, заменит файлы и перезапустится за 10–30 секунд.\n"
        "База, медиа и переменные не трогаются.\nЕсли новый код не запустится, бот останется на старой версии.")))
    return out


def users_blocks(total: int, connected: int, users: list[tuple[str, str]]) -> list[dict]:
    """users: (summary line, details in simple HTML)."""
    return [rich.heading("👥 Пользователи"), rich.p("Всего: ", b(num(total)), " · подключили: ", b(num(connected))),
            *(rich.details(summary, rich.lines(info)) for summary, info in users)]
