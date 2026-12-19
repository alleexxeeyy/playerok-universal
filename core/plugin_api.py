import asyncio
from logging import getLogger

from core.text import esc


logger = getLogger("universal.plugins")


async def _on_loop(loop, method, *args, **kwargs):
    async def run():
        return await method(*args, **kwargs)

    if loop is asyncio.get_running_loop():
        return await run()
    if loop is None or not loop.is_running():
        raise RuntimeError("Цикл событий бота не запущен")
    coro = run()
    try:
        future = asyncio.run_coroutine_threadsafe(coro, loop)
    except RuntimeError:
        coro.close()
        raise
    return await asyncio.wrap_future(future)


async def pl_call(method, *args, **kwargs):
    from plbot.playerokbot import get_playerok_bot

    plbot = get_playerok_bot()
    if not getattr(plbot, "runtime", None) or plbot.client is None:
        raise RuntimeError("Клиент PlayerokAPI 2.0 не запущен")
    return await _on_loop(plbot.runtime.loop, method, plbot.client, *args, **kwargs)


async def notify_admins(text: str, kb=None, *, html: bool = False) -> int:
    from tgbot.telegrambot import get_telegram_bot, get_telegram_bot_loop

    tg = get_telegram_bot()
    loop = get_telegram_bot_loop()
    if not tg or not loop or not loop.is_running():
        logger.warning("Не удалось отправить уведомление: Telegram-бот не запущен")
        return 0
    return await _on_loop(loop, tg.log_event, text if html else esc(text), kb)
