from aiogram import Router
from aiogram.types import CallbackQuery
from aiogram.fsm.context import FSMContext

import asyncio

from settings import Settings as sett
from core.blacklist import get_blacklist
from core.text import item_hash

from .. import templates as templ
from .. import callback_datas as calls
from ..helpful import throw_float_message, notify
from ..helpful import pl_call, pl_client


router = Router()


@router.callback_query(calls.CustomCommandPage.filter())
async def callback_custom_command_page(callback: CallbackQuery, callback_data: calls.CustomCommandPage, state: FSMContext):
    await state.set_state(None)
    data = await state.get_data()
    last_page = data.get("last_page", 0)

    commands = list(sett.get("custom_commands").keys())
    index = callback_data.index
    if not 0 <= index < len(commands) or item_hash(commands[index]) != callback_data.h:
        from .pagination import callback_custom_commands_pagination
        await notify(callback, "🔄 Список команд уже изменился — откройте команду заново", alert=True)
        return await callback_custom_commands_pagination(callback, calls.CustomCommandsPagination(page=last_page), state)
    command = commands[index]
    await state.update_data(custom_command=command)
    
    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.comm_page_text(command),
        reply_markup=templ.comm_page_kb(command, last_page),
        callback=callback
    )


@router.callback_query(calls.BlacklistUserPage.filter())
async def callback_blacklist_user_page(callback: CallbackQuery, callback_data: calls.BlacklistUserPage, state: FSMContext):
    await state.set_state(None)
    data = await state.get_data()
    last_page = data.get("last_page") or 0

    users = list(get_blacklist().keys())
    if not 0 <= callback_data.index < len(users):
        return await throw_float_message(
            state=state, 
            message=callback.message, 
            text=templ.blacklist_page_float_text("❌ Покупатель не найден, список уже изменился"), 
            reply_markup=templ.back_kb(calls.BlacklistPagination(page=last_page).pack()), 
            callback=callback
        )
    username = users[callback_data.index]
    await state.update_data(blacklist_user=username, blacklist_index=callback_data.index)
    
    await throw_float_message(
        state=state, 
        message=callback.message, 
        text=templ.blacklist_page_text(username), 
        reply_markup=templ.blacklist_page_kb(last_page), 
        callback=callback
    )


@router.callback_query(calls.AutoDeliveryPage.filter())
async def callback_auto_delivery_page(callback: CallbackQuery, callback_data: calls.AutoDeliveryPage, state: FSMContext):
    await state.set_state(None)
    
    index = callback_data.index
    auto_deliveries = sett.get("auto_deliveries") or []
    entry = auto_deliveries[index] if 0 <= index < len(auto_deliveries) else None
    await state.update_data(auto_delivery_index=index, auto_delivery_hash=item_hash(entry)) # удаление сверит, что запись та же
    
    data = await state.get_data()
    last_page = data.get("last_page", 0)
    
    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.deliv_page_text(index),
        reply_markup=templ.deliv_page_kb(index, last_page),
        callback=callback
    )
    

@router.callback_query(calls.DataReplacementPage.filter())
async def callback_data_replacement(callback: CallbackQuery, callback_data: calls.DataReplacementPage, state: FSMContext):
    await state.set_state(None)

    index = callback_data.index
    replacements = sett.get("data_replacement") or []
    entry = replacements[index] if 0 <= index < len(replacements) else None
    await state.update_data(data_replacement_index=index, data_replacement_hash=item_hash(entry))

    data = await state.get_data()
    last_page = data.get("last_page", 0)

    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.data_replacement_text(index),
        reply_markup=templ.data_replacement_kb(index, last_page),
        callback=callback
    )


