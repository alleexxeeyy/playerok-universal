from aiogram import F, Router
from html import escape
from aiogram.types import CallbackQuery, FSInputFile, BufferedInputFile
from aiogram.fsm.context import FSMContext
from aiogram.exceptions import TelegramAPIError
from pathlib import Path
from collections import deque

import shutil
import asyncio
import os

from playerokapi.enums import (
    ItemDealDirections, 
    ItemDealStatuses,
    ItemStatuses,
    TransactionStatuses, 
    TransactionOperations, 
    TransactionProviderIds,
    MessageTemplateTypes
)
from settings import Settings as sett
from core.blacklist import get_blacklist_entry, add_to_blacklist, remove_from_blacklist
from core.modules import install_staged_module, clear_module_import_dir, ModuleImportError

from core.text import esc
from core.storage import StorageWriteError

from .. import templates as templ
from .. import callback_datas as calls
from .. import states
from ..helpful import throw_float_message, do_auth, notify, answer_callback, require_state_item, show_module_checks, drop_group
from ..helpful import pl_call, pl_account, pl_bot, claim, release, notify, pop_checked, STALE_LIST_TEXT
from .navigation import *
from .pagination import *
from .page import *
from .actions_playerok import *

from utils import parse_date, piece_delivery_conflicts, piece_conflict_text


router = Router()


@router.callback_query(F.data == "destroy")
async def callback_destroy(callback: CallbackQuery, state: FSMContext):
    try:
        await callback.bot.delete_message(callback.message.chat.id, callback.message.message_id)
    except TelegramAPIError: # старше 48 часов Telegram удалить не даёт — хотя бы убираем кнопки
        try: await callback.bot.edit_message_reply_markup(chat_id=callback.message.chat.id, message_id=callback.message.message_id, reply_markup=None)
        except TelegramAPIError: pass
    await answer_callback(callback.bot, callback)
    if (await state.get_data()).get("accent_message_id") == callback.message.message_id:
        await state.update_data(accent_message_id=None) # закрыли актуальное меню — остальные не должны стать «устаревшими»

@router.callback_query(F.data == "null_answer")
async def callback_null_answer(callback: CallbackQuery):
    await answer_callback(callback.bot, callback)


@router.callback_query(calls.DeleteSignedUser.filter())
async def callback_delete_signed_user(callback: CallbackQuery, callback_data: calls.DeleteSignedUser, state: FSMContext):
    from core import access

    data = await state.get_data()
    last_page = data.get("last_page", 0)
    try:
        await state.set_state(None)
        id = callback_data.id

        if not access.is_signed(callback.from_user.id): # у удалённого юзера могло остаться старое меню
            return await answer_callback(callback.bot, callback)
        
        with sett.edit("config") as config:
            if config["telegram"]["bot"]["signed_users"] == [id]:
                raise Exception("❌ Это последний пользователь — без него у бота не останется владельца")
            config["telegram"]["bot"]["signed_users"].remove(id)
        for chat_id in access.chats_added_by(id): # группы, где он открывал доступ, без него закрываются
            await drop_group(callback.bot, chat_id)
        await notify(callback, "🗑️ Пользователь удалён из доступа")
        
        if callback.from_user.id == id:
            return await do_auth(callback.message, state)
        else:
            return await callback_signed_users_pagination(
                callback, calls.SignedUsersPagination(page=last_page), state
            )
    except Exception as e:
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.signed_users_float_text(e),
            reply_markup=templ.back_kb(calls.SignedUsersPagination(page=last_page).pack()),
            callback=callback
        )


@router.callback_query(calls.DeleteSignedChat.filter())
async def callback_delete_signed_chat(callback: CallbackQuery, callback_data: calls.DeleteSignedChat, state: FSMContext):
    data = await state.get_data()
    last_page = data.get("last_page", 0)
    await state.set_state(None)
    await drop_group(callback.bot, callback_data.id)
    await notify(callback, "🗑️ Группа удалена, бот из неё вышел")
    return await callback_signed_chats_pagination(callback, calls.SignedChatsPagination(page=last_page), state)

        
async def _render_signed_chat(callback: CallbackQuery, state: FSMContext, chat_id: int):
    from core import access

    last_page = (await state.get_data()).get("last_page", 0)
    chat = next((chat for chat in access.get_signed_chats() if chat["id"] == chat_id), None)
    if chat is None:
        await notify(callback, "Группы уже нет в списке")
        return await callback_signed_chats_pagination(callback, calls.SignedChatsPagination(page=last_page), state)
    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.signed_chat_text(chat),
        reply_markup=templ.signed_chat_kb(chat, last_page),
        callback=callback
    )


@router.callback_query(calls.SignedChatPage.filter())
async def callback_signed_chat_page(callback: CallbackQuery, callback_data: calls.SignedChatPage, state: FSMContext):
    await state.set_state(None)
    await _render_signed_chat(callback, state, callback_data.id)


@router.callback_query(calls.ToggleGroupRight.filter())
async def callback_toggle_group_right(callback: CallbackQuery, callback_data: calls.ToggleGroupRight, state: FSMContext):
    from core import access

    await state.set_state(None)
    # в кнопке — нужное значение, а не «переключить»: старая кнопка или двойное нажатие не вернёт право обратно
    try:
        access.set_group_right(callback_data.id, callback_data.right, callback_data.on)
    except StorageWriteError:
        return await notify(callback, "❌ Не удалось сохранить настройку — файл конфига недоступен для записи", alert=True)
    await _render_signed_chat(callback, state, callback_data.id)


@router.callback_query(calls.AccessRequest.filter())
async def callback_access_request(callback: CallbackQuery, callback_data: calls.AccessRequest, state: FSMContext):
    from core import access

    if not access.is_signed(callback.from_user.id): # callback_data подделывается — проверяем, кто жмёт
        return await answer_callback(callback.bot, callback)

    user_id = callback_data.id
    request = access.get_request(user_id) or {}
    username, name = request.get("username"), request.get("name")
    await state.set_state(None)

    if callback_data.do == "deny":
        return await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.access_request_text(user_id, username, name, "❌ Запрос отклонён"),
            reply_markup=templ.destroy_kb(),
            callback=callback
        )

    if callback_data.do == "cancel":
        return await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.access_request_text(user_id, username, name),
            reply_markup=templ.access_request_kb(user_id),
            callback=callback
        )

    if callback_data.do == "off": # именно выключить, а не переключить: старая кнопка из другого запроса не включит обратно
        try:
            access.set_requests_enabled(False)
        except StorageWriteError:
            return await notify(callback, "❌ Не удалось сохранить настройку — файл конфига недоступен для записи", alert=True)
        return await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.access_request_text(user_id, username, name, templ.access_requests_off_text()),
            reply_markup=templ.access_request_kb(user_id),
            callback=callback
        )

    if callback_data.do != "allow":
        return await answer_callback(callback.bot, callback)

    if access.is_signed(user_id):
        return await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.access_request_text(user_id, username, name, "✅ У этого человека уже есть доступ"),
            reply_markup=templ.destroy_kb(),
            callback=callback
        )

    await state.set_state(states.SystemStates.waiting_for_access_confirm)
    await state.update_data(access_user_id=user_id, access_request={"username": username, "name": name})
    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.access_confirm_text(user_id, username, name),
        reply_markup=templ.access_confirm_kb(user_id),
        callback=callback
    )


@router.callback_query(calls.DeleteIncludedRestoreItem.filter())
async def callback_delete_included_restore_item(callback: CallbackQuery, callback_data: calls.DeleteIncludedRestoreItem, state: FSMContext):
    try:
        await state.set_state(None)
        
        data = await state.get_data()
        last_page = data.get("last_page", 0)
        
        index = callback_data.index
        
        with sett.edit("auto_restore_items") as auto_restore_items:
            removed = pop_checked(auto_restore_items["included"], index, callback_data.h)
        await notify(callback, "🗑️ Товар убран из включенных" if removed else STALE_LIST_TEXT, alert=not removed)
        
        return await callback_included_restore_items_pagination(
            callback, calls.IncludedRestoreItemsPagination(page=last_page), state
        )
    except Exception as e:
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.restore_included_float_text(e),
            reply_markup=templ.back_kb(calls.IncludedRestoreItemsPagination(page=last_page).pack()),
            callback=callback
        )


@router.callback_query(calls.DeleteExcludedRestoreItem.filter())
async def callback_delete_excluded_restore_item(callback: CallbackQuery, callback_data: calls.DeleteExcludedRestoreItem, state: FSMContext):
    try:
        await state.set_state(None)
        
        data = await state.get_data()
        last_page = data.get("last_page", 0)
        
        index = callback_data.index
        
        with sett.edit("auto_restore_items") as auto_restore_items:
            removed = pop_checked(auto_restore_items["excluded"], index, callback_data.h)
        await notify(callback, "🗑️ Товар убран из исключений" if removed else STALE_LIST_TEXT, alert=not removed)
        
        return await callback_excluded_restore_items_pagination(
            callback, calls.ExcludedRestoreItemsPagination(page=last_page), state
        )
    except Exception as e:
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.restore_excluded_float_text(e),
            reply_markup=templ.back_kb(calls.ExcludedRestoreItemsPagination(page=last_page).pack()),
            callback=callback
        )


