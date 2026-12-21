from aiogram import F, Router
from aiogram.types import CallbackQuery
from aiogram.fsm.context import FSMContext

from core.modules import (
    get_module_by_uuid, 
    enable_module, 
    disable_module,
    set_module_disabled
)
from settings import Settings as sett
from core.storage import StorageWriteError

from .. import templates as templ
from .. import callback_datas as calls
from .. import states as states
from ..helpful import throw_float_message, notify
from utils import piece_delivery_conflicts, piece_conflict_text
from .pagination import callback_blacklist_pagination, callback_signed_users_pagination
from ..callback_handlers.page import (
    callback_message_page,
    callback_module_page,
    callback_auto_delivery_page,
    callback_data_replacement
)
from .navigation import *
from .pagination import *


router = Router()


@router.callback_query(F.data == "switch_blacklist_auto_refund")
async def callback_switch_blacklist_auto_refund(callback: CallbackQuery, state: FSMContext):
    with sett.edit("config") as config:
        config["playerok"]["blacklist"]["auto_refund"] = not config["playerok"]["blacklist"]["auto_refund"]
    data = await state.get_data()
    return await callback_blacklist_pagination(
        callback, calls.BlacklistPagination(page=data.get("last_page", 0)), state
    )


@router.callback_query(F.data == "switch_auto_restore_items_sold")
async def callback_switch_auto_restore_items_sold(callback: CallbackQuery, state: FSMContext):
    with sett.edit("config") as config:
        config["playerok"]["auto_restore_items"]["sold"] = not config["playerok"]["auto_restore_items"]["sold"]

    return await callback_menu_navigation(
        callback, calls.MenuNavigation(to="restore"), state
    )


@router.callback_query(F.data == "switch_auto_restore_items_expired")
async def callback_switch_auto_restore_items_expired(callback: CallbackQuery, state: FSMContext):
    with sett.edit("config") as config:
        config["playerok"]["auto_restore_items"]["expired"] = not config["playerok"]["auto_restore_items"]["expired"]

    return await callback_menu_navigation(
        callback, calls.MenuNavigation(to="restore"), state
    )


@router.callback_query(F.data == "switch_auto_restore_items_all")
async def callback_switch_auto_restore_items_all(callback: CallbackQuery, state: FSMContext):
    with sett.edit("config") as config:
        config["playerok"]["auto_restore_items"]["all"] = not config["playerok"]["auto_restore_items"]["all"]

    return await callback_menu_navigation(
        callback, calls.MenuNavigation(to="restore"), state
    )


@router.callback_query(F.data == "switch_auto_restore_items_free")
async def callback_switch_auto_restore_items_free(callback: CallbackQuery, state: FSMContext):
    with sett.edit("config") as config:
        config["playerok"]["auto_restore_items"]["free"] = not config["playerok"]["auto_restore_items"]["free"]

    return await callback_menu_navigation(
        callback, calls.MenuNavigation(to="restore"), state
    )


@router.callback_query(F.data == "switch_auto_restore_items_premium")
async def callback_switch_auto_restore_items_premium(callback: CallbackQuery, state: FSMContext):
    with sett.edit("config") as config:
        config["playerok"]["auto_restore_items"]["premium"] = not config["playerok"]["auto_restore_items"]["premium"]

    return await callback_menu_navigation(
        callback, calls.MenuNavigation(to="restore"), state
    )


@router.callback_query(F.data == "switch_auto_restore_items_publish_status")
async def callback_switch_auto_restore_items_publish_status(callback: CallbackQuery, state: FSMContext):
    statuses = list(templ.PUBLISH_STATUSES.keys())

    with sett.edit("config") as config:
        current = config["playerok"]["auto_restore_items"]["publish_status"]
        index = statuses.index(current) if current in statuses else statuses.index("last")
        new_status = statuses[(index + 1) % len(statuses)]
        config["playerok"]["auto_restore_items"]["publish_status"] = new_status

    return await callback_menu_navigation(
        callback, calls.MenuNavigation(to="restore"), state
    )


@router.callback_query(F.data == "switch_auto_restore_items_recreate")
async def callback_switch_auto_restore_items_recreate(callback: CallbackQuery, state: FSMContext):
    with sett.edit("config") as config:
        config["playerok"]["auto_restore_items"]["recreate"] = not config["playerok"]["auto_restore_items"]["recreate"]

    return await callback_menu_navigation(
        callback, calls.MenuNavigation(to="restore"), state
    )


