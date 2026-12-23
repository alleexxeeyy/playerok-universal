from aiogram import F, Router
from aiogram.types import CallbackQuery
from aiogram.fsm.context import FSMContext

from settings import Settings as sett
from utils import escape_html, binding_links

from core.text import esc, display_proxy

from .. import templates as templ
from .. import callback_datas as calls
from .. import states as states
from ..helpful import throw_float_message, answer_callback
from utils import cookies_closed, works_by_api_key
from .navigation import *
from .pagination import *


router = Router()


@router.callback_query(calls.EnterFastReplyText.filter())
async def callback_enter_fast_reply_text(callback: CallbackQuery, callback_data: calls.EnterFastReplyText, state: FSMContext):
    await state.set_state(None)
    
    index = callback_data.index
    await state.update_data(fast_reply_index=index)

    data = await state.get_data()
    last_page = data.get("last_page", 0)

    fast_replies = sett.get("fast_replies")
    text = fast_replies[index]
    
    await state.set_state(states.SettingsStates.waiting_for_fast_reply_text)
    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.fast_replies_float_text(
            f"💬 Введите новый <b>текст сообщения</b> быстрого ответа:"
            f"\n\n・ <b>Текущий:</b> <blockquote>{esc(text)}</blockquote>"
        ),
        reply_markup=templ.back_kb(calls.FastRepliesPagination(page=last_page).pack()),
        callback=callback
    )


@router.callback_query(F.data == "enter_new_fast_reply_text")
async def callback_enter_new_fast_reply_text(callback: CallbackQuery, state: FSMContext):
    await state.set_state(states.SettingsStates.waiting_for_new_fast_reply_text)

    data = await state.get_data()
    last_page = data.get("last_page", 0)

    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.new_fast_reply_text(
            f"💬 Введите <b>текст сообщения</b> быстрого ответа:"
        ),
        reply_markup=templ.back_kb(calls.FastRepliesPagination(page=last_page).pack()),
        callback=callback
    )


@router.callback_query(F.data == "enter_chat_answer_message")
async def callback_enter_chat_answer_message(callback: CallbackQuery, state: FSMContext):
    await state.set_state(states.ActionsStates.waiting_for_chat_answer_message)

    data = await state.get_data()
    chat = data.get("chat")

    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.chat_float_text(
            chat,
            f"💬 Введите <b>текст сообщения</b> для ответа:"
            f"\n\n🖼️ Вы также можете отправить <b>изображения</b>"
        ),
        reply_markup=templ.back_kb(calls.ChatPage(id=chat.id).pack()),
        callback=callback
    )


@router.callback_query(F.data.in_({"enter_api_key", "remind_api_key"}))
async def callback_enter_api_key(callback: CallbackQuery, state: FSMContext):
    await state.set_state(states.SettingsStates.waiting_for_api_key)
    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.auth_float_text(f"🔑 Отправьте <b>API-ключ</b> Playerok\n{templ.api_key_guide()}"),
        reply_markup=templ.back_kb(calls.MenuNavigation(to="auth").pack()),
        callback=callback
    )


@router.callback_query(F.data == "session_api_key")
async def callback_session_api_key(callback: CallbackQuery, state: FSMContext):
    from core.access import is_signed
    if not is_signed(callback.from_user.id):
        return await answer_callback(callback.bot, callback)

    await state.set_state(states.SettingsStates.waiting_for_session_api_key)
    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.setup_api_key_text(),
        reply_markup=templ.session_cookies_kb(),
        callback=callback
    )


@router.callback_query(F.data == "enter_cookies")
async def callback_enter_cookies(callback: CallbackQuery, state: FSMContext):
    await state.set_state(states.SettingsStates.waiting_for_cookies)
    
    config = sett.get("config")
    cookies = config["playerok"]["api"]["cookies"]
    cookies = cookies[:30] + "*" * 10 if cookies else "❌ Не задано" # целиком куки — это доступ к аккаунту
    
    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.auth_float_text(
            f"🍪 Введите новые <b>Cookie-данные</b> вашего аккаунта:"
            f"\n\n・ <b>Текущие:</b> <blockquote>{cookies}</blockquote>"
        ),
        reply_markup=templ.back_kb(calls.MenuNavigation(to="auth").pack()),
        callback=callback
    )


@router.callback_query(F.data == "session_cookies")
async def callback_session_cookies(callback: CallbackQuery, state: FSMContext):
    if cookies_closed(): # кнопка из старого уведомления
        return await callback_session_api_key(callback, state)

    from core.access import is_signed
    if not is_signed(callback.from_user.id):
        return await answer_callback(callback.bot, callback)

    await state.set_state(states.SettingsStates.waiting_for_session_cookies)
    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.setup_cookies_text(),
        reply_markup=templ.session_cookies_kb(),
        callback=callback
    )


