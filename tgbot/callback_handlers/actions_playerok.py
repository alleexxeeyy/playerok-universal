from aiogram import Router
from aiogram.types import CallbackQuery
from aiogram.fsm.context import FSMContext

from playerokapi.enums import ItemDealStatuses
from settings import Settings as sett

from core.text import esc

from .. import templates as templ
from .. import callback_datas as calls
from .. import states
from ..helpful import throw_float_message, notify
from ..helpful import pl_call, pl_account, claim, release, notify

from .navigation import *
from .pagination import *
from .page import *


router = Router()


@router.callback_query(calls.FastSendFastReply.filter())
async def callback_fast_send_fast_reply(callback: CallbackQuery, callback_data: calls.FastSendFastReply, state: FSMContext):
    try:
        await state.set_state(None)

        chat_id = callback_data.id
        index = callback_data.index

        fast_replies = sett.get("fast_replies")
        reply_text = fast_replies[index]

        acc = pl_account()

        await pl_call(acc.send_message, chat_id, reply_text)
        
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.do_action_text(
                f"✅ Быстрое сообщение <b>успешно отправлено</b>: <blockquote>{esc(reply_text)}</blockquote>"
            ),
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


@router.callback_query(calls.SendFastReply.filter())
async def callback_send_fast_reply(callback: CallbackQuery, callback_data: calls.SendFastReply, state: FSMContext):
    chat_id = callback_data.id
    chat = None
    try:
        await state.set_state(None)
        data = await state.get_data()

        acc = pl_account()

        index = callback_data.index
        
        chat = data.get("chat") if getattr(data.get("chat"), "id", None) == chat_id else None # только для текста ошибки

        fast_replies = sett.get("fast_replies")
        reply_text = fast_replies[index]

        await pl_call(acc.send_message, chat_id, reply_text)

        await callback_chat_page(callback, calls.ChatPage(id=chat_id), state)
    except Exception as e:
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.chat_float_text(chat, e),
            reply_markup=templ.back_kb(calls.ChatPage(id=chat_id).pack()),
            callback=callback
        )


@router.callback_query(calls.FastChangeDealStatus.filter())
async def callback_fast_change_deal_status(callback: CallbackQuery, callback_data: calls.FastChangeDealStatus, state: FSMContext):
    if not claim(("deal_status", callback_data.id)): # двойное нажатие: ответ на второе перезаписал бы успех ошибкой
        return await notify(callback, "⏳ Уже выполняется — дождитесь результата", alert=True)
    try:
        await state.set_state(None)
        
        deal_id = callback_data.id
        status_str = callback_data.st

        acc = pl_account()

        status = ItemDealStatuses.__members__.get(status_str)
        if status not in (ItemDealStatuses.SENT, ItemDealStatuses.ROLLED_BACK):
            raise Exception("❌ Неизвестное действие со сделкой")
        await throw_float_message(state, callback.message, "⌛", callback=callback) # кнопки убираем до запроса — второе нажатие ничего не сделает
        await pl_call(acc.update_deal, deal_id, status)

        if status == ItemDealStatuses.SENT:
            text = "✅ Сделка <b>успешно подтверждена</b>"
        else:
            text = "✅ По сделке <b>успешно оформлен возврат</b>"

        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.do_action_text(text),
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
    finally:
        release(("deal_status", callback_data.id))


@router.callback_query(calls.ChangeDealStatus.filter())
async def callback_change_deal_status(callback: CallbackQuery, callback_data: calls.ChangeDealStatus, state: FSMContext):
    await state.set_state(None)
    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.deal_float_text(templ.deal_status_confirm_text(callback_data.st)),
        reply_markup=templ.confirm_kb(
            calls.ApplyDealStatus(id=callback_data.id, st=callback_data.st).pack(),
            calls.DealPage(id=callback_data.id).pack()
        ),
        callback=callback
    )


@router.callback_query(calls.ApplyDealStatus.filter())
async def callback_apply_deal_status(callback: CallbackQuery, callback_data: calls.ApplyDealStatus, state: FSMContext):
    if not claim(("deal_status", callback_data.id)): # двойное нажатие: ответ на второе перезаписал бы успех ошибкой
        return await notify(callback, "⏳ Уже выполняется — дождитесь результата", alert=True)
    try:
        await state.set_state(None)
        status = ItemDealStatuses.__members__.get(callback_data.st)
        if status not in (ItemDealStatuses.SENT, ItemDealStatuses.ROLLED_BACK, ItemDealStatuses.CONFIRMED):
            raise Exception("❌ Неизвестное действие со сделкой")
        await throw_float_message(state, callback.message, "⌛", callback=callback) # кнопки убираем до запроса — второе нажатие ничего не сделает
        await pl_call(pl_account().update_deal, callback_data.id, status)
        await callback_deal_page(callback, calls.DealPage(id=callback_data.id), state)
    except Exception as e:
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.deal_float_text(e),
            reply_markup=templ.back_kb(calls.DealPage(id=callback_data.id).pack()),
            callback=callback
        )
    finally:
        release(("deal_status", callback_data.id))


