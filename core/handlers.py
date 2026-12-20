import asyncio
import threading
import traceback
from colorama import Fore
from logging import getLogger

from playerokapi.listener.events import EventTypes
from core import bootreport


logger = getLogger("universal.handlers")

INIT_EVENTS = ("ON_TELEGRAM_BOT_INIT", "ON_PLAYEROK_BOT_INIT", "ON_INIT")
INIT_HOOK_TIMEOUT = 60
_fired_init_events: dict[str, tuple] = {}
_called_init_handlers: set = set()
_init_lock = threading.Lock()


def _claim_init_call(event: str, handler) -> bool:
    # общий вызов хука и догонялка включённого модуля могут идти одновременно из разных лупов — хук вызывается один раз
    with _init_lock:
        if (event, handler) in _called_init_handlers:
            return False
        _called_init_handlers.add((event, handler))
        return True

_bot_event_handlers: dict[str, list[callable]] = {
    "ON_MODULE_CONNECTED": [],
    "ON_MODULE_ENABLED": [],
    "ON_INIT": [],
    "ON_PLAYEROK_BOT_INIT": [], 
    "ON_TELEGRAM_BOT_INIT": []
}
_playerok_event_handlers: dict[EventTypes, list[callable]] = {
    EventTypes.CHAT_INITIALIZED: [],
    EventTypes.NEW_MESSAGE: [],
    EventTypes.NEW_DEAL: [],
    EventTypes.NEW_REVIEW: [],
    EventTypes.DEAL_CONFIRMED: [],
    EventTypes.DEAL_CONFIRMED_AUTOMATICALLY: [],
    EventTypes.DEAL_ROLLED_BACK: [],
    EventTypes.DEAL_HAS_PROBLEM: [],
    EventTypes.DEAL_PROBLEM_RESOLVED: [],
    EventTypes.DEAL_STATUS_CHANGED: [],
    EventTypes.ITEM_PAID: [],
    EventTypes.ITEM_SENT: []
}


def get_bot_event_handlers() -> dict[str, list[callable]]:
    """
    Возвращает хендлеры ивентов бота.

    :return: Словарь с событиями и списками хендлеров.
    :rtype: `dict[str, list[callable]]`
    """
    return _bot_event_handlers


def handler_name(handler) -> str:
    # у functools.partial и объектов с __call__ нет __qualname__ — иначе падал бы сам except и остальные хендлеры не вызывались
    func = getattr(handler, "func", handler)
    return f"{getattr(func, '__module__', '?')}.{getattr(func, '__qualname__', None) or repr(handler)}"


def _insert_handler(handlers: list, handler: callable, index: int | None):
    # -1 плагины передают в смысле «в конец», а insert(-1) ставит перед последним
    if index is None or index == -1 or index >= len(handlers):
        handlers.append(handler)
    else:
        handlers.insert(index, handler)


def set_bot_event_handlers(data: dict[str, list[callable]]):
    """
    Устанавливает новые хендлеры ивентов бота.

    :param data: Словарь с названиями событий и списками хендлеров.
    :type data: `dict[str, list[callable]]`
    """
    global _bot_event_handlers
    _bot_event_handlers = data


def add_bot_event_handler(event: str, handler: callable, index: int | None = None):
    """
    Добавляет новый хендлер в ивенты бота.

    :param event: Название события, для которого добавляется хендлер.
    :type event: `str`

    :param handler: Вызываемый метод.
    :type handler: `callable`

    :param index: Индекс в массиве хендлеров, _опционально_.
    :type index: `int` or `None`
    """
    global _bot_event_handlers
    _insert_handler(_bot_event_handlers.setdefault(event, []), handler, index)


def register_bot_event_handlers(handlers: dict[str, list[callable]]):
    """
    Регистрирует хендлеры ивентов бота (добавляет переданные хендлеры, если их нету). 

    :param data: Словарь с названиями событий и списками хендлеров.
    :type data: `dict[str, list[callable]]`
    """
    global _bot_event_handlers
    for event_type, funcs in handlers.items():
        if event_type not in _bot_event_handlers:
            _bot_event_handlers[event_type] = []
        _bot_event_handlers[event_type].extend(f for f in funcs if f not in _bot_event_handlers[event_type])


def remove_bot_event_handlers(handlers: dict[str, list[callable]]):
    """
    Удаляет переданные хендлеры бота.

    :param handlers: Словарь с событиями и списками хендлеров бота.
    :type handlers: `dict[str, list[callable]]`
    """
    for event, funcs in handlers.items():
        if event in _bot_event_handlers:
            for func in funcs:
                if func in _bot_event_handlers[event]:
                    _bot_event_handlers[event].remove(func)


def get_playerok_event_handlers() -> dict[EventTypes, list]:
    """
    Возвращает хендлеры ивентов Playerok.

    :return: Словарь с событиями и списками хендлеров.
    :rtype: `dict[playerokapi.listener.events.EventTypes, list[callable]]`
    """
    return _playerok_event_handlers