@router.callback_query(calls.DeleteIncludedCompleteDeal.filter())
async def callback_delete_included_complete_deal(callback: CallbackQuery, callback_data: calls.DeleteIncludedCompleteDeal, state: FSMContext):
    try:
        await state.set_state(None)
        
        data = await state.get_data()
        last_page = data.get("last_page", 0)
        
        index = callback_data.index
        
        with sett.edit("auto_complete_deals") as auto_complete_deals:
            removed = pop_checked(auto_complete_deals["included"], index, callback_data.h)
        await notify(callback, "🗑️ Товар убран из включенных" if removed else STALE_LIST_TEXT, alert=not removed)
        
        return await callback_included_complete_deals_pagination(
            callback, calls.IncludedCompleteDealsPagination(page=last_page), state
        )
    except Exception as e:
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.complete_included_float_text(e),
            reply_markup=templ.back_kb(calls.IncludedCompleteDealsPagination(page=last_page).pack()),
            callback=callback
        )


@router.callback_query(calls.DeleteExcludedCompleteDeal.filter())
async def callback_delete_excluded_complete_deal(callback: CallbackQuery, callback_data: calls.DeleteExcludedCompleteDeal, state: FSMContext):
    try:
        await state.set_state(None)
        
        data = await state.get_data()
        last_page = data.get("last_page", 0)
        
        index = callback_data.index

        with sett.edit("auto_complete_deals") as auto_complete_deals:
            removed = pop_checked(auto_complete_deals["excluded"], index, callback_data.h)
        await notify(callback, "🗑️ Товар убран из исключений" if removed else STALE_LIST_TEXT, alert=not removed)

        return await callback_excluded_complete_deals_pagination(
            callback, calls.ExcludedCompleteDealsPagination(page=last_page), state
        )
    except Exception as e:
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.complete_excluded_float_text(e),
            reply_markup=templ.back_kb(calls.ExcludedCompleteDealsPagination(page=last_page).pack()),
            callback=callback
        )


@router.callback_query(calls.DeleteIncludedBumpItem.filter())
async def callback_delete_included_bump_item(callback: CallbackQuery, callback_data: calls.DeleteIncludedBumpItem, state: FSMContext):
    try:
        await state.set_state(None)
        
        data = await state.get_data()
        last_page = data.get("last_page", 0)
        
        index = callback_data.index
        
        with sett.edit("auto_bump_items") as auto_bump_items:
            removed = pop_checked(auto_bump_items["included"], index, callback_data.h)
        await notify(callback, "🗑️ Товар убран из включенных" if removed else STALE_LIST_TEXT, alert=not removed)
        
        return await callback_included_bump_items_pagination(
            callback, calls.IncludedBumpItemsPagination(page=last_page), state
        )
    except Exception as e:
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.bump_included_float_text(e),
            reply_markup=templ.back_kb(calls.IncludedBumpItemsPagination(page=last_page).pack()),
            callback=callback
        )


@router.callback_query(calls.DeleteExcludedBumpItem.filter())
async def callback_delete_excluded_bump_item(callback: CallbackQuery, callback_data: calls.DeleteExcludedBumpItem, state: FSMContext):
    try:
        await state.set_state(None)
        
        data = await state.get_data()
        last_page = data.get("last_page", 0)
        
        index = callback_data.index
        
        with sett.edit("auto_bump_items") as auto_bump_items:
            removed = pop_checked(auto_bump_items["excluded"], index, callback_data.h)
        await notify(callback, "🗑️ Товар убран из исключений" if removed else STALE_LIST_TEXT, alert=not removed)
        
        return await callback_excluded_bump_items_pagination(
            callback, calls.ExcludedBumpItemsPagination(page=last_page), state
        )
    except Exception as e:
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.bump_excluded_float_text(e),
            reply_markup=templ.back_kb(calls.ExcludedBumpItemsPagination(page=last_page).pack()),
            callback=callback
        )


@router.callback_query(calls.RememberChatId.filter())
async def callback_remember_chat_id(callback: CallbackQuery, callback_data: calls.RememberChatId, state: FSMContext):
    await state.set_state(None)
    
    chat_id = callback_data.id
    do = callback_data.do

    await state.update_data(chat_id=chat_id)
    
    if do == "send_mess":
        await state.set_state(states.ActionsStates.waiting_for_fast_answer_message)
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.do_action_text(f"💬 Введите <b>сообщение</b> для отправки в чат:"),
            reply_markup=templ.destroy_kb(),
            callback=callback,
            reply_to=callback.message.message_id
        )

    elif do == "send_fast_reply":
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.do_action_text(f"⚡ Выберите <b>быстрый ответ</b> для отправки:"),
            reply_markup=templ.fast_sel_fast_reply_kb(chat_id=chat_id, page=0),
            callback=callback,
            reply_to=callback.message.message_id
        )

    elif do == "blacklist":
        from plbot.playerokbot import get_playerok_bot
        plbot = get_playerok_bot()
        try:
            chat = await asyncio.to_thread(plbot.account.get_chat, chat_id)
            chat_name = plbot.chat_username(chat)
        except Exception:
            chat_name = None
        if not chat_name:
            return await throw_float_message(
                state=state,
                message=callback.message,
                text=templ.do_action_text("❌ Не удалось определить покупателя в этом чате"),
                reply_markup=templ.destroy_kb(),
                callback=callback,
                reply_to=callback.message.message_id
            )

        await state.update_data(blacklist_chat_user=chat_name)
        entry = get_blacklist_entry(chat_name)
        if entry:
            await throw_float_message(
                state=state,
                message=callback.message,
                text=templ.do_action_text(f"🚫 Покупатель уже <b>в чёрном списке</b>:\n{templ.blacklist_entry_text(entry)}"),
                reply_markup=templ.chat_blacklisted_kb(),
                callback=callback,
                reply_to=callback.message.message_id
            )
        else:
            await state.update_data(chat_blacklist_reason=None)
            await state.set_state(states.BlacklistStates.waiting_for_chat_blacklist_reason)
            await throw_float_message(
                state=state,
                message=callback.message,
                text=templ.do_action_text(f"🚫 Введите <b>причину</b> добавления <code>{escape(chat_name)}</code> в чёрный список:"),
                reply_markup=templ.chat_blacklist_reason_kb(),
                callback=callback,
                reply_to=callback.message.message_id
            )


async def _start_fast_problem(callback: CallbackQuery, state: FSMContext, deal_id: str):
    # жалоба — отдельным сообщением под уведомлением: категория → описание → подтверждение
    mess = callback.message
    try:
        mess = await throw_float_message(state, callback.message, "⌛", callback=callback, reply_to=callback.message.message_id) or mess
        await state.update_data(mt_id=None, problem_desc=None) # от прошлой жалобы ничего не тянем
        deal = await pl_call(pl_account().get_deal, deal_id)
        if deal.has_problem:
            raise Exception("❌ По этой сделке уже открыта проблема")
        finished = deal.status in (ItemDealStatuses.CONFIRMED, ItemDealStatuses.CONFIRMED_AUTOMATICALLY, ItemDealStatuses.ROLLED_BACK)
        mt_type = MessageTemplateTypes.FINISHED_DEAL_PROBLEM if finished else MessageTemplateTypes.ACTIVE_DEAL_PROBLEM
        await state.update_data(deal_id=deal_id, message_template_type=mt_type.value)
        await render_fast_sel_message_template(mess, state, 0)
    except Exception as e:
        await throw_float_message(state=state, message=mess, text=templ.do_action_text(e), reply_markup=templ.destroy_kb())


@router.callback_query(calls.RememberDealId.filter())
async def callback_remember_deal_id(callback: CallbackQuery, callback_data: calls.RememberDealId, state: FSMContext):
    await state.set_state(None)
    
    deal_id = callback_data.de_id
    do = callback_data.do
    
    await state.update_data(deal_id=deal_id)
    
    if do == "problem":
        return await _start_fast_problem(callback, state, deal_id)

    st = {"refund": "ROLLED_BACK", "complete": "SENT"}.get(do)
    if st is None:
        return await answer_callback(callback.bot, callback)
    # необратимо — сначала спрашиваем, отдельным сообщением под уведомлением
    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.do_action_text(templ.deal_status_confirm_text(st)),
        reply_markup=templ.confirm_kb(calls.FastChangeDealStatus(id=deal_id, st=st).pack(), "destroy"),
        callback=callback,
        reply_to=callback.message.message_id
    )


