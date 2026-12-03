from aiogram import types, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext

from tgbot.helpful import throw_float_message, do_auth

from .. import templates as templ
from ..access import has_access


router = Router()


@router.message(Command("forms"))
async def cmd_forms(message: types.Message, state: FSMContext):
    from ... import get_module
    if not has_access(message):
        return await do_auth(message, state)
    await state.set_state(None)
    if not get_module().enabled:
        return
    await throw_float_message(state, message, templ.menu_text(), templ.menu_kb())