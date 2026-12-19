from aiogram import Router
from aiogram.filters import StateFilter
from aiogram.fsm.state import State
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from logging import getLogger

from core import access

from .handlers import router as handlers_router
from .handlers.setup import router as setup_router
from .callback_handlers import router as callback_handlers_router
from .groups import router as groups_router
from .helpful import notify, do_auth
from . import templates as templ


logger = getLogger("universal.telegram")


class StaleMenu(BaseException): # не Exception: хендлеры ловят Exception и показали бы его как ошибку
    pass


class GuardedState(FSMContext):
    # в группе стейт общий на чат, да и в личке меню бывает два (уведомление и главное): сделка, товар, чат в стейте —
    # от последнего открытого меню, а не от того, где нажали кнопку
    def __init__(self, state: FSMContext, user_id: int | None = None, fresh: bool = True, strict: bool = True):
        super().__init__(storage=state.storage, key=state.key)
        self.user_id = user_id
        self.fresh = fresh
        self.strict = strict # ядро на устаревшем меню не пишет в стейт; плагинам — только запрет на чтение, как раньше

    def _check(self, write: bool = False):
        if not self.fresh and (self.strict or not write):
            raise StaleMenu

    async def get_data(self):
        self._check()
        return await super().get_data()

    async def get_value(self, key, default=None):
        self._check()
        return await super().get_value(key, default)

    async def set_state(self, state=None):
        self._check(write=True)
        if state is not None and self.user_id is not None:
            await super().update_data(input_by=self.user_id) # ввод в группе принимаем только от того, кто его начал; до стейта — без окна
        elif state is None:
            data = await super().get_data()
            if "input_by" in data:
                data.pop("input_by")
                await super().set_data(data)
        await super().set_state(state)

    async def set_data(self, data):
        self._check(write=True)
        data = dict(data)
        if self.user_id is not None and await super().get_state() is not None:
            data.setdefault("input_by", self.user_id)
        await super().set_data(data)

    async def update_data(self, data=None, **kwargs):
        if (set(data or {}) | set(kwargs)) - {"accent_message_id"}: # отредактированное сообщение и так стало актуальным меню
            self._check(write=True)
        return await super().update_data(data, **kwargs)


def _is_core_handler(data: dict) -> bool:
    module = getattr(getattr(data.get("handler"), "callback", None), "__module__", "") or ""
    return module == "tgbot.callback_handlers" or module.startswith("tgbot.callback_handlers.")


def _is_input_handler(data: dict) -> bool:
    return any(isinstance(f.callback, (State, StateFilter)) for f in getattr(data.get("handler"), "filters", None) or [])


async def callback_state_guard(handler, callback: CallbackQuery, data: dict):
    state = data.get("state")
    if state is None:
        return await handler(callback, data)
    core = _is_core_handler(data)
    fresh = True
    if not access.is_menu_entry(callback.data) and (core or not access.is_private(callback)):
        accent_id = (await state.get_data()).get("accent_message_id")
        fresh = accent_id is None or getattr(callback.message, "message_id", None) == accent_id
    data["state"] = GuardedState(state, callback.from_user.id, fresh, strict=core)
    try:
        return await handler(callback, data)
    except StaleMenu:
        await notify(callback, "🔄 Это меню устарело: уже открыто другое. Откройте раздел заново", alert=True)


async def message_input_guard(handler, message: Message, data: dict):
    state = data.get("state")
    if state is None:
        return await handler(message, data)
    user_id = message.from_user.id if message.from_user else None
    # только хендлеры ввода (со стейтом): команды и хендлеры плагинов без стейта работают для всех как раньше
    if not access.is_private(message) and _is_input_handler(data) and await state.get_state() is not None:
        input_by = (await state.get_data()).get("input_by")
        if input_by is not None and input_by != user_id:
            logger.debug(f"Ввод в чате {message.chat.id} начал {input_by} — сообщение {user_id} не принимаю")
            raise SkipHandler # «ок» коллеге не уйдёт покупателю и не удалится
    data["state"] = GuardedState(state, user_id)
    return await handler(message, data)


router = Router()
router.callback_query.filter(access.can_pass) # один рубеж на ядро и плагины: callback_data подделывается, а у удалённого юзера остаются старые меню
router.message.filter(access.can_pass)
router.callback_query.middleware(callback_state_guard) # inner-мидлвари родителя работают и для вложенных роутеров плагинов
router.message.middleware(message_input_guard)
router.include_routers(setup_router, callback_handlers_router, handlers_router) # настройка первой — в режиме настройки перехватывает остальное


def module_router(module, plugin_router: Router) -> Router:
    wrapper = Router(name=f"module_{module.meta.name}")
    if not module.meta.group_access: # пока плагин не разметил экраны с секретами, в группе они открылись бы всем участникам
        wrapper.callback_query.filter(access.is_private)
        wrapper.message.filter(access.is_private)
    # /<имя плагина> рубеж пропускает как публичную команду — без доступа до самого плагина она не доходит
    wrapper.message.filter(lambda message: access.command_name(message.text) != module.meta.name or access.has_access(message))
    wrapper.include_router(plugin_router)
    return wrapper


denied_router = Router() # в диспетчер после router — сюда доходят только апдейты тех, кого не пустил рубеж


@denied_router.callback_query(lambda callback: not access.has_access(callback))
async def callback_denied(callback: CallbackQuery):
    await notify(callback, "⛔ Нет доступа", alert=True)


@denied_router.callback_query(lambda callback: access.is_right_denied(callback))
async def callback_right_denied(callback: CallbackQuery):
    await notify(callback, "🔒 Участникам этой группы это не разрешено — владелец включает права в разделе «👥 Группы»", alert=True)


@denied_router.callback_query(lambda callback: not access.is_private(callback))
async def callback_private_only(callback: CallbackQuery):
    # в группе сюда доходят кнопки разделов с секретами и плагинов — они работают только в личке
    text = "🔒 Открывается только в личке с ботом" if access.is_owner(callback) else "🔒 Доступно только владельцу бота"
    await notify(callback, text, alert=True)


def _denied_command(message: Message) -> bool:
    if access.has_access(message) or not access.is_public(message):
        return False
    return access.command_name(message.text) in access.PUBLIC_COMMANDS or access.is_private(message) # команды плагинов — вход только в личке


@denied_router.message(_denied_command)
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
