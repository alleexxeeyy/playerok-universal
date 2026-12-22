from aiogram import F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup

from core import access


router = Router()


def review_keyboard(token, confirm=False):
    def button(text, action):
        return InlineKeyboardButton(text=text, callback_data=f"deal_review:{action}:{token}")

    if confirm:
        rows = [[button("Да, запустить выдачу", "approve")], [button("Назад", "back")]]
    else:
        rows = [[button("Передать плагину", "ask")], [button("Пропустить", "skip")]]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def retry_keyboard(token, confirm=False):
    def button(text, action):
        return InlineKeyboardButton(text=text, callback_data=f"deal_review:{action}:{token}")

    if confirm:
        return InlineKeyboardMarkup(inline_keyboard=[[button("Товар не выдан, запустить выдачу", "approve")], [button("Назад", "stay")]])
    return InlineKeyboardMarkup(inline_keyboard=[[button("Проверить снова", "retry")]])


@router.callback_query(F.data.startswith("deal_review:"), access.is_owner, access.is_private)
async def review_deal(callback: CallbackQuery):
    from plbot.playerokbot import get_playerok_bot

    _, action, token = callback.data.split(":", 2)
    if action in ("ask", "back"):
        await callback.answer()
        await callback.message.edit_reply_markup(reply_markup=review_keyboard(token, action == "ask"))
        return
    if action in ("retry", "stay"):
        await callback.answer()
        await callback.message.edit_reply_markup(reply_markup=retry_keyboard(token, action == "retry"))
        return
    if action not in ("approve", "skip"):
        return await callback.answer("Неизвестное действие", show_alert=True)
    try:
        ok, text = await get_playerok_bot().fulfillment.decide(token, action == "approve")
    except Exception:
        return await callback.answer("Не удалось проверить сделку. Попробуйте позже", show_alert=True)
    await callback.answer(text if len(text) <= 200 else text[:199] + "…", show_alert=True) # длиннее Telegram не принимает
    if ok:
        await callback.message.edit_reply_markup(reply_markup=None)
