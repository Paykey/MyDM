"""다운로드 기록(SQLite)."""
import os
import sqlite3
import threading

COLUMNS = (
    "url", "final_url", "filename", "save_dir", "total_size", "downloaded",
    "status", "resumable", "segments", "headers", "connections", "error",
    "created_at", "finished_at", "kind", "extra",
)


class Database:
    def __init__(self, path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock, self._conn:
            self._conn.execute(
                """CREATE TABLE IF NOT EXISTS downloads (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    url TEXT NOT NULL,
                    final_url TEXT,
                    filename TEXT,
                    save_dir TEXT NOT NULL,
                    total_size INTEGER,
                    downloaded INTEGER DEFAULT 0,
                    status TEXT NOT NULL,
                    resumable INTEGER DEFAULT 0,
                    segments TEXT,
                    headers TEXT,
                    connections INTEGER DEFAULT 8,
                    error TEXT,
                    created_at REAL NOT NULL,
                    finished_at REAL
                )"""
            )
            # 1.1: 동영상 사이트 다운로드(kind='media')와 부가 정보(extra JSON)
            existing = {row[1] for row in self._conn.execute("PRAGMA table_info(downloads)")}
            if "kind" not in existing:
                self._conn.execute("ALTER TABLE downloads ADD COLUMN kind TEXT DEFAULT 'file'")
            if "extra" not in existing:
                self._conn.execute("ALTER TABLE downloads ADD COLUMN extra TEXT")

    def insert(self, rec):
        cols = [c for c in COLUMNS if c in rec]
        sql = f"INSERT INTO downloads ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})"
        with self._lock, self._conn:
            cur = self._conn.execute(sql, [rec[c] for c in cols])
            return cur.lastrowid

    def update(self, row_id, fields):
        cols = [c for c in COLUMNS if c in fields]
        if not cols:
            return
        sql = f"UPDATE downloads SET {', '.join(c + ' = ?' for c in cols)} WHERE id = ?"
        with self._lock, self._conn:
            self._conn.execute(sql, [fields[c] for c in cols] + [row_id])

    def delete(self, ids):
        if not ids:
            return
        with self._lock, self._conn:
            self._conn.executemany("DELETE FROM downloads WHERE id = ?", [(i,) for i in ids])

    def all(self):
        with self._lock:
            rows = self._conn.execute("SELECT * FROM downloads ORDER BY id").fetchall()
        return [dict(r) for r in rows]

    def close(self):
        with self._lock:
            self._conn.close()
