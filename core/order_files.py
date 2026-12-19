import hashlib
import json
import os
import tempfile
from pathlib import Path

from core.orders import OrderConflict, OrderJournal


def _unique(pairs):
    records = dict(pairs)
    if len(records) != len(pairs):
        raise OrderConflict("Повторяющийся ключ в истории заказов")
    return records


def _hash(raw):
    return hashlib.sha256(raw).hexdigest()


def _write(path, raw):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        tmp = Path(file.name)
        try:
            file.write(raw)
            file.flush()
            os.fsync(file.fileno())
        except BaseException:
            file.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


class OrderFiles:
    def __init__(self, account, plugin, directory, paths, index, verify):
        self.seller = str(account.id or "")
        self.plugin = plugin
        self.paths = {name: Path(path) for name, path in paths.items()}
        source = next(iter(self.paths.values())).parent
        self.marker = source / "order_journal.json"
        pending = source / "order_journal.pending"
        self.key = self.seller, plugin
        self.stamps = {}
        first = not self.marker.exists()
        if not self.seller:
            raise OrderConflict("Аккаунт Playerok не загружен")
        source.mkdir(parents=True, exist_ok=True)
        self.journal = OrderJournal.open(directory, first=first and not pending.exists())
        registered = self.journal.registration(*self.key)
        if first and registered and not pending.exists():
            raise OrderConflict("Нет привязки истории к журналу")
        if first and not registered and not pending.exists() and not any(p.exists() for p in self.paths.values()):
            if (source / "order_status.json").exists():
                raise OrderConflict("Отсутствуют файлы заказов")
            for path in self.paths.values():
                with path.open("xb") as file:
                    file.write(b"{}")
                    file.flush()
                    os.fsync(file.fileno())

        raw = self.read()
        self.hashes = {name: _hash(content) for name, content in raw.items()}
        if first:
            digest = _hash(json.dumps(self.hashes, sort_keys=True).encode())
            folder = self.journal.path.parent / plugin / digest
            folder.mkdir(mode=0o700, exist_ok=True, parents=True)
            for name, content in raw.items():
                target = folder / self.paths[name].name
                if not target.exists():
                    _write(target, content)
                if target.read_bytes() != content:
                    raise OrderConflict("Не удалось проверить резервную копию заказов")
        self.records = {name: json.loads(content, object_pairs_hook=_unique) for name, content in raw.items()}
        states = index(self.records)
        if first:
            binding = json.dumps([*self.key, digest]).encode()
            if pending.exists() and pending.read_bytes() != binding:
                raise OrderConflict("История или продавец изменились во время переноса")
            verify(account, self.records)
            if str(account.id) != self.seller or self.read() != raw:
                raise OrderConflict("История или продавец изменились во время проверки")
            _write(pending, binding)
            self.started = self.journal.import_history(*self.key, states, digest)
            self._checkpoint(first=True)
            _write(self.marker, json.dumps([*self.key, self.started, digest]).encode())
        else:
            if not registered or json.loads(self.marker.read_bytes()) != [*self.key, *registered]:
                raise OrderConflict("История принадлежит другому аккаунту или журналу")
            self.started = registered[0]
            self._checkpoint()
        self.binding = self.marker.read_bytes()
        self.registration = self.started, json.loads(self.binding)[3]
        pending.unlink(missing_ok=True)
        self.check(account)

    def read(self):
        return {name: path.read_bytes() for name, path in self.paths.items()}

    def _checkpoint(self, first=False):
        with self.journal._db(True) as db:
            if first:
                db.execute("""CREATE TABLE IF NOT EXISTS order_files (
                    seller TEXT, plugin TEXT, name TEXT, digest TEXT, pending TEXT,
                    PRIMARY KEY (seller, plugin, name))""")
                db.executemany("INSERT OR IGNORE INTO order_files VALUES (?, ?, ?, ?, NULL)",
                               [(*self.key, name, digest) for name, digest in self.hashes.items()])
            saved = db.execute("SELECT name, digest, pending FROM order_files WHERE seller=? AND plugin=?", self.key).fetchall()
            if len(saved) != len(self.hashes):
                raise OrderConflict("Неполный список файлов заказов")
            for name, digest, pending in saved:
                if name not in self.hashes or self.hashes[name] not in (digest, pending):
                    raise OrderConflict(f"Файл {name}.json не совпадает с журналом")
                if pending:
                    db.execute("UPDATE order_files SET digest=?, pending=NULL WHERE seller=? AND plugin=? AND name=?",
                               (self.hashes[name], *self.key, name))

    def check(self, account):
        if str(account.id) != self.seller or self.marker.read_bytes() != self.binding:
            raise OrderConflict("Изменилась привязка истории к продавцу")
        if self.journal.registration(*self.key) != self.registration:
            raise OrderConflict("Регистрация истории изменилась")
        for name, path in self.paths.items():
            st = path.stat()
            stamp = st.st_ino, st.st_size, st.st_mtime_ns
            if stamp != self.stamps.get(name):
                if _hash(path.read_bytes()) != self.hashes[name]:
                    raise OrderConflict(f"Файл {path.name} изменён извне")
                self.stamps[name] = stamp

    def save(self, account, name, records):
        self.check(account)
        raw = json.dumps(records, ensure_ascii=False, indent=4).encode()
        digest = _hash(raw)
        if digest == self.hashes[name]:
            return
        with self.journal._db(True) as db:
            changed = db.execute("""UPDATE order_files SET pending=? WHERE seller=? AND plugin=? AND name=?
                                  AND digest=? AND pending IS NULL""", (digest, *self.key, name, self.hashes[name]))
            if changed.rowcount != 1:
                raise OrderConflict(f"Версия файла {name}.json изменилась")
        _write(self.paths[name], raw)
        with self.journal._db(True) as db:
            changed = db.execute("""UPDATE order_files SET digest=?, pending=NULL
                                  WHERE seller=? AND plugin=? AND name=? AND pending=?""", (digest, *self.key, name, digest))
            if changed.rowcount != 1:
                raise OrderConflict(f"Не удалось подтвердить запись {name}.json")
        self.hashes[name] = digest
        self.stamps.pop(name, None)
