from colorama import Fore
from logging import getLogger

from core.modules import Module
from playerokapi import NewMessageEvent, Router


ACCENT_COLOR = Fore.YELLOW
PREFIX = f"{ACCENT_COLOR}example {Fore.LIGHTBLACK_EX}·{Fore.WHITE}"
VERSION = "1.0"
NAME = "example"
DESCRIPTION = "Одиночный модуль-пример для бота Playerok Universal. Отвечает «понг» на сообщение «пинг»"
AUTHORS = "@friedfluoride"
LINKS = "https://t.me/friedfluoride"


logger = getLogger(NAME)
router = Router(name=NAME)
_module: Module = None


def set_module(new: Module):
    global _module
    _module = new


def get_module():
    return _module


async def on_module_enabled(module: Module):
    set_module(module)
    logger.info(f"{PREFIX} Модуль подключен и активен")


# свои сообщения в события не приходят — проверять автора не нужно
@router.new_message(lambda event: (event.message.text or "").strip().lower() == "пинг")
async def on_ping(event: NewMessageEvent, plbot):
    await plbot.send_message_async(event.chat.id, "понг")


BOT_EVENT_HANDLERS = {
    "ON_MODULE_ENABLED": [on_module_enabled]
}
PLAYEROK_ROUTERS = [router]
TELEGRAM_BOT_ROUTERS = []