@router.callback_query(F.data == "switch_auto_bump_items_enabled")
async def callback_switch_auto_bump_items_enabled(callback: CallbackQuery, state: FSMContext):
    with sett.edit("config") as config:
        config["playerok"]["auto_bump_items"]["enabled"] = not config["playerok"]["auto_bump_items"]["enabled"]

    return await callback_menu_navigation(
        callback, calls.MenuNavigation(to="bump"), state
    )


@router.callback_query(F.data == "switch_auto_bump_items_mode")
async def callback_switch_auto_bump_items_mode(callback: CallbackQuery, state: FSMContext):
    with sett.edit("config") as config:
        config["playerok"]["auto_bump_items"]["mode"] = (
            "interval" if config["playerok"]["auto_bump_items"]["mode"] == "position" else "position"
        )

    return await callback_menu_navigation(
        callback, calls.MenuNavigation(to="bump"), state
    )


@router.callback_query(F.data == "switch_auto_bump_items_all")
async def callback_switch_auto_bump_items_all(callback: CallbackQuery, state: FSMContext):
    with sett.edit("config") as config:
        config["playerok"]["auto_bump_items"]["all"] = not config["playerok"]["auto_bump_items"]["all"]

    return await callback_menu_navigation(
        callback, calls.MenuNavigation(to="bump"), state
    )


@router.callback_query(F.data == "switch_auto_bump_items_night_enabled")
async def callback_switch_auto_bump_items_night_enabled(callback: CallbackQuery, state: FSMContext):
    with sett.edit("config") as config:
        config["playerok"]["auto_bump_items"]["night"]["enabled"] = not config["playerok"]["auto_bump_items"]["night"]["enabled"]

    return await callback_menu_navigation(
        callback, calls.MenuNavigation(to="bump"), state
    )


@router.callback_query(F.data == "switch_read_chat_enabled")
async def callback_switch_read_chat_enabled(callback: CallbackQuery, state: FSMContext):
    with sett.edit("config") as config:
        config["playerok"]["read_chat"] = not config["playerok"]["read_chat"]

    return await callback_menu_navigation(
        callback, calls.MenuNavigation(to="other"), state
    )


@router.callback_query(F.data == "switch_auto_complete_deals_enabled")
async def callback_switch_auto_complete_deals_enabled(callback: CallbackQuery, state: FSMContext):
    with sett.edit("config") as config:
        config["playerok"]["auto_complete_deals"]["enabled"] = not config["playerok"]["auto_complete_deals"]["enabled"]

    return await callback_menu_navigation(
        callback, calls.MenuNavigation(to="complete"), state
    )


@router.callback_query(F.data == "switch_auto_complete_deals_all")
async def callback_switch_auto_complete_deals_all(callback: CallbackQuery, state: FSMContext):
    with sett.edit("config") as config:
        config["playerok"]["auto_complete_deals"]["all"] = not config["playerok"]["auto_complete_deals"]["all"]

    return await callback_menu_navigation(
        callback, calls.MenuNavigation(to="complete"), state
    )


