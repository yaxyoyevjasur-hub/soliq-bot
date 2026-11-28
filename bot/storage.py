import json
import os
import sqlite3
from datetime import datetime, timezone
from typing import Optional


class Storage:
    def __init__(self, path: str):
        d = os.path.dirname(path)
        if d:
            os.makedirs(d, exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE IF NOT EXISTS used_news (
                url TEXT PRIMARY KEY, title TEXT, used_at TEXT
            );
            CREATE TABLE IF NOT EXISTS drafts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                day TEXT NOT NULL,
                status TEXT NOT NULL,          -- pending | approved | published | skipped
                post_html TEXT NOT NULL,
                news_json TEXT NOT NULL,
                image_path TEXT,
                revision INTEGER NOT NULL DEFAULT 0,
                admin_message_id INTEGER,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
        self.conn.commit()

    # --- kv ---
    def get(self, key: str) -> Optional[str]:
        row = self.conn.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return row["value"] if row else None

    def set(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
        self.conn.commit()

    # --- used news ---
    def is_used(self, url: str) -> bool:
        return self.conn.execute("SELECT 1 FROM used_news WHERE url=?", (url,)).fetchone() is not None

    def used_titles(self, limit: int = 60) -> list[str]:
        rows = self.conn.execute(
            "SELECT title FROM used_news ORDER BY used_at DESC LIMIT ?", (limit,)
        ).fetchall()
        return [r["title"] for r in rows if r["title"]]

    def mark_used(self, url: str, title: str) -> None:
        self.conn.execute(
            "INSERT OR IGNORE INTO used_news(url,title,used_at) VALUES(?,?,?)",
            (url, title, datetime.now(timezone.utc).isoformat()),
        )
        self.conn.commit()

    # --- drafts ---
    def create_draft(self, day: str, post_html: str, news: dict, image_path: Optional[str]) -> int:
        now = datetime.now(timezone.utc).isoformat()
        # Bir kunda faqat bitta faol qoralama
        self.conn.execute(
            "UPDATE drafts SET status='skipped', updated_at=? WHERE day=? AND status IN ('pending','approved')",
            (now, day),
        )
        cur = self.conn.execute(
            "INSERT INTO drafts(day,status,post_html,news_json,image_path,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (day, "pending", post_html, json.dumps(news, ensure_ascii=False), image_path, now, now),
        )
        self.conn.commit()
        return cur.lastrowid

    def get_draft(self, draft_id: int) -> Optional[dict]:
        row = self.conn.execute("SELECT * FROM drafts WHERE id=?", (draft_id,)).fetchone()
        return self._row(row)

    def active_draft(self, day: str) -> Optional[dict]:
        row = self.conn.execute(
            "SELECT * FROM drafts WHERE day=? AND status IN ('pending','approved') ORDER BY id DESC LIMIT 1",
            (day,),
        ).fetchone()
        return self._row(row)

    def update_draft(self, draft_id: int, **fields) -> None:
        if "news" in fields:
            fields["news_json"] = json.dumps(fields.pop("news"), ensure_ascii=False)
        fields["updated_at"] = datetime.now(timezone.utc).isoformat()
        cols = ", ".join(f"{k}=?" for k in fields)
        self.conn.execute(f"UPDATE drafts SET {cols} WHERE id=?", (*fields.values(), draft_id))
        self.conn.commit()

    @staticmethod
    def _row(row) -> Optional[dict]:
        if not row:
            return None
        d = dict(row)
        d["news"] = json.loads(d.pop("news_json"))
        return d