@router.callback_query(calls.MessagePage.filter())
async def callback_message_page(callback: CallbackQuery, callback_data: calls.MessagePage, state: FSMContext):
    try:
        await state.set_state(None)
        
        message_id = callback_data.message_id
        await state.update_data(message_id=message_id)
        
        data = await state.get_data()
        last_page = data.get("last_page", 0)
        
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.mess_page_text(message_id),
            reply_markup=templ.mess_page_kb(message_id, last_page),
            callback=callback
        )
    except:
        import traceback
        traceback.print_exc()


@router.callback_query(calls.ModulePage.filter())
async def callback_module_page(callback: CallbackQuery, callback_data: calls.ModulePage, state: FSMContext):
    await state.set_state(None)
    
    module_uuid = callback_data.uuid
    await state.update_data(module_uuid=module_uuid)
    
    data = await state.get_data()
    last_page = data.get("last_page", 0)
    
    from core.modules import get_module_by_uuid
    if get_module_by_uuid(module_uuid) is None: # модуль удалили, пока меню висело
        from .pagination import callback_modules_pagination
        await notify(callback, "🔄 Этого модуля уже нет — список обновлён", alert=True)
        return await callback_modules_pagination(callback, calls.ModulesPagination(page=last_page), state)
    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.module_page_text(module_uuid),
        reply_markup=templ.module_page_kb(module_uuid, last_page),
        callback=callback
    )


@router.callback_query(calls.ChatPage.filter())
async def callback_chat_page(callback: CallbackQuery, callback_data: calls.ChatPage, state: FSMContext):
    last_page = 0
    try:
        await state.set_state(None)
        await throw_float_message(state, callback.message, "⌛️", callback=callback)

        chat_id = callback_data.id
        await state.update_data(chat_id=chat_id)
        
        data = await state.get_data()
        last_page = data.get("last_page", 0)

        chats = data.get("chats") or []
        _chat = next((c for c in chats if c.id == chat_id), None)

        from plbot.playerokbot import get_playerok_bot as plbot
        acc = pl_client()
        
        chat = await pl_call(acc.get_chat, chat_id)
        msg_lst = await pl_call(acc.get_chat_messages, chat.id, count=12)
        msgs = [msg for msg in msg_lst.items if msg][::-1]
        if msgs: # в пустом чате последнего сообщения нет
            chat.last_message = msgs[-1]
        if _chat:
            chats[chats.index(_chat)] = chat

        await state.update_data(chats=chats, chat=chat)
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.chat_text(chat, msgs),
            reply_markup=templ.chat_kb(chat, last_page),
            callback=callback
        )
    except Exception as e:
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.chat_float_text(e),
            reply_markup=templ.back_kb(calls.ChatsPagination(page=last_page).pack()),
            callback=callback
        )


@router.callback_query(calls.DealPage.filter())
async def callback_deal_page(callback: CallbackQuery, callback_data: calls.DealPage, state: FSMContext):
    try:
        await state.set_state(None)
        await throw_float_message(state, callback.message, "⌛️", callback=callback)
        
        deal_id = callback_data.id
        await state.update_data(deal_id=deal_id)
        
        data = await state.get_data()
        last_page = data.get("last_page", 0)

        deals = data.get("deals") or []
        _deal = next((c for c in deals if c.id == deal_id), None)

        from plbot.playerokbot import get_playerok_bot as plbot
        acc = pl_client()
        
        deal = await pl_call(acc.get_deal, deal_id)
        if _deal:
            deals[deals.index(_deal)] = deal

        await state.update_data(deals=deals, deal=deal)
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.deal_text(deal),
            reply_markup=templ.deal_kb(deal, last_page),
            callback=callback
        )
    except Exception as e:
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.deal_float_text(e),
            reply_markup=templ.back_kb(calls.DealsPagination(page=last_page).pack()),
            callback=callback
        )