@router.callback_query(F.data == "switch_auto_delivery_piece")
async def callback_switch_auto_delivery_piece(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    last_page = data.get("last_page", 0)
    index = data.get("auto_delivery_index")

    if index is None:
        return await callback_auto_deliveries_pagination(
            callback, calls.AutoDeliveriesPagination(page=last_page), state
        )

    conflict = None
    with sett.edit("auto_deliveries") as auto_deliveries:
        entry = auto_deliveries[index]
        conflicts = [] if entry.get("piece", False) else piece_delivery_conflicts(entry, auto_deliveries, index)
        if conflicts:
            conflict = piece_conflict_text(auto_deliveries, conflicts)
        else:
            entry["piece"] = not entry.get("piece", False)
    if conflict:
        return await notify(callback, f"❌ {conflict}", alert=True)

    return await callback_auto_delivery_page(
        callback, calls.AutoDeliveryPage(index=index), state
    )


@router.callback_query(F.data == "switch_data_replacement_enabled")
async def callback_switch_data_replacement_enabled(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    last_page = data.get("last_page", 0)
    index = data.get("data_replacement_index")

    if index is None:
        return await callback_data_replacements_pagination(
            callback, calls.DataReplacementsPagination(page=last_page), state
        )

    with sett.edit("data_replacement") as data_replacement:
        data_replacement[index]["enabled"] = not data_replacement[index].get("enabled", False)

    return await callback_data_replacement(
        callback, calls.DataReplacementPage(index=index), state
    )


@router.callback_query(F.data == "switch_auto_withdrawal_enabled")
async def callback_switch_auto_withdrawal_enabled(callback: CallbackQuery, state: FSMContext):
    with sett.edit("config") as config:
        config["playerok"]["auto_withdrawal"]["enabled"] = not config["playerok"]["auto_withdrawal"]["enabled"]

    return await callback_menu_navigation(
        callback, calls.MenuNavigation(to="withdrawal"), state
    )


@router.callback_query(F.data == "switch_watermark_enabled")
async def callback_switch_watermark_enabled(callback: CallbackQuery, state: FSMContext):
    with sett.edit("config") as config:
        config["playerok"]["watermark"]["enabled"] = not config["playerok"]["watermark"]["enabled"]

    return await callback_menu_navigation(
        callback, calls.MenuNavigation(to="other"), state
    )


@router.callback_query(F.data == "switch_notifications_enabled")
async def callback_switch_notifications_enabled(callback: CallbackQuery, state: FSMContext):
    with sett.edit("config") as config:
        config["playerok"]["notifications"]["enabled"] = not config["playerok"]["notifications"]["enabled"]

    return await callback_menu_navigation(
        callback, calls.MenuNavigation(to="notifications"), state
    )


@router.callback_query(F.data == "switch_notifications_new_user_message")
async def callback_switch_notifications_new_user_message(callback: CallbackQuery, state: FSMContext):
    with sett.edit("config") as config:
        config["playerok"]["notifications"]["events"]["new_user_message"] = not config["playerok"]["notifications"]["events"]["new_user_message"]

    return await callback_menu_navigation(
        callback, calls.MenuNavigation(to="notifications"), state
    )


@router.callback_query(F.data == "switch_notifications_new_system_message")
async def callback_switch_notifications_new_system_message(callback: CallbackQuery, state: FSMContext):
    with sett.edit("config") as config:
        config["playerok"]["notifications"]["events"]["new_system_message"] = not config["playerok"]["notifications"]["events"]["new_system_message"]

    return await callback_menu_navigation(
        callback, calls.MenuNavigation(to="notifications"), state
    )


@router.callback_query(F.data == "switch_notifications_new_deal")
async def callback_switch_notifications_new_deal(callback: CallbackQuery, state: FSMContext):
    with sett.edit("config") as config:
        config["playerok"]["notifications"]["events"]["new_deal"] = not config["playerok"]["notifications"]["events"]["new_deal"]

    return await callback_menu_navigation(
        callback, calls.MenuNavigation(to="notifications"), state
    )


@router.callback_query(F.data == "switch_notifications_new_review")
async def callback_switch_notifications_new_review(callback: CallbackQuery, state: FSMContext):
    with sett.edit("config") as config:
        config["playerok"]["notifications"]["events"]["new_review"] = not config["playerok"]["notifications"]["events"]["new_review"]

    return await callback_menu_navigation(
        callback, calls.MenuNavigation(to="notifications"), state
    )


@router.callback_query(F.data == "switch_notifications_new_problem")
async def callback_switch_notifications_new_problem(callback: CallbackQuery, state: FSMContext):
    with sett.edit("config") as config:
        config["playerok"]["notifications"]["events"]["new_problem"] = not config["playerok"]["notifications"]["events"]["new_problem"]

    return await callback_menu_navigation(
        callback, calls.MenuNavigation(to="notifications"), state
    )


@router.callback_query(F.data == "switch_notifications_deal_status_changed")
async def callback_switch_notifications_deal_status_changed(callback: CallbackQuery, state: FSMContext):
    with sett.edit("config") as config:
        config["playerok"]["notifications"]["events"]["deal_status_changed"] = not config["playerok"]["notifications"]["events"]["deal_status_changed"]

    return await callback_menu_navigation(
        callback, calls.MenuNavigation(to="notifications"), state
    )


@router.callback_query(F.data == "switch_notifications_item_restored")
async def callback_switch_notifications_item_restored(callback: CallbackQuery, state: FSMContext):
    with sett.edit("config") as config:
        config["playerok"]["notifications"]["events"]["item_restored"] = not config["playerok"]["notifications"]["events"]["item_restored"]

    return await callback_menu_navigation(
        callback, calls.MenuNavigation(to="notifications"), state
    )


@router.callback_query(F.data == "switch_notifications_item_bumped")
async def callback_switch_notifications_item_bumped(callback: CallbackQuery, state: FSMContext):
    with sett.edit("config") as config:
        config["playerok"]["notifications"]["events"]["item_bumped"] = not config["playerok"]["notifications"]["events"]["item_bumped"]

    return await callback_menu_navigation(
        callback, calls.MenuNavigation(to="notifications"), state
    )


@router.callback_query(F.data == "switch_notifications_withdrawal_requested")
async def callback_switch_notifications_withdrawal_requested(callback: CallbackQuery, state: FSMContext):
    with sett.edit("config") as config:
        config["playerok"]["notifications"]["events"]["withdrawal_requested"] = not config["playerok"]["notifications"]["events"]["withdrawal_requested"]

    return await callback_menu_navigation(
        callback, calls.MenuNavigation(to="notifications"), state
    )


@router.callback_query(F.data == "switch_updates_auto_update")
async def callback_switch_updates_auto_update(callback: CallbackQuery, state: FSMContext):
    with sett.edit("config") as config:
        config["updates"]["auto_update"] = not config["updates"]["auto_update"]

    return await callback_menu_navigation(
        callback, calls.MenuNavigation(to="updates"), state
    )


@router.callback_query(F.data.in_({"enable_access_requests", "disable_access_requests"}))
async def callback_switch_access_requests(callback: CallbackQuery, state: FSMContext):
    from core import access

    await state.set_state(None)
    try:
        access.set_requests_enabled(callback.data == "enable_access_requests")
    except StorageWriteError:
        return await notify(callback, "❌ Не удалось сохранить настройку — файл конфига недоступен для записи", alert=True)
    last_page = (await state.get_data()).get("last_page", 0)
    return await callback_signed_users_pagination(
        callback, calls.SignedUsersPagination(page=last_page), state
    )


@router.callback_query(F.data == "switch_updates_notify")
async def callback_switch_updates_notify(callback: CallbackQuery, state: FSMContext):
    with sett.edit("config") as config:
        config["updates"]["notify"] = not config["updates"]["notify"]

    return await callback_menu_navigation(
        callback, calls.MenuNavigation(to="updates"), state
    )


@router.callback_query(F.data == "switch_message_enabled")
async def callback_switch_message_enabled(callback: CallbackQuery, state: FSMContext):
    try:
        data = await state.get_data()
        last_page = data.get("last_page", 0)
        
        message_id = data.get("message_id")
        if not message_id:
            return await callback_messages_pagination(
                callback, calls.MessagesPagination(page=last_page), state
            )
        
        with sett.edit("messages") as messages:
            messages[message_id]["enabled"] = not messages[message_id]["enabled"]

        return await callback_message_page(
            callback, calls.MessagePage(message_id=message_id), state
        )
    except Exception as e:
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.mess_float_text(e),
            reply_markup=templ.back_kb(calls.MessagesPagination(page=last_page).pack()),
            callback=callback
        )


@router.callback_query(F.data == "switch_module_enabled")
async def callback_switch_module_enabled(callback: CallbackQuery, state: FSMContext):
    try:
        data = await state.get_data()
        last_page = data.get("last_page", 0)
        
        module_uuid = data.get("module_uuid")
        module = get_module_by_uuid(module_uuid)
        if not all((module_uuid, module)):
            return await callback_modules_pagination(
                callback, calls.ModulesPagination(page=last_page), state
            )

        if module.enabled:
            await disable_module(module_uuid)
            set_module_disabled(module._dir_name, True)
        else:
            set_module_disabled(module._dir_name, False)
            await enable_module(module_uuid)

        return await callback_module_page(
            callback, calls.ModulePage(uuid=module_uuid), state
        )
    except Exception as e:
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.module_page_float_text(e),
            reply_markup=templ.back_kb(calls.ModulesPagination(page=last_page).pack()),
            callback=callback
        )