from aiogram import Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from core import access

from .handlers import router as handlers_router
from .handlers.setup import router as setup_router
from .callback_handlers import router as callback_handlers_router
from .helpful import notify, do_auth


router = Router()
router.callback_query.filter(access.can_pass) # один рубеж на ядро и плагины: callback_data подделывается, а у удалённого юзера остаются старые меню
router.message.filter(access.can_pass)
router.include_routers(setup_router, callback_handlers_router, handlers_router) # настройка первой — в режиме настройки перехватывает остальное

denied_router = Router() # в диспетчер после router — сюда доходят только апдейты тех, кого не пустил рубеж


@denied_router.callback_query(lambda callback: not access.has_access(callback))
async def callback_denied(callback: CallbackQuery):
    await notify(callback, "⛔ Нет доступа", alert=True)


@denied_router.message(Command(*access.PUBLIC_COMMANDS), lambda message: not access.has_access(message))
async def handler_denied_command(message: Message, state: FSMContext):
    await state.set_state(None) # юзера убрали из доступа посреди ввода — застрявший стейт не должен глушить ему /start
    await do_auth(message, state)
