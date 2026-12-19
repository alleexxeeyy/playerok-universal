import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path
from threading import Lock


class OrderConflict(Exception):
    pass


class OrderJournal:
    _opening = Lock()

    @classmethod
    def open(cls, directory, *, first=False):
        with cls._opening:
            return cls(directory, create=first and not Path(directory).exists())

    def __init__(self, directory="bot_data/orders", *, create=False):
        root = Path(directory).resolve()
        self.path = root / "orders.sqlite3"
        self.uri = self.path.as_uri() + "?mode=rw"
        if create:
            root.mkdir(mode=0o700, parents=True)
            with closing(sqlite3.connect(self.path)) as db:
                db.executescript("""
                    BEGIN IMMEDIATE;
                    CREATE TABLE imports (
                        seller TEXT, plugin TEXT, started INTEGER, digest TEXT,
                        PRIMARY KEY (seller, plugin)
                    );
                    CREATE TABLE deals (
                        seller TEXT, deal TEXT, plugin TEXT, legacy_state TEXT,
                        PRIMARY KEY (seller, deal)
                    );
                    CREATE TABLE operations (
                        seller TEXT, deal TEXT, part TEXT, reference TEXT,
                        provider_id TEXT, created INTEGER,
                        PRIMARY KEY (seller, deal, part),
                        FOREIGN KEY (seller, deal) REFERENCES deals (seller, deal)
                    );
                    PRAGMA user_version=1;
                    COMMIT;
                """)
        with self._db() as db:
            if db.execute("PRAGMA quick_check").fetchall() != [("ok",)] or db.execute("PRAGMA foreign_key_check").fetchone():
                raise sqlite3.DatabaseError("Журнал заказов повреждён")

    @contextmanager
    def _db(self, write=False):
        with closing(sqlite3.connect(self.uri, uri=True)) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA synchronous=FULL")
            if write:
                db.execute("BEGIN IMMEDIATE")
            if db.execute("PRAGMA user_version").fetchone() != (1,):
                raise sqlite3.DatabaseError("Неизвестный формат журнала заказов")
            yield db

    @staticmethod
    def _check(*keys):
        if not all(isinstance(key, str) and key.strip() == key and key for key in keys):
            raise ValueError("Не заполнен идентификатор заказа, операции, плагина или аккаунта")

    def import_history(self, seller: str, plugin: str, states: dict[str, str], digest: str) -> int:
        self._check(seller, plugin, digest)
        states = dict(states)
        with self._db(True) as db:
            row = db.execute("SELECT started, digest FROM imports WHERE seller=? AND plugin=?", (seller, plugin)).fetchone()
            if row and row[1] != digest:
                raise OrderConflict("Исходная история изменилась после переноса")
            if not row:
                for deal, state in states.items():
                    self._check(deal, state)
                    db.execute("INSERT INTO deals VALUES (?, ?, ?, ?)", (seller, deal, plugin, state))
            saved = dict(db.execute("SELECT deal, legacy_state FROM deals WHERE seller=? AND plugin=? AND legacy_state IS NOT NULL",
                                    (seller, plugin)))
            if saved != states:
                raise OrderConflict("История заказов не совпала после переноса")
            if row:
                return row[0]
            started = time.time_ns()
            db.execute("INSERT INTO imports VALUES (?, ?, ?, ?)", (seller, plugin, started, digest))
            return started

    def registration(self, seller: str, plugin: str):
        self._check(seller, plugin)
        with self._db() as db:
            return db.execute("SELECT started, digest FROM imports WHERE seller=? AND plugin=?", (seller, plugin)).fetchone()

    def deal(self, seller: str, deal: str):
        self._check(seller, deal)
        with self._db() as db:
            return db.execute("SELECT plugin, legacy_state FROM deals WHERE seller=? AND deal=?", (seller, deal)).fetchone()

    @staticmethod
    def _assign(db, seller, plugin, deal, started):
        row = db.execute("SELECT started FROM imports WHERE seller=? AND plugin=?", (seller, plugin)).fetchone()
        if not row or (started is not None and row[0] != started):
            raise OrderConflict("История заказов ещё не проверена")
        db.execute("INSERT INTO deals VALUES (?, ?, ?, NULL) ON CONFLICT DO NOTHING", (seller, deal, plugin))
        owner, legacy = db.execute("SELECT plugin, legacy_state FROM deals WHERE seller=? AND deal=?", (seller, deal)).fetchone()
        return owner, legacy

    def assign(self, seller: str, plugin: str, deal: str, *, started: int) -> bool:
        self._check(seller, plugin, deal)
        with self._db(True) as db:
            owner, _ = self._assign(db, seller, plugin, deal, started)
            return owner == plugin

    def claim(self, seller: str, plugin: str, deal: str, part: str, reference: str, *,
              resume_legacy=False, started=None) -> bool:
        self._check(seller, plugin, deal, part, reference)
        with self._db(True) as db:
            owner, legacy = self._assign(db, seller, plugin, deal, started)
            if owner != plugin:
                raise OrderConflict(f"Заказ уже закреплён за {owner}")
            if legacy is not None and not resume_legacy:
                return False
            return db.execute("INSERT INTO operations VALUES (?, ?, ?, ?, NULL, ?) ON CONFLICT DO NOTHING",
                              (seller, deal, part, reference, time.time_ns())).rowcount == 1

    def operation(self, seller: str, plugin: str, deal: str, part: str):
        self._check(seller, plugin, deal, part)
        with self._db() as db:
            return db.execute("""SELECT reference, provider_id FROM operations JOIN deals USING (seller, deal)
                                 WHERE seller=? AND plugin=? AND deal=? AND part=?""", (seller, plugin, deal, part)).fetchone()

    def confirm(self, seller: str, plugin: str, deal: str, part: str, reference: str, provider_id: str):
        self._check(seller, plugin, deal, part, reference, provider_id)
        with self._db(True) as db:
            changed = db.execute("""UPDATE operations SET provider_id=?
                                    WHERE seller=? AND deal=? AND part=? AND reference=?
                                    AND (provider_id IS NULL OR provider_id=?)
                                    AND EXISTS (SELECT 1 FROM deals WHERE seller=? AND deal=? AND plugin=?)""",
                                 (provider_id, seller, deal, part, reference, provider_id, seller, deal, plugin))
            if changed.rowcount != 1:
                raise OrderConflict("Подтверждение не соответствует операции")

    def release_unsent(self, seller: str, plugin: str, deal: str, part: str, reference: str):
        self._check(seller, plugin, deal, part, reference)
        with self._db(True) as db:
            changed = db.execute("""DELETE FROM operations
                                    WHERE seller=? AND deal=? AND part=? AND reference=? AND provider_id IS NULL
                                    AND EXISTS (SELECT 1 FROM deals WHERE seller=? AND deal=? AND plugin=?)""",
                                 (seller, deal, part, reference, seller, deal, plugin))
            if changed.rowcount != 1:
                raise OrderConflict("Не удалось снять резерв неотправленного заказа")