@router.callback_query(calls.SelectBankCard.filter())
async def callback_select_bank_card(callback: CallbackQuery, callback_data: calls.SelectBankCard, state: FSMContext):
    await state.set_state(None)
    card_id = callback_data.id

    with sett.edit("config") as config:
        config["playerok"]["auto_withdrawal"]["credentials_type"] = "card"
        config["playerok"]["auto_withdrawal"]["card_id"] = card_id
    
    return await callback_menu_navigation(
        callback, calls.MenuNavigation(to="withdrawal"), state
    )


@router.callback_query(calls.SelectSbpBank.filter())
async def callback_select_sbp_bank(callback: CallbackQuery, callback_data: calls.SelectSbpBank, state: FSMContext):
    await state.set_state(states.SettingsStates.waiting_for_sbp_bank_phone_number)
    
    bank_id = callback_data.id
    await state.update_data(sbp_bank_id=bank_id)
    
    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.withdrawal_sbp_float_text(f"📲 Введите <b>номер телефона</b>, на который нужно будет совершать вывод:"),
        reply_markup=templ.back_kb(calls.MenuNavigation(to="withdrawal").pack()),
        callback=callback
    )


@router.callback_query(calls.SetNewDelivPiece.filter())
async def callback_set_new_deliv_piece(callback: CallbackQuery, callback_data: calls.SetNewDelivPiece, state: FSMContext):
    await state.set_state(None)

    data = await state.get_data()
    last_page = data.get("last_page", 0)
    
    value = callback_data.val
    if value:
        auto_deliveries = sett.get("auto_deliveries") or []
        conflicts = piece_delivery_conflicts({"items": data.get("new_auto_delivery_items") or []}, auto_deliveries)
        if conflicts:
            return await notify(callback, f"❌ {piece_conflict_text(auto_deliveries, conflicts)}", alert=True)
    await state.update_data(new_auto_delivery_piece=value)
    
    if value:
        await state.set_state(states.AutoDeliveriesStates.waiting_for_new_auto_delivery_goods)
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.new_deliv_float_text(
                f"📦 Отправьте <b>товары</b> для поштучной выдачи (1 строка = 1 товар):"
                f"\n\n📄 Можно прислать <b>.txt файл</b>"
            ),
            reply_markup=templ.back_kb(calls.AutoDeliveriesPagination(page=last_page).pack()),
            callback=callback
        )
    else:
        await state.set_state(states.AutoDeliveriesStates.waiting_for_new_auto_delivery_message)
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.new_deliv_float_text(
                f"💬 Введите <b>сообщение авто-выдачи</b>, которое будет отправляться после покупки товара:"
            ),
            reply_markup=templ.back_kb(calls.AutoDeliveriesPagination(page=last_page).pack()),
            callback=callback
        )


@router.callback_query(calls.DeleteFastReply.filter())
async def callback_delete_fast_reply(callback: CallbackQuery, callback_data: calls.DeleteFastReply, state: FSMContext):
    try:
        await state.set_state(None)
        
        data = await state.get_data()
        last_page = data.get("last_page", 0)
        
        index = callback_data.index
        
        with sett.edit("fast_replies") as fast_replies:
            removed = pop_checked(fast_replies, index, callback_data.h)
        await notify(callback, "🗑️ Быстрый ответ удалён" if removed else STALE_LIST_TEXT, alert=not removed)
        
        return await callback_fast_replies_pagination(
            callback, calls.FastRepliesPagination(page=last_page), state
        )
    except Exception as e:
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.fast_replies_float_text(e),
            reply_markup=templ.back_kb(calls.FastRepliesPagination(page=last_page).pack()),
            callback=callback
        )


@router.callback_query(F.data == "add_chat_to_blacklist")
async def callback_add_chat_to_blacklist(callback: CallbackQuery, state: FSMContext):
    try:
        await state.set_state(None)
        data = await state.get_data()
        chat_name = data.get("blacklist_chat_user")
        if not chat_name:
            raise Exception("❌ Чат не был найден, повторите процесс с самого начала")

        if not add_to_blacklist(chat_name, data.get("chat_blacklist_reason") or ""):
            raise Exception(f"❌ Покупатель <code>{escape(chat_name)}</code> уже в чёрном списке")
        await state.update_data(chat_blacklist_reason=None)
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.do_action_text(f"✅ Покупатель <code>{escape(chat_name)}</code> добавлен <b>в чёрный список</b>"),
            reply_markup=templ.destroy_kb(),
            callback=callback
        )
    except Exception as e:
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.do_action_text(e),
            reply_markup=templ.destroy_kb(),
            callback=callback
        )


@router.callback_query(F.data == "remove_chat_from_blacklist")
async def callback_remove_chat_from_blacklist(callback: CallbackQuery, state: FSMContext):
    try:
        await state.set_state(None)
        data = await state.get_data()
        chat_name = data.get("blacklist_chat_user")
        if not chat_name:
            raise Exception("❌ Чат не был найден, повторите процесс с самого начала")

        if not remove_from_blacklist(chat_name):
            raise Exception(f"❌ Покупателя <code>{escape(chat_name)}</code> нет в чёрном списке")
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.do_action_text(f"✅ Покупатель <code>{escape(chat_name)}</code> убран <b>из чёрного списка</b>"),
            reply_markup=templ.destroy_kb(),
            callback=callback
        )
    except Exception as e:
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.do_action_text(e),
            reply_markup=templ.destroy_kb(),
            callback=callback
        )


@router.callback_query(F.data == "add_new_blacklist_user")
async def callback_add_new_blacklist_user(callback: CallbackQuery, state: FSMContext):
    try:
        await state.set_state(None)
        data = await state.get_data()
        last_page = data.get("last_page", 0)
        username = data.get("new_blacklist_user")
        if not username:
            raise Exception("❌ Никнейм покупателя не был найден, повторите процесс с самого начала")

        if not add_to_blacklist(username):
            raise Exception(f"❌ Покупатель <code>{escape(username)}</code> уже в чёрном списке")
        await state.update_data(new_blacklist_user=None)
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.new_blacklist_user_float_text(f"✅ Покупатель <code>{escape(username)}</code> добавлен в чёрный список"),
            reply_markup=templ.back_kb(calls.BlacklistPagination(page=last_page).pack()),
            callback=callback
        )
    except Exception as e:
        data = await state.get_data()
        last_page = data.get("last_page", 0)
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.new_blacklist_user_float_text(e),
            reply_markup=templ.back_kb(calls.BlacklistPagination(page=last_page).pack()),
            callback=callback
        )


@router.callback_query(F.data == "remove_blacklist_user")
async def callback_remove_blacklist_user(callback: CallbackQuery, state: FSMContext):
    try:
        await state.set_state(None)
        data = await state.get_data()
        last_page = data.get("last_page", 0)
        username = data.get("blacklist_user")
        if not username:
            raise Exception("❌ Покупатель не был найден, повторите процесс с самого начала")

        remove_from_blacklist(username)
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.blacklist_page_float_text(f"✅ Покупатель <code>{escape(username)}</code> убран из чёрного списка"),
            reply_markup=templ.back_kb(calls.BlacklistPagination(page=last_page).pack()),
            callback=callback
        )
    except Exception as e:
        data = await state.get_data()
        last_page = data.get("last_page", 0)
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.blacklist_page_float_text(e),
            reply_markup=templ.back_kb(calls.BlacklistPagination(page=last_page).pack()),
            callback=callback
        )


@router.callback_query(F.data == "bump_items")
async def callback_bump_items(callback: CallbackQuery, state: FSMContext):
    if not claim(("bump_items",)): # платное действие: второе нажатие не должно выполнить его ещё раз
        return await notify(callback, "⏳ Уже выполняется — дождитесь результата", alert=True)
    try:
        await state.set_state(None)
        
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.bump_float_text(f"⬆️ Идёт <b>поднятие товаров</b>, ожидайте (см. консоль)..."),
            reply_markup=templ.back_kb(calls.MenuNavigation(to="bump").pack()),
            callback=callback
        )

        from plbot.playerokbot import get_playerok_bot as plbot
        success, total, cnt, error = await pl_call(pl_bot().bump_items)
        
        if success:
            await throw_float_message(
                state=state,
                message=callback.message,
                text=templ.bump_float_text(f"✅ Успешно поднято <b>{cnt}/{total} товаров</b>"),
                reply_markup=templ.back_kb(calls.MenuNavigation(to="bump").pack()),
                callback=callback
            )
        else:
            await throw_float_message(
                state=state,
                message=callback.message,
                text=templ.bump_float_text(f"❌ Не удалось <b>поднять товары</b>: <blockquote>{esc(error)}</blockquote>"),
                reply_markup=templ.back_kb(calls.MenuNavigation(to="bump").pack()),
                callback=callback
            )
    except Exception as e:
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.bump_float_text(e),
            reply_markup=templ.back_kb(calls.MenuNavigation(to="bump").pack()),
            callback=callback
        )
    finally:
        release(("bump_items",))