def set_playerok_event_handlers(data: dict[EventTypes, list[callable]]):
    """
    Устанавливает новые хендлеры ивентов Playerok.

    :param data: Словарь с событиями и списками хендлеров.
    :type data: `dict[playerokapi.listener.events.EventTypes, list[callable]]`
    """
    global _playerok_event_handlers
    _playerok_event_handlers = data


def add_playerok_event_handler(event: EventTypes, handler: callable, index: int | None = None):
    """
    Добавляет новый хендлер в ивенты Playerok.

    :param event: Событие, для которого добавляется хендлер.
    :type event: `playerokapi.listener.events.EventTypes`

    :param handler: Вызываемый метод.
    :type handler: `callable`

    :param index: Индекс в массиве хендлеров, _опционально_.
    :type index: `int` or `None`
    """
    global _playerok_event_handlers
    _insert_handler(_playerok_event_handlers.setdefault(event, []), handler, index)


def register_playerok_event_handlers(handlers: dict[EventTypes, list[callable]]):
    """
    Регистрирует хендлеры ивентов Playerok (добавляет переданные хендлеры, если их нету). 

    :param data: Словарь с событиями и списками хендлеров.
    :type data: `dict[playerokapi.listener.events.EventTypes, list[callable]]`
    """
    global _playerok_event_handlers
    for event_type, funcs in handlers.items():
        if event_type not in _playerok_event_handlers:
            _playerok_event_handlers[event_type] = []
        _playerok_event_handlers[event_type].extend(f for f in funcs if f not in _playerok_event_handlers[event_type])


def remove_playerok_event_handlers(handlers: dict[EventTypes, list[callable]]):
    """
    Удаляет переданные хендлеры Playerok.

    :param handlers: Словарь с событиями и списками хендлеров Playerok.
    :type handlers: `dict[playerokapi.listener.events.EventTypes, list[callable]]`
    """
    global _playerok_event_handlers
    for event, funcs in handlers.items():
        if event in _playerok_event_handlers:
            for func in funcs:
                if func in _playerok_event_handlers[event]:
                    _playerok_event_handlers[event].remove(func)


async def call_bot_event(event: str, args: list = [], func = None):
    """
    Вызывает ивент бота.

    :param event: Тип ивента.
    :type event: `str`

    :param args: Аргументы.
    :type args: `list`
    
    :param func: Функция, для которой нужно вызвать ивент (если нужно вызвать только для одной определённой), _опционально_.
    :type func: `callable` or `None`
    """
    if not func: 
        handlers = get_bot_event_handlers().get(event, [])
        if event in INIT_EVENTS:
            _fired_init_events[event] = (args, asyncio.get_running_loop())
            handlers = [handler for handler in handlers if _claim_init_call(event, handler)]
    else:
        handlers = [func]
    for handler in handlers:
        try:
            await handler(*args)
        except Exception as e:
            logger.error(f"{Fore.LIGHTRED_EX}Ошибка при обработке хендлера «{handler_name(handler)}» для ивента бота «{event}»: {Fore.WHITE}{e}")
            logger.debug(traceback.format_exc())
            module = bootreport.module_of(handler)
            if module:
                bootreport.add_error(module, "start", traceback.format_exc())


async def catch_up_init_events(handlers: dict):
    # модуль включили уже после запуска бота — догоняем init-хуки, которые он пропустил, по одному разу
    for event in INIT_EVENTS:
        if event not in _fired_init_events:
            continue
        args, loop = _fired_init_events[event]
        for handler in handlers.get(event, []):
            if not _claim_init_call(event, handler):
                continue
            coro = call_bot_event(event, args, handler)
            try:
                if loop.is_running() and loop is not asyncio.get_running_loop():
                    # хук ТГ-бота работает с его aiohttp-сессией — только в его лупе
                    await asyncio.wait_for(asyncio.wrap_future(asyncio.run_coroutine_threadsafe(coro, loop)), INIT_HOOK_TIMEOUT)
                elif loop.is_running():
                    await asyncio.wait_for(coro, INIT_HOOK_TIMEOUT)
                else:
                    # главный луп ещё не крутится (модуль включили посреди запуска) — гоняем в своём, чтобы не занять луп ТГ-бота
                    await asyncio.wait_for(asyncio.to_thread(asyncio.run, coro), INIT_HOOK_TIMEOUT)
            except asyncio.TimeoutError:
                logger.error(f"{Fore.LIGHTRED_EX}Хук «{handler_name(handler)}» для ивента «{event}» не завершился за {INIT_HOOK_TIMEOUT} сек")


def _modules_playerok_handlers() -> set:
    from core.modules import get_modules
    handlers = set()
    for module in get_modules():
        for funcs in (module.playerok_event_handlers or {}).values():
            for func in funcs:
                try: handlers.add(func)
                except TypeError: pass
    return handlers