@router.callback_query(F.data == "session_cookies_cancel")
async def callback_session_cookies_cancel(callback: CallbackQuery, state: FSMContext):
    await state.set_state(None)
    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.session_ended_text(works_by_api_key()),
        reply_markup=templ.session_ended_kb(),
        callback=callback
    )


@router.callback_query(F.data == "enter_user_agent")
async def callback_enter_user_agent(callback: CallbackQuery, state: FSMContext):
    await state.set_state(states.SettingsStates.waiting_for_user_agent)
    
    config = sett.get("config")
    user_agent = config["playerok"]["api"]["user_agent"] or "❌ Не задано"
    
    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.auth_float_text(
            f"🎩 Введите новый <b>User Agent</b> вашего браузера:"
            f"\n\n・ <b>Текущее:</b> <code>{user_agent}</code>"
        ),
        reply_markup=templ.back_kb(calls.MenuNavigation(to="auth").pack()),
        callback=callback
    )


@router.callback_query(F.data == "enter_pl_proxy")
async def callback_enter_pl_proxy(callback: CallbackQuery, state: FSMContext):
    await state.set_state(states.SettingsStates.waiting_for_pl_proxy)
    
    config = sett.get("config")
    proxy = esc(display_proxy(config["playerok"]["api"]["proxy"])) or "❌ Не задано"
    
    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.conn_float_text(
            f"🌐 Введите новый <b>прокси для Playerok</b> (формат: user:pass@ip:port или ip:port):"
            f"\n\n・ <b>Текущий:</b> <code>{proxy}</code>"
        ),
        reply_markup=templ.back_kb(calls.MenuNavigation(to="conn").pack()),
        callback=callback
    )


@router.callback_query(F.data == "enter_tg_proxy")
async def callback_enter_tg_proxy(callback: CallbackQuery, state: FSMContext):
    await state.set_state(states.SettingsStates.waiting_for_tg_proxy)
    
    config = sett.get("config")
    proxy = esc(display_proxy(config["telegram"]["api"]["proxy"])) or "❌ Не задано"
    
    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.conn_float_text(
            f"🌐 Введите новый <b>прокси для Telegram</b> (формат: user:pass@ip:port или ip:port):"
            f"\n\n・ <b>Текущий:</b> <code>{proxy}</code>"
        ),
        reply_markup=templ.back_kb(calls.MenuNavigation(to="conn").pack()),
        callback=callback
    )


@router.callback_query(F.data == "enter_requests_timeout")
async def callback_enter_requests_timeout(callback: CallbackQuery, state: FSMContext):
    await state.set_state(states.SettingsStates.waiting_for_requests_timeout)
    
    config = sett.get("config")
    requests_timeout = config["playerok"]["api"]["requests_timeout"] or "❌ Не задано"
    
    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.conn_float_text(
            f"📶 Введите новый <b>таймаут подключения</b> (в секундах):"
            f"\n\n・ <b>Текущее:</b> <code>{requests_timeout}</code> сек."
        ),
        reply_markup=templ.back_kb(calls.MenuNavigation(to="conn").pack()),
        callback=callback
    )


@router.callback_query(F.data == "enter_watermark_value")
async def callback_enter_watermark_value(callback: CallbackQuery, state: FSMContext):
    await state.set_state(states.SettingsStates.waiting_for_watermark_value)
    
    config = sett.get("config")
    watermark_value = config["playerok"]["watermark"]["value"] or "❌ Не задано"
    
    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.other_float_text(
            f"🏷️©️ Введите новый <b>текст водяного знака</b> под сообщениями:"
            f"\n\n・ <b>Текущее:</b> <code>{watermark_value}</code>"
        ),
        reply_markup=templ.back_kb(calls.MenuNavigation(to="other").pack()),
        callback=callback
    )


@router.callback_query(F.data == "enter_new_included_restore_items")
async def callback_enter_new_included_restore_items(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    last_page = data.get("last_page", 0)
    
    await state.set_state(states.RestoreItemsStates.waiting_for_new_included_restore_items)
    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.new_restore_included_float_text(
            f"🔗 Отправьте <b>ссылку на товар</b>, который нужно включить в авто-восстановление "
            f"(например, <code>https://playerok.com/products/samp-akkaunt</code>):"
            f"\n\n📄 Несколько товаров — 1 строка = 1 ссылка, можно прислать <b>.txt файл</b>"
        ),
        reply_markup=templ.back_kb(calls.IncludedRestoreItemsPagination(page=last_page).pack()),
        callback=callback
    )


