from dataclasses import dataclass
import pytz
from datetime import datetime


# объекты приходят и из PlayerokAPI 2.0 (ядро), и из 1.x (старые плагины передают свои события) — сверяем по именам
ROLE_NAMES = {
    "USER": "Пользователь",
    "MODERATOR": "Модератор",
    "BOT": "Бот",
    "CHECKER": "Проверяющий",
    "POSTMODERATOR": "Постмодератор",
    "SECURITY": "Служба безопасности"
}
DEAL_STATUSES = {
    "PAID": "Оплачено",
    "PENDING": "В ожидании",
    "SENT": "Товар отправлен",
    "CONFIRMED": "Выполнено",
    "CONFIRMED_AUTOMATICALLY": "Подтверждено автоматически",
    "ROLLED_BACK": "Возврат"
}
CHAT_TYPES = {"PM": "Приватный", "NOTIFICATIONS": "Уведомления", "SUPPORT": "Поддержка"}
CHAT_STATUSES = {"NEW": "Новый", "FINISHED": "Активный"}


def _name(value) -> str | None:
    return getattr(value, "name", value) if value is not None else None


def _created_at(value) -> str:
    if not value:
        return "-"
    if not isinstance(value, datetime):
        value = str(value)
        if value.endswith("Z"):
            value = value[:-1] + "+00:00"
        value = datetime.fromisoformat(value)
    return value.astimezone(pytz.timezone("Europe/Moscow")).strftime("%d.%m %H:%M:%S")


def _other_user(chat):
    from plbot.playerokbot import get_playerok_bot as plbot
    me = plbot().account_id
    return next((u for u in chat.users or [] if u.id != me), None)


@dataclass
class MsgAccount:
    id: str
    username: str
    email: str
    role: str
    avatar_url: str
    rating: int
    reviews_count: int
    created_at: str


def msg_account(data) -> MsgAccount:
    if not data:
        return None

    return MsgAccount(
        id=data.id or "-",
        username=data.username or "-",
        email=data.email or "-",
        role=ROLE_NAMES.get(_name(data.role), "-"),
        avatar_url=data.avatar_url or "-",
        rating=data.rating or "-",
        reviews_count=data.reviews_count or "-",
        created_at=_created_at(data.created_at)
    )


@dataclass
class MsgUser:
    id: str
    username: str
    role: str
    avatar_url: str
    is_online: str
    is_blocked: str
    rating: int
    reviews_count: int
    created_at: str


def msg_user(data) -> MsgUser:
    if not data:
        return None

    return MsgUser(
        id=data.id or "-",
        username=data.username or "-",
        role=ROLE_NAMES.get(_name(data.role), "-"),
        avatar_url=data.avatar_url or "-",
        is_online="Онлайн" if data.is_online else "Оффлайн",
        is_blocked="Заблокирован" if data.is_blocked else "Свободен",
        rating=data.rating or "-",
        reviews_count=data.reviews_count or "-",
        created_at=_created_at(data.created_at)
    )


def msg_user_from_chat(data) -> MsgUser:
    if data is None:
        return
    return msg_user(_other_user(data))


@dataclass
class MsgItem:
    id: str
    slug: str
    name: str
    description: str
    price: int
    raw_price: str
    game: str
    category: str


def msg_item(data) -> MsgItem:
    if not data:
        return None

    game = getattr(data, "game", None)
    category = getattr(data, "category", None)
    return MsgItem(
        id=data.id or "-",
        slug=data.slug or "-",
        name=data.name or "-",
        description=getattr(data, "description", None) or "-",
        price=data.price or "-",
        raw_price=data.raw_price or "-",
        game=game.name if game and game.name else "-",
        category=category.name if category and category.name else "-"
    )


@dataclass
class MsgDeal:
    id: str
    status: str
    user: MsgUser
    item: MsgItem
    created_at: str
    completed_at: str


def msg_deal(data) -> MsgDeal:
    if not data:
        return None

    return MsgDeal(
        id=data.id or "-",
        status=DEAL_STATUSES.get(_name(data.status), "-"),
        user=msg_user(data.user) if data.user else "-",
        item=msg_item(data.item) if data.item else "-",
        created_at=_created_at(data.created_at),
        completed_at=_created_at(data.completed_at)
    )


@dataclass
class MsgChat:
    id: str
    type: str
    status: str
    user: MsgUser
    last_message: str


def msg_chat(data) -> MsgChat:
    if not data:
        return None

    user = _other_user(data)
    return MsgChat(
        id=data.id or "-",
        type=CHAT_TYPES.get(_name(data.type), "-"),
        status=CHAT_STATUSES.get(_name(data.status), "-"),
        user=msg_user(user) if user else "-",
        last_message=data.last_message.text if data.last_message and data.last_message.text else "-"
    )
