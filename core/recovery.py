import secrets
import sqlite3
import time
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path
from typing import NamedTuple


def needs_review(created, started):
    try:
        date = datetime.fromisoformat(created.replace("Z", "+00:00")) if isinstance(created, str) else created
        if not isinstance(date, datetime) or date.utcoffset() is None:
            return True
        stamp = date.timestamp()
        return stamp <= started / 1e9 or stamp > time.time()
    except (ValueError, OverflowError, OSError):
        return True


class Candidate(NamedTuple):
    plugin: str
    item: str
    state: str
    token: str
    notified: int
    chat: str | None


class DealQueue:
    def __init__(self, directory="bot_data/recovery"):
        path = Path(directory).resolve()
        file = path / "deals.sqlite3"
        self.uri = file.as_uri() + "?mode=rw"
        if not path.exists():
            path.mkdir(mode=0o700, parents=True)
            with closing(sqlite3.connect(file)) as db:
                db.executescript("""
                    BEGIN IMMEDIATE;
                    CREATE TABLE windows (
                        seller TEXT, plugin TEXT, started INTEGER NOT NULL,
                        PRIMARY KEY (seller, plugin)
                    );
                    CREATE TABLE candidates (
                        seller TEXT, deal TEXT, plugin TEXT, item TEXT,
                        token TEXT UNIQUE, state TEXT NOT NULL, notified INTEGER DEFAULT 0, chat TEXT,
                        PRIMARY KEY (seller, deal)
                    );
                    PRAGMA user_version=1;
                    COMMIT;
                """)
        with self._db(True) as db:
            if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise sqlite3.DatabaseError("Повреждена очередь сделок")
            db.execute("UPDATE candidates SET state='conflict' WHERE state='issuing'")

    @contextmanager
    def _db(self, write=False):
        with closing(sqlite3.connect(self.uri, uri=True)) as db, db:
            if write:
                db.execute("BEGIN IMMEDIATE")
            if db.execute("PRAGMA user_version").fetchone() != (1,):
                raise sqlite3.DatabaseError("Неизвестный формат очереди сделок")
            yield db

    def start(self, seller, plugin, started=None):
        with self._db(True) as db:
            db.execute("INSERT OR IGNORE INTO windows VALUES (?, ?, ?)", (seller, plugin, started or time.time_ns()))
            return db.execute("SELECT started FROM windows WHERE seller=? AND plugin=?", (seller, plugin)).fetchone()[0]

    def get(self, seller, deal):
        with self._db() as db:
            row = db.execute("SELECT plugin, item, state, token, notified, chat FROM candidates WHERE seller=? AND deal=?",
                             (seller, deal)).fetchone()
            return Candidate(*row) if row else None

    def add(self, seller, deal, plugin, item, state, chat=None):
        with self._db(True) as db:
            db.execute("""INSERT INTO candidates (seller, deal, plugin, item, token, state, chat)
                          VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(seller, deal) DO NOTHING""",
                       (seller, deal, plugin, item, secrets.token_hex(12), state, chat))
        return self.get(seller, deal)

    def bind(self, seller, token, plugin, item, state):
        with self._db(True) as db:
            return db.execute("""UPDATE candidates SET plugin=?, item=?, state=?
                                 WHERE seller=? AND token=? AND state='lookup'""", (plugin, item, state, seller, token)).rowcount == 1

    def pending(self, seller):
        with self._db() as db:
            return [row[0] for row in db.execute("""SELECT deal FROM candidates WHERE seller=?
                       AND (state IN ('waiting','approved','lookup') OR (state IN ('review','conflict') AND notified=0))""", (seller,))]

    def review(self, seller, token):
        with self._db() as db:
            return db.execute("""SELECT deal, plugin, item, chat FROM candidates
                                 WHERE seller=? AND token=? AND state='review'""", (seller, token)).fetchone()

    def mark_notified(self, seller, token):
        with self._db(True) as db:
            db.execute("UPDATE candidates SET notified=1 WHERE seller=? AND token=?", (seller, token))

    def change(self, seller, token, before, after):
        with self._db(True) as db:
            return db.execute("""UPDATE candidates SET state=?, notified=0
                                 WHERE seller=? AND token=? AND state=?""", (after, seller, token, before)).rowcount == 1
