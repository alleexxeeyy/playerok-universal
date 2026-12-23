import time
import asyncio
import logging
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    InlineKeyboardMarkup, 
    Message, 
    CallbackQuery, 
    InputMediaPhoto, 
    FSInputFile,
    LinkPreviewOptions
)
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramRetryAfter
from logging import getLogger

from core.text import mask_values, plain_text, safe_error
from settings import Settings as sett

from . import templates as templ


logger = getLogger("universal.telegram")

TEXT_LIMIT = 4096
CAPTION_LIMIT = 1024
TOO_LONG_ERRORS = ("message is too long", "caption is too long", "message_too_long", "caption_too_long", "text is too long")
_failed_chats = set()


async def do_auth(message: Message, state: FSMContext) -> Message | None:
    from . import states
    from core import access

    if message.chat.type != "private": # в группе пароль увидят все, а запрос доступа ушёл бы на id группы
        return None

    if access.is_legacy_password_login():
        await state.set_state(states.SystemStates.waiting_for_password)
        return await throw_float_message(
            state=state,
            message=message,
            text=templ.sign_text(
                "🔑 Введите <b>ключ-пароль</b>, указанный вами в конфиге бота:"
                '\n\n<span class="tg-spoiler">Если вы забыли, его можно посмотреть напрямую в конфиге по пути bot_settings/config.json, параметр password в разделе telegram.bot</span>'
            ),
            reply_markup=templ.destroy_kb()
        )

    await state.set_state(None)
    if not access.get_signed_users():
        return await throw_float_message(
            state=state,
            message=message,
            text=templ.not_linked_text(),
            reply_markup=templ.destroy_kb()
        )

    chat = message.chat # do_auth зовут и с сообщением бота из колбэка — в личке chat и есть пользователь
    if not access.requests_enabled():
        return await throw_float_message(
            state=state,
            message=message,
            text=templ.access_closed_text(chat.id)
        )

    requested = access.remember_request(chat.id, chat.username, chat.full_name)
    if requested:
        await send_access_request(message.bot, chat.id, chat.username, chat.full_name)

    return await throw_float_message(
        state=state,
        message=message,
        text=templ.access_denied_text(chat.id, requested)
    )


async def send_access_request(bot, user_id: int, username: str | None, name: str | None):
    from core import access

    await broadcast(bot, access.get_signed_users(), templ.access_request_text(user_id, username, name), templ.access_request_kb(user_id))


async def show_module_checks(message: Message, state: FSMContext, header: str, names: list[str], back_cb: str):
    from core.modules import check_installed_modules

    if not names:
        return await throw_float_message(state=state, message=message, text=templ.modules_float_text(header), reply_markup=templ.back_kb(back_cb))

    await throw_float_message(
        state=state,
        message=message,
        text=templ.modules_float_text(f"{header}\n\n⏳ Проверяю, что модуль запускается — это может занять до минуты...")
    )
    checks = await asyncio.to_thread(check_installed_modules, names)
    token = int(time.time() * 1000) % 10**8 # кнопки старого экрана проверки не должны трогать модули из нового
    await state.update_data(module_checks=checks, module_checks_header=header, module_checks_back=back_cb, module_checks_token=token)
    await throw_float_message(
        state=state,
        message=message,
        text=templ.modules_float_text(templ.module_check_text(header, checks)),
        reply_markup=templ.module_check_kb(checks, back_cb, token)
    )


async def drop_group(bot, chat_id: int):
    from core import access

    access.revoke_chat(chat_id)
    try:
        await bot.leave_chat(chat_id)
    except Exception:
        pass # бота уже убрали из группы или её удалили


async def notify_access_granted(bot, user_id: int):
    try: # если человек ещё ни разу не писал боту, Telegram не даст ему написать — это не ошибка
        await bot.send_message(chat_id=user_id, text=templ.access_granted_text(), parse_mode="HTML")
    except Exception:
        pass


MAX_TXT_FILE_SIZE = 5 * 1024 * 1024


async def notify(callback: CallbackQuery, text: str, alert: bool = False) -> None:
    if not callback or not callback.id:
        return
    try:
        await callback.bot.answer_callback_query(
            callback.id, text=text, show_alert=alert, cache_time=0
        )
    except Exception:
        pass


