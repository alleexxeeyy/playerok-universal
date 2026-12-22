import copy
from dataclasses import dataclass
from logging import getLogger

from core.storage import store, StorageWriteError


logger = getLogger("universal.settings")


@dataclass
class SettingsFile:
    name: str
    path: str
    need_restore: bool
    default: list | dict


CONFIG = SettingsFile(
    name="config",
    path="bot_settings/config.json",
    need_restore=True,
    default={
        "playerok": {
            "api": {
                "cookies": "",
                "user_agent": "",
                "proxy": "",
                "requests_timeout": 30,
                "engine": "v2",
                "min_request_interval_ms": 0
            },
            "watermark": {
                "enabled": True,
                "value": "©️ 𝗣𝗹𝗮𝘆𝗲𝗿𝗼𝗸 𝗨𝗻𝗶𝘃𝗲𝗿𝘀𝗮𝗹"
            },
            "read_chat": True,
            "auto_restore_items": {
                "sold": True,
                "expired": False,
                "all": True,
                "free": True,
                "premium": True,
                "publish_status": "last",
                "recreate": False
            },
            "auto_complete_deals": {
                "enabled": False,
                "all": True
            },
            "blacklist": {
                "auto_refund": False
            },
            "auto_bump_items": {
                "enabled": False,
                "mode": "interval",
                "interval": 3600,
                "position": 10,
                "cooldown": 600,
                "check_interval": 120,
                "all": False,
                "last_time": "",
                "last_check_time": "",
                "night": {
                    "enabled": False,
                    "interval": 14400,
                    "position": 25,
                    "time_from": "23:00",
                    "time_to": "08:00"
                }
            },
            "auto_withdrawal": {
                "enabled": False,
                "interval": 86400,
                "last_time": "",
                "credentials_type": "",
                "card_id": "",
                "sbp_bank_id": "",
                "sbp_phone_number": "",
                "usdt_address": ""
            },
            "notifications": {
                "enabled": True,
                "chat_id": "",
                "events": {
                    "new_user_message": True,
                    "new_system_message": True,
                    "new_deal": True,
                    "new_review": True,
                    "new_problem": True,
                    "deal_status_changed": True,
                    "item_restored": True,
                    "item_bumped": True,
                    "withdrawal_requested": True
                }
            },
        },
        "telegram": {
            "api": {
                "token": "",
                "proxy": "",
                "custom_api_url": ""
            },
            "bot": {
                "password": "",
                "signed_users": [],
                "signed_chats": [],
                "access_requests": True
            }
        },
        "updates": {
            "auto_update": True,
            "notify": True
        },
        "logs": {
            "max_file_size": 512
        }
    }
)
MESSAGES = SettingsFile(
    name="messages",
    path="bot_settings/messages.json",
    need_restore=True,
    default={
        "first_message": {
            "label": "👋 Приветствие",
            "enabled": True,
            "text": [
                "👋 Привет, {user.username}, я бот-помощник 𝗣𝗹𝗮𝘆𝗲𝗿𝗼𝗸 𝗨𝗻𝗶𝘃𝗲𝗿𝘀𝗮𝗹",
                "",
                "💡 Если вы хотите поговорить с продавцом, напишите команду !продавец, чтобы я пригласил его в этот диалог"
            ]
        },
        "cmd_error": {
            "label": "❌ Ошибка команды",
            "enabled": True,
            "text": [
                "❌ При вводе команды произошла ошибка: {error}"
            ]
        },
        "cmd_seller": {
            "label": "💬 Вызов продавца",
            "enabled": True,
            "text": [
                "💬 Продавец был вызван в этот чат. Ожидайте, пока он подключится к диалогу..."
            ]
        },
        "new_deal": {
            "label": "📋 Новая сделка",
            "enabled": False,
            "text": [
                "📋 Спасибо за покупку «{item.name}» за {item.price}₽",
                "",
                "Меня сейчас может не быть на месте, чтобы позвать его, используйте команду !продавец"
            ]
        },
        "deal_sent": {
            "label": "✅ Товар отправлен",
            "enabled": False,
            "text": [
                "✅ Я подтвердил выполнение вашего заказа! Если вы не получили купленный товар - напишите это в чате"
            ]
        },
        "deal_confirmed": {
            "label": "🌟 Сделка подтверждена",
            "enabled": False,
            "text": [
                "🌟 Спасибо за успешную сделку. Буду рад, если оставите отзыв. Жду вас в своём магазине в следующий раз, удачи!"
            ]
        },
        "deal_refunded": {
            "label": "📦 Возврат сделки",
            "enabled": False,
            "text": [
                "📦 Заказ был возвращён. Надеюсь, эта сделка не принесла вам неудобств. Жду вас в своём магазине в следующий раз, удачи!"
            ]
        },
        "deal_has_problem": {
            "label": "🙏 Проблема в сделке",
            "enabled": False,
            "text": [
                "🙏 Пожалуйста, напишите, с чем у вас возникли проблемы, чтобы я смог вам помочь.",
                "",
                "❗ Если меня нет в сети, позовите командой !продавец"
            ]
        },
        "new_review": {
            "label": "✨ Спасибо за отзыв",
            "enabled": False,
            "text": [
                "✨ Спасибо за {review_rating}⭐ отзыв! Надеюсь, вам понравилось качество выполненной работы"
            ]
        },
        "blacklist_deal_refunded": {
            "label": "🚫 Возврат сделки из ЧС",
            "enabled": True,
            "text": [
                "🚫 Вы находитесь в чёрном списке продавца, поэтому сделка была возвращена"
            ]
        }
    }
)
CUSTOM_COMMANDS = SettingsFile(
    name="custom_commands",
    path="bot_settings/custom_commands.json",
    need_restore=False,
    default={}
)
AUTO_DELIVERIES = SettingsFile(
    name="auto_deliveries",
    path="bot_settings/auto_deliveries.json",
    need_restore=False,
    default=[]
)
AUTO_RESTORE_ITEMS = SettingsFile(
    name="auto_restore_items",
    path="bot_settings/auto_restore_items.json",
    need_restore=False,
    default={
        "included": [],
        "excluded": []
    }
)
AUTO_COMPLETE_DEALS = SettingsFile(
    name="auto_complete_deals",
    path="bot_settings/auto_complete_deals.json",
    need_restore=False,
    default={
        "included": [],
        "excluded": []
    }
)
AUTO_BUMP_ITEMS = SettingsFile(
    name="auto_bump_items",
    path="bot_settings/auto_bump_items.json",
    need_restore=False,
    default={
        "included": [],
        "excluded": []
    }
)
FAST_REPLIES = SettingsFile(
    name="fast_replies",
    path="bot_settings/fast_replies.json",
    need_restore=False,
    default=[]
)
DATA_REPLACEMENT = SettingsFile(
    name="data_replacement",
    path="bot_settings/data_replacement.json",
    need_restore=False,
    default=[]
)
BLACKLIST = SettingsFile(
    name="blacklist",
    path="bot_settings/blacklist.json",
    need_restore=True,
    default={
        "users": {}
    }
)
DATA = [CONFIG, MESSAGES, CUSTOM_COMMANDS, AUTO_DELIVERIES, AUTO_RESTORE_ITEMS, AUTO_COMPLETE_DEALS, AUTO_BUMP_ITEMS, FAST_REPLIES, DATA_REPLACEMENT, BLACKLIST]


