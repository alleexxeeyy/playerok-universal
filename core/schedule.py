import math
import time
from datetime import datetime
from logging import getLogger

from core.storage import store, StorageWriteError
from data import SCHEDULE


logger = getLogger("universal.schedule")

BUMP = "playerok.auto_bump_items"
BUMP_CHECK = "playerok.auto_bump_items.check"
WITHDRAWAL = "playerok.auto_withdrawal"
API_KEY_REMINDER = "playerok.api_key_reminder"


def to_timestamp(value) -> float | None:
    if isinstance(value, bool) or value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        try: value = float(value)
        except OverflowError: return None
        return value if math.isfinite(value) else None
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value).timestamp()
        except ValueError:
            pass
    return None


class Schedule:
    def __init__(self, path: str):
        self.path = path

    def last_run(self, key: str) -> float | None:
        value = to_timestamp(store.get(self.path, {}).get(key))
        now = time.time()
        if value is not None and value > now:
            # часы перевели назад — считаем, что запуск был сейчас, и запоминаем это, иначе интервал не наступит,
            # пока время не догонит старую метку
            self.mark_run(key, now)
            return now
        return value

    def mark_run(self, key: str, at: float | None = None):
        try:
            with store.edit(self.path, {}) as schedule:
                schedule[key] = time.time() if at is None else at
        except StorageWriteError:
            pass

    def next_run(self, key: str, interval: float) -> float:
        last = self.last_run(key)
        return time.time() if last is None else last + interval

    def is_due(self, key: str, interval: float) -> bool:
        last = self.last_run(key)
        return last is None or time.time() >= last + interval

    def migrate(self, values: dict) -> list[str]:
        current = store.get(self.path, {})
        moved = {}
        for key, value in values.items():
            if key in current:
                continue
            timestamp = to_timestamp(value)
            if timestamp is not None:
                moved[key] = timestamp
            elif value:
                logger.warning(f"Не удалось разобрать время «{value}» для {key}, считаю, что события ещё не было")
        if moved:
            try:
                with store.edit(self.path, {}) as schedule:
                    for key, timestamp in moved.items():
                        schedule.setdefault(key, timestamp)
            except StorageWriteError:
                pass
        return list(moved)


schedule = Schedule(SCHEDULE.path)


def migrate_config_times(config: dict) -> list[str]:
    bump = config["playerok"]["auto_bump_items"]
    return schedule.migrate({
        BUMP: bump.get("last_time"),
        BUMP_CHECK: bump.get("last_check_time"),
        WITHDRAWAL: config["playerok"]["auto_withdrawal"].get("last_time")
    })