def pl_bot():
    from plbot.playerokbot import get_playerok_bot
    bot = get_playerok_bot()
    if bot is None or getattr(bot, "client", None) is None:
        raise Exception("❌ Аккаунт Playerok ещё не подключён — дождитесь запуска бота или проверьте раздел «Авторизация»")
    return bot


def pl_client():
    # клиент 2.0 без await — его методы зовём через pl_call, в отдельном потоке
    client = pl_bot().sync_client
    if client is None:
        raise Exception("❌ Аккаунт Playerok ещё не подключён — дождитесь запуска бота или проверьте раздел «Авторизация»")
    return client


def pl_account():
    # старый Account для плагинов на PlayerokAPI 1.x, ядро им не пользуется
    return pl_bot().account


async def pl_call(fn, *args, **kwargs):
    # запросы к Playerok синхронные — в отдельном потоке, иначе весь ТГ-бот стоит, пока Playerok отвечает
    return await asyncio.to_thread(fn, *args, **kwargs)


def pop_checked(items: list, index: int, h: str) -> bool:
    # удаляем, только если под индексом всё тот же элемент: после первого удаления индексы сдвигаются
    from core.text import item_hash
    if not isinstance(items, list) or not 0 <= index < len(items) or item_hash(items[index]) != h:
        return False
    items.pop(index)
    return True


STALE_LIST_TEXT = "🔄 Список уже изменился — проверьте и нажмите ещё раз"


_running: set = set()


def claim(key) -> bool:
    # платные действия по одному: пока первое нажатие ждёт Playerok, второе не должно запустить его заново
    if key in _running:
        return False
    _running.add(key)
    return True


def release(key):
    _running.discard(key)


class MessageCallback:
    # перерисовать меню после ввода текстом: вместо живого CallbackQuery из стейта — сообщение пользователя,
    # throw_float_message по нему сам найдёт актуальное меню и уберёт введённое сообщение
    def __init__(self, message: Message):
        self.id = None
        self.data = None
        self.message = message
        self.bot = message.bot
        self.from_user = message.from_user

    async def answer(self, *args, **kwargs):
        return None


async def answer_callback(bot, callback: CallbackQuery) -> None:
    if not callback or not callback.id: # MessageCallback — отвечать некому
        return
    try:
        await bot.answer_callback_query(callback.id, cache_time=0)
    except Exception:
        pass


async def extract_lines(message: Message) -> list[str]:
    if message.text:
        content = message.text
    elif message.document:
        file_name = (message.document.file_name or "").lower()
        if not file_name.endswith(".txt"):
            raise Exception("❌ Нужен файл в формате <b>.txt</b>")
        if (message.document.file_size or 0) > MAX_TXT_FILE_SIZE:
            raise Exception(f"❌ Файл слишком большой (максимум {MAX_TXT_FILE_SIZE // 1024 // 1024} МБ)")

        file = await message.bot.get_file(message.document.file_id)
        file_bytes = await message.bot.download_file(file.file_path)
        content = file_bytes.read().decode("utf-8", errors="ignore")
    else:
        raise Exception("❌ Отправьте текст или .txt файл")

    if len(content.strip()) == 0:
        raise Exception("❌ Пустое значение")

    lines = [line.strip() for line in content.splitlines() if line.strip()]
    if not lines:
        raise Exception("❌ Не удалось извлечь данные")
    return lines


def require_state_item(data: dict):
    # состояние живёт в памяти: после перезапуска бота старое меню остаётся у юзера, а товар в нём — нет
    item = data.get("item")
    if not item:
        raise Exception("❌ Меню устарело после перезапуска бота — откройте страницу товара заново")
    return item


MAX_SHOWN_ITEM_ERRORS = 10


async def resolve_item_lines(lines: list[str]) -> tuple[list[dict], list[str]]:
    from plbot.playerokbot import get_playerok_bot
    from utils import resolve_item_refs

    bot = get_playerok_bot()
    client = bot.sync_client if getattr(bot, "client", None) is not None else None
    if client is None:
        raise Exception("❌ Аккаунт Playerok ещё не подключён, попробуйте позже")

    return await asyncio.to_thread(resolve_item_refs, client, lines)


def _item_errors_block(errors: list[str]) -> str:
    shown = errors[:MAX_SHOWN_ITEM_ERRORS]
    block = "\n".join(f"・ {error}" for error in shown)
    if len(errors) > len(shown):
        block += f"\n・ ...и ещё {len(errors) - len(shown)}"
    return block


