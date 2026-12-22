from html import escape
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton


NOT_ADMIN_NOTE = (
    "\n\n⚠️ <b>Я не администратор группы</b> — без этого я не увижу ответы на свои вопросы, когда меню просит что-то ввести, "
    "и не смогу убирать сообщения за собой. Сделайте меня администратором с правом удалять сообщения."
)


def group_offer_text(name: str, is_admin: bool):
    txt = (
        "<b>👋 Бота добавили в группу</b>"
        f"\n\nДобавил: <b>{escape(name)}</b>"
        "\n\nОткройте доступ участникам — и все, кто есть в группе, смогут пользоваться ботом прямо здесь: меню, чаты, сделки, товары."
        "\n\n<blockquote><b>⚠️ Важно</b>"
        "\n・ доступ получат все участники, в том числе те, кто вступит позже — по ссылке-приглашению или кого добавят админы"
        "\n・ участники сразу смогут читать чаты, отвечать покупателям и менять тексты сообщений. Сделки, платные действия, удаление товаров, авто-выдачу и профиль вы включаете сами в «👥 Группы»"
        "\n・ куки, прокси, вывод средств, пользователи, конфиги, логи, модули, плагины, перезапуск и обновления остаются только у владельца в личке с ботом</blockquote>"
    )
    if not is_admin:
        txt += NOT_ADMIN_NOTE
    return txt


def group_offer_kb():
    rows = [
        [InlineKeyboardButton(text="🔓 Открыть доступ участникам", callback_data="grp_trust")],
        [InlineKeyboardButton(text="🚪 Выйти из группы", callback_data="grp_leave")]
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def group_trusted_text(is_admin: bool):
    txt = (
        "<b>✅ Доступ открыт</b>"
        "\n\nУчастники группы могут пользоваться ботом здесь — меню открывается командой /start"
        "\n\n<blockquote><b>📢 Уведомления</b> можно присылать сюда, в группу. "
        "В них бывают данные выдачи — товары, коды, ключи. Их увидят все участники, в том числе новые, в истории чата.</blockquote>"
    )
    if not is_admin:
        txt += NOT_ADMIN_NOTE
    return txt


def group_trusted_kb():
    rows = [[InlineKeyboardButton(text="📢 Слать уведомления сюда", callback_data="grp_notify")]]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def group_notify_text():
    return (
        "<b>📢 Уведомления теперь приходят сюда</b>"
        "\n\nВернуть их в личку можно в личке с ботом: «🔔 Уведомления» → «💬 Чат» → «❌ Очистить»"
    )


def group_public_text():
    return (
        "<b>🔓 Это публичная группа</b>"
        "\n\nВ публичные группы бот не заходит: доступ к нему получил бы любой, кто её найдёт. "
        "Сделайте группу закрытой и добавьте бота снова."
    )


def group_anonymous_text():
    return (
        "<b>🕶 Бота добавили анонимно</b>"
        "\n\nЯ не могу проверить, кто меня добавил. Добавьте меня от своего аккаунта, а не от имени группы."
    )


def group_not_admin_text():
    return f"<b>⚠️ У бота забрали права администратора</b>{NOT_ADMIN_NOTE}"


def group_private_only_command_text(command: str):
    return f"🔒 /{escape(command)} работает только в личке с ботом"


def group_owner_command_text(command: str):
    return f"🔒 /{escape(command)} доступна только владельцу бота в личке"
