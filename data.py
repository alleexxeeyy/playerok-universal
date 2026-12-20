from dataclasses import dataclass
from logging import getLogger

from core.storage import store, StorageWriteError


logger = getLogger("universal.data")


@dataclass
class DataFile:
    name: str
    path: str
    default: list | dict


INITIALIZED_USERS = DataFile(
    name="initialized_users",
    path="bot_data/initialized_users.json",
    default=[]
)
SAVED_ITEMS = DataFile(
    name="saved_items",
    path="bot_data/saved_items.json",
    default=[]
)
CACHED_ORDERS = DataFile(
    name="cached_orders",
    path="bot_data/cached_orders.json",
    default={}
)
BUMPED_ITEMS = DataFile(
    name="bumped_items",
    path="bot_data/bumped_items.json",
    default={}
)
SCHEDULE = DataFile(
    name="schedule",
    path="bot_data/schedule.json",
    default={}
)
DATA = [INITIALIZED_USERS, SAVED_ITEMS, CACHED_ORDERS, BUMPED_ITEMS, SCHEDULE]

# служебные файлы — не попадают в экспорт конфигов
BOOT_MARKER = DataFile(
    name="boot_marker",
    path="bot_data/boot_marker.json",
    default={}
)
OWNER_LINK = DataFile(
    name="owner_link",
    path="bot_data/owner_link.json",
    default={}
)
ACCESS_REQUESTS = DataFile(
    name="access_requests",
    path="bot_data/access_requests.json",
    default={}
)
DISABLED_MODULES = DataFile(
    name="disabled_modules",
    path="bot_data/disabled_modules.json",
    default=[]
)
DELIVERY_PENDING = DataFile(
    name="delivery_pending",
    path="bot_data/delivery_pending.json",
    default={}
)
MENU_SECTIONS = DataFile(
    name="menu_sections",
    path="bot_data/menu_sections.json",
    default={}
)
DEALS = DataFile(
    name="deals",
    path="bot_data/deals.json",
    default={}
)
SYSTEM_DATA = [BOOT_MARKER, OWNER_LINK, ACCESS_REQUESTS, DISABLED_MODULES, DELIVERY_PENDING, MENU_SECTIONS, DEALS]


def get_json(path: str, default: dict | list) -> dict:
    """
    Получает содержимое файла данных.
    Создаёт файл данных, если его нет.

    :param path: Путь к json файлу.
    :type path: `str`

    :param default: Стандартная структура файла.
    :type default: `dict`
    """
    return store.get(path, default)
    

def set_json(path: str, new: dict):
    """
    Устанавливает новые данные в файл данных.

    :param path: Путь к json файлу.
    :type path: `str`

    :param new: Новые данные.
    :type new: `dict`
    """
    store.set(path, new)


def _find(name: str, data: list[DataFile]) -> DataFile | None:
    return next((file for file in data if file.name == name), None)


class Data:
    
    @staticmethod
    def get(name: str, data: list[DataFile] = DATA) -> dict | list | None:
        file = _find(name, data)
        if file is None:
            return None
        return store.get(file.path, file.default)

    @staticmethod
    def text(name: str, data: list[DataFile] = DATA) -> str | None:
        file = _find(name, data)
        if file is None:
            return None
        return store.text(file.path, file.default) # тот же объект строки, пока файл не менялся

    @staticmethod
    def set(name: str, new: list | dict, data: list[DataFile] = DATA) -> bool:
        file = _find(name, data)
        if file is None:
            logger.error(f"Не удалось сохранить данные «{name}»: такого файла нет")
            return False
        try:
            store.set(file.path, new, file.default)
            return True
        except StorageWriteError:
            return False
        except (TypeError, ValueError) as e:
            logger.error(f"Не удалось сохранить {file.path}: {e}")
            return False

    @staticmethod
    def edit(name: str, data: list[DataFile] = DATA):
        file = _find(name, data)
        if file is None:
            raise KeyError(f"Нет файла данных «{name}»")
        return store.edit(file.path, file.default)