def item_refs_report(items: list[dict], errors: list[str], one: str, many: str) -> str:
    from utils import binding_links

    if not items:
        raise Exception(
            "❌ Не удалось добавить ни одного товара:"
            f"\n\n{_item_errors_block(errors)}"
        )

    if len(items) == 1:
        text = one.format(name=binding_links({"items": items}, "-"))
    else:
        text = many.format(count=len(items))

    if errors:
        text += (
            f"\n\n⚠️ Не удалось добавить <b>{len(errors)}</b>:"
            f"\n{_item_errors_block(errors)}"
        )
    return text


async def get_accent_message_id(state: FSMContext, message: Message, bot) -> int | None:
    data = await state.get_data()

    user = getattr(message, "from_user", None) # у старого недоступного сообщения его нет
    if user and user.id != bot.id:
        return data.get("accent_message_id")

    return message.message_id


def need_new_message(message: Message, bot, send: bool) -> bool:
    if send:
        return True
    
    user = getattr(message, "from_user", None)
    if getattr(message, "text", None) and user and user.id != bot.id:
        return message.text.startswith('/')

    return False


def _proxy_secrets(proxy: str) -> list[str]:
    rest = (proxy or "").strip().split("://", 1)[-1]
    if "@" in rest:
        creds = rest.rsplit("@", 1)[0]
        return [creds, creds.partition(":")[2]]
    parts = rest.split(":")
    return [f"{parts[2]}:{parts[3]}", parts[3]] if len(parts) == 4 else []


def known_secrets() -> list[str]:
    # секреты самого бота: в ошибке они могут оказаться целиком (URL с токеном, прокси с паролем)
    try:
        config = sett.get("config")
        secrets = [config["telegram"]["api"]["token"], config["playerok"]["api"]["api_key"]]
        secrets += _proxy_secrets(config["telegram"]["api"]["proxy"]) + _proxy_secrets(config["playerok"]["api"]["proxy"])
        for part in (config["playerok"]["api"]["cookies"] or "").split(";"):
            name, _, value = part.strip().partition("=")
            if name in ("token", "refresh", "access"):
                secrets.append(value.strip())
        return secrets
    except Exception:
        return []


def _fit(text: str, limit: int) -> str:
    # Telegram считает длину в UTF-16: эмодзи занимают по два места
    data = text.encode("utf-16-le")
    if len(data) <= limit * 2:
        return text
    return data[:(limit - 1) * 2].decode("utf-16-le", "ignore") + "…"


def _is_group_chat(chat_id) -> bool:
    try: return int(chat_id) < 0
    except (TypeError, ValueError): return False


def visible_kb(chat_id, markup):
    # в группе не показываем кнопки, которые участнику всё равно ответят «🔒» (секреты владельца, выключенные права группы)
    if not isinstance(markup, InlineKeyboardMarkup) or not _is_group_chat(chat_id):
        return markup
    from core.access import hidden_in_group
    rows = [[button for button in row if not hidden_in_group(chat_id, button.callback_data)] for row in markup.inline_keyboard]
    return InlineKeyboardMarkup(inline_keyboard=[row for row in rows if row])


async def _send_html(send, text: str | None, limit: int):
    # Telegram не принял разметку или длину (покупатель написал «<3», длинная ошибка) — отправляем простым текстом, а не теряем
    text = mask_values(text, known_secrets())
    try:
        return await send(text, "HTML")
    except TelegramBadRequest as e:
        error = (e.message or "").lower()
        if "can't parse entities" not in error and not any(m in error for m in TOO_LONG_ERRORS):
            raise
        logger.debug(f"Telegram не принял сообщение с разметкой ({e.message}), отправляю простым текстом")
        return await send(_fit(plain_text(text), limit), None)


