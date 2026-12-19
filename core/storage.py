import os
import re
import json
import time
import shutil
import itertools
import threading
from contextlib import contextmanager
from datetime import datetime
from logging import getLogger


logger = getLogger("universal.storage")

_UNSET = object()
TMP_MARK = ".store-tmp-"
LEGACY_TMP_RE = re.compile(r"^tmp[a-z0-9_]{8}$")


class StorageWriteError(OSError):
    pass


def _dumps(value) -> str:
    return json.dumps(value, ensure_ascii=False, indent=4)


def _sig(st: os.stat_result) -> tuple:
    return (st.st_mtime_ns, st.st_size, st.st_ino)


def _read(path: str) -> bytes:
    with open(path, "rb") as f:
        return f.read()


def _parse(raw: bytes, default):
    if not raw.strip():
        raise ValueError("файл пустой")
    value = json.loads(raw.decode("utf-8-sig"))
    if isinstance(default, (dict, list)) and type(value) is not type(default):
        raise ValueError(f"в файле должен быть {'объект {...}' if isinstance(default, dict) else 'список [...]'}")
    return value


def _describe(e: Exception) -> str:
    if isinstance(e, json.JSONDecodeError):
        return f"ошибка в строке {e.lineno}, столбце {e.colno}"
    if isinstance(e, UnicodeDecodeError):
        return "файл сохранён не в кодировке UTF-8"
    return str(e)


def _rel(path: str) -> str:
    try:
        rel = os.path.relpath(path)
    except ValueError:
        return path
    return path if rel.startswith("..") else rel


class _Entry:
    def __init__(self, path: str, default, restore):
        self.path = path
        self.default = default
        self.default_src = default
        self.restore = restore
        self.lock = threading.RLock()
        self.text = None
        self.disk = None
        self.sig = None
        self.dirty = False
        self.bad = None
        self.broken = False
        self.warned_sig = _UNSET
        self.copied_sig = _UNSET
        self.missing_since = None
        self.last_full = time.monotonic()
        self.last_error = None
        self.conflict_warned = False
        self.pending_restore = False
        self.checking = False # замок держит наблюдатель, а не чужой edit