async def call_playerok_event(event: EventTypes, args: list = [], skip_modules: bool = False):
    """
    Вызывает ивент бота.

    :param event: Тип ивента.
    :type event: `playerokapi.enums.EventTypes`

    :param args: Аргументы.
    :type args: `list`

    :param skip_modules: Не вызывать хендлеры модулей (только хендлеры самого бота).
    :type skip_modules: `bool`
    """
    handlers = list(_playerok_event_handlers.get(event, [])) # модуль могут выключить из ТГ посреди события
    fulfillment = None
    if event == EventTypes.NEW_DEAL and not skip_modules and len(args) == 2:
        fulfillment = getattr(args[0], "fulfillment", None)
        if fulfillment:
            await fulfillment.route(args[1])
    modules_handlers = _modules_playerok_handlers() if skip_modules else set()
    for handler in handlers:
        if fulfillment and getattr(handler, "matches_item", None):
            continue # плагинам с привязкой товаров сделку отдаёт fulfillment.issue
        if skip_modules and (
            handler in modules_handlers
            or str(getattr(handler, "__module__", "")).startswith("modules.")
        ):
            continue
        try:
            await handler(*args)
        except Exception as e:
            logger.error(f"{Fore.LIGHTRED_EX}Ошибка при обработке хендлера «{handler_name(handler)}» для ивента Playerok «{event.name}»: {Fore.WHITE}{e}")
            logger.debug(traceback.format_exc())
    if fulfillment:
        try:
            await fulfillment.issue(args[1])
        except Exception as e:
            logger.error(f"{Fore.LIGHTRED_EX}Ошибка при выдаче товара по сделке {args[1].deal.id}: {Fore.WHITE}{e}")
            logger.debug(traceback.format_exc())

_playerok_routers: list = []
_playerok_dispatcher = None
_playerok_dispatcher_loop = None


def _in_dispatcher_loop(func, *args):
    # роутеры диспетчера меняем только в его loop: модули включают и выключают из других потоков (ТГ-бот)
    loop = _playerok_dispatcher_loop
    try:
        running = asyncio.get_running_loop()
    except RuntimeError:
        running = None
    if loop is None or running is loop:
        func(*args)
        return
    try:
        loop.call_soon_threadsafe(func, *args)
    except RuntimeError:
        # loop движка уже закрыт — роутер подключится к следующему диспетчеру из _playerok_routers
        pass


def _attach_router(router):
    dp = _playerok_dispatcher
    if dp is None or router not in _playerok_routers:
        return
    try:
        if router.parent is dp:
            return
        if router.parent is not None:
            router.parent.remove_router(router)
        dp.include_router(router)
    except Exception as e:
        logger.error(f"{Fore.LIGHTRED_EX}Не удалось подключить роутер Playerok {router}: {Fore.WHITE}{e}")


def _detach_router(router):
    try:
        if router.parent is not None:
            router.parent.remove_router(router)
    except Exception as e:
        logger.error(f"{Fore.LIGHTRED_EX}Не удалось отключить роутер Playerok {router}: {Fore.WHITE}{e}")


def get_playerok_routers() -> list:
    """
    Возвращает роутеры Playerok-событий 2.0, подключённые модулями.

    :return: Список роутеров в порядке подключения.
    :rtype: `list[playerokapi.Router]`
    """
    return list(_playerok_routers)


def register_playerok_routers(routers: list):
    """
    Подключает роутеры Playerok-событий 2.0 (сразу, если диспетчер уже работает, иначе — при его запуске).

    :param routers: Роутеры.
    :type routers: `list[playerokapi.Router]`
    """
    for router in routers:
        if router in _playerok_routers:
            continue
        _playerok_routers.append(router)
        if _playerok_dispatcher is not None:
            _in_dispatcher_loop(_attach_router, router)


def remove_playerok_routers(routers: list):
    """
    Отключает роутеры Playerok-событий 2.0.

    :param routers: Роутеры.
    :type routers: `list[playerokapi.Router]`
    """
    for router in routers:
        if router in _playerok_routers:
            _playerok_routers.remove(router)
        _in_dispatcher_loop(_detach_router, router)


def attach_playerok_dispatcher(dispatcher, loop):
    """
    Привязывает диспетчер событий 2.0 и подключает к нему накопленные роутеры. Вызывается из loop диспетчера.
    """
    global _playerok_dispatcher, _playerok_dispatcher_loop
    _playerok_dispatcher, _playerok_dispatcher_loop = dispatcher, loop
    for router in list(_playerok_routers):
        _attach_router(router)


def detach_playerok_dispatcher(dispatcher=None):
    global _playerok_dispatcher, _playerok_dispatcher_loop
    if dispatcher is not None and dispatcher is not _playerok_dispatcher:
        return
    _playerok_dispatcher, _playerok_dispatcher_loop = None, None