@router.callback_query(F.data == "enter_new_excluded_restore_items")
async def callback_enter_new_excluded_restore_items(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    last_page = data.get("last_page", 0)
    
    await state.set_state(states.RestoreItemsStates.waiting_for_new_excluded_restore_items)
    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.new_restore_excluded_float_text(
            f"🔗 Отправьте <b>ссылку на товар</b>, который нужно исключить из авто-восстановления "
            f"(например, <code>https://playerok.com/products/samp-akkaunt</code>):"
            f"\n\n📄 Несколько товаров — 1 строка = 1 ссылка, можно прислать <b>.txt файл</b>"
        ),
        reply_markup=templ.back_kb(calls.ExcludedRestoreItemsPagination(page=last_page).pack()),
        callback=callback
    )


@router.callback_query(F.data == "enter_new_included_complete_deal_items")
async def callback_enter_new_included_complete_deal_items(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    last_page = data.get("last_page", 0)
    
    await state.set_state(states.CompleteDealsStates.waiting_for_new_included_complete_deal_items)
    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.new_complete_included_float_text(
            f"🔗 Отправьте <b>ссылку на товар</b>, сделку по которому нужно включить в авто-подтверждение "
            f"(например, <code>https://playerok.com/products/samp-akkaunt</code>):"
            f"\n\n📄 Несколько товаров — 1 строка = 1 ссылка, можно прислать <b>.txt файл</b>"
        ),
        reply_markup=templ.back_kb(calls.IncludedCompleteDealsPagination(page=last_page).pack()),
        callback=callback
    )


@router.callback_query(F.data == "enter_new_excluded_complete_deal_items")
async def callback_enter_new_excluded_complete_deal_items(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    last_page = data.get("last_page", 0)
    
    await state.set_state(states.CompleteDealsStates.waiting_for_new_excluded_complete_deal_items)
    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.new_complete_excluded_float_text(
            f"🔗 Отправьте <b>ссылку на товар</b>, сделку по которому нужно исключить из авто-подтверждения "
            f"(например, <code>https://playerok.com/products/samp-akkaunt</code>):"
            f"\n\n📄 Несколько товаров — 1 строка = 1 ссылка, можно прислать <b>.txt файл</b>"
        ),
        reply_markup=templ.back_kb(calls.ExcludedCompleteDealsPagination(page=last_page).pack()),
        callback=callback
    )


@router.callback_query(F.data == "enter_auto_bump_items_interval")
async def callback_enter_auto_bump_items_interval(callback: CallbackQuery, state: FSMContext):
    await state.set_state(states.BumpItemsStates.waiting_for_bump_items_interval)
    
    config = sett.get("config")
    interval = config["playerok"]["auto_bump_items"]["interval"]
    
    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.bump_float_text(
            f"⏰ Введите <b>интервал поднятия товаров</b>:"
            f"\n\n・ <b>Текущее:</b> <code>{interval}</code> сек."
        ),
        reply_markup=templ.back_kb(calls.MenuNavigation(to="bump").pack()),
        callback=callback
    )


@router.callback_query(F.data == "enter_auto_bump_items_position")
async def callback_enter_auto_bump_items_position(callback: CallbackQuery, state: FSMContext):
    await state.set_state(states.BumpItemsStates.waiting_for_bump_items_position)

    config = sett.get("config")
    position = config["playerok"]["auto_bump_items"]["position"]

    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.bump_float_text(
            f"📊 Введите <b>позицию, выйдя за которую товар будет подниматься</b>:"
            f"\n\n・ <b>Текущее:</b> <code>{position}</code>"
        ),
        reply_markup=templ.back_kb(calls.MenuNavigation(to="bump").pack()),
        callback=callback
    )


@router.callback_query(F.data == "enter_auto_bump_items_cooldown")
async def callback_enter_auto_bump_items_cooldown(callback: CallbackQuery, state: FSMContext):
    await state.set_state(states.BumpItemsStates.waiting_for_bump_items_cooldown)

    config = sett.get("config")
    cooldown = config["playerok"]["auto_bump_items"]["cooldown"]

    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.bump_float_text(
            f"🕒 Введите <b>кулдаун поднятия одного товара</b>:"
            f"\n\n・ <b>Текущее:</b> <code>{cooldown}</code> сек."
        ),
        reply_markup=templ.back_kb(calls.MenuNavigation(to="bump").pack()),
        callback=callback
    )