@router.callback_query(F.data == "request_withdrawal")
async def callback_request_withdrawal(callback: CallbackQuery, state: FSMContext):
    if not claim(("withdrawal",)): # платное действие: второе нажатие не должно выполнить его ещё раз
        return await notify(callback, "⏳ Уже выполняется — дождитесь результата", alert=True)
    try:
        await state.set_state(None)
        
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.withdrawal_float_text("💸 Проверяю доступную сумму для вывода..."),
            reply_markup=templ.back_kb(calls.MenuNavigation(to="withdrawal").pack()),
            callback=callback
        )

        from plbot.playerokbot import get_playerok_bot as plbot
        success, bal, error = await pl_call(pl_bot().request_withdrawal)
        
        if success:
            await throw_float_message(
                state=state,
                message=callback.message,
                text=templ.withdrawal_float_text(f"✅ Успешно создана <b>транзакция на вывод {bal}₽</b>"),
                reply_markup=templ.back_kb(calls.MenuNavigation(to="withdrawal").pack()),
                callback=callback
            )
        else:
            await throw_float_message(
                state=state,
                message=callback.message,
                text=templ.withdrawal_float_text(f"❌ Не удалось <b>создать транзакцию на вывод</b>: <blockquote>{esc(error)}</blockquote>"),
                reply_markup=templ.back_kb(calls.MenuNavigation(to="withdrawal").pack()),
                callback=callback
            )
    except Exception as e:
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.withdrawal_float_text(e),
            reply_markup=templ.back_kb(calls.MenuNavigation(to="withdrawal").pack()),
            callback=callback
        )
    finally:
        release(("withdrawal",))


@router.callback_query(F.data == "clean_pl_proxy")
async def callback_clean_pl_proxy(callback: CallbackQuery, state: FSMContext):
    await state.set_state(None)
    
    with sett.edit("config") as config:
        config["playerok"]["api"]["proxy"] = ""
    
    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.conn_float_text("✅ <b>Прокси для Playerok</b> убран" + templ.RESTART_NOTE),
        reply_markup=templ.restart_offer_kb(calls.MenuNavigation(to="conn").pack()),
        callback=callback
    )


@router.callback_query(F.data == "clean_tg_proxy")
async def callback_clean_tg_proxy(callback: CallbackQuery, state: FSMContext):
    await state.set_state(None)
    
    with sett.edit("config") as config:
        config["telegram"]["api"]["proxy"] = ""
    
    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.conn_float_text("✅ <b>Прокси для Telegram</b> убран" + templ.RESTART_NOTE),
        reply_markup=templ.restart_offer_kb(calls.MenuNavigation(to="conn").pack()),
        callback=callback
    )


@router.callback_query(F.data == "clean_tg_custom_api_url")
async def callback_clean_tg_custom_api_url(callback: CallbackQuery, state: FSMContext):
    await state.set_state(None)

    with sett.edit("config") as config:
        config["telegram"]["api"]["custom_api_url"] = ""

    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.conn_float_text("✅ <b>Кастомный URL Telegram API</b> убран" + templ.RESTART_NOTE),
        reply_markup=templ.restart_offer_kb(calls.MenuNavigation(to="conn").pack()),
        callback=callback
    )


@router.callback_query(F.data == "clean_notifications_chat_id")
async def callback_clean_notifications_chat_id(callback: CallbackQuery, state: FSMContext):
    await state.set_state(None)
    
    with sett.edit("config") as config:
        config["playerok"]["notifications"]["chat_id"] = ""
    
    return await callback_menu_navigation(
        callback, calls.MenuNavigation(to="notifications"), state
    )


@router.callback_query(F.data == "add_new_custom_command")
async def callback_add_new_custom_command(callback: CallbackQuery, state: FSMContext):
    try:
        await state.set_state(None)
        
        data = await state.get_data()
        last_page = data.get("last_page", 0)
        
        command = data.get("new_custom_command")
        answer = data.get("new_custom_command_answer")
        
        if not all((command, answer)):
            return await callback_custom_commands_pagination(
                callback, calls.CustomCommandsPagination(page=last_page), state
            )

        with sett.edit("custom_commands") as custom_commands:
            custom_commands[command] = answer.splitlines()
        await notify(callback, f"✅ Команда {command} добавлена")
        
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.new_comm_float_text(f"✅ <b>Команда</b> <code>{esc(command)}</code> была успешно добавлена"),
            reply_markup=templ.back_kb(calls.CustomCommandsPagination(page=last_page).pack()),
            callback=callback
        )
    except Exception as e:
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.new_comm_float_text(e),
            reply_markup=templ.back_kb(calls.CustomCommandsPagination(page=last_page).pack()),
            callback=callback
        )


@router.callback_query(F.data == "confirm_deleting_custom_command")
async def callback_confirm_deleting_custom_command(callback: CallbackQuery, state: FSMContext):
    try:
        await state.set_state(None)
        
        data = await state.get_data()
        last_page = data.get("last_page", 0)
        
        command = data.get("custom_command")
        if not command:
            return await callback_custom_commands_pagination(
                callback, calls.CustomCommandsPagination(page=last_page), state
            )
        
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.comm_page_float_text(f"🗑️ Подтвердите <b>удаление команды</b> <code>{esc(command)}</code>:"),
            reply_markup=templ.confirm_kb(
                confirm_cb="delete_custom_command", 
                cancel_cb=templ.command_page_cb(command)
            ),
            callback=callback
        )
    except Exception as e:
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.comm_page_float_text(e),
            reply_markup=templ.back_kb(calls.CustomCommandsPagination(page=last_page).pack()),
            callback=callback
        )


@router.callback_query(F.data == "delete_custom_command")
async def callback_delete_custom_command(callback: CallbackQuery, state: FSMContext):
    try:
        await state.set_state(None)
        
        data = await state.get_data()
        last_page = data.get("last_page", 0)

        command = data.get("custom_command")
        if not command:
            return await callback_custom_commands_pagination(
                callback, calls.CustomCommandsPagination(page=last_page), state
            )
        
        with sett.edit("custom_commands") as custom_commands:
            del custom_commands[command]
        await notify(callback, f"🗑️ Команда {command} удалена")
        
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.comm_page_float_text(f"✅ <b>Команда</b> <code>{esc(command)}</code> была удалена"),
            reply_markup=templ.back_kb(calls.CustomCommandsPagination(page=last_page).pack()),
            callback=callback
        )
    except Exception as e:
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.comm_page_float_text(e),
            reply_markup=templ.back_kb(calls.CustomCommandsPagination(page=last_page).pack()),
            callback=callback
        )


@router.callback_query(F.data == "add_new_auto_delivery")
async def callback_add_new_auto_delivery(callback: CallbackQuery, state: FSMContext):
    try:
        await state.set_state(None)
        
        data = await state.get_data()
        last_page = data.get("last_page", 0)
        
        items = data.get("new_auto_delivery_items")
        piece = data.get("new_auto_delivery_piece")
        message = data.get("new_auto_delivery_message")
        goods = data.get("new_auto_delivery_goods")
        
        if (
            not items 
            or piece is None
            or (piece is True and not goods)
            or (piece is False and not message)
        ):
            return await callback_auto_deliveries_pagination(
                callback, calls.AutoDeliveriesPagination(page=last_page), state
            )
        
        await state.update_data(new_auto_delivery_items=None) # черновик забираем до записи: второе «Подтвердить» не добавит копию
        try:
            with sett.edit("auto_deliveries") as auto_deliveries:
                conflicts = piece_delivery_conflicts({"items": items}, auto_deliveries) if piece else []
                if conflicts:
                    raise Exception(f"❌ {escape(piece_conflict_text(auto_deliveries, conflicts))}")
                auto_deliveries.append({
                    "piece": piece,
                    "items": items, 
                    "message": message.splitlines() if message and not piece else "",
                    "goods": goods if goods and piece else [],
                })
        except Exception:
            await state.update_data(new_auto_delivery_items=items) # не добавили — черновик возвращаем
            raise
        await notify(callback, "✅ Авто-выдача добавлена")
        
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.new_deliv_float_text(f"✅ <b>Авто-выдача</b> была успешно добавлена"),
            reply_markup=templ.back_kb(calls.AutoDeliveriesPagination(page=last_page).pack()),
            callback=callback
        )
    except Exception as e:
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.new_deliv_float_text(e),
            reply_markup=templ.back_kb(calls.AutoDeliveriesPagination(page=last_page).pack()),
            callback=callback
        )


