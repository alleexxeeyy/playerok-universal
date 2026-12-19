from aiogram import types, Router, F
from aiogram.fsm.context import FSMContext

from settings import Settings as sett

from core.text import esc

from .. import templates as templ
from .. import states
from .. import callback_datas as calls
from ..helpful import throw_float_message


router = Router()


@router.message(states.CustomCommandsStates.waiting_for_new_custom_command, F.text)
async def handler_waiting_for_new_custom_command(message: types.Message, state: FSMContext):
    try:
        await state.set_state(None)
        
        if len(message.text.strip()) <= 0 or len(message.text.strip()) >= 32:
            raise Exception("❌ Слишком короткая или длинная команда")

        data = await state.get_data()
        
        await state.update_data(new_custom_command=message.text.strip())
        await state.set_state(states.CustomCommandsStates.waiting_for_new_custom_command_answer)
        
        await throw_float_message(
            state=state,
            message=message,
            text=templ.new_comm_float_text(f"💬 Введите <b>ответ для команды</b> <code>{esc(message.text.strip())}</code>:"),
            reply_markup=templ.back_kb(calls.CustomCommandsPagination(page=data.get("last_page", 0)).pack())
        )
    except Exception as e:
        data = await state.get_data()
        await throw_float_message(
            state=state,
            message=message,
            text=templ.new_comm_float_text(e), 
            reply_markup=templ.back_kb(calls.CustomCommandsPagination(page=data.get("last_page", 0)).pack())
        )
        
        
@router.message(states.CustomCommandsStates.waiting_for_new_custom_command_answer, F.text)
async def handler_waiting_for_new_custom_command_answer(message: types.Message, state: FSMContext):
    try:
        await state.set_state(None)
        
        if len(message.text.strip()) <= 0:
            raise Exception("❌ Слишком короткий ответ")

        data = await state.get_data()
        
        await state.update_data(new_custom_command_answer=message.text.strip())
        
        cmd = data.get("new_custom_command")
        answr = message.text.strip()

        await throw_float_message(
            state=state,
            message=message,
            text=templ.new_comm_float_text(
                f"✔️ Подтвердите <b>добавление новой команды</b>:"
                f"\n\n<b>· Команда:</b> {esc(cmd)}"
                f"\n<b>· Ответ:</b> <blockquote>{esc(answr)}</blockquote>"
            ),
            reply_markup=templ.confirm_kb(confirm_cb="add_new_custom_command", cancel_cb=calls.CustomCommandsPagination(page=data.get("last_page", 0)).pack())
        )
    except Exception as e:
        data = await state.get_data()
        await throw_float_message(
            state=state,
            message=message,
            text=templ.new_comm_float_text(e), 
            reply_markup=templ.back_kb(calls.CustomCommandsPagination(page=data.get("last_page", 0)).pack())
        )


@router.message(states.CustomCommandsStates.waiting_for_custom_command_answer, F.text)
async def handler_waiting_for_custom_command_answer(message: types.Message, state: FSMContext):
    try:
        await state.set_state(None)
        
        if len(message.text.strip()) <= 0:
            raise Exception("❌ Слишком короткий текст")

        data = await state.get_data()
        
        with sett.edit("custom_commands") as custom_commands:
            custom_commands[data["custom_command"]] = message.text.strip().split('\n')
        
        await throw_float_message(
            state=state,
            message=message,
            text=templ.comm_page_float_text(f"✅ <b>Текст ответа</b> команды <code>{esc(data['custom_command'])}</code> был успешно изменён на: <blockquote>{esc(message.text.strip())}</blockquote>"),
            reply_markup=templ.back_kb(calls.CustomCommandPage(command=data["custom_command"]).pack())
        )
    except Exception as e:
        data = await state.get_data()
        await throw_float_message(
            state=state,
            message=message,
            text=templ.comm_page_float_text(e), 
            reply_markup=templ.back_kb(calls.CustomCommandPage(command=data["custom_command"]).pack())
        )