@router.callback_query(F.data == "enter_auto_bump_items_night_interval")
async def callback_enter_auto_bump_items_night_interval(callback: CallbackQuery, state: FSMContext):
    await state.set_state(states.BumpItemsStates.waiting_for_bump_items_night_interval)

    config = sett.get("config")
    interval = config["playerok"]["auto_bump_items"]["night"]["interval"]

    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.bump_float_text(
            f"⏰ Введите <b>интервал поднятия товаров ночью</b>:"
            f"\n\n・ <b>Текущее:</b> <code>{interval}</code> сек."
        ),
        reply_markup=templ.back_kb(calls.MenuNavigation(to="bump").pack()),
        callback=callback
    )


@router.callback_query(F.data == "enter_auto_bump_items_night_position")
async def callback_enter_auto_bump_items_night_position(callback: CallbackQuery, state: FSMContext):
    await state.set_state(states.BumpItemsStates.waiting_for_bump_items_night_position)

    config = sett.get("config")
    position = config["playerok"]["auto_bump_items"]["night"]["position"]

    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.bump_float_text(
            f"📊 Введите <b>позицию, выйдя за которую товар будет подниматься ночью</b>:"
            f"\n\n・ <b>Текущее:</b> <code>{position}</code>"
        ),
        reply_markup=templ.back_kb(calls.MenuNavigation(to="bump").pack()),
        callback=callback
    )


@router.callback_query(F.data == "enter_auto_bump_items_night_time_from")
async def callback_enter_auto_bump_items_night_time_from(callback: CallbackQuery, state: FSMContext):
    await state.set_state(states.BumpItemsStates.waiting_for_bump_items_night_time_from)

    config = sett.get("config")
    time_from = config["playerok"]["auto_bump_items"]["night"]["time_from"]

    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.bump_float_text(
            f"🕓 Введите <b>время начала ночи</b> в формате <code>ЧЧ:ММ</code> (например, <code>23:00</code>):"
            f"\n\n・ <b>Текущее:</b> <code>{time_from}</code>"
        ),
        reply_markup=templ.back_kb(calls.MenuNavigation(to="bump").pack()),
        callback=callback
    )


@router.callback_query(F.data == "enter_auto_bump_items_night_time_to")
async def callback_enter_auto_bump_items_night_time_to(callback: CallbackQuery, state: FSMContext):
    await state.set_state(states.BumpItemsStates.waiting_for_bump_items_night_time_to)

    config = sett.get("config")
    time_to = config["playerok"]["auto_bump_items"]["night"]["time_to"]

    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.bump_float_text(
            f"🕗 Введите <b>время конца ночи</b> в формате <code>ЧЧ:ММ</code> (например, <code>08:00</code>):"
            f"\n\n・ <b>Текущее:</b> <code>{time_to}</code>"
        ),
        reply_markup=templ.back_kb(calls.MenuNavigation(to="bump").pack()),
        callback=callback
    )


@router.callback_query(F.data == "enter_new_included_bump_items")
async def callback_enter_new_included_bump_items(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    last_page = data.get("last_page", 0)
    
    await state.set_state(states.BumpItemsStates.waiting_for_new_included_bump_items)
    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.new_bump_included_float_text(
            f"🔗 Отправьте <b>ссылку на товар</b>, который нужно включить в авто-поднятие "
            f"(например, <code>https://playerok.com/products/samp-akkaunt</code>):"
            f"\n\n📄 Несколько товаров — 1 строка = 1 ссылка, можно прислать <b>.txt файл</b>"
        ),
        reply_markup=templ.back_kb(calls.IncludedBumpItemsPagination(page=last_page).pack()),
        callback=callback
    )


@router.callback_query(F.data == "enter_new_excluded_bump_items")
async def callback_enter_new_excluded_bump_items(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    last_page = data.get("last_page", 0)
    
    await state.set_state(states.BumpItemsStates.waiting_for_new_excluded_bump_items)
    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.new_bump_excluded_float_text(
            f"🔗 Отправьте <b>ссылку на товар</b>, который нужно исключить из авто-поднятия "
            f"(например, <code>https://playerok.com/products/samp-akkaunt</code>):"
            f"\n\n📄 Несколько товаров — 1 строка = 1 ссылка, можно прислать <b>.txt файл</b>"
        ),
        reply_markup=templ.back_kb(calls.ExcludedBumpItemsPagination(page=last_page).pack()),
        callback=callback
    )


@router.callback_query(F.data == "enter_new_custom_command")
async def callback_enter_new_custom_command(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    last_page = data.get("last_page", 0)
    
    await state.set_state(states.CustomCommandsStates.waiting_for_new_custom_command)
    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.new_comm_float_text(f"⌨️ Введите <b>новую команду</b> (например, <code>!тест</code>):"),
        reply_markup=templ.back_kb(calls.CustomCommandsPagination(page=last_page).pack()),
        callback=callback
    )


