from aiogram import Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from core import access

from .handlers import router as handlers_router
from .handlers.setup import router as setup_router
from .callback_handlers import router as callback_handlers_router
from .groups import router as groups_router
from .helpful import notify, do_auth
from . import templates as templ


class StaleMenu(BaseException): # не Exception: хендлеры ловят Exception и показали бы его как ошибку
    pass


class MenuState(FSMContext):
    # в группе стейт общий: сделка, товар, чат в нём — от последнего открытого меню, а не от того, где нажали кнопку
    def __init__(self, state: FSMContext, fresh: bool):
        super().__init__(storage=state.storage, key=state.key)
        self.fresh = fresh

    async def get_data(self):
        if not self.fresh:
            raise StaleMenu
        return await super().get_data()

    async def get_value(self, key, default=None):
        if not self.fresh:
            raise StaleMenu
        return await super().get_value(key, default)


async def stale_menu_guard(handler, callback: CallbackQuery, data: dict):
    state = data.get("state")
    if state is None or access.is_private(callback) or access.is_menu_entry(callback.data):
        return await handler(callback, data)
    accent_id = (await state.get_data()).get("accent_message_id")
    data["state"] = MenuState(state, accent_id is None or callback.message.message_id == accent_id)
    try:
        return await handler(callback, data)
    except StaleMenu:
        await notify(callback, "🔄 Это меню устарело: другой участник уже открыл другое. Откройте раздел заново", alert=True)


callback_handlers_router.callback_query.middleware(stale_menu_guard)

router = Router()
router.callback_query.filter(access.can_pass) # один рубеж на ядро и плагины: callback_data подделывается, а у удалённого юзера остаются старые меню
router.message.filter(access.can_pass)
router.include_routers(setup_router, callback_handlers_router, handlers_router) # настройка первой — в режиме настройки перехватывает остальное


def module_router(module, plugin_router: Router) -> Router:
    wrapper = Router(name=f"module_{module.meta.name}")
    if not module.meta.group_access: # пока плагин не разметил экраны с секретами, в группе они открылись бы всем участникам
        wrapper.callback_query.filter(access.is_private)
        wrapper.message.filter(access.is_private)
    wrapper.include_router(plugin_router)
    return wrapper


denied_router = Router() # в диспетчер после router — сюда доходят только апдейты тех, кого не пустил рубеж


@denied_router.callback_query(lambda callback: not access.has_access(callback))
async def callback_denied(callback: CallbackQuery):
    await notify(callback, "⛔ Нет доступа", alert=True)


@denied_router.callback_query(lambda callback: not access.is_private(callback))
async def callback_private_only(callback: CallbackQuery):
    # в группе сюда доходят кнопки разделов с секретами и плагинов — они работают только в личке
    text = "🔒 Открывается только в личке с ботом" if access.is_owner(callback) else "🔒 Доступно только владельцу бота"
    await notify(callback, text, alert=True)


@denied_router.message(Command(*access.PUBLIC_COMMANDS), lambda message: not access.has_access(message))
async def handler_denied_command(message: Message, state: FSMContext):
    await state.set_state(None) # юзера убрали из доступа посреди ввода — застрявший стейт не должен глушить ему /start
    await do_auth(message, state)


@denied_router.message(lambda message: not access.is_private(message) and access.has_access(message) and access.command_name(message.text) is not None)
async def handler_private_only_command(message: Message):
    command = message.text.split()[0]
    mention = command.split("@")[1] if "@" in command else None
    if mention and mention.lower() != ((await message.bot.me()).username or "").lower():
        return # команда другому боту в той же группе
    name = access.command_name(message.text)
    if name in access.OWNER_COMMANDS:
        await message.reply(templ.group_owner_command_text(name), parse_mode="HTML")
    elif name in access.private_module_commands():
        await message.reply(templ.group_private_only_command_text(name), parse_mode="HTML")
