from __future__ import annotations
from colorama import Fore
from aiogram import Bot, Dispatcher
from aiogram.fsm.strategy import FSMStrategy
from aiogram.client.telegram import TelegramAPIServer
from aiogram.types import BotCommand, InlineKeyboardMarkup
from aiogram.client.session.aiohttp import AiohttpSession

import asyncio
import time
import textwrap
import logging

from settings import Settings as sett
from core.modules import get_modules
from core.handlers import call_bot_event
from core.notify import get_connection
from core import access
from core.proxy import parse_proxy, mask_proxy, proxy_url
from core.text import safe_error
from utils import normalize_custom_api_url

from . import router as main_router, denied_router, groups_router, module_router
from . import templates as templ
from .helpful import broadcast


logger = logging.getLogger("universal.telegram")


def get_telegram_bot() -> TelegramBot | None:
    if hasattr(TelegramBot, "instance"):
        return getattr(TelegramBot, "instance")


def get_telegram_bot_loop() -> asyncio.AbstractEventLoop | None:
    if hasattr(get_telegram_bot(), "loop"):
        return getattr(get_telegram_bot(), "loop")


class TelegramBot:
    def __new__(cls, *args, **kwargs) -> TelegramBot:
        if not hasattr(cls, "instance"):
            cls.instance = super(TelegramBot, cls).__new__(cls)
        return getattr(cls, "instance")

    def __init__(self):
        logging.getLogger("aiogram").setLevel(logging.CRITICAL)
        logging.getLogger("aiogram.event").setLevel(logging.CRITICAL)
        logging.getLogger("aiogram.dispatcher").setLevel(logging.CRITICAL)
        
        config = sett.get("config")
        connection = get_connection() # при запуске могли переключиться на запасное подключение, если прокси не ответил
        self.token = config["telegram"]["api"]["token"]
        self.proxy = connection["proxy"]
        self.custom_api_url = connection["custom_api_url"]

        if self.proxy:
            session = AiohttpSession(proxy=proxy_url(self.proxy))
        else:
            session = None

        self.bot = Bot(token=self.token, session=session)

        # Кастомный URL Telegram API — ставим на session.api,
        # т.к. Bot() в aiogram 3.30 не принимает server=
        if self.custom_api_url:
            self.custom_api_url = normalize_custom_api_url(self.custom_api_url)
            self.bot.session.api = TelegramAPIServer.from_base(self.custom_api_url)

        self.dp = Dispatcher(fsm_strategy=FSMStrategy.CHAT_TOPIC) # в группе меню одно на всех — и стейт общий на чат (тему форума); в личке ключ тот же, что раньше
        self.me = None
        self.loop = None

        self.attach_modules(get_modules())
        self.dp.include_router(groups_router) # вступление в группу и миграцию слушаем до рубежа: группа ещё не доверенная
        self.dp.include_router(main_router)
        self.dp.include_router(denied_router)

    def attach_modules(self, modules: list):
        for module in modules:
            for router in module.telegram_bot_routers:
                if router.parent_router is None:
                    main_router.include_router(module_router(module, router))

    def replace_module_routers(self, module, old_routers: list):
        # перезагрузка модуля: старые роутеры плагина вынимаем вместе с обёртками, новые подключаем как при запуске
        def replace():
            # роутер не из папки модуля новый импорт не пересоздаёт — его обёртку оставляем
            wrappers = [r.parent_router for r in old_routers if r.parent_router is not None and r not in module.telegram_bot_routers]
            # новый список, а не remove: апдейт, который сейчас идёт по роутерам, дойдёт по старому списку без пропусков
            main_router.sub_routers = [r for r in main_router.sub_routers if r not in wrappers]
            self.attach_modules([module])

        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if self.loop is not None and self.loop.is_running() and running is not self.loop:
            self.loop.call_soon_threadsafe(replace) # список роутеров aiogram перебирает в своём лупе
        else:
            replace()

    async def refresh_polling(self):
        # их ON_TELEGRAM_BOT_INIT догнал _enable_module, тут только поллинг под новые роутеры
        self._polling_restart = asyncio.create_task(self._restart_polling())

    async def _restart_polling(self):
        # aiogram считает allowed_updates при старте поллинга — у новых роутеров могут быть свои типы апдейтов
        try:
            await self.dp.stop_polling()
        except RuntimeError:
            pass

    async def _set_main_menu(self):
        try:
            main_menu_commands = [
                BotCommand(command="/start", description="🏠 Главное меню"),
                BotCommand(command="/restart", description="🔄️ Перезагрузить")
            ]
            await self.bot.set_my_commands(main_menu_commands)
        except:
            pass

    async def _set_short_description(self):
        try:
            short_description = textwrap.dedent(f"""
                Playerok Universal — бесплатный бот-помощник для playerok.com
                
                📢 @friedplayerok
                🤖 @friedshopbot
                🧑‍💻 devfried.com
            """)
            await self.bot.set_my_short_description(short_description=short_description)
        except:
            pass

    async def _set_description(self):
        try:
            description = textwrap.dedent(f"""
                💙 𝐏𝐋𝐀𝐘𝐄𝐑𝐎𝐊 𝐔𝐍𝐈𝐕𝐄𝐑𝐒𝐀𝐋 💙
                                          
                🟢 Вечный онлайн
                ♻️ Авто-восстановление товаров
                ⬆️ Авто-поднятие товаров
                💸 Авто-вывод средств
                🚀 Авто-выдача товаров
                ❗ Кастомные команды
                💬 Вызов продавца
                👋 Приветственное сообщение
                📊 Подробная статистика
                📲 Управление в Telegram
                🔔 Уведомления о событиях
                🖌️ Кастомизация
                🔌 Плагины
                                        
                ⬇️ Скачать бота: https://github.com/alleexxeeyy/playerok-universal
                
                📢 Новости: @friedplayerok
                🤖 Плагины: @friedshopbot
                🧑‍💻 Разработка: https://devfried.com
            """)
            await self.bot.set_my_description(description=description)
        except:
            pass

    async def run_bot(self):
        self.loop = asyncio.get_running_loop()

        await self._set_main_menu()
        await self._set_short_description()
        await self._set_description()

        await call_bot_event("ON_TELEGRAM_BOT_INIT", [self])
        
        self.me = await self.bot.get_me()
        started = f"{Fore.LIGHTBLUE_EX}Telegram бот {Fore.LIGHTWHITE_EX}@{self.me.username} {Fore.LIGHTBLUE_EX}запущен и активен"

        if self.proxy:
            from core.console import log_panel

            proxy = parse_proxy(self.proxy)
            rows = [("Адрес", mask_proxy(self.proxy))]
            if proxy and proxy.user:
                rows.append(("Юзер", f"{proxy.user[:3]}*****"))
            log_panel(logger, "🌐 Прокси для Telegram", rows, message=started, color="bright_blue", width=64)
        else:
            logger.info(started)

        drop_updates = True # старые апдейты сбрасываем только при запуске, а не при перезапуске поллинга
        delay = 0
        while True:
            # поллинг перезапускают (refresh_polling) или он падает от сети — штатная остановка (CancelledError) выходит из цикла
            started = time.monotonic()
            try:
                await self.bot.delete_webhook(drop_pending_updates=drop_updates)
                drop_updates = False
                await self.dp.start_polling(self.bot, skip_updates=True, handle_signals=False)
                delay = 0
            except asyncio.CancelledError:
                raise
            except Exception as e:
                if time.monotonic() - started > 60: # перед сбоем долго работал — начинаем ожидание заново
                    delay = 0
                delay = min(max(delay * 2, 5), 60) # Telegram недоступен — не крутим пустой цикл, ждём всё дольше
                logger.warning(f"Telegram-бот потерял связь: {safe_error(e)}. Переподключаюсь через {delay} сек.")
                await asyncio.sleep(delay)

    async def call_seller(self, username: str, chat_id: int | str):
        await broadcast(self.bot, access.get_signed_users(), templ.call_seller_text(username, chat_id), templ.call_seller_kb(chat_id))
        
    async def log_event(self, text: str, kb: InlineKeyboardMarkup | None = None) -> int:
        chat_id = sett.get("config")["playerok"]["notifications"]["chat_id"]
        if not chat_id:
            return await broadcast(self.bot, access.get_signed_users(), text, kb)
        elif access.is_signed_chat(chat_id): # участники доверенной группы сами жмут кнопки уведомлений
            return await broadcast(self.bot, [chat_id], text, kb)
        else:
            return await broadcast(
                self.bot, [chat_id],
                f'{text}\n<span class="tg-spoiler">Переключите чат логов на чат с ботом, чтобы отображалось меню с действиями</span>'
            )