@router.callback_query(F.data == "enter_new_blacklist_user")
async def callback_enter_new_blacklist_user(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    last_page = data.get("last_page", 0)
    await state.set_state(states.BlacklistStates.waiting_for_new_blacklist_username)
    await throw_float_message(
        state=state, 
        message=callback.message, 
        text=templ.new_blacklist_user_float_text(
            "👤 Введите <b>никнейм покупателя</b>, которого нужно добавить в чёрный список:"
        ), 
        reply_markup=templ.back_kb(calls.BlacklistPagination(page=last_page).pack()),
        callback=callback
    )


@router.callback_query(F.data == "enter_custom_command_answer")
async def callback_enter_custom_command_answer(callback: CallbackQuery, state: FSMContext):
    try:
        await state.set_state(None)

        data = await state.get_data()
        last_page = data.get("last_page", 0)
        
        command = data.get("custom_command")
        if not command:
            return await callback_custom_commands_pagination(
                callback, calls.CustomCommandsPagination(page=last_page), state
            )
        
        await state.set_state(states.CustomCommandsStates.waiting_for_custom_command_answer)
        custom_commands = sett.get("custom_commands")
        custom_command_answer = esc("\n".join(custom_commands[command])) or "❌ Не задано"
        
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.comm_page_float_text(
                f"💬 Введите новый <b>текст ответа</b> команды <code>{esc(command)}</code>:"
                f"\n\n・ <b>Текущее:</b> <blockquote>{custom_command_answer}</blockquote>"
            ),
            reply_markup=templ.back_kb(templ.command_page_cb(command)),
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


@router.callback_query(F.data == "enter_new_auto_delivery_items")
async def callback_enter_new_auto_delivery_items(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    last_page = data.get("last_page", 0)
    
    await state.set_state(states.AutoDeliveriesStates.waiting_for_new_auto_delivery_items)
    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.new_deliv_float_text(
            f"🔗 Отправьте <b>ссылку на товар</b>, на который нужно добавить авто-выдачу "
            f"(например, <code>https://playerok.com/products/telegram-podpischiki</code>):"
            f"\n\n📄 Несколько товаров — 1 строка = 1 ссылка, можно прислать <b>.txt файл</b>"
        ),
        reply_markup=templ.back_kb(calls.AutoDeliveriesPagination(page=last_page).pack()),
        callback=callback
    )


@router.callback_query(F.data == "enter_auto_delivery_items")
async def callback_enter_auto_delivery_items(callback: CallbackQuery, state: FSMContext):
    try:
        data = await state.get_data()
        last_page = data.get("last_page", 0)
        
        index = data.get("auto_delivery_index")
        if index is None:
            return await callback_auto_deliveries_pagination(
                callback, calls.AutoDeliveriesPagination(page=last_page), state
            )
        
        await state.set_state(states.AutoDeliveriesStates.waiting_for_auto_delivery_items)
        auto_deliveries = sett.get("auto_deliveries")
        current = binding_links(auto_deliveries[index])
        
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.deliv_page_float_text(
                f"🔗 Отправьте <b>ссылки на товары</b>, на которые нужно повесить эту авто-выдачу:"
                f"\n\n📄 1 строка = 1 ссылка, можно прислать <b>.txt файл</b>"
                f"\n\n・ <b>Текущее:</b> {current}"
            ),
            reply_markup=templ.back_kb(calls.AutoDeliveryPage(index=index).pack()),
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


@router.callback_query(F.data == "enter_auto_delivery_message")
async def callback_enter_auto_delivery_message(callback: CallbackQuery, state: FSMContext):
    try:
        data = await state.get_data()
        last_page = data.get("last_page", 0)
        
        index = data.get("auto_delivery_index")
        if index is None:
            return await callback_auto_deliveries_pagination(
                callback, calls.AutoDeliveriesPagination(page=last_page), state
            )
        
        await state.set_state(states.AutoDeliveriesStates.waiting_for_auto_delivery_message)
        auto_deliveries = sett.get("auto_deliveries")
        auto_delivery_message = "\n".join(auto_deliveries[index]["message"]) or "❌ Не задано"
        
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.deliv_page_float_text(
                f"💬 Введите новое <b>сообщение</b> после покупки:"
                f"\n\n・ <b>Текущее:</b> <blockquote>{auto_delivery_message}</blockquote>"
            ),
            reply_markup=templ.back_kb(calls.AutoDeliveryPage(index=index).pack()),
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


@router.callback_query(F.data == "enter_auto_delivery_goods_add")
async def callback_enter_auto_delivery_goods_add(callback: CallbackQuery, state: FSMContext):
    try:
        data = await state.get_data()
        last_page = data.get("last_page", 0)
        
        index = data.get("auto_delivery_index")
        if index is None:
            return await callback_auto_deliveries_pagination(
                callback, calls.AutoDeliveriesPagination(page=last_page), state
            )
        
        await state.set_state(states.AutoDeliveriesStates.waiting_for_auto_delivery_goods_add)
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.new_deliv_goods_float_text(
                f"📦 Отправьте <b>товары</b> для добавления в поштучную выдачу (1 строка = 1 товар):"
                f"\n\n📄 Можно прислать <b>.txt файл</b>"
            ),
            reply_markup=templ.back_kb(calls.DelivGoodsPagination(page=last_page).pack()),
            callback=callback
        )
    except Exception as e:
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.new_deliv_goods_float_text(e),
            reply_markup=templ.back_kb(calls.DelivGoodsPagination(page=last_page).pack()),
            callback=callback
        )