async def try_edit_message(bot, chat_id, message_id, text, photo, reply_markup, callback, **kwargs):
    reply_markup = visible_kb(chat_id, reply_markup)

    async def edit(text, parse_mode):
        if photo:
            media = InputMediaPhoto(
                media=FSInputFile(photo),
                caption=text,
                parse_mode=parse_mode
            )
            return await bot.edit_message_media(
                chat_id=chat_id,
                message_id=message_id,
                media=media,
                reply_markup=reply_markup,
                **kwargs
            )
        return await bot.edit_message_text(
            chat_id=chat_id,
            message_id=message_id,
            text=text,
            reply_markup=reply_markup,
            parse_mode=parse_mode,
            link_preview_options=LinkPreviewOptions(is_disabled=True),
            **kwargs
        )

    try:
        return await _send_html(edit, text, CAPTION_LIMIT if photo else TEXT_LIMIT)
    except TelegramAPIError as e:
        msg = e.message.lower()

        if "message to edit not found" in msg:
            return None

        if "message is not modified" in msg:
            if callback:
                await answer_callback(bot, callback)
            return "not_modified"

        if "query is too old" in msg:
            return "callback_expired"

        raise


async def send_new_message(bot, chat_id, text, photo, reply_markup, reply_to, **kwargs):
    reply_markup = visible_kb(chat_id, reply_markup)

    async def send(text, parse_mode):
        if photo:
            return await bot.send_photo(
                chat_id=chat_id,
                photo=FSInputFile(photo),
                caption=text,
                reply_markup=reply_markup,
                parse_mode=parse_mode,
                **kwargs
            )
        return await bot.send_message(
            chat_id=chat_id,
            text=text,
            reply_markup=reply_markup,
            parse_mode=parse_mode,
            reply_to_message_id=reply_to,
            link_preview_options=LinkPreviewOptions(is_disabled=True),
            **kwargs
        )

    return await _send_html(send, text, CAPTION_LIMIT if photo else TEXT_LIMIT)


async def broadcast(bot, chat_ids, text: str, reply_markup: InlineKeyboardMarkup = None) -> int:
    # каждому получателю отдельно: один заблокировавший бота не обрывает рассылку остальным
    sent = 0
    for chat_id in chat_ids:
        try:
            try:
                await send_new_message(bot, chat_id, text, None, reply_markup, None)
            except TelegramRetryAfter as e:
                if e.retry_after > 30:
                    raise
                await asyncio.sleep(e.retry_after) # флуд-контроль Telegram — одна повторная попытка, а не потеря уведомления
                await send_new_message(bot, chat_id, text, None, reply_markup, None)
            sent += 1
            _failed_chats.discard(chat_id)
        except Exception as e:
            level = logging.DEBUG if chat_id in _failed_chats else logging.WARNING # про один и тот же чат предупреждаем один раз
            _failed_chats.add(chat_id)
            logger.log(level, f"Не удалось отправить сообщение в Telegram-чат {chat_id}: {safe_error(e)}")
    return sent


async def throw_float_message(
    state: FSMContext,
    message: Message,
    text: str = None,
    reply_markup: InlineKeyboardMarkup = None,
    callback: CallbackQuery = None,
    photo: str = None,
    send: bool = False,
    reply_to: int = None,
    **kwargs
) -> Message | None:
    
    if not text and not photo:
        return None

    from .telegrambot import get_telegram_bot
    bot = get_telegram_bot().bot

    accent_id = await get_accent_message_id(state, message, bot)
    new_message_needed = need_new_message(message, bot, bool(send or reply_to))

    mess = None

    if accent_id and not new_message_needed:
        mess = await try_edit_message(
            bot=bot,
            chat_id=message.chat.id,
            message_id=accent_id,
            text=text,
            photo=photo,
            reply_markup=reply_markup,
            callback=callback,
            **kwargs
        )

        if getattr(getattr(message, "from_user", None), "id", bot.id) != bot.id:
            try: 
                await bot.delete_message(message.chat.id, message.message_id)
            except TelegramBadRequest: 
                pass

        if mess in ("not_modified", "callback_expired"):
            await state.update_data(accent_message_id=accent_id) # стейт хендлер уже записал — актуальное меню это
            return None

    if not mess:
        if getattr(message, "is_topic_message", None): # в форуме отвечаем в ту же тему, иначе меню уедет в General
            kwargs.setdefault("message_thread_id", message.message_thread_id)
        mess = await send_new_message(
            bot=bot,
            chat_id=message.chat.id,
            text=text,
            photo=photo,
            reply_markup=reply_markup,
            reply_to=reply_to,
            **kwargs
        )

    if callback:
        await answer_callback(bot, callback)

    if mess:
        await state.update_data(accent_message_id=mess.message_id)

    return mess