def restore_config(config: dict, default: dict):
    """
    Восстанавливает недостающие параметры в конфиге из стандартного шаблона.
    И удаляет параметры из конфига, которых нету в стандартном шаблоне.

    :param config: Текущий конфиг.
    :type config: `dict`

    :param default: Стандартный шаблон конфига.
    :type default: `dict`

    :return: Восстановленный конфиг.
    :rtype: `dict`
    """
    config = copy.deepcopy(config)

    def check_default(config, default):
        for key, value in dict(default).items():
            if key not in config:
                config[key] = copy.deepcopy(value)
            elif type(value) is not type(config[key]):
                config[key] = copy.deepcopy(value)
            elif isinstance(value, dict) and isinstance(config[key], dict):
                check_default(config[key], value)
        return config

    config = check_default(config, default)
    return config
    

def get_json(path: str, default: dict, need_restore: bool = True) -> dict:
    """
    Получает данные файла настроек.
    Создаёт файл настроек, если его нет.
    Добавляет новые данные, если такие есть.

    :param path: Путь к json файлу.
    :type path: `str`

    :param default: Стандартный шаблон файла.
    :type default: `dict`

    :param need_restore: Нужно ли сделать проверку на целостность конфига.
    :type need_restore: `bool`
    """
    return store.get(path, default, restore_config if need_restore else None)
    

def set_json(path: str, new: dict):
    """
    Устанавливает новые данные в файл настроек.

    :param path: Путь к json файлу.
    :type path: `str`

    :param new: Новые данные.
    :type new: `dict`
    """
    store.set(path, new)


def config_problem() -> str | None:
    return store.problem(CONFIG.path, CONFIG.default, restore_config)


def _find(name: str, data: list[SettingsFile]) -> SettingsFile | None:
    return next((file for file in data if file.name == name), None)


def _restore(file: SettingsFile):
    return restore_config if getattr(file, "need_restore", False) else None


class Settings:
    
    @staticmethod
    def get(name: str, data: list[SettingsFile] = DATA) -> dict | list | None:
        file = _find(name, data)
        if file is None:
            return None
        return store.get(file.path, file.default, _restore(file))

    @staticmethod
    def set(name: str, new: list | dict, data: list[SettingsFile] = DATA) -> bool:
        file = _find(name, data)
        if file is None:
            logger.error(f"Не удалось сохранить настройки «{name}»: такого файла нет")
            return False
        try:
            store.set(file.path, new, file.default, _restore(file))
            return True
        except StorageWriteError:
            return False
        except (TypeError, ValueError) as e:
            logger.error(f"Не удалось сохранить {file.path}: {e}")
            return False

    @staticmethod
    def edit(name: str, data: list[SettingsFile] = DATA):
        file = _find(name, data)
        if file is None:
            raise KeyError(f"Нет файла настроек «{name}»")
        return store.edit(file.path, file.default, _restore(file))

    @staticmethod
    def get_message_label(message_id: str) -> str:
        return MESSAGES.default.get(message_id, {}).get("label") or message_id
