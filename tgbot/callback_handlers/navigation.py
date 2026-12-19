from aiogram import Router
from aiogram.types import CallbackQuery
from aiogram.fsm.context import FSMContext

from settings import Settings as sett
from data import Data as data, SYSTEM_DATA
from core.storage import StorageWriteError

from .. import templates as templ
from .. import callback_datas as calls
from ..helpful import throw_float_message, answer_callback
from ..helpful import pl_call, pl_account, pl_bot, notify


router = Router()


async def _load_withdrawal_info(state: FSMContext):
    acc = pl_account()

    config = sett.get("config")
    credentials_type = config["playerok"]["auto_withdrawal"]["credentials_type"]
    card_id = config["playerok"]["auto_withdrawal"]["card_id"]
    sbp_bank_id = config["playerok"]["auto_withdrawal"]["sbp_bank_id"]
    
    card = None
    sbp_bank = None

    try: 
        cards, crsr = [], None
        while True: # карты со всех страниц, а не только с последней
            card_list = await pl_call(acc.get_verified_cards, after_cursor=crsr)
            cards += card_list.bank_cards or []
            if not card_list.page_info.has_next_page: break
            crsr = card_list.page_info.end_cursor
        
        await state.update_data(bank_cards=cards)
        if credentials_type == "card":
            card = next((card for card in cards if card.id == card_id), None)
    except Exception: # карт нет или Playerok не ответил — раздел вывода откроется и без них
        pass

    try: 
        sbp_banks = await pl_call(acc.get_sbp_bank_members)
        await state.update_data(sbp_banks=sbp_banks)
        if credentials_type == "sbp":
            sbp_bank = next((bank for bank in sbp_banks if bank.id == sbp_bank_id), None)
    except Exception:
        pass

    return card, sbp_bank


@router.callback_query(calls.MenuSection.filter())
async def callback_menu_section(callback: CallbackQuery, callback_data: calls.MenuSection):
    if callback_data.name not in templ.MENU_SECTIONS or not hasattr(callback.message, "edit_reply_markup"):
        return await answer_callback(callback.bot, callback)

    chat_id = callback.message.chat.id
    try:
        with data.edit("menu_sections", SYSTEM_DATA) as sections:
            collapsed = set(sections.get(str(chat_id)) or []) ^ {callback_data.name}
            if collapsed:
                sections[str(chat_id)] = sorted(collapsed)
            else:
                sections.pop(str(chat_id), None)
    except StorageWriteError:
        return await callback.answer("❌ Не удалось сохранить вид меню, попробуйте ещё раз", show_alert=True)

    try:
        await callback.message.edit_reply_markup(reply_markup=templ.menu_kb(chat_id))
    except Exception:
        pass # двойное нажатие или старое меню — вид уже сохранён, покажется при следующем открытии
    await answer_callback(callback.bot, callback)


@router.callback_query(calls.MenuNavigation.filter())
async def callback_menu_navigation(callback: CallbackQuery, callback_data: calls.MenuNavigation, state: FSMContext):
    await state.set_state(None)
    to = callback_data.to

    if to == "default":
        await throw_float_message(
            state, callback.message, templ.menu_text(), templ.menu_kb(callback.message.chat.id), callback
        )
    elif to == "profile":
        try:
            await pl_call(pl_bot().refresh_account)
        except Exception as e:
            return await notify(callback, str(e), alert=True)
        await throw_float_message(
            state, callback.message, templ.profile_text(), templ.profile_kb(), callback
        )
    elif to == "logs":
        await throw_float_message(
            state, callback.message, templ.logs_text(), templ.logs_kb(), callback
        )
    elif to == "updates":
        await throw_float_message(
            state, callback.message, templ.updates_text(), templ.updates_kb(), callback
        )
    elif to == "configs":
        await throw_float_message(
            state, callback.message, templ.configs_text(), templ.configs_kb(), callback
        )

    elif to == "auth":
        await throw_float_message(
            state, callback.message, templ.auth_text(), templ.auth_kb(), callback
        )
    elif to == "conn":
        await throw_float_message(
            state, callback.message, templ.conn_text(), templ.conn_kb(), callback
        )
    elif to == "restore":
        await throw_float_message(
            state, callback.message, templ.restore_text(), templ.restore_kb(), callback
        )
    elif to == "complete":
        await throw_float_message(
            state, callback.message, templ.complete_text(), templ.complete_kb(), callback
        )
    elif to == "withdrawal":
        card, sbp_bank = await _load_withdrawal_info(state)
        await throw_float_message(
            state, callback.message, templ.withdrawal_text(card, sbp_bank), templ.withdrawal_kb(card, sbp_bank), callback
        )
    elif to == "bump":
        await throw_float_message(
            state, callback.message, templ.bump_text(), templ.bump_kb(), callback
        )
    elif to == "notifications":
        await throw_float_message(
            state, callback.message, templ.notifications_text(), templ.notifications_kb(), callback
        )
    elif to == "other":
        await throw_float_message(
            state, callback.message, templ.other_text(), templ.other_kb(), callback
        )

@router.callback_query(calls.PlaceholdersNavigation.filter())
async def callback_placeholders_navigation(callback: CallbackQuery, callback_data: calls.PlaceholdersNavigation, state: FSMContext):
    await state.set_state(None)
    
    to = callback_data.to
    by = callback_data.by

    data = await state.get_data()
    last_page = data.get("last_page", 0)
    
    await throw_float_message(
        state, callback.message, templ.plholders_text(to), templ.plholders_kb(to, by, last_page), callback
    )


@router.callback_query(calls.StatsNavigation.filter())
async def callback_stats_navigation(callback: CallbackQuery, callback_data: calls.StatsNavigation, state: FSMContext):
    await state.set_state(None)
    to = callback_data.to
    
    if to == "day":
        await throw_float_message(
            state, callback.message, templ.stats_day_text(), templ.stats_day_kb(), callback
        )
    elif to == "week":
        await throw_float_message(
            state, callback.message, templ.stats_week_text(), templ.stats_week_kb(), callback
        )
    elif to == "month":
        await throw_float_message(
            state, callback.message, templ.stats_month_text(), templ.stats_month_kb(), callback
        )
    elif to == "all":
        await throw_float_message(
            state, callback.message, templ.stats_all_text(), templ.stats_all_kb(), callback
        )