class JsonStore:
    def __init__(self, watch: bool = True):
        self.watch = watch
        self.watch_interval = 1
        self.full_check_interval = 30
        self.settle_time = 1
        self.replace_attempts = 10
        self.replace_delay = 0.05
        self.broken_dir = os.path.join("bot_data", "broken")
        self._entries: dict[str, _Entry] = {}
        self._lock = threading.Lock()
        self._local = threading.local()
        self._counter = itertools.count()
        self._cleaned_dirs = set()
        self._watcher_pid = None
        self._warning_handler = None
        self._pending_warnings = []

    def get(self, path: str, default=_UNSET, restore=None):
        return json.loads(self.text(path, default, restore))

    def text(self, path: str, default=_UNSET, restore=None) -> str:
        e = self._entry(path, default, restore)
        # наблюдателя ждём (он держит файл миллисекунды), иначе сразу после прямой записи в файл отдали бы прошлое значение;
        # чужой edit не ждём — внутри него может быть что угодно
        if not self._editing() and (e.lock.acquire(blocking=False) or (e.checking and e.lock.acquire(timeout=1))):
            try:
                self._sync(e)
            finally:
                e.lock.release()
        if e.text is None:
            raise FileNotFoundError(path)
        return e.text

    def set(self, path: str, value, default=_UNSET, restore=None):
        self._forbid_nested()
        text = _dumps(value)
        e = self._entry(path, default, restore)
        with e.lock:
            self._sync(e)
            if not self._same(e, text):
                self._commit(e, text)

    @contextmanager
    def edit(self, path: str, default=_UNSET, restore=None):
        self._forbid_nested()
        e = self._entry(path, default, restore)
        with e.lock:
            self._local.editing = True
            try:
                self._sync(e)
                if e.text is None:
                    raise FileNotFoundError(path)
                value = json.loads(e.text)
                yield value
                text = _dumps(value)
                if not self._same(e, text):
                    self._commit(e, text)
            finally:
                self._local.editing = False

    def problem(self, path: str, default=_UNSET, restore=None) -> str | None:
        e = self._entry(path, default, restore)
        return e.bad[2] if e.broken and e.bad else None

    def set_warning_handler(self, handler):
        self._warning_handler = handler
        pending, self._pending_warnings = self._pending_warnings, []
        for text in pending:
            self._emit(text)

    def check(self, full: bool = False):
        now = time.monotonic()
        with self._lock:
            entries = list(self._entries.values())
        for e in entries:
            if not e.lock.acquire(blocking=False):
                continue
            e.checking = True
            try:
                due = full or now - e.last_full >= self.full_check_interval
                if due:
                    e.last_full = now
                self._sync(e, flush=True, full=due, create=False)
            except Exception:
                logger.debug(f"Ошибка при проверке {_rel(e.path)}", exc_info=True)
            finally:
                e.checking = False
                e.lock.release()

    def _editing(self) -> bool:
        return getattr(self._local, "editing", False)

    def _forbid_nested(self):
        if self._editing():
            raise RuntimeError("Внутри edit() нельзя записывать файлы: сначала закончите блок edit")

    def _same(self, e: _Entry, text: str) -> bool:
        # битый файл без настоящего изменения не перезаписываем — пользователь может как раз его править
        return text == e.text and not e.dirty and e.sig is not None

    def _entry(self, path: str, default, restore) -> _Entry:
        key = os.path.normcase(os.path.abspath(path))
        e = self._entries.get(key)
        if e is None:
            with self._lock:
                e = self._entries.get(key)
                if e is None:
                    e = _Entry(os.path.abspath(path), self._copy(default), restore)
                    self._clean_dir(os.path.dirname(e.path))
                    with e.lock:
                        self._load(e)
                    self._entries[key] = e
                    self._start_watcher()
            return e
        if default is _UNSET or default is e.default_src:
            return e
        if e.default is _UNSET:
            e.default, e.default_src, e.restore = self._copy(default), default, restore
            e.pending_restore = restore is not None
            if e.text is None:
                e.text = _dumps(e.default)
        elif not e.conflict_warned and (restore is not e.restore or default != e.default):
            e.conflict_warned = True
            logger.warning(f"Файл {_rel(e.path)} подключён дважды с разными шаблонами, использую первый")
        return e

    def _copy(self, default):
        return default if default is _UNSET else json.loads(_dumps(default))

    def _restored(self, e: _Entry, value):
        if e.restore and isinstance(value, dict) and isinstance(e.default, dict):
            return e.restore(value, e.default)
        return value

    def _load(self, e: _Entry):
        sig, reason = None, ""
        for attempt in range(3):
            if attempt:
                time.sleep(0.1)
            try:
                st = os.stat(e.path)
                raw = _read(e.path)
            except FileNotFoundError:
                if e.default is not _UNSET:
                    e.text = _dumps(e.default)
                    self._try_commit(e)
                return
            except OSError as ex:
                sig, reason = None, f"нет доступа к файлу ({ex.strerror or ex})"
                continue
            sig = _sig(st)
            try:
                value = _parse(raw, e.default)
            except ValueError as ex:
                reason = _describe(ex)
                continue
            restored = self._restored(e, value)
            e.text, e.disk, e.sig = _dumps(restored), raw, sig
            if restored != value:
                self._try_commit(e)
            return

        e.text = None if e.default is _UNSET else _dumps(e.default)
        e.sig, e.bad, e.broken, e.warned_sig = sig, (sig, time.monotonic(), reason), True, sig
        self._warn(
            f"Файл {_rel(e.path)} не читается: {reason}. Бот работает со стандартными значениями этого файла, "
            f"сам файл не трогаю. Исправьте его — бот подхватит исправление без перезапуска"
        )

    def _sync(self, e: _Entry, flush: bool = False, full: bool = False, create: bool = True):
        if e.pending_restore:
            e.pending_restore = False
            value = json.loads(e.text)
            restored = self._restored(e, value)
            if restored != value:
                e.text = _dumps(restored)
                self._try_commit(e)
        if e.dirty:
            if flush and e.text is not None:
                self._try_commit(e)
            return
        try:
            st = os.stat(e.path)
        except FileNotFoundError:
            self._missing(e, create)
            return
        except OSError:
            return
        e.missing_since = None
        sig = _sig(st)
        if not full and sig == e.sig:
            if e.bad and e.warned_sig != sig and time.monotonic() - e.bad[1] >= self.settle_time:
                self._mark_broken(e)
            return

        try:
            raw = _read(e.path)
        except FileNotFoundError:
            self._missing(e, create)
            return
        except OSError:
            return

        if raw == e.disk:
            e.sig = sig
            if e.bad:
                self._mark_fixed(e)
            return
        try:
            value = _parse(raw, e.default)
        except ValueError as ex:
            if not e.bad or e.bad[0] != sig:
                e.bad = (sig, time.monotonic(), _describe(ex))
            e.sig = sig
            return

        if e.bad:
            self._mark_fixed(e)
        restored = self._restored(e, value)
        e.text, e.disk, e.sig = _dumps(restored), raw, sig
        logger.debug(f"Файл {_rel(e.path)} изменён снаружи, значения обновлены")
        if restored != value:
            self._try_commit(e)

    def _missing(self, e: _Entry, create: bool):
        now = time.monotonic()
        if e.missing_since is None:
            e.missing_since = now
            return
        if now - e.missing_since < self.settle_time or e.default is _UNSET:
            return
        if e.sig is not None:
            e.text, e.disk, e.sig, e.bad, e.broken = _dumps(e.default), None, None, None, False
            logger.warning(f"Файл {_rel(e.path)} удалён, значения сброшены к стандартным")
        if create or os.path.isdir(os.path.dirname(e.path)):
            self._try_commit(e)

    def _mark_broken(self, e: _Entry):
        e.broken, e.warned_sig = True, e.bad[0]
        self._warn(
            f"Файл {_rel(e.path)} не читается: {e.bad[2]}. Бот работает с последними рабочими значениями, "
            f"файл не трогаю. Исправьте его — бот подхватит исправление без перезапуска. Если бот сам изменит "
            f"этот файл, испорченная версия сохранится в {self.broken_dir}"
        )

    def _mark_fixed(self, e: _Entry):
        if e.broken:
            logger.info(f"Файл {_rel(e.path)} снова читается")
        e.bad, e.broken, e.warned_sig = None, False, _UNSET

    def _try_commit(self, e: _Entry):
        try:
            self._commit(e, e.text)
        except StorageWriteError:
            pass

    def _commit(self, e: _Entry, text: str):
        data = text.encode("utf-8")
        e.text = text
        try:
            if e.bad:
                self._keep_broken_copy(e)
            os.makedirs(os.path.dirname(e.path), exist_ok=True)
            self._atomic_write(e.path, data)
            st = os.stat(e.path)
        except OSError as ex:
            e.dirty = True
            if e.last_error != str(ex):
                e.last_error = str(ex)
                logger.error(f"Не удалось записать {_rel(e.path)}: {ex}. Значения держу в памяти, повторю запись")
            raise StorageWriteError(f"Не удалось записать {_rel(e.path)}: {ex}") from ex
        e.disk, e.sig, e.dirty, e.missing_since = data, _sig(st), False, None
        if e.bad:
            e.bad, e.broken, e.warned_sig = None, False, _UNSET
        if e.last_error:
            e.last_error = None
            logger.info(f"Файл {_rel(e.path)} записан")

    def _atomic_write(self, path: str, data: bytes):
        folder, name = os.path.split(path)
        tmp = os.path.join(folder, f".{name}{TMP_MARK}{os.getpid()}-{next(self._counter)}")
        try:
            mode = os.stat(path).st_mode & 0o777
        except OSError:
            mode = 0o600
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), mode)
            with open(fd, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            for attempt in range(self.replace_attempts):
                try:
                    os.replace(tmp, path)
                    return
                except PermissionError:
                    if attempt == self.replace_attempts - 1:
                        raise
                    time.sleep(self.replace_delay)
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass

    def _keep_broken_copy(self, e: _Entry):
        if e.copied_sig == e.sig or not os.path.exists(e.path):
            return
        root, ext = os.path.splitext(re.sub(r"[\\/:]+", "__", _rel(e.path)).lstrip("_."))
        dest = os.path.join(self.broken_dir, f"{root}.{datetime.now().strftime('%Y-%m-%d_%H-%M-%S')}{ext}")
        os.makedirs(self.broken_dir, exist_ok=True)
        shutil.copyfile(e.path, dest)
        e.copied_sig = e.sig
        logger.warning(f"Испорченная версия {_rel(e.path)} сохранена в {dest}")

    def _clean_dir(self, folder: str):
        if folder in self._cleaned_dirs:
            return
        self._cleaned_dirs.add(folder)
        try:
            names = os.listdir(folder)
        except OSError:
            return
        own = f"{TMP_MARK}{os.getpid()}-"
        for name in names:
            path = os.path.join(folder, name)
            try:
                if TMP_MARK in name and own not in name:
                    os.remove(path)
                elif LEGACY_TMP_RE.match(name) and os.path.isfile(path) and time.time() - os.path.getmtime(path) > 3600:
                    os.remove(path)
            except OSError:
                pass

    def _start_watcher(self):
        if not self.watch or self._watcher_pid == os.getpid():
            return
        self._watcher_pid = os.getpid()
        threading.Thread(target=self._watch, name="storage-watcher", daemon=True).start()

    def _watch(self):
        while True:
            time.sleep(self.watch_interval)
            self.check()

    def _warn(self, text: str):
        logger.warning(text)
        if self._warning_handler is None:
            self._pending_warnings = (self._pending_warnings + [text])[-20:]
        else:
            self._emit(text)

    def _emit(self, text: str):
        def run():
            try:
                self._warning_handler(text)
            except Exception:
                logger.debug("Не удалось отправить предупреждение хранилища", exc_info=True)
        threading.Thread(target=run, name="storage-warning", daemon=True).start()


store = JsonStore()