@router.callback_query(F.data == "confirm_deleting_auto_delivery")
async def callback_confirm_deleting_auto_delivery(callback: CallbackQuery, state: FSMContext):
    try:
        await state.set_state(None)
        
        data = await state.get_data()
        last_page = data.get("last_page", 0)
        index = data.get("auto_delivery_index")
        
        if index is None:
            return await callback_auto_deliveries_pagination(
                callback, calls.AutoDeliveriesPagination(page=last_page), state
            )
       
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.deliv_page_float_text(
                "🗑️ Подтвердите <b>удаление авто-выдачи</b>:"
            ),
            reply_markup=templ.confirm_kb(
                confirm_cb="delete_auto_delivery", 
                cancel_cb=calls.AutoDeliveryPage(index=index).pack()
            ),
            callback=callback
        )
    except Exception as e:
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.deliv_page_float_text(e),
            reply_markup=templ.back_kb(calls.AutoDeliveriesPagination(page=last_page).pack()),
            callback=callback
        )


@router.callback_query(F.data == "delete_auto_delivery")
async def callback_delete_auto_delivery(callback: CallbackQuery, state: FSMContext):
    try:
        await state.set_state(None)
        
        data = await state.get_data()
        last_page = data.get("last_page", 0)
        
        index = data.get("auto_delivery_index")
        if index is None:
            return await callback_auto_deliveries_pagination(
                callback, calls.AutoDeliveriesPagination(page=last_page), state
            )
        
        await state.update_data(auto_delivery_index=None) # второе «Подтвердить» не удалит следующую авто-выдачу
        try:
            with sett.edit("auto_deliveries") as auto_deliveries:
                # другой участник мог удалить запись раньше — тогда под этим индексом уже чужая авто-выдача
                if not pop_checked(auto_deliveries, index, data.get("auto_delivery_hash") or ""):
                    raise Exception(STALE_LIST_TEXT)
        except Exception:
            await state.update_data(auto_delivery_index=index)
            raise
        await notify(callback, "🗑️ Авто-выдача удалена")
        
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.deliv_page_float_text("✅ <b>Авто-выдача</b> была удалена"),
            reply_markup=templ.back_kb(calls.AutoDeliveriesPagination(page=last_page).pack()),
            callback=callback
        )
    except Exception as e:
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.deliv_page_float_text(e),
            reply_markup=templ.back_kb(calls.AutoDeliveriesPagination(page=last_page).pack()),
            callback=callback
        )


@router.callback_query(calls.DeleteDelivGood.filter())
async def callback_delete_deliv_good(callback: CallbackQuery, callback_data: calls.DeleteDelivGood, state: FSMContext):
    try:
        await state.set_state(None)
        index = callback_data.index
        
        data = await state.get_data()
        last_page = data.get("last_page", 0)
        deliv_index = data.get("auto_delivery_index")
        
        if deliv_index is None:
            return await callback_auto_deliveries_pagination(
                callback, calls.AutoDeliveriesPagination(page=last_page), state
            )
        
        with sett.edit("auto_deliveries") as auto_deliveries:
            removed = pop_checked(auto_deliveries[deliv_index]["goods"], index, callback_data.h)
        await notify(callback, "🗑️ Товар удалён из выдачи" if removed else STALE_LIST_TEXT, alert=not removed)
        
        return await callback_deliv_goods_pagination(
            callback, calls.DelivGoodsPagination(page=last_page), state
        )
    except Exception as e:
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.deliv_goods_float_text(e),
            reply_markup=templ.back_kb(calls.AutoDeliveriesPagination(page=last_page).pack()),
            callback=callback
        )


@router.callback_query(F.data == "add_new_data_replacement")
async def callback_add_new_data_replacement(callback: CallbackQuery, state: FSMContext):
    try:
        await state.set_state(None)

        data = await state.get_data()
        last_page = data.get("last_page", 0)

        items = data.get("new_data_replacement_items")
        values = data.get("new_data_replacement_values")

        if not items or not values:
            return await callback_data_replacements_pagination(
                callback, calls.DataReplacementsPagination(page=last_page), state
            )

        await state.update_data(new_data_replacement_items=None) # черновик забираем до записи: второе «Подтвердить» не добавит копию
        try:
            with sett.edit("data_replacement") as data_replacement:
                data_replacement.append({
                    "enabled": True,
                    "items": items,
                    "separator": ":",
                    "data": values
                })
        except Exception:
            await state.update_data(new_data_replacement_items=items)
            raise
        await notify(callback, "✅ Замена данных добавлена")

        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.new_data_replacement_float_text(f"✅ <b>Замена данных</b> была успешно добавлена"),
            reply_markup=templ.back_kb(calls.DataReplacementsPagination(page=last_page).pack()),
            callback=callback
        )
    except Exception as e:
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.new_data_replacement_float_text(e),
            reply_markup=templ.back_kb(calls.DataReplacementsPagination(page=last_page).pack()),
            callback=callback
        )


@router.callback_query(F.data == "confirm_deleting_data_replacement")
async def callback_confirm_deleting_data_replacement(callback: CallbackQuery, state: FSMContext):
    try:
        await state.set_state(None)

        data = await state.get_data()
        last_page = data.get("last_page", 0)
        index = data.get("data_replacement_index")

        if index is None:
            return await callback_data_replacements_pagination(
                callback, calls.DataReplacementsPagination(page=last_page), state
            )

        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.data_replacement_float_text(
                "🗑️ Подтвердите <b>удаление замены данных</b>:"
            ),
            reply_markup=templ.confirm_kb(
                confirm_cb="delete_data_replacement",
                cancel_cb=calls.DataReplacementPage(index=index).pack()
            ),
            callback=callback
        )
    except Exception as e:
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.data_replacement_float_text(e),
            reply_markup=templ.back_kb(calls.DataReplacementsPagination(page=last_page).pack()),
            callback=callback
        )


@router.callback_query(F.data == "delete_data_replacement")
async def callback_delete_data_replacement(callback: CallbackQuery, state: FSMContext):
    try:
        await state.set_state(None)

        data = await state.get_data()
        last_page = data.get("last_page", 0)

        index = data.get("data_replacement_index")
        if index is None:
            return await callback_data_replacements_pagination(
                callback, calls.DataReplacementsPagination(page=last_page), state
            )

        await state.update_data(data_replacement_index=None)
        try:
            with sett.edit("data_replacement") as data_replacement:
                if not pop_checked(data_replacement, index, data.get("data_replacement_hash") or ""):
                    raise Exception(STALE_LIST_TEXT)
        except Exception:
            await state.update_data(data_replacement_index=index)
            raise
        await notify(callback, "🗑️ Замена данных удалена")

        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.data_replacement_float_text("✅ <b>Замена данных</b> была удалена"),
            reply_markup=templ.back_kb(calls.DataReplacementsPagination(page=last_page).pack()),
            callback=callback
        )
    except Exception as e:
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.data_replacement_float_text(e),
            reply_markup=templ.back_kb(calls.DataReplacementsPagination(page=last_page).pack()),
            callback=callback
        )


@router.callback_query(calls.DeleteDataReplacementValue.filter())
async def callback_delete_data_replacement_value(callback: CallbackQuery, callback_data: calls.DeleteDataReplacementValue, state: FSMContext):
    try:
        await state.set_state(None)
        index = callback_data.index

        data = await state.get_data()
        last_page = data.get("last_page", 0)
        values_page = data.get("data_replacement_values_page", 0)
        repl_index = data.get("data_replacement_index")

        if repl_index is None:
            return await callback_data_replacements_pagination(
                callback, calls.DataReplacementsPagination(page=last_page), state
            )

        with sett.edit("data_replacement") as data_replacement:
            removed = pop_checked(data_replacement[repl_index]["data"], index, callback_data.h)
        await notify(callback, "🗑️ Строка данных удалена" if removed else STALE_LIST_TEXT, alert=not removed)

        return await callback_data_replacement_values_pagination(
            callback, calls.DataReplacementValuesPagination(page=values_page), state
        )
    except Exception as e:
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.data_replacement_values_float_text(e),
            reply_markup=templ.back_kb(calls.DataReplacementsPagination(page=last_page).pack()),
            callback=callback
        )


@router.callback_query(F.data == "send_module_file")
async def callback_send_module_file(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    last_page = data.get("last_page", 0)
    
    await state.set_state(states.SettingsStates.waiting_for_module_file)
    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.modules_float_text(
            "🗂 Отправьте <b>архив</b> с модулем/модулями (zip, rar) "
            "или одиночный файл модуля (<b>.py</b>):"
        ),
        reply_markup=templ.back_kb(calls.ModulesPagination(page=last_page).pack()),
        callback=callback
    )


