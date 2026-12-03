import asyncio
from aiogram import Bot, Router, F
from aiogram.enums import ChatMemberStatus
from aiogram.types import CallbackQuery, ChatMemberUpdated, Message

from settings import Settings as sett
from core import access

from . import templates as templ
from .helpful import notify, answer_callback, drop_group


# стоит в диспетчере до основного рубежа: бота добавляют в ещё не доверенную группу, а миграция приходит из нового чата
router = Router()

ANONYMOUS_ADMIN_ID = 1087968824
GONE = (ChatMemberStatus.LEFT, ChatMemberStatus.KICKED)
ADMINS = (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.CREATOR)
MIGRATION_GRACE = 3 # при переводе группы в супергруппу вступление и выход могут прийти раньше сообщения о миграции


async def is_bot_admin(bot: Bot, chat_id: int) -> bool:
    try:
        member = await bot.get_chat_member(chat_id, bot.id)
        return member.status in ADMINS
    except Exception:
        return False


async def is_open_discussion(bot: Bot, chat_id: int) -> bool:
    # обсуждение канала: комментировать посты могут и не участники группы
    try:
        chat = await bot.get_chat(chat_id)
    except Exception:
        return True
    return bool(chat.linked_chat_id) and not chat.join_to_send_messages


async def send(bot: Bot, chat_id: int, text: str, kb=None):
    try:
        return await bot.send_message(chat_id=chat_id, text=text, reply_markup=kb, parse_mode="HTML")
    except Exception:
        return None


@router.my_chat_member(F.chat.type.in_(access.GROUP_TYPES))
async def handler_my_chat_member(event: ChatMemberUpdated, bot: Bot):
    chat = event.chat
    old, new = event.old_chat_member.status, event.new_chat_member.status

    if new in GONE:
        await asyncio.sleep(MIGRATION_GRACE)
        access.revoke_chat(chat.id)
        return

    if old in GONE:
        return await on_bot_joined(event, bot)

    if old in ADMINS and new not in ADMINS and access.is_signed_chat(chat.id):
        await send(bot, chat.id, templ.group_not_admin_text())


async def on_bot_joined(event: ChatMemberUpdated, bot: Bot):
    chat, user = event.chat, event.from_user

    await asyncio.sleep(MIGRATION_GRACE)
    if access.is_recently_migrated(chat.id):
        return
    access.revoke_chat(chat.id) # доверие, оставшееся с прошлого раза (выгнали, пока бот был выключен), заново не включаем
    if user.id == ANONYMOUS_ADMIN_ID:
        await send(bot, chat.id, templ.group_anonymous_text())
        return await drop_group(bot, chat.id)
    if not access.is_signed(user.id):
        return await drop_group(bot, chat.id)
    if chat.username:
        await send(bot, chat.id, templ.group_public_text())
        return await drop_group(bot, chat.id)

    await send(bot, chat.id, templ.group_offer_text(user.full_name, await is_bot_admin(bot, chat.id)), templ.group_offer_kb())


@router.message(F.migrate_to_chat_id)
async def handler_migrate_to(message: Message):
    access.migrate_chat(message.chat.id, message.migrate_to_chat_id)


@router.message(F.migrate_from_chat_id)
async def handler_migrate_from(message: Message):
    access.migrate_chat(message.migrate_from_chat_id, message.chat.id)


def group_message(callback: CallbackQuery) -> Message | None:
    message = callback.message
    if isinstance(message, Message) and message.chat.type in access.GROUP_TYPES:
        return message
    return None


@router.callback_query(F.data == "grp_trust", access.is_owner)
async def callback_group_trust(callback: CallbackQuery, bot: Bot):
    message = group_message(callback)
    if not message:
        return await answer_callback(bot, callback)
    if message.chat.username:
        return await notify(callback, "🔓 Группа стала публичной — сделайте её закрытой, тогда доступ можно будет открыть", alert=True)
    if await is_open_discussion(bot, message.chat.id):
        return await notify(callback, "💬 Это обсуждение канала, писать сюда могут и не участники. Разрешите писать только участникам в настройках группы и нажмите ещё раз", alert=True)

    if not access.add_signed_chat(message.chat.id, message.chat.title or str(message.chat.id), callback.from_user.id):
        return await notify(callback, "✅ Доступ уже открыт")
    await message.edit_text(
        text=templ.group_trusted_text(await is_bot_admin(bot, message.chat.id)),
        reply_markup=templ.group_trusted_kb(),
        parse_mode="HTML"
    )
    await notify(callback, "✅ Доступ для участников открыт")


@router.callback_query(F.data == "grp_notify", access.is_owner)
async def callback_group_notify(callback: CallbackQuery, bot: Bot):
    message = group_message(callback)
    if not message:
        return await answer_callback(bot, callback)
    if not access.is_signed_chat(message.chat.id):
        return await notify(callback, "Сначала откройте доступ участникам", alert=True)

    config = sett.get("config")
    config["playerok"]["notifications"]["chat_id"] = str(message.chat.id) # в конфиге строка: restore_config откатит int на дефолт
    sett.set("config", config)
    await message.edit_text(text=templ.group_notify_text(), parse_mode="HTML")
    await notify(callback, "📢 Уведомления теперь приходят сюда")


@router.callback_query(F.data == "grp_leave", access.is_owner)
async def callback_group_leave(callback: CallbackQuery, bot: Bot):
    message = group_message(callback)
    if not message:
        return await answer_callback(bot, callback)
    await answer_callback(bot, callback)
    await drop_group(bot, message.chat.id)