@router.callback_query(calls.FastSelMessageTemplate.filter())
async def callback_fast_sel_message_template(callback: CallbackQuery, callback_data: calls.FastSelMessageTemplate, state: FSMContext):
    await state.set_state(states.ActionsStates.waiting_for_fast_problem_description)
    data = await state.get_data()

    mt_id = callback_data.id
    mt = next((mt for mt in data.get("mts") or [] if mt.id == mt_id), None)
    if mt is None:
        await state.set_state(None)
        return await notify(callback, "🔄 Список категорий устарел — нажмите «⚠️ Проблема» в уведомлении ещё раз", alert=True)

    mt_str = f"<b>{esc(mt.title)}</b>\n{esc(mt.text)}"
    await state.update_data(mt_id=mt_id, mt_str=mt_str)

    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.do_action_text(
            f"<b>🗂️ Категория:</b>"
            f"<blockquote>{mt_str}</blockquote>"
            f"\n\n💬 Введите <b>описание проблемы</b>:"
        ),
        reply_markup=templ.destroy_kb(),
        callback=callback
    )


@router.callback_query(calls.SelMessageTemplate.filter())
async def callback_sel_message_template(callback: CallbackQuery, callback_data: calls.SelMessageTemplate, state: FSMContext):
    await state.set_state(states.ActionsStates.waiting_for_deal_problem_description)
    data = await state.get_data()

    deal_id = data.get("deal_id")
    mt_id = callback_data.id
    mt = next((mt for mt in data.get("mts") or [] if mt.id == mt_id), None)
    if mt is None:
        await state.set_state(None)
        return await notify(callback, "🔄 Список категорий устарел — откройте сделку заново", alert=True)

    mt_str = f"<b>{esc(mt.title)}</b>\n{esc(mt.text)}"
    await state.update_data(mt_id=mt_id, mt_str=mt_str)

    await throw_float_message(
        state=state,
        message=callback.message,
        text=templ.deal_float_text(
            f"<b>🗂️ Категория:</b>"
            f"<blockquote>{mt_str}</blockquote>"
            f"\n\n💬 Введите <b>описание проблемы</b>:"
        ),
        reply_markup=templ.back_kb(calls.DealPage(id=deal_id).pack()),
        callback=callback
    )


@router.callback_query(calls.FastReportDealProblem.filter())
async def callback_fast_report_deal_problem(callback: CallbackQuery, callback_data: calls.FastReportDealProblem, state: FSMContext):
    deal_id = callback_data.id
    if not claim(("deal_problem", deal_id)): # двойное «Подтвердить» не создаст две жалобы
        return await notify(callback, "⏳ Уже выполняется — дождитесь результата", alert=True)
    problem_desc = None
    try:
        await state.set_state(None)
        data = await state.get_data()

        acc = pl_account()

        mt_id = data.get("mt_id")
        problem_desc = data.get("problem_desc")
        if not mt_id or not problem_desc:
            raise Exception("❌ Жалоба уже отправлена или меню устарело — начните заново из уведомления")
        await state.update_data(problem_desc=None)
        await throw_float_message(state, callback.message, "⌛", callback=callback)

        await pl_call(acc.report_deal_problem, deal_id, problem_desc, mt_id)

        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.do_action_text(
                f"✅ Проблема <b>успешно создана</b>"
            ),
            reply_markup=templ.destroy_kb(),
            callback=callback
        )
    except Exception as e:
        if problem_desc:
            await state.update_data(problem_desc=problem_desc) # запрос не прошёл — описание не теряем
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.do_action_text(e),
            reply_markup=templ.destroy_kb(),
            callback=callback
        )
    finally:
        release(("deal_problem", deal_id))