@router.callback_query(F.data == "enter_new_data_replacement_items")
async def callback_enter_new_data_replacement_items(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    last_page = data.get("last_page", 0)

    await state.set_state(states.DataReplacementStates.waiting_for_new_data_replacement_items)
    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.new_data_replacement_float_text(
            f"🔗 Отправьте <b>ссылку на товар</b>, которому нужно заменять данные при восстановлении "
            f"(например, <code>https://playerok.com/products/steam-akkaunt</code>):"
            f"\n\n📄 Несколько товаров — 1 строка = 1 ссылка, можно прислать <b>.txt файл</b>"
        ),
        reply_markup=templ.back_kb(calls.DataReplacementsPagination(page=last_page).pack()),
        callback=callback
    )


@router.callback_query(F.data == "enter_data_replacement_items")
async def callback_enter_data_replacement_items(callback: CallbackQuery, state: FSMContext):
    try:
        data = await state.get_data()
        last_page = data.get("last_page", 0)

        index = data.get("data_replacement_index")
        if index is None:
            return await callback_data_replacements_pagination(
                callback, calls.DataReplacementsPagination(page=last_page), state
            )

        await state.set_state(states.DataReplacementStates.waiting_for_data_replacement_items)
        data_replacement = sett.get("data_replacement")
        current = binding_links(data_replacement[index])

        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.data_replacement_float_text(
                f"🔗 Отправьте <b>ссылки на товары</b>, которым нужно заменять данные:"
                f"\n\n📄 1 строка = 1 ссылка, можно прислать <b>.txt файл</b>"
                f"\n\n・ <b>Текущее:</b> {current}"
            ),
            reply_markup=templ.back_kb(calls.DataReplacementPage(index=index).pack()),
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


@router.callback_query(F.data == "enter_data_replacement_separator")
async def callback_enter_data_replacement_separator(callback: CallbackQuery, state: FSMContext):
    try:
        data = await state.get_data()
        last_page = data.get("last_page", 0)

        index = data.get("data_replacement_index")
        if index is None:
            return await callback_data_replacements_pagination(
                callback, calls.DataReplacementsPagination(page=last_page), state
            )

        await state.set_state(states.DataReplacementStates.waiting_for_data_replacement_separator)
        data_replacement = sett.get("data_replacement")
        separator = escape_html(data_replacement[index].get("separator") or ":")

        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.data_replacement_float_text(
                f"🔣 Введите новый <b>разделитель</b>, которым разделены значения в строке данных:"
                f"\n\n・ <b>Текущий:</b> <code>{separator}</code>"
            ),
            reply_markup=templ.back_kb(calls.DataReplacementPage(index=index).pack()),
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


@router.callback_query(F.data == "enter_data_replacement_values_add")
async def callback_enter_data_replacement_values_add(callback: CallbackQuery, state: FSMContext):
    try:
        data = await state.get_data()
        last_page = data.get("last_page", 0)
        values_page = data.get("data_replacement_values_page", 0)

        index = data.get("data_replacement_index")
        if index is None:
            return await callback_data_replacements_pagination(
                callback, calls.DataReplacementsPagination(page=last_page), state
            )

        separator = sett.get("data_replacement")[index].get("separator") or ":"
        await state.set_state(states.DataReplacementStates.waiting_for_data_replacement_values_add)
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.new_data_replacement_values_float_text(
                f"💽 Отправьте <b>данные</b> для замены (1 строка = 1 набор данных, значения разделяются "
                f"разделителем <code>{escape_html(separator)}</code>):"
                f"\n\n📄 Можно прислать <b>.txt файл</b>"
            ),
            reply_markup=templ.back_kb(calls.DataReplacementValuesPagination(page=values_page).pack()),
            callback=callback
        )
    except Exception as e:
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.new_data_replacement_values_float_text(e),
            reply_markup=templ.back_kb(calls.DataReplacementsPagination(page=last_page).pack()),
            callback=callback
        )


