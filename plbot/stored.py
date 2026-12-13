import json
import threading
from logging import getLogger

import settings
import data
from core.storage import store, StorageWriteError


logger = getLogger("universal.playerok")

SETTINGS_ATTRS = (
    "config", "messages", "custom_commands", "auto_deliveries", "auto_restore_items",
    "auto_complete_deals", "auto_bump_items", "data_replacement"
)
DATA_ATTRS = ("initialized_users", "saved_items", "cached_orders", "bumped_items")


def _file(name: str):
    for file in settings.DATA:
        if file.name == name:
            return file, settings.restore_config if file.need_restore else None
    for file in data.DATA:
        if file.name == name:
            return file, None
    raise KeyError(name)


def _merge(base, mine, current):
    if isinstance(base, dict) and isinstance(mine, dict) and isinstance(current, dict):
        result = dict(current)
        for key in base.keys() - mine.keys():
            result.pop(key, None)
        for key, value in mine.items():
            if key not in base or base[key] != value:
                result[key] = value
        return result
    if isinstance(base, list) and isinstance(mine, list) and isinstance(current, list):
        removed = [x for x in base if x not in mine]
        result = [x for x in current if x not in removed]
        result += [x for x in mine if x not in base and x not in result]
        return result
    return mine


class _Copy:
    __slots__ = ("text", "value")

    def __init__(self, text: str, value):
        self.text = text
        self.value = value

    def changed(self) -> bool:
        try:
            return json.dumps(self.value, ensure_ascii=False, indent=4) != self.text
        except (TypeError, ValueError):
            return True


class StoredAttr:
    def __set_name__(self, owner, name):
        self.name = name

    def __get__(self, obj, objtype=None):
        if obj is None:
            return self
        return obj._stored.get(self.name)

    def __set__(self, obj, value):
        obj._stored.replace(self.name, value)


class StoredCopies:
    def __init__(self):
        self._lock = threading.RLock()
        self._copies: dict[str, _Copy] = {}
        self._warned = set()

    def get(self, name: str):
        file, restore = _file(name)
        with self._lock:
            copy = self._copies.get(name)
            if copy is not None and copy.text is store.text(file.path, file.default, restore):
                return copy.value
            pending = self._copies.pop(name, None) if copy is not None and name in DATA_ATTRS and copy.changed() else None
        if pending is not None:
            self._save(name, pending)
        with self._lock:
            text = store.text(file.path, file.default, restore)
            copy = self._copies.get(name)
            if copy is None or copy.text is not text:
                copy = self._copies[name] = _Copy(text, json.loads(text))
            return copy.value

    def replace(self, name: str, value):
        file, restore = _file(name)
        self._warn_once(f"set:{name}", f"Плагин присваивает plbot.{name} — это устарело, используйте sett.set / Data.set")
        with self._lock:
            self._copies[name] = _Copy(store.text(file.path, file.default, restore), value)

    def tick(self):
        pending = []
        with self._lock:
            for name, copy in list(self._copies.items()):
                if copy.changed():
                    del self._copies[name]
                    if name in DATA_ATTRS:
                        pending.append((name, copy))
        for name, copy in pending:
            self._save(name, copy)

    def _save(self, name: str, copy: _Copy):
        file, _ = _file(name)
        self._warn_once(
            f"save:{name}",
            f"Плагин меняет plbot.{name} напрямую — сохраняю, но лучше используйте Data.edit(\"{name}\")"
        )
        try:
            base = json.loads(copy.text)
            with store.edit(file.path, file.default) as current:
                merged = _merge(base, copy.value, current)
                if isinstance(current, dict):
                    current.clear()
                    current.update(merged)
                else:
                    current[:] = merged
        except (StorageWriteError, RuntimeError, TypeError, ValueError) as e:
            logger.error(f"Не удалось сохранить plbot.{name}: {e}")

    def _warn_once(self, key: str, text: str):
        if key not in self._warned:
            self._warned.add(key)
            logger.warning(text)
