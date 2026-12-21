import textwrap
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton

from __init__ import VERSION
from data import Data as data, SYSTEM_DATA

from .. import callback_datas as calls


MENU_SECTIONS = ("settings", "control", "system", "links")


def menu_text():
    txt = textwrap.dedent(f"""
        <b>🏠 Playerok Universal</b> v{VERSION}
        Ваш бот-помощник для Playerok
    """)
    return txt


def collapsed_sections(chat_id) -> set[str]:
    if chat_id is None:
        return set()
    try:
        return set(data.get("menu_sections", SYSTEM_DATA).get(str(chat_id)) or [])
    except Exception:
        return set()


def _section_row(name: str, title: str, collapsed: set[str]):
    arrow = "▼" if name in collapsed else "▲"
    return [InlineKeyboardButton(
        text=f"{arrow}  {title}  {arrow}",
        callback_data=calls.MenuSection(name=name).pack(),
        style="primary"
    )]


def menu_kb(chat_id: int | None = None):
    collapsed = collapsed_sections(chat_id)
    sections = [
        ("settings", "НАСТРОЙКИ", [
            [
            InlineKeyboardButton(text="🔒 Авторизация", callback_data=calls.MenuNavigation(to="auth").pack()),
            InlineKeyboardButton(text="🛜 Соединение", callback_data=calls.MenuNavigation(to="conn").pack()),
            ],
            [
            InlineKeyboardButton(text="💬 Сообщения", callback_data=calls.MessagesPagination(page=0).pack()),
            InlineKeyboardButton(text="❗ Команды", callback_data=calls.CustomCommandsPagination(page=0).pack()),
            ],
            [
            InlineKeyboardButton(text="🚀 Авто-выдача", callback_data=calls.AutoDeliveriesPagination(page=0).pack()),
            InlineKeyboardButton(text="⬆️ Авто-поднятие", callback_data=calls.MenuNavigation(to="bump").pack()),
            ],
            [
            InlineKeyboardButton(text="♻️ Восстановление", callback_data=calls.MenuNavigation(to="restore").pack()),
            InlineKeyboardButton(text="☑️ Подтверждение", callback_data=calls.MenuNavigation(to="complete").pack()),
            ],
            [
            InlineKeyboardButton(text="💸 Авто-вывод", callback_data=calls.MenuNavigation(to="withdrawal").pack()),
            InlineKeyboardButton(text="⚡ Быстрые ответы", callback_data=calls.FastRepliesPagination(page=0).pack()),
            ],
            [
            InlineKeyboardButton(text="🔔 Уведомления", callback_data=calls.MenuNavigation(to="notifications").pack()),
            InlineKeyboardButton(text="🔧 Прочее", callback_data=calls.MenuNavigation(to="other").pack()),
            ],
            [InlineKeyboardButton(text="🚫 Чёрный список", callback_data=calls.BlacklistPagination(page=0).pack())],
        ]),
        ("control", "УПРАВЛЕНИЕ", [
            [
            InlineKeyboardButton(text="👤 Профиль", callback_data=calls.MenuNavigation(to="profile").pack()),
            InlineKeyboardButton(text="📊 Статистика", callback_data=calls.StatsNavigation(to="day").pack()),
            ],
            [
            InlineKeyboardButton(text="💬 Чаты", callback_data=calls.ChatsPagination(page=0).pack()),
            InlineKeyboardButton(text="📋 Сделки", callback_data=calls.DealsPagination(page=0).pack()),
            ],
            [
            InlineKeyboardButton(text="🛍️ Товары", callback_data=calls.ItemsPagination(page=0).pack()),
            InlineKeyboardButton(text="💳 Транзакции", callback_data=calls.TransactionsPagination(page=0).pack()),
            ],
            [InlineKeyboardButton(text="🌟 Отзывы", callback_data=calls.ReviewsPagination(page=0).pack())],
        ]),
        ("system", "СИСТЕМА", [
            [
            InlineKeyboardButton(text="🔃 Обновления", callback_data=calls.MenuNavigation(to="updates").pack()),
            InlineKeyboardButton(text="🗒️ Логи", callback_data=calls.MenuNavigation(to="logs").pack()),
            ],
            [
            InlineKeyboardButton(text="🔌 Модули", callback_data=calls.ModulesPagination(page=0).pack()),
            InlineKeyboardButton(text="🔑 Авторизации", callback_data=calls.SignedUsersPagination(page=0).pack()),
            ],
            [
            InlineKeyboardButton(text="🗂 Конфиги", callback_data=calls.MenuNavigation(to="configs").pack()),
            InlineKeyboardButton(text="👥 Группы", callback_data=calls.SignedChatsPagination(page=0).pack()),
            ],
        ]),
        ("links", "ССЫЛКИ", [
            [
            InlineKeyboardButton(text="📢 Новости", url="https://t.me/friedplayerok"),
            InlineKeyboardButton(text="🧩 Плагины", url="https://t.me/friedshopbot"),
            ],
            [
            InlineKeyboardButton(text="👨‍💻 Разработчик", url="https://t.me/friedfluoride"),
            InlineKeyboardButton(text="🐈‍⬛ GitHub", url="https://github.com/alleexxeeyy/playerok-universal"),
            ]
        ]),
    ]

    rows = []
    for name, title, section_rows in sections:
        rows.append(_section_row(name, title, collapsed))
        if name not in collapsed:
            rows += section_rows

    kb = InlineKeyboardMarkup(inline_keyboard=rows)
    return kb
