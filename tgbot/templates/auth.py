import textwrap
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton

from settings import Settings as sett

from .. import callback_datas as calls


def auth_text():
    config = sett.get("config")
    
    api_key = config["playerok"]["api"].get("api_key")
    key_status = f"✅ Задан ({len(api_key)} симв.)" if api_key else "❌ Не задан"
    user_agent = config["playerok"]["api"]["user_agent"] or "❌ Не задано"
    
    txt = textwrap.dedent(f"""
        <b>🔒 Авторизация</b>

        <b>🔑 API-ключ:</b> {key_status}
        <b>🎩 User Agent:</b> {user_agent}
    """)
    return txt


def auth_kb():
    config = sett.get("config")
    
    api_key = config["playerok"]["api"].get("api_key")
    key_status = f"✅ Задан ({len(api_key)} симв.)" if api_key else "❌ Не задан"
    user_agent = config["playerok"]["api"]["user_agent"] or "❌ Не задано"
    
    rows = [
        [InlineKeyboardButton(text=f"🔑 API-ключ: {key_status}", callback_data="enter_cookies")],
        [InlineKeyboardButton(text=f"🎩 User Agent: {user_agent}", callback_data="enter_user_agent")],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data=calls.MenuNavigation(to="default").pack())]
    ]
    kb = InlineKeyboardMarkup(inline_keyboard=rows)
    return kb


def auth_float_text(placeholder: str):
    txt = textwrap.dedent(f"""
        <b>🔒 Авторизация</b>
        \n{placeholder}
    """)
    return txt


def session_ended_text():
    return (
        "🍪 <b>Сессия Playerok закончилась</b>"
        "\n\nPlayerok больше не принимает Cookie-данные бота — скорее всего, из аккаунта вышли на сайте. "
        "Пока вы не пришлёте свежие, бот не сможет работать с Playerok."
        "\n\nПосле этого бот перезапустится сам"
    )


def session_ended_kb():
    rows = [[InlineKeyboardButton(text="🍪 Прислать Cookie-данные", callback_data="session_cookies")]]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def session_cookies_kb():
    rows = [[InlineKeyboardButton(text="⬅️ Назад", callback_data="session_cookies_cancel")]]
    return InlineKeyboardMarkup(inline_keyboard=rows)