@router.callback_query(calls.ReportDealProblem.filter())
async def callback_report_deal_problem(callback: CallbackQuery, callback_data: calls.ReportDealProblem, state: FSMContext):
    deal_id = callback_data.id
    if not claim(("deal_problem", deal_id)):
        return await notify(callback, "⏳ Уже выполняется — дождитесь результата", alert=True)
    problem_desc = None
    try:
        await state.set_state(None)
        data = await state.get_data()

        acc = pl_account()

        mt_id = data.get("mt_id")
        problem_desc = data.get("problem_desc")
        if not mt_id or not problem_desc:
            raise Exception("❌ Жалоба уже отправлена или меню устарело — начните заново со страницы сделки")
        await state.update_data(problem_desc=None)
        await throw_float_message(state, callback.message, "⌛", callback=callback)

        await pl_call(acc.report_deal_problem, deal_id, problem_desc, mt_id)

        await callback_deal_page(
            callback, calls.DealPage(id=deal_id), state
        )
    except Exception as e:
        if problem_desc:
            await state.update_data(problem_desc=problem_desc) # запрос не прошёл — описание не теряем
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.deal_float_text(e),
            reply_markup=templ.back_kb(calls.DealPage(id=deal_id).pack()),
            callback=callback
        )
    finally:
        release(("deal_problem", deal_id))


@router.callback_query(calls.PublishItem.filter())
async def callback_publish_item(callback: CallbackQuery, callback_data: calls.PublishItem, state: FSMContext):
    if not claim(("item_paid", callback_data.id)): # платное действие: второе нажатие не должно выполнить его ещё раз
        return await notify(callback, "⏳ Уже выполняется — дождитесь результата", alert=True)
    item_id = callback_data.id
    try:
        await state.set_state(None)
        data = await state.get_data()

        status_id = data.get("item_pr_status_id")
        if not status_id or data.get("item_pr_status_item") != item_id:
            raise Exception("❌ Выберите статус ещё раз — меню устарело")
        await state.update_data(item_pr_status_id=None) # выбор одноразовый: повторное нажатие не спишет деньги второй раз
        await throw_float_message(state, callback.message, "⌛", callback=callback)

        await pl_call(pl_account().publish_item, item_id, status_id)

        await callback_item_page(
            callback, calls.ItemPage(id=item_id), state
        )
    except Exception as e:
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.item_float_text(e),
            reply_markup=templ.back_kb(calls.ItemPage(id=item_id).pack()),
            callback=callback
        )
    finally:
        release(("item_paid", callback_data.id))


@router.callback_query(calls.IncreaseItemPriority.filter())
async def callback_increase_item_priority(callback: CallbackQuery, callback_data: calls.IncreaseItemPriority, state: FSMContext):
    if not claim(("item_paid", callback_data.id)): # платное действие: второе нажатие не должно выполнить его ещё раз
        return await notify(callback, "⏳ Уже выполняется — дождитесь результата", alert=True)
    item_id = callback_data.id
    try:
        await state.set_state(None)
        data = await state.get_data()

        status_id = data.get("item_pr_status_id")
        if not status_id or data.get("item_pr_status_item") != item_id:
            raise Exception("❌ Выберите статус ещё раз — меню устарело")
        await state.update_data(item_pr_status_id=None) # выбор одноразовый: повторное нажатие не спишет деньги второй раз
        await throw_float_message(state, callback.message, "⌛", callback=callback)

        await pl_call(pl_account().increase_item_priority_status, item_id, status_id)

        await callback_item_page(
            callback, calls.ItemPage(id=item_id), state
        )
    except Exception as e:
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.item_float_text(e),
            reply_markup=templ.back_kb(calls.ItemPage(id=item_id).pack()),
            callback=callback
        )
    finally:
        release(("item_paid", callback_data.id))


@router.callback_query(calls.DeleteItem.filter())
async def callback_delete_item(callback: CallbackQuery, callback_data: calls.DeleteItem, state: FSMContext):
    item_id = callback_data.id
    if not claim(("item_delete", item_id)):
        return await notify(callback, "⏳ Уже выполняется — дождитесь результата", alert=True)
    try:
        await state.set_state(None)
        data = await state.get_data()
        last_page = data.get("last_page", 0)

        await throw_float_message(state, callback.message, "⌛") # на коллбэк отвечает тост об удалении ниже
        await pl_call(pl_account().remove_item, item_id)
        await notify(callback, "🗑️ Товар удалён")

        # в кэше списка убираем именно этот товар: в общем стейте группы мог лежать уже другой
        await state.update_data(items=[item for item in data.get("items") or [] if getattr(item, "id", None) != item_id])

        await callback_items_pagination(
            callback, calls.ItemsPagination(page=last_page), state
        )
    except Exception as e:
        await throw_float_message(
            state=state,
            message=callback.message,
            text=templ.item_float_text(e),
            reply_markup=templ.back_kb(calls.ItemPage(id=item_id).pack()),
            callback=callback
        )
    finally:
        release(("item_delete", item_id))