@router.callback_query(F.data == "enter_auto_withdrawal_interval")
async def callback_enter_auto_withdrawal_interval(callback: CallbackQuery, state: FSMContext):
    await state.set_state(None)

    config = sett.get("config")
    interval = config["playerok"]["auto_withdrawal"]["interval"]

    await state.set_state(states.SettingsStates.waiting_for_auto_withdrawal_interval)
    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.withdrawal_float_text(
            f"⏰ Введите новый <b>интервал вывода средств</b> (в секундах):"
            f"\n\n・ <b>Текущее:</b> <code>{interval}</code> сек."
        ),
        reply_markup=templ.back_kb(calls.MenuNavigation(to="withdrawal").pack()),
        callback=callback
    )


@router.callback_query(F.data == "enter_usdt_address")
async def callback_enter_usdt_address(callback: CallbackQuery, state: FSMContext):
    await state.set_state(None)

    await state.set_state(states.SettingsStates.waiting_for_usdt_address)
    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.withdrawal_usdt_float_text(
            f"💲 Введите <b>адрес кошелька</b> USDT (TRC20):"
        ),
        reply_markup=templ.back_kb(calls.MenuNavigation(to="withdrawal").pack()),
        callback=callback
    )


@router.callback_query(F.data == "enter_message_text")
async def callback_enter_message_text(callback: CallbackQuery, state: FSMContext):
    try:
        data = await state.get_data()
        last_page = data.get("last_page", 0)
        
        message_id = data.get("message_id")
        if not message_id:
            return await callback_messages_pagination(
                callback, calls.MessagesPagination(page=last_page), state
            )
        
        await state.set_state(states.MessagesStates.waiting_for_message_text)
        messages = sett.get("messages")
        mess_text = "\n".join(messages[message_id]["text"]) or "❌ Не задано"
        
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.mess_float_text(
                f"💬 Введите новый <b>текст сообщения</b> «{sett.get_message_label(message_id)}»:"
                f"\n\n・ <b>Текущее:</b> <blockquote>{escape_html(mess_text)}</blockquote>"
            ),
            reply_markup=templ.back_kb(calls.MessagePage(message_id=message_id).pack()),
            callback=callback
        )
    except Exception as e:
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.mess_float_text(e),
            reply_markup=templ.back_kb(calls.MessagePage(message_id=message_id).pack()),
            callback=callback
        )


@router.callback_query(F.data == "enter_notifications_chat_id")
async def callback_enter_notifications_chat_id(callback: CallbackQuery, state: FSMContext):
    await state.set_state(states.SettingsStates.waiting_for_notifications_chat_id)
    
    config = sett.get("config")
    chat_id = config["playerok"]["notifications"]["chat_id"] or "Текущий"
    
    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.notifications_float_text(
            f"💬 Введите новый <b>ID чата для уведомлений</b> (вы можете указать как цифровой ID, так и юзернейм чата):"
            f"\n\n・ <b>Текущий:</b> {chat_id}"
        ),
        reply_markup=templ.back_kb(calls.MenuNavigation(to="notifications").pack()),
        callback=callback
    )


@router.callback_query(F.data == "enter_logs_max_file_size")
async def callback_enter_logs_max_file_size(callback: CallbackQuery, state: FSMContext):
    await state.set_state(states.SettingsStates.waiting_for_logs_max_file_size)
    
    config = sett.get("config")
    max_file_size = config["logs"]["max_file_size"] or "❌ Не указано"
    
    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.logs_float_text(
            f"📄 Введите новый <b>максимальный размер файла логов</b> (в мегабайтах):"
            f"\n\n・ <b>Текущее:</b> <b>{max_file_size} MB</b>"
        ),
        reply_markup=templ.back_kb(calls.MenuNavigation(to="logs").pack()),
        callback=callback
    )


@router.callback_query(F.data == "enter_items_filter_game_name")
async def callback_enter_items_filter_game_name(callback: CallbackQuery, state: FSMContext):
    await state.set_state(states.ActionsStates.waiting_for_items_game_name)
    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.items_float_text("🎮 Введите <b>название игры</b> для поиска:"),
        reply_markup=templ.back_kb("items_filter"),
        callback=callback
    )