@router.callback_query(calls.ItemPage.filter())
async def callback_item_page(callback: CallbackQuery, callback_data: calls.ItemPage, state: FSMContext):
    try:
        await state.set_state(None)
        await throw_float_message(state, callback.message, "⌛️", callback=callback)
        
        item_id = callback_data.id
        await state.update_data(item_id=item_id)
        
        data = await state.get_data()
        last_page = data.get("last_page", 0)

        items = data.get("items") or []
        _item = next((c for c in items if c.id == item_id), None)

        from plbot.playerokbot import get_playerok_bot as plbot
        acc = pl_client()
        
        item = await pl_call(acc.get_item, item_id)
        if item is None:
            raise Exception("❌ Товар не найден — возможно, он уже удалён")
        if _item:
            items[items.index(_item)] = item

        await state.update_data(items=items, item=item)
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.item_text(item),
            reply_markup=templ.item_kb(item, last_page),
            callback=callback
        )
    except Exception as e:
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.item_float_text(e),
            reply_markup=templ.back_kb(calls.ItemsPagination(page=last_page).pack()),
            callback=callback
        )


@router.callback_query(calls.TransactionPage.filter())
async def callback_transaction_page(callback: CallbackQuery, callback_data: calls.TransactionPage, state: FSMContext):
    last_page = 0
    try:
        await state.set_state(None)
        await throw_float_message(state, callback.message, "⌛️", callback=callback)
        
        trans_id = callback_data.id
        await state.update_data(transaction_id=trans_id)
        
        data = await state.get_data()
        last_page = data.get("last_page", 0)

        transes = data.get("transactions") or []
        trans = next((c for c in transes if c.id == trans_id), None)
        if trans is None: # открыли из уведомления — списка ещё нет или в нём нет этой транзакции
            transes = (await pl_call(pl_client().get_transactions)).items
            trans = next((c for c in transes if c.id == trans_id), None)
        if trans is None:
            raise Exception("❌ Транзакция не найдена среди последних — откройте её из списка транзакций")

        await state.update_data(transaction=trans)
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.transaction_text(trans),
            reply_markup=templ.transaction_kb(trans, last_page),
            callback=callback
        )
    except Exception as e:
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.transaction_float_text(e),
            reply_markup=templ.back_kb(calls.TransactionsPagination(page=last_page).pack()),
            callback=callback
        )


@router.callback_query(calls.ReviewPage.filter())
async def callback_review_page(callback: CallbackQuery, callback_data: calls.ReviewPage, state: FSMContext):
    last_page = 0
    try:
        await state.set_state(None)
        await throw_float_message(state, callback.message, "⌛️", callback=callback)
        
        review_id = callback_data.id
        await state.update_data(review_id=review_id)
        
        data = await state.get_data()
        last_page = data.get("last_page", 0)

        reviews = data.get("reviews") or []
        review = next((c for c in reviews if c.id == review_id), None)
        if review is None:
            reviews = (await pl_call(pl_client().get_my_reviews)).items
            review = next((c for c in reviews if c.id == review_id), None)
        if review is None:
            raise Exception("❌ Отзыв не найден среди последних — откройте его из списка отзывов")

        await state.update_data(review=review)
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.review_text(review),
            reply_markup=templ.review_kb(review, last_page),
            callback=callback
        )
    except Exception as e:
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.review_float_text(e),
            reply_markup=templ.back_kb(calls.ReviewsPagination(page=last_page).pack()),
            callback=callback
        )


@router.callback_query(calls.ReleasePage.filter())
async def callback_release_page(callback: CallbackQuery, callback_data: calls.ReleasePage, state: FSMContext):
    await state.set_state(None)

    from updater import get_cached_releases

    index = callback_data.index
    data = await state.get_data()
    last_page = data.get("rel_last_page", 0)

    try:
        releases = await asyncio.to_thread(get_cached_releases)
        release = releases[index]
    except Exception as e:
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.release_float_text(e),
            reply_markup=templ.back_kb(calls.ReleasesPagination(page=last_page).pack()),
            callback=callback
        )
        return

    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.release_text(release),
        reply_markup=templ.release_kb(last_page),
        callback=callback
    )