@router.callback_query(F.data.startswith("modimp_"))
async def callback_module_import_action(callback: CallbackQuery, state: FSMContext):
    action = callback.data.split("_", 1)[1]
    user_id = callback.from_user.id
    data = await state.get_data()
    pending = data.get("import_pending")
    last_page = (pending or {}).get("last_page", data.get("last_page", 0))

    await state.update_data(import_pending=None)

    fresh = (pending or {}).get("fresh_installed") or []
    collided = (pending or {}).get("collided") or []

    if not pending or action not in ("merge", "replace", "duplicate", "cancel"):
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.modules_float_text("❌ Сессия импорта истекла — повторите импорт заново."),
            reply_markup=templ.back_kb(calls.ModulesPagination(page=last_page).pack()),
            callback=callback
        )
        await callback.answer()
        return

    fresh_note = ""
    if fresh:
        fresh_note = "\n\n✅ Новые модули из архива установлены: " + ", ".join(f"<b>{n}</b>" for n in fresh)

    if action == "cancel":
        clear_module_import_dir(user_id)
        await callback.answer()
        return await show_module_checks(
            callback.message, state,
            "✖️ Импорт существующих модулей отменён." + fresh_note,
            fresh, calls.ModulesPagination(page=last_page).pack()
        )

    if any(not os.path.exists(mod["source"]) for mod in collided):
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.modules_float_text("❌ Сессия импорта истекла — повторите импорт заново."),
            reply_markup=templ.back_kb(calls.ModulesPagination(page=last_page).pack()),
            callback=callback
        )
        clear_module_import_dir(user_id)
        await callback.answer()
        return

    installed = []
    try:
        for mod in collided:
            installed.append(install_staged_module(mod, action))
        verb = {"merge": "обновлены", "replace": "переустановлены", "duplicate": "добавлены копией"}[action]
        str_installed = "\n".join(f"・ <b>{name}</b>" for name in installed)
        text = f"✅ Модули {verb}:\n<blockquote>{str_installed}</blockquote>{fresh_note}"
    except Exception as e:
        done = ("\n\nУспели установиться: " + ", ".join(f"<b>{n}</b>" for n in installed)) if installed else ""
        text = (str(e) if isinstance(e, ModuleImportError) else
                f"❌ Не удалось установить модуль: <blockquote>{escape(str(e))}</blockquote>") + done

    clear_module_import_dir(user_id)
    await callback.answer()
    await show_module_checks(callback.message, state, text, installed + fresh, calls.ModulesPagination(page=last_page).pack())


_module_check_lock = asyncio.Lock() # два быстрых нажатия не должны откатить и тут же удалить модуль


@router.callback_query(calls.ModuleCheckAction.filter())
async def callback_module_check_action(callback: CallbackQuery, callback_data: calls.ModuleCheckAction, state: FSMContext):
    from core.access import is_signed
    from core.modules import remove_module, restore_module_backup, drop_module_backup

    if not is_signed(callback.from_user.id):
        return await answer_callback(callback.bot, callback)

    async with _module_check_lock:
        data = await state.get_data()
        checks = data.get("module_checks") or []
        back_cb = data.get("module_checks_back") or calls.ModulesPagination(page=0).pack()
        token = data.get("module_checks_token")
        if callback_data.token != token or callback_data.idx >= len(checks):
            return await notify(callback, "Меню устарело — импортируйте модуль заново", alert=True)

        check = checks[callback_data.idx]
        do = callback_data.do
        if do == "trace":
            await callback.bot.send_document(
                chat_id=callback.from_user.id,
                document=BufferedInputFile(check["trace"].encode("utf-8"), filename=f"{check['name']}_error.txt"),
                reply_markup=templ.destroy_kb()
            )
            return await answer_callback(callback.bot, callback)

        if check["status"] not in ("error", "timeout"):
            return await answer_callback(callback.bot, callback)

        try:
            if do in ("delete", "rollback"): # проверка вне бота может ошибиться — удаление и откат только со второго нажатия
                check["confirm"] = do
            elif do == "cancel":
                check.pop("confirm", None)
            elif do == "rollback_yes" and check.get("confirm") == "rollback":
                restore_module_backup(check["name"])
                check["status"] = "rolled_back"
                check.pop("confirm", None)
            elif do == "delete_yes" and check.get("confirm") == "delete":
                remove_module(check["name"])
                drop_module_backup(check["name"])
                check["status"] = "deleted"
                check.pop("confirm", None)
            else:
                return await answer_callback(callback.bot, callback)
        except Exception as e:
            check.pop("confirm", None)
            await state.update_data(module_checks=checks)
            return await notify(callback, str(e) if isinstance(e, ModuleImportError) else f"❌ Не получилось: {e}", alert=True)

        await state.update_data(module_checks=checks)
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.modules_float_text(templ.module_check_text(data.get("module_checks_header", ""), checks)),
            reply_markup=templ.module_check_kb(checks, back_cb, token),
            callback=callback
        )


@router.callback_query(F.data.in_({"module_check_restart", "restart_bot"}))
async def callback_module_check_restart(callback: CallbackQuery, state: FSMContext):
    from core.utils import restart
    from core.bootreport import set_marker
    from core.access import is_signed

    if not is_signed(callback.from_user.id):
        return await answer_callback(callback.bot, callback)

    await state.set_state(None)
    mess = await throw_float_message(
        state=state,
        message=callback.message,
        text="🔄️ <b>Перезагружаю бота</b>, подождите...",
        reply_markup=templ.destroy_kb(),
        callback=callback
    )
    set_marker("restart", callback.message.chat.id, mess.message_id if mess else callback.message.message_id)
    restart(from_tg=True)


@router.callback_query(F.data == "reload_module")
async def callback_reload_module(callback: CallbackQuery, state: FSMContext):
    try:
        await state.set_state(None)
        
        data = await state.get_data()
        last_page = data.get("last_page", 0)
        uuid = data.get("module_uuid")
        
        if not uuid:
            return await callback_modules_pagination(
                callback, calls.ModulesPagination(page=last_page), state
            )
        
        from core.modules import reload_module
        if not await reload_module(uuid):
            return await throw_float_message(
                state=state,
                message=callback.message,
                text=templ.module_page_float_text("❌ Не удалось перезагрузить модуль — подробности в консоли"),
                reply_markup=templ.back_kb(calls.ModulePage(uuid=uuid).pack()),
                callback=callback
            )

        return await callback_module_page(
            callback, calls.ModulePage(uuid=uuid), state
        )
    except Exception as e:
        await throw_float_message(
            state=state, 
            message=callback.message, 
            text=templ.module_page_float_text(e), 
            reply_markup=templ.back_kb(calls.ModulesPagination(page=last_page).pack()),
            callback=callback
        )


@router.callback_query(F.data == "select_logs_file_lines")
async def callback_select_logs_file_lines(callback: CallbackQuery, state: FSMContext):
    await state.set_state(None)
    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.logs_float_text("Выберите объём файла:"),
        reply_markup=templ.logs_file_lines_kb(),
        callback=callback
    )


LOG_SEND_LIMIT = 45 * 1024 * 1024 # ботам Telegram принимает файлы до 50 МБ


def _read_log(path: str, lines: int) -> bytes:
    if lines > 0:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return "".join(deque(f, lines)).encode("utf-8")
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        if size > LOG_SEND_LIMIT: # весь лог не влезет — отдаём хвост с целой строки
            f.seek(size - LOG_SEND_LIMIT)
            f.readline()
        return f.read()


@router.callback_query(calls.SendLogsFile.filter())
async def callback_send_logs_file(callback: CallbackQuery, callback_data: calls.SendLogsFile, state: FSMContext):
    await state.set_state(None)

    logs_file = os.path.join(Path(__file__).resolve().parents[2], "logs", "latest.log")
    try:
        # из памяти и в отдельном потоке: большой лог не останавливает бота, два нажатия не делят один временный файл
        data = await asyncio.to_thread(_read_log, logs_file, callback_data.lines)
    except FileNotFoundError:
        return await notify(callback, "📭 Файла логов пока нет", alert=True)
    except Exception as e:
        return await notify(callback, f"❌ Не удалось прочитать логи: {e}", alert=True)
    if not data:
        return await notify(callback, "📭 Лог пока пустой", alert=True)

    await callback.message.answer_document(
        document=BufferedInputFile(data, filename="logs.log"),
        reply_markup=templ.destroy_kb()
    )
    await answer_callback(callback.bot, callback)

    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.logs_text(),
        reply_markup=templ.logs_kb(),
        callback=callback
    )


@router.callback_query(calls.BootErrorFile.filter())
async def callback_boot_error_file(callback: CallbackQuery, callback_data: calls.BootErrorFile):
    from core import bootreport

    if callback.from_user.id not in sett.get("config")["telegram"]["bot"]["signed_users"]:
        return await answer_callback(callback.bot, callback)

    errors = bootreport.get_errors()
    if callback_data.boot != bootreport.boot_id or callback_data.idx >= len(errors):
        return await notify(callback, "Этот отчёт от прошлого запуска бота — ошибки в нём уже неактуальны", alert=True)

    error = errors[callback_data.idx]
    content = f"Модуль: {error['module']}\nЭтап: {error['stage']}\n\n{error['trace']}"
    await callback.bot.send_document(
        chat_id=callback.from_user.id,
        document=BufferedInputFile(content.encode("utf-8"), filename=f"{error['module']}_error.txt"),
        reply_markup=templ.destroy_kb()
    )
    await answer_callback(callback.bot, callback)


