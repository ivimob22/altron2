"""Хранилище Альтрона в одном файле SQLite: память о хозяине, профиль, разговоры, напоминания."""
from __future__ import annotations

import datetime as dt
import json
import re
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS facts(
    id INTEGER PRIMARY KEY,
    text TEXT NOT NULL UNIQUE,
    created TEXT NOT NULL,
    uses INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS profile(
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS settings(
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS chats(
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL DEFAULT '',
    created TEXT NOT NULL,
    updated TEXT NOT NULL,
    api_messages TEXT NOT NULL DEFAULT '[]',
    display TEXT NOT NULL DEFAULT '[]',
    summary TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS reminders(
    id INTEGER PRIMARY KEY,
    text TEXT NOT NULL,
    due TEXT NOT NULL,
    repeat TEXT NOT NULL DEFAULT 'none',
    status TEXT NOT NULL DEFAULT 'pending',
    source TEXT NOT NULL DEFAULT 'web',
    created TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS reminders_due ON reminders(status, due);
"""

FTS_SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS facts_fts USING fts5(
    text, content='facts', content_rowid='id', tokenize='unicode61 remove_diacritics 2');
CREATE TRIGGER IF NOT EXISTS facts_ai AFTER INSERT ON facts BEGIN
    INSERT INTO facts_fts(rowid, text) VALUES (new.id, new.text); END;
CREATE TRIGGER IF NOT EXISTS facts_ad AFTER DELETE ON facts BEGIN
    INSERT INTO facts_fts(facts_fts, rowid, text) VALUES('delete', old.id, old.text); END;
CREATE TRIGGER IF NOT EXISTS facts_au AFTER UPDATE OF text ON facts BEGIN
    INSERT INTO facts_fts(facts_fts, rowid, text) VALUES('delete', old.id, old.text);
    INSERT INTO facts_fts(rowid, text) VALUES (new.id, new.text); END;
"""

PROFILE_KEYS = ("name", "city", "language", "address", "about")
_WORD = re.compile(r"\w+", re.UNICODE)


def now_local() -> dt.datetime:
    return dt.datetime.now().replace(microsecond=0)


def _iso(t: dt.datetime | None = None) -> str:
    return (t or now_local()).isoformat(timespec="seconds")


def search_terms(query: str) -> list[str]:
    """Слова запроса, укороченные до «основы»: «Москве» и «Москва» найдут друг друга."""
    terms = []
    for w in _WORD.findall(query.lower()):
        if len(w) < 3 and not w.isdigit():
            continue
        stem = w if len(w) <= 4 else w[: max(4, len(w) - 2)]
        if stem not in terms:
            terms.append(stem)
    return terms[:12]


class Store:
    def __init__(self, path: str | Path):
        self.path = str(path)
        self._lock = threading.RLock()
        self._con = sqlite3.connect(self.path, timeout=30, check_same_thread=False)
        self._con.row_factory = sqlite3.Row
        with self._lock:
            self._con.execute("PRAGMA journal_mode=WAL")
            self._con.executescript(SCHEMA)
            try:
                self._con.executescript(FTS_SCHEMA)
                self.has_fts = True
            except sqlite3.OperationalError:  # SQLite без FTS5 — ищем по LIKE
                self.has_fts = False
            self._con.commit()

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            try:
                yield self._con
                self._con.commit()
            except Exception:
                self._con.rollback()
                raise

    def close(self) -> None:
        with self._lock:
            self._con.close()

    # ---------- память ----------
    def add_fact(self, text: str) -> tuple[int, bool]:
        """Запомнить факт. Возвращает (id, новый ли)."""
        text = " ".join(text.split())
        if not text:
            raise ValueError("пустой факт")
        with self._tx() as con:
            row = con.execute("SELECT id FROM facts WHERE text = ?", (text,)).fetchone()
            if row:
                return int(row["id"]), False
            cur = con.execute("INSERT INTO facts(text, created) VALUES (?, ?)", (text, _iso()))
            return int(cur.lastrowid), True

    def search_facts(self, query: str, limit: int = 8) -> list[dict]:
        terms = search_terms(query)
        if not terms:
            return []
        with self._lock:
            if self.has_fts:
                match = " OR ".join(f'"{t}"*' for t in terms)
                rows = self._con.execute(
                    "SELECT f.id, f.text, f.created FROM facts_fts JOIN facts f ON f.id = facts_fts.rowid "
                    "WHERE facts_fts MATCH ? ORDER BY bm25(facts_fts), f.uses DESC LIMIT ?",
                    (match, limit),
                ).fetchall()
            else:
                where = " OR ".join("lower(text) LIKE ?" for _ in terms)
                rows = self._con.execute(
                    f"SELECT id, text, created FROM facts WHERE {where} ORDER BY uses DESC, id DESC LIMIT ?",
                    (*[f"%{t}%" for t in terms], limit),
                ).fetchall()
        return [dict(r) for r in rows]

    def mark_used(self, ids: list[int]) -> None:
        if not ids:
            return
        with self._tx() as con:
            con.executemany("UPDATE facts SET uses = uses + 1 WHERE id = ?", [(i,) for i in ids])

    def list_facts(self, limit: int = 500) -> list[dict]:
        with self._lock:
            rows = self._con.execute(
                "SELECT id, text, created, uses FROM facts ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]

    def delete_fact(self, fact_id: int) -> bool:
        with self._tx() as con:
            return con.execute("DELETE FROM facts WHERE id = ?", (fact_id,)).rowcount > 0

    # ---------- профиль ----------
    def profile(self) -> dict[str, str]:
        with self._lock:
            rows = self._con.execute("SELECT key, value FROM profile").fetchall()
        return {r["key"]: r["value"] for r in rows}

    def update_profile(self, **values: str) -> dict[str, str]:
        with self._tx() as con:
            for k, v in values.items():
                if k not in PROFILE_KEYS:
                    raise ValueError(f"неизвестное поле профиля: {k}")
                if v is None:
                    continue
                v = str(v).strip()
                if v:
                    con.execute("INSERT INTO profile(key, value) VALUES (?, ?) "
                                "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (k, v))
                else:
                    con.execute("DELETE FROM profile WHERE key = ?", (k,))
        return self.profile()

    # ---------- настройки из окна (например, выбранный «мозг») ----------
    def get_setting(self, key: str, default: str = "") -> str:
        with self._lock:
            row = self._con.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default

    def set_setting(self, key: str, value: str) -> None:
        with self._tx() as con:
            con.execute("INSERT INTO settings(key, value) VALUES (?, ?) "
                        "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))

    # ---------- разговоры ----------
    def create_chat(self, chat_id: str | None = None, title: str = "") -> str:
        cid = chat_id or uuid.uuid4().hex[:12]
        with self._tx() as con:
            con.execute("INSERT OR IGNORE INTO chats(id, title, created, updated) VALUES (?, ?, ?, ?)",
                        (cid, title, _iso(), _iso()))
        return cid

    def get_chat(self, chat_id: str) -> dict | None:
        with self._lock:
            row = self._con.execute("SELECT * FROM chats WHERE id = ?", (chat_id,)).fetchone()
        if not row:
            return None
        chat = dict(row)
        chat["api_messages"] = json.loads(chat["api_messages"])
        chat["display"] = json.loads(chat["display"])
        return chat

    def save_chat(self, chat_id: str, *, api_messages: list | None = None, display: list | None = None,
                  title: str | None = None, summary: str | None = None) -> None:
        sets, vals = ["updated = ?"], [_iso()]
        if api_messages is not None:
            sets.append("api_messages = ?")
            vals.append(json.dumps(api_messages, ensure_ascii=False))
        if display is not None:
            sets.append("display = ?")
            vals.append(json.dumps(display, ensure_ascii=False))
        if title is not None:
            sets.append("title = ?")
            vals.append(title)
        if summary is not None:
            sets.append("summary = ?")
            vals.append(summary)
        with self._tx() as con:
            con.execute(f"UPDATE chats SET {', '.join(sets)} WHERE id = ?", (*vals, chat_id))

    def list_chats(self, limit: int = 100, prefix: str | None = None) -> list[dict]:
        sql = "SELECT id, title, created, updated FROM chats"
        args: list[Any] = []
        if prefix is not None:
            sql += " WHERE id LIKE ?"
            args.append(prefix + "%")
        sql += " ORDER BY updated DESC LIMIT ?"
        args.append(limit)
        with self._lock:
            rows = self._con.execute(sql, args).fetchall()
        return [dict(r) for r in rows]

    def delete_chat(self, chat_id: str) -> bool:
        with self._tx() as con:
            return con.execute("DELETE FROM chats WHERE id = ?", (chat_id,)).rowcount > 0

    # ---------- напоминания ----------
    def add_reminder(self, text: str, due: dt.datetime, repeat: str = "none", source: str = "web") -> int:
        with self._tx() as con:
            cur = con.execute(
                "INSERT INTO reminders(text, due, repeat, source, created) VALUES (?, ?, ?, ?, ?)",
                (text.strip(), _iso(due), repeat, source, _iso()),
            )
            return int(cur.lastrowid)

    def list_reminders(self, status: str = "pending") -> list[dict]:
        with self._lock:
            rows = self._con.execute(
                "SELECT * FROM reminders WHERE status = ? ORDER BY due", (status,)
            ).fetchall()
        return [dict(r) for r in rows]

    def cancel_reminder(self, reminder_id: int) -> bool:
        with self._tx() as con:
            return con.execute("UPDATE reminders SET status = 'cancelled' WHERE id = ? AND status = 'pending'",
                               (reminder_id,)).rowcount > 0

    def take_due_reminders(self, now: dt.datetime | None = None) -> list[dict]:
        """Забрать наступившие напоминания: разовые закрыть, повторяющиеся перенести на следующий раз."""
        now = now or now_local()
        step = {"daily": dt.timedelta(days=1), "weekly": dt.timedelta(weeks=1)}
        with self._tx() as con:
            rows = [dict(r) for r in con.execute(
                "SELECT * FROM reminders WHERE status = 'pending' AND due <= ? ORDER BY due", (_iso(now),)
            ).fetchall()]
            for r in rows:
                if r["repeat"] in step:
                    nxt = dt.datetime.fromisoformat(r["due"])
                    while nxt <= now:
                        nxt += step[r["repeat"]]
                    con.execute("UPDATE reminders SET due = ? WHERE id = ?", (_iso(nxt), r["id"]))
                else:
                    con.execute("UPDATE reminders SET status = 'done' WHERE id = ?", (r["id"],))
        return rows
