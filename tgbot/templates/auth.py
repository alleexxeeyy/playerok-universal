import textwrap
from html import escape as esc
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton

from settings import Settings as sett
from utils import COOKIES_LAST_DAY, cookies_closed, cookies_refused_text, mask_api_key, moscow_today

from .. import callback_datas as calls


def auth_text():
    config = sett.get("config")
    
    api_key = f"✅ Задан ({mask_api_key(config['playerok']['api']['api_key'])})" if config["playerok"]["api"]["api_key"] else "❌ Не задано"
    cookies = f"✅ Заданы ({len(config['playerok']['api']['cookies'])} симв.)" if config["playerok"]["api"]["cookies"] else "❌ Не задано"
    user_agent = esc(config["playerok"]["api"]["user_agent"]) or "❌ Не задано"
    
    txt = textwrap.dedent(f"""
        <b>🔒 Авторизация</b>

        <b>🔑 API-ключ:</b> {api_key}
        <b>🍪 Cookie-данные:</b> {cookies}
        <b>🎩 User Agent:</b> {user_agent}

        <blockquote><b>(?)</b> С API-ключом Cookie-данные и User Agent не нужны. Если заданы и ключ, и куки, бот работает по ключу. Вход по кукам Playerok отключает после {COOKIES_LAST_DAY.strftime("%d.%m.%Y")}.</blockquote>
    """)
    return txt


def auth_kb():
    config = sett.get("config")
    
    api_key = "✅ Задан" if config["playerok"]["api"]["api_key"] else "❌ Не задано"
    cookies = f"✅ Заданы ({len(config['playerok']['api']['cookies'])} симв.)" if config["playerok"]["api"]["cookies"] else "❌ Не задано"
    user_agent = config["playerok"]["api"]["user_agent"] or "❌ Не задано"
    
    rows = [
        [InlineKeyboardButton(text=f"🔑 API-ключ: {api_key}", callback_data="enter_api_key")],
        [InlineKeyboardButton(text=f"🍪 Cookie-данные: {cookies}", callback_data="enter_cookies")],
        [InlineKeyboardButton(text=f"🎩 User Agent: {user_agent}", callback_data="enter_user_agent")],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data=calls.MenuNavigation(to="default").pack())]
    ]
    if config["playerok"]["api"]["api_key"] and config["playerok"]["api"]["cookies"] and not cookies_closed(): # без ключа есть на чём работать
        rows[0].append(InlineKeyboardButton(text="❌ Убрать ключ", callback_data="clean_api_key"))
    kb = InlineKeyboardMarkup(inline_keyboard=rows)
    return kb


def auth_float_text(placeholder: str):
    txt = textwrap.dedent(f"""
        <b>🔒 Авторизация</b>
        \n{placeholder}
    """)
    return txt


def api_key_guide():
    return (
        "<blockquote>1. Войдите на playerok.com под аккаунтом, на котором работает бот"
        "\n2. Откройте <b>playerok.com/api-keys</b> → <b>Выпустить ключ</b>"
        "\n3. Срок действия — <b>Бессрочно</b>"
        "\n4. Скопируйте ключ (он начинается с <code>plk_</code>, сайт показывает его один раз) и пришлите сюда</blockquote>"
        "\n\n❓ Страница ключей не открывается — доступ к API для аккаунта ещё не включён, напишите в поддержку Playerok"
        "\n🔐 Сообщение с ключом бот сразу удалит из чата"
    )


def api_key_reminder_text():
    left = (COOKIES_LAST_DAY - moscow_today()).days
    return (
        "🔑 <b>Переведите бота на API-ключ Playerok</b>"
        f"\n\nСейчас бот входит по Cookie-данным. Playerok принимает их до <b>{COOKIES_LAST_DAY.strftime('%d.%m.%Y')}</b> включительно"
        f" ({f'осталось дней: {left}' if left > 0 else 'сегодня последний день'}), потом бот без ключа работать не сможет."
        "\n\nЭто займёт пару минут — нажмите кнопку ниже"
    )


def api_key_reminder_kb():
    rows = [
        [InlineKeyboardButton(text="🔑 Подключить API-ключ", callback_data="remind_api_key")],
        [InlineKeyboardButton(text="❌ Закрыть", callback_data="destroy")]
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def session_ended_text(by_key: bool):
    if by_key:
        return (
            "🔑 <b>API-ключ Playerok больше не работает</b>"
            "\n\nPlayerok не принимает ключ бота — скорее всего, его срок закончился или его отозвали. "
            "Пока вы не пришлёте новый, бот не сможет работать с Playerok."
            "\n\nПосле этого бот перезапустится сам"
        )
    return (
        "🍪 <b>Сессия Playerok закончилась</b>"
        f"\n\n{cookies_refused_text()}. "
        "Пока вы не пришлёте API-ключ, бот не сможет работать с Playerok."
        "\n\nПосле этого бот перезапустится сам"
    )


def session_ended_kb():
    rows = [[InlineKeyboardButton(text="🔑 Прислать API-ключ", callback_data="session_api_key")]]
    if not cookies_closed():
        rows.append([InlineKeyboardButton(text="🍪 Нет доступа к ключам", callback_data="session_cookies")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def session_cookies_kb():
    rows = [[InlineKeyboardButton(text="⬅️ Назад", callback_data="session_cookies_cancel")]]
    return InlineKeyboardMarkup(inline_keyboard=rows)