@router.callback_query(calls.BootModuleDisable.filter())
async def callback_boot_module_disable(callback: CallbackQuery, callback_data: calls.BootModuleDisable):
    from core import bootreport
    from core.modules import get_modules, disable_module, set_module_disabled

    if callback.from_user.id not in sett.get("config")["telegram"]["bot"]["signed_users"]:
        return await answer_callback(callback.bot, callback)

    errors = bootreport.get_errors()
    if callback_data.boot != bootreport.boot_id or callback_data.idx >= len(errors):
        return await notify(callback, "Этот отчёт от прошлого запуска бота — ошибки в нём уже неактуальны", alert=True)

    name = errors[callback_data.idx]["module"]
    module = next((m for m in get_modules() if m._dir_name == name), None)
    if not module:
        return await notify(callback, f"Модуль {name} не загружен", alert=True)

    if module.enabled:
        await disable_module(module.uuid)
    set_module_disabled(name, True)
    await notify(callback, f"🔴 Модуль {name} выключен и не будет включаться при запуске. Включить обратно можно на его странице в «Модулях»", alert=True)


@router.callback_query(F.data == "mark_chat_as_read")
async def callback_mark_chat_as_read(callback: CallbackQuery, state: FSMContext):
    await state.set_state(None)
    
    data = await state.get_data()
    chat_id = data.get("chat_id")

    try:
        await pl_call(pl_account().mark_chat_as_read, chat_id)
    except Exception as e:
        return await notify(callback, f"❌ Не удалось отметить чат прочитанным: {e}", alert=True)

    return await callback_chat_page(
        callback, calls.ChatPage(id=chat_id), state
    )


@router.callback_query(F.data == "deals_filter")
async def callback_deals_filter(callback: CallbackQuery, state: FSMContext):
    await state.set_state(None)

    data = await state.get_data()
    last_page = data.get("last_page", 0)
    deals_filter = data.get("deals_filter") or default_filter("deals")

    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.deals_float_text("✨ Настройте <b>фильтр</b> сделок:"),
        reply_markup=templ.deals_filter_kb(deals_filter, last_page),
        callback=callback
    )


@router.callback_query(calls.ChangeDealsFilter.filter())
async def callback_change_deals_filter(callback: CallbackQuery, callback_data: calls.ChangeDealsFilter, state: FSMContext):
    await state.set_state(None)
    
    di = callback_data.di
    st = callback_data.st

    data = await state.get_data()
    filter = data.get("deals_filter") or default_filter("deals")
    
    if 0 < di < 3:
        if not filter["statuses"]:
            filter["statuses"] = [ItemDealStatuses.PAID]
    if di == 1:
        filter["direction"] = ItemDealDirections.IN
    if di == 2:
        filter["direction"] = ItemDealDirections.OUT
    if di == 3:
        filter["direction"] = None
        filter["statuses"] = []

    if 0 < st < 5:
        if not filter["direction"]:
            filter["direction"] = ItemDealDirections.IN
    if st == 1:
        filter["statuses"] = [ItemDealStatuses.PAID]
    if st == 2:
        filter["statuses"] = [ItemDealStatuses.SENT]
    if st == 3:
        filter["statuses"] = [ItemDealStatuses.CONFIRMED]
    if st == 4:
        filter["statuses"] = [ItemDealStatuses.ROLLED_BACK]
    if st == 5:
        filter["direction"] = None
        filter["statuses"] = []

    await state.update_data(deals_filter=filter)
    await answer_callback(callback.bot, callback)

    await callback_deals_filter(callback, state)


@router.callback_query(F.data == "items_filter")
async def callback_items_filter(callback: CallbackQuery, state: FSMContext):
    await state.set_state(None)

    data = await state.get_data()
    last_page = data.get("last_page", 0)
    items_filter = data.get("items_filter") or default_filter("items")

    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.items_float_text("✨ Настройте <b>фильтр</b> товаров:"),
        reply_markup=templ.items_filter_kb(items_filter, last_page),
        callback=callback
    )


@router.callback_query(calls.ChangeItemsFilter.filter())
async def callback_change_items_filter(callback: CallbackQuery, callback_data: calls.ChangeItemsFilter, state: FSMContext):
    await state.set_state(None)
    data = await state.get_data()
    
    st = callback_data.st
    ga_id = callback_data.ga_id
    ca_id = callback_data.ca_id

    filter = data.get("items_filter") or default_filter("items")

    if st == 1:
        if ItemStatuses.PENDING_APPROVAL in filter["statuses"]:
            filter["statuses"].remove(ItemStatuses.PENDING_APPROVAL)
        else:
            filter["statuses"].append(ItemStatuses.PENDING_APPROVAL)
    if st == 2:
        if ItemStatuses.PENDING_MODERATION in filter["statuses"]:
            filter["statuses"].remove(ItemStatuses.PENDING_MODERATION)
        else:
            filter["statuses"].append(ItemStatuses.PENDING_MODERATION)
    if st == 3:
        if ItemStatuses.APPROVED in filter["statuses"]:
            filter["statuses"].remove(ItemStatuses.APPROVED)
        else:
            filter["statuses"].append(ItemStatuses.APPROVED)
    if st == 4:
        if ItemStatuses.DECLINED in filter["statuses"]:
            filter["statuses"].remove(ItemStatuses.DECLINED)
        else:
            filter["statuses"].append(ItemStatuses.DECLINED)
    if st == 5:
        if ItemStatuses.BLOCKED in filter["statuses"]:
            filter["statuses"].remove(ItemStatuses.BLOCKED)
        else:
            filter["statuses"].append(ItemStatuses.BLOCKED)
    if st == 6:
        if ItemStatuses.EXPIRED in filter["statuses"]:
            filter["statuses"].remove(ItemStatuses.EXPIRED)
        else:
            filter["statuses"].append(ItemStatuses.EXPIRED)
    if st == 7:
        if ItemStatuses.SOLD in filter["statuses"]:
            filter["statuses"].remove(ItemStatuses.SOLD)
        else:
            filter["statuses"].append(ItemStatuses.SOLD)
    if st == 8:
        if ItemStatuses.DRAFT in filter["statuses"]:
            filter["statuses"].remove(ItemStatuses.DRAFT)
        else:
            filter["statuses"].append(ItemStatuses.DRAFT)
    if st == 9:
        filter["statuses"] = []

    if ga_id == "all":
        filter["game_id"] = None
    elif ga_id != "":
        games = data.get("games") or []
        game = next((g for g in games if g.id == ga_id), None)
        if game is None:
            return await notify(callback, "🔄 Список игр устарел — найдите игру заново", alert=True)
        
        filter["game_id"] = ga_id
        filter["game_name"] = game.name

    if ca_id == "all":
        filter["category_id"] = None
    elif ca_id != "":
        cats = data.get("cats") or []
        cat = next((c for c in cats if c.id == ca_id), None)
        if cat is None:
            return await notify(callback, "🔄 Список категорий устарел — выберите игру заново", alert=True)
        
        filter["category_id"] = ca_id
        filter["category_name"] = cat.name

    await state.update_data(items_filter=filter)
    await answer_callback(callback.bot, callback)

    await callback_items_filter(callback, state)


@router.callback_query(F.data == "sel_items_filter_category")
async def callback_sel_items_filter_category(callback: CallbackQuery, state: FSMContext):
    await state.set_state(None)

    data = await state.get_data()
    games = data.get("games") or []
    filter = data.get("items_filter") or default_filter("items")
    
    game_id = filter.get("game_id")
    game_name = filter.get("game_name")
    game = next((g for g in games if g.id == game_id), None)
    if game is None:
        return await notify(callback, "🔄 Сначала выберите игру в фильтре", alert=True)

    cats = game.categories
    await state.update_data(cats=cats)
    
    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.items_float_text(f"📂 У игры <b>{game_name}</b> всего <b>{len(cats)} категорий</b>:"),
        reply_markup=templ.items_filter_categories_kb(cats),
        callback=callback
    )


@router.callback_query(F.data == "sel_item_pr_status")
async def callback_sel_item_pr_status(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    try:
        await state.set_state(None)

        item = require_state_item(data)

        from plbot.playerokbot import get_playerok_bot as plbot
        pr_statuses = await pl_call(pl_account().get_item_priority_statuses, item.id, item.raw_price)
        if not pr_statuses:
            raise Exception("❌ Playerok не вернул ни одного статуса приоритета для этого товара")
        await state.update_data(item_pr_statuses=pr_statuses)

        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.item_float_text("⚡ Выберите <b>статус приоритета</b> товара:"),
            reply_markup=templ.sel_item_pr_status_kb(item, pr_statuses),
            callback=callback
        )
    except Exception as e:
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.item_float_text(e),
            reply_markup=templ.back_kb(calls.ItemsPagination(page=data.get("last_page", 0)).pack()),
            callback=callback
        )


