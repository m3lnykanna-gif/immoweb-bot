"""Просте сховище на SQLite: користувачі з фільтрами та вже побачені оголошення."""
from __future__ import annotations

import json
import os
import sqlite3
import time

from filters import Filters


class DB:
    def __init__(self, path: str):
        if os.path.dirname(path):
            os.makedirs(os.path.dirname(path), exist_ok=True)
        self.conn = sqlite3.connect(path)
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                chat_id INTEGER PRIMARY KEY,
                active INTEGER NOT NULL DEFAULT 1,
                filters TEXT NOT NULL DEFAULT '{}'
            );
            CREATE TABLE IF NOT EXISTS kv (
                k TEXT PRIMARY KEY,
                v TEXT
            );
            CREATE TABLE IF NOT EXISTS seen (
                id INTEGER PRIMARY KEY,
                ts INTEGER NOT NULL
            );
            -- ID з префіксом сайту: "immoweb:123", "zimmo:LTSKH"
            CREATE TABLE IF NOT EXISTS seen_ids (
                id TEXT PRIMARY KEY,
                ts INTEGER NOT NULL
            );
            -- "відбитки" оголошень (адреса+ціна), щоб не слати одне житло з різних сайтів
            CREATE TABLE IF NOT EXISTS fingerprints (
                fp TEXT PRIMARY KEY,
                ts INTEGER NOT NULL
            );
            """
        )
        # Переносимо старі ID Immoweb у нову таблицю (один раз)
        self.conn.execute(
            "INSERT OR IGNORE INTO seen_ids(id, ts) SELECT 'immoweb:' || id, ts FROM seen"
        )
        self.conn.execute("DELETE FROM seen")
        self.conn.commit()

    def get(self, key: str, default: str | None = None) -> str | None:
        row = self.conn.execute("SELECT v FROM kv WHERE k=?", (key,)).fetchone()
        return row[0] if row else default

    def set(self, key: str, value: str | None):
        if value is None:
            self.conn.execute("DELETE FROM kv WHERE k=?", (key,))
        else:
            self.conn.execute("INSERT OR REPLACE INTO kv(k, v) VALUES (?, ?)", (key, value))
        self.conn.commit()

    def add_user(self, chat_id: int):
        self.conn.execute("INSERT OR IGNORE INTO users(chat_id) VALUES (?)", (chat_id,))
        self.conn.commit()

    def get_filters(self, chat_id: int) -> Filters:
        row = self.conn.execute("SELECT filters FROM users WHERE chat_id=?", (chat_id,)).fetchone()
        return Filters.from_dict(json.loads(row[0])) if row else Filters()

    def save_filters(self, chat_id: int, f: Filters):
        self.add_user(chat_id)
        self.conn.execute("UPDATE users SET filters=? WHERE chat_id=?", (json.dumps(f.to_dict()), chat_id))
        self.conn.commit()

    def set_active(self, chat_id: int, active: bool):
        self.add_user(chat_id)
        self.conn.execute("UPDATE users SET active=? WHERE chat_id=?", (int(active), chat_id))
        self.conn.commit()

    def active_users(self) -> list[tuple[int, Filters]]:
        rows = self.conn.execute("SELECT chat_id, filters FROM users WHERE active=1").fetchall()
        return [(cid, Filters.from_dict(json.loads(f))) for cid, f in rows]

    def seen_count(self, prefix: str) -> int:
        return self.conn.execute(
            "SELECT COUNT(*) FROM seen_ids WHERE id LIKE ?", (prefix + ":%",)
        ).fetchone()[0]

    def filter_unseen(self, ids: list[str]) -> set[str]:
        if not ids:
            return set()
        q = f"SELECT id FROM seen_ids WHERE id IN ({','.join('?' * len(ids))})"
        known = {r[0] for r in self.conn.execute(q, ids)}
        return set(ids) - known

    def mark_seen(self, ids: list[str]):
        now = int(time.time())
        self.conn.executemany("INSERT OR IGNORE INTO seen_ids(id, ts) VALUES (?, ?)", [(i, now) for i in ids])
        # прибираємо записи старші за 30 днів
        self.conn.execute("DELETE FROM seen_ids WHERE ts < ?", (now - 30 * 86400,))
        self.conn.execute("DELETE FROM fingerprints WHERE ts < ?", (now - 30 * 86400,))
        self.conn.commit()

    def add_fingerprint(self, fp: str) -> bool:
        """Запам'ятовує відбиток. Повертає False, якщо таке житло вже було (з іншого сайту)."""
        cur = self.conn.execute(
            "INSERT OR IGNORE INTO fingerprints(fp, ts) VALUES (?, ?)", (fp, int(time.time()))
        )
        self.conn.commit()
        return cur.rowcount == 1