@router.callback_query(F.data == "enter_transactions_filter_min_value")
async def callback_enter_transactions_filter_min_value(callback: CallbackQuery, state: FSMContext):
    await state.set_state(states.ActionsStates.waiting_for_trans_min_value)

    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.transactions_float_text("💰 Введите <b>минимальную сумму</b> транзакций:"),
        reply_markup=templ.back_kb("transactions_filter"),
        callback=callback
    )


@router.callback_query(F.data == "enter_transactions_filter_max_value")
async def callback_enter_transactions_filter_max_value(callback: CallbackQuery, state: FSMContext):
    await state.set_state(states.ActionsStates.waiting_for_trans_max_value)
    
    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.transactions_float_text("💰 Введите <b>максимальную сумму</b> транзакций:"),
        reply_markup=templ.back_kb("transactions_filter"),
        callback=callback
    )


@router.callback_query(F.data == "enter_transactions_filter_from_date")
async def callback_enter_transactions_filter_from_date(callback: CallbackQuery, state: FSMContext):
    await state.set_state(states.ActionsStates.waiting_for_trans_from_date)
    
    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.transactions_float_text(
            "📅 Введите <b>минимальную дату</b> транзакций (формат: <code>дд.мм.гггг</code>, например: <code>01.05.2026</code>):"
        ),
        reply_markup=templ.back_kb("transactions_filter"),
        callback=callback
    )


@router.callback_query(F.data == "enter_transactions_filter_to_date")
async def callback_enter_transactions_filter_to_date(callback: CallbackQuery, state: FSMContext):
    await state.set_state(states.ActionsStates.waiting_for_trans_to_date)
    
    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.transactions_float_text(
            "📅 Введите <b>максимальную дату</b> транзакций (формат: <code>дд.мм.гггг</code>, например: <code>01.05.2026</code>):"
        ),
        reply_markup=templ.back_kb("transactions_filter"),
        callback=callback
    )


@router.callback_query(F.data == "enter_reviews_filter_game_name")
async def callback_enter_reviews_filter_game_name(callback: CallbackQuery, state: FSMContext):
    await state.set_state(states.ActionsStates.waiting_for_reviews_game_name)
    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.reviews_float_text("🎮 Введите <b>название игры</b> для поиска:"),
        reply_markup=templ.back_kb("reviews_filter"),
        callback=callback
    )


@router.callback_query(F.data == "enter_reviews_filter_min_item_price")
async def callback_enter_reviews_filter_min_value(callback: CallbackQuery, state: FSMContext):
    await state.set_state(states.ActionsStates.waiting_for_reviews_min_item_price)

    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.reviews_float_text("💰 Введите <b>минимальную цену</b> товаров:"),
        reply_markup=templ.back_kb("reviews_filter"),
        callback=callback
    )


@router.callback_query(F.data == "enter_reviews_filter_max_item_price")
async def callback_enter_reviews_filter_max_value(callback: CallbackQuery, state: FSMContext):
    await state.set_state(states.ActionsStates.waiting_for_reviews_max_item_price)
    
    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.reviews_float_text("💰 Введите <b>максимальную цену</b> товаров:"),
        reply_markup=templ.back_kb("reviews_filter"),
        callback=callback
    )


@router.callback_query(F.data == "add_signed_user_id")
async def callback_add_signed_user_id(callback: CallbackQuery, state: FSMContext):
    from core.access import is_signed
    if not is_signed(callback.from_user.id):
        return await answer_callback(callback.bot, callback)

    await state.set_state(states.SystemStates.waiting_for_signed_user_id)

    data = await state.get_data()
    last_page = data.get("last_page", 0)
    
    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.signed_users_float_text(
            "🆔 Введите <b>Telegram ID</b> человека, которому нужно открыть доступ:"
            "\n<blockquote><b>(?)</b> Свой ID человек увидит, если напишет этому боту /start.</blockquote>"
        ),
        reply_markup=templ.back_kb(calls.SignedUsersPagination(page=last_page).pack()),
        callback=callback
    )


@router.callback_query(F.data == "pick_signed_user")
async def callback_pick_signed_user(callback: CallbackQuery, state: FSMContext):
    from core.access import is_signed
    if not is_signed(callback.from_user.id):
        return await answer_callback(callback.bot, callback)

    await state.set_state(states.SystemStates.waiting_for_shared_user)
    await callback.bot.send_message(
        chat_id=callback.from_user.id,
        text=templ.pick_user_text(),
        reply_markup=templ.pick_user_kb(),
        parse_mode="HTML"
    )
    await answer_callback(callback.bot, callback)