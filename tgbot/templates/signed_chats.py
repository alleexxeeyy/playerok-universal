import math
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton

from core.access import get_signed_chats, GROUP_RIGHTS
from core.text import esc

from .. import callback_datas as calls


def signed_chats_text():
    chats = get_signed_chats()
    return (
        "<b>👥 Группы</b>"
        "\n<blockquote><b>(?)</b> Добавьте бота в свою закрытую группу — он предложит открыть доступ участникам. "
        "Участники пользуются ботом только внутри группы, разделы с секретами остаются у владельца в личке. "
        "Если удалить группу из списка, бот из неё выйдет.</blockquote>"
        f"\n\nВсего <b>{len(chats)}</b> групп:"
    )


def signed_chats_kb(page=0):
    chats = get_signed_chats()

    rows = []
    items_per_page = 10
    total_pages = math.ceil(len(chats) / items_per_page)
    total_pages = total_pages if total_pages > 0 else 1

    if page < 0: page = 0
    elif page >= total_pages: page = total_pages - 1

    start_offset = page * items_per_page
    end_offset = start_offset + items_per_page

    for chat in chats[start_offset:end_offset]:
        rows.append([
            InlineKeyboardButton(text=chat.get("title") or str(chat["id"]), callback_data=calls.SignedChatPage(id=chat["id"]).pack()),
            InlineKeyboardButton(text="🗑️", callback_data=calls.DeleteSignedChat(id=chat["id"]).pack())
        ])

    if total_pages > 1:
        buttons_row = []
        btn_back = InlineKeyboardButton(text="←", callback_data=calls.SignedChatsPagination(page=page - 1).pack()) if page > 0 else InlineKeyboardButton(text="🛑", callback_data="null_answer")
        buttons_row.append(btn_back)

        btn_pages = InlineKeyboardButton(text=f"📃 {page+1}/{total_pages}", callback_data=calls.PageEnter(to="signed_chats", page=page, total=total_pages).pack())
        buttons_row.append(btn_pages)

        btn_next = InlineKeyboardButton(text="→", callback_data=calls.SignedChatsPagination(page=page+1).pack()) if page < total_pages - 1 else InlineKeyboardButton(text="🛑", callback_data="null_answer")
        buttons_row.append(btn_next)
        rows.append(buttons_row)

    from tgbot.telegrambot import get_telegram_bot
    me = getattr(get_telegram_bot(), "me", None)
    if me and me.username:
        rows.append([InlineKeyboardButton(text="➕ Добавить в группу", url=f"https://t.me/{me.username}?startgroup=true")])
    rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data=calls.MenuNavigation(to="default").pack())])

    return InlineKeyboardMarkup(inline_keyboard=rows)


def signed_chat_text(chat: dict):
    rights = chat.get("rights") or {}
    lines = [
        f"<b>👥 {esc(chat.get('title') or chat['id'])}</b>",
        "<blockquote><b>(?)</b> Что разрешено участникам группы. Выключенные разделы в группе не показываются — "
        "владелец открывает их в личке с ботом. По умолчанию всё выключено.</blockquote>",
        ""
    ]
    lines += [f"{'🟢' if rights.get(right) else '🔴'} {title}" for right, title in GROUP_RIGHTS.items()]
    return "\n".join(lines)


def signed_chat_kb(chat: dict, page: int = 0):
    rights = chat.get("rights") or {}
    rows = [
        [InlineKeyboardButton(text=f"{'🟢' if rights.get(right) else '🔴'} {title}", callback_data=calls.ToggleGroupRight(id=chat["id"], right=right, on=not rights.get(right)).pack())]
        for right, title in GROUP_RIGHTS.items()
    ]
    rows.append([InlineKeyboardButton(text="🗑️ Удалить группу", callback_data=calls.DeleteSignedChat(id=chat["id"]).pack())])
    rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data=calls.SignedChatsPagination(page=page).pack())])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def signed_chats_float_text(placeholder):
    return f"<b>👥 Группы</b>\n\n{placeholder}"