@router.callback_query(F.data == "transactions_filter")
async def callback_transactions_filter(callback: CallbackQuery, state: FSMContext):
    await state.set_state(None)

    data = await state.get_data()
    last_page = data.get("last_page", 0)
    transactions_filter = data.get("transactions_filter") or default_filter("transactions")

    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.transactions_float_text("✨ Настройте <b>фильтр</b> транзакций:"),
        reply_markup=templ.transactions_filter_kb(transactions_filter, last_page),
        callback=callback
    )


@router.callback_query(calls.ChangeTransactionsFilter.filter())
async def callback_change_transactions_filter(callback: CallbackQuery, callback_data: calls.ChangeTransactionsFilter, state: FSMContext):
    await state.set_state(None)
    
    st = callback_data.st
    op = callback_data.op
    pr = callback_data.pr

    min_val = callback_data.min_val
    max_val = callback_data.max_val
    from_dt = callback_data.from_dt
    to_dt = callback_data.to_dt

    data = await state.get_data()
    filter = data.get("transactions_filter") or default_filter("transactions")

    if st == 1:
        filter["status"] = TransactionStatuses.PENDING
    elif st == 2:
        filter["status"] = TransactionStatuses.PROCESSING
    elif st == 3:
        filter["status"] = TransactionStatuses.CONFIRMED
    elif st == 4:
        filter["status"] = TransactionStatuses.ROLLED_BACK
    elif st == 5:
        filter["status"] = TransactionStatuses.FAILED
    elif st == 6:
        filter["status"] = None

    if op == 1:
        filter["operation"] = TransactionOperations.DEPOSIT
    elif op == 2:
        filter["operation"] = TransactionOperations.BUY
    elif op == 3:
        filter["operation"] = TransactionOperations.SELL
    elif op == 4:
        filter["operation"] = TransactionOperations.ITEM_PREMIUM_PRIORITY
    elif op == 5:
        filter["operation"] = TransactionOperations.WITHDRAW
    elif op == 6:
        filter["operation"] = TransactionOperations.MANUAL_BALANCE_INCREASE
    elif op == 7:
        filter["operation"] = TransactionOperations.MANUAL_BALANCE_DECREASE
    elif op == 8:
        filter["operation"] = TransactionOperations.REFERRAL_BONUS
    elif op == 9:
        filter["operation"] = TransactionOperations.STEAM_DEPOSIT
    elif op == 10:
        filter["operation"] = None

    if pr == 1:
        filter["provider_id"] = TransactionProviderIds.LOCAL
    elif pr == 2:
        filter["provider_id"] = TransactionProviderIds.SBP
    elif pr == 3:
        filter["provider_id"] = TransactionProviderIds.BANK_CARD_RU
    elif pr == 4:
        filter["provider_id"] = TransactionProviderIds.BANK_CARD_BY
    elif pr == 5:
        filter["provider_id"] = TransactionProviderIds.BANK_CARD
    elif pr == 6:
        filter["provider_id"] = TransactionProviderIds.YMONEY
    elif pr == 7:
        filter["provider_id"] = TransactionProviderIds.USDT
    elif pr == 8:
        filter["provider_id"] = TransactionProviderIds.PENDING_INCOME
    elif pr == 9:
        filter["provider_id"] = None

    if min_val >= 0:
        filter["min_value"] = min_val or None
    if max_val >= 0:
        filter["max_value"] = max_val or None

    if from_dt == "clear":
        filter["from_date"] = None
    elif from_dt:
        filter["from_date"] = parse_date(from_dt)
        
    if to_dt == "clear":
        filter["to_date"] = None
    elif to_dt:
        filter["to_date"] = parse_date(to_dt)

    await state.update_data(transactions_filter=filter)
    await answer_callback(callback.bot, callback)

    await callback_transactions_filter(callback, state)


@router.callback_query(F.data == "reviews_filter")
async def callback_reviews_filter(callback: CallbackQuery, state: FSMContext):
    await state.set_state(None)

    data = await state.get_data()
    last_page = data.get("last_page", 0)
    reviews_filter = data.get("reviews_filter") or default_filter("reviews")

    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.reviews_float_text("✨ Настройте <b>фильтр</b> отзывов:"),
        reply_markup=templ.reviews_filter_kb(reviews_filter, last_page),
        callback=callback
    )


@router.callback_query(calls.ChangeReviewsFilter.filter())
async def callback_change_reviews_filter(callback: CallbackQuery, callback_data: calls.ChangeReviewsFilter, state: FSMContext):
    await state.set_state(None)
    
    st = callback_data.st
    cr = callback_data.cr
    rt = callback_data.rt
    ga_id = callback_data.ga_id
    ca_id = callback_data.ca_id

    min_pr = callback_data.min_pr
    max_pr = callback_data.max_pr

    data = await state.get_data()
    filter = data.get("reviews_filter") or default_filter("reviews")

    if st == 1:
        filter["status"] = ReviewStatuses.APPROVED
    elif st == 2:
        filter["status"] = ReviewStatuses.DELETED
    elif st == 3:
        filter["status"] = None

    if cr == 1:
        filter["comment_required"] = not filter["comment_required"]

    if 1 <= rt <= 5:
        filter["rating"] = rt
    elif rt == 0:
        filter["rating"] = None

    if ga_id == "all":
        filter["game_id"] = None
    elif ga_id != "":
        games = data.get("games") or []
        game = next((g for g in games if g.id == ga_id), None)
        if game is None:
            return await notify(callback, "🔄 Список игр устарел — найдите игру заново", alert=True)
        
        filter["game_id"] = ga_id
        filter["game_name"] = game.name

    if ca_id == "all":
        filter["category_id"] = None
    elif ca_id != "":
        cats = data.get("cats") or []
        cat = next((c for c in cats if c.id == ca_id), None)
        if cat is None:
            return await notify(callback, "🔄 Список категорий устарел — выберите игру заново", alert=True)
        
        filter["category_id"] = ca_id
        filter["category_name"] = cat.name

    if min_pr >= 0:
        filter["min_item_price"] = min_pr or None
    if max_pr >= 0:
        filter["max_item_price"] = max_pr or None

    await state.update_data(reviews_filter=filter)
    await answer_callback(callback.bot, callback)

    await callback_reviews_filter(callback, state)


@router.callback_query(F.data == "sel_reviews_filter_category")
async def callback_sel_reviews_filter_category(callback: CallbackQuery, state: FSMContext):
    await state.set_state(None)

    data = await state.get_data()
    games = data.get("games") or []
    filter = data.get("reviews_filter") or default_filter("reviews")
    
    game_id = filter.get("game_id")
    game_name = filter.get("game_name")
    game = next((g for g in games if g.id == game_id), None)
    if game is None:
        return await notify(callback, "🔄 Сначала выберите игру в фильтре", alert=True)

    cats = game.categories
    await state.update_data(cats=cats)
    
    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.reviews_float_text(f"📂 У игры <b>{game_name}</b> всего <b>{len(cats)} категорий</b>:"),
        reply_markup=templ.reviews_filter_categories_kb(cats),
        callback=callback
    )


@router.callback_query(F.data == "install_update")
async def callback_install_update(callback: CallbackQuery, state: FSMContext):
    try:
        await state.set_state(None)

        mess = await throw_float_message(
            state=state,
            message=callback.message,
            text="<b>🚀 Устанавливаю обновление...</b>" ,
            callback=callback,
            reply_to=callback.message.message_id
        )

        from updater import download_update, install_update, latest_release
        from core.utils import restart
        from core.bootreport import set_marker

        if not latest_release:
            raise Exception("❌ Не удалось узнать последнюю версию — GitHub не ответил. Попробуйте позже")
        # скачивание и распаковка — в отдельном потоке, иначе ТГ-бот замирает на всё время загрузки
        bytes = await asyncio.to_thread(download_update, latest_release)
        if not bytes:
            return
        
        if await asyncio.to_thread(install_update, latest_release, bytes):
            await throw_float_message(
                state=state,
                message=mess,
                text="<b>✅ Обновление установлено</b>" ,
                callback=callback
            )

            mess = await throw_float_message(
                state=state,
                message=mess,
                text="🔄️ <b>Перезагружаю бота</b>, подождите...",
                reply_markup=templ.destroy_kb(),
                callback=callback,
                send=True
            )
            
            set_marker("update", callback.message.chat.id, mess.message_id if mess else None)
            restart(from_tg=True)
    except Exception as e:
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.error_text(e),
            reply_markup=templ.destroy_kb(),
            callback=callback
        )