import json
import sqlite3
import threading
import time
from typing import Any, Optional

from config import DB_PATH, DEFAULT_EXTRACTED_BY, DEFAULT_FOOTER_LABEL, DEFAULT_FOOTER_URL, DEFAULT_QUALITY, OWNER_ID


class DatabaseManager:
    """Thread-safe SQLite store with WAL mode, schema migrations, and per-user state."""

    def __init__(self, db_path: str = DB_PATH):
        self.db_path = db_path
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False, timeout=30.0)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            cur = self._conn.cursor()
            cur.executescript(
                """
                PRAGMA journal_mode=WAL;
                PRAGMA synchronous=NORMAL;

                CREATE TABLE IF NOT EXISTS approved_users (
                    user_id INTEGER PRIMARY KEY,
                    label TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'Approved',
                    updated_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS user_settings (
                    user_id INTEGER PRIMARY KEY,
                    video_quality TEXT NOT NULL DEFAULT '480p',
                    extracted_by TEXT NOT NULL DEFAULT 'CLAT OWNER',
                    footer_url TEXT NOT NULL DEFAULT 'https://t.me/CLAT_OWNER',
                    footer_label TEXT NOT NULL DEFAULT '➥ 🌷 𝐂𝐋𝐀𝐓 𝐎𝐖𝐍𝐄𝐑 🌷',
                    send_thumbnail INTEGER NOT NULL DEFAULT 1,
                    auto_retry INTEGER NOT NULL DEFAULT 1,
                    updated_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS user_sessions (
                    user_id INTEGER PRIMARY KEY,
                    email TEXT NOT NULL,
                    password TEXT NOT NULL,
                    active_course_id TEXT NOT NULL DEFAULT '',
                    active_batch_name TEXT NOT NULL DEFAULT '',
                    updated_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS metadata_cache (
                    cache_key TEXT PRIMARY KEY,
                    payload_json TEXT NOT NULL,
                    expires_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS download_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    video_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    section_name TEXT NOT NULL,
                    batch_name TEXT NOT NULL,
                    quality TEXT NOT NULL,
                    status TEXT NOT NULL,
                    detail TEXT NOT NULL DEFAULT '',
                    created_at INTEGER NOT NULL
                );
                """
            )
            self._migrate_columns(cur)
            if OWNER_ID:
                cur.execute(
                    """
                    INSERT INTO approved_users (user_id, label, status, updated_at)
                    VALUES (?, ?, 'Approved', ?)
                    ON CONFLICT(user_id) DO UPDATE SET
                        status = 'Approved',
                        updated_at = excluded.updated_at
                    """,
                    (OWNER_ID, "Owner", int(time.time())),
                )
            self._conn.commit()

    def _migrate_columns(self, cur: sqlite3.Cursor) -> None:
        cur.execute("PRAGMA table_info(user_settings)")
        existing = {row["name"] for row in cur.fetchall()}
        migrations = {
            "send_thumbnail": "ALTER TABLE user_settings ADD COLUMN send_thumbnail INTEGER NOT NULL DEFAULT 1",
            "auto_retry": "ALTER TABLE user_settings ADD COLUMN auto_retry INTEGER NOT NULL DEFAULT 1",
            "footer_label": f"ALTER TABLE user_settings ADD COLUMN footer_label TEXT NOT NULL DEFAULT '{DEFAULT_FOOTER_LABEL}'",
        }
        for col, sql in migrations.items():
            if col not in existing:
                cur.execute(sql)

    def is_owner(self, user_id: int) -> bool:
        return bool(OWNER_ID and user_id == OWNER_ID)

    def is_approved(self, user_id: int) -> bool:
        if not user_id:
            return False
        if self.is_owner(user_id):
            return True
        with self._lock:
            row = self._conn.execute(
                "SELECT status FROM approved_users WHERE user_id = ?",
                (user_id,),
            ).fetchone()
            return bool(row and row["status"] == "Approved")

    def approve_user(self, user_id: int, label: str) -> None:
        clean_label = (label or "User").strip() or "User"
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO approved_users (user_id, label, status, updated_at)
                VALUES (?, ?, 'Approved', ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    label = excluded.label,
                    status = 'Approved',
                    updated_at = excluded.updated_at
                """,
                (user_id, clean_label, int(time.time())),
            )
            self._conn.commit()

    def remove_user(self, user_id: int) -> bool:
        if self.is_owner(user_id):
            return False
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM approved_users WHERE user_id = ?",
                (user_id,),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def list_approved_users(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT user_id, label, status FROM approved_users WHERE status = 'Approved' ORDER BY user_id ASC"
            ).fetchall()
            return [dict(r) for r in rows]

    def get_user_settings(self, user_id: int) -> dict[str, Any]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM user_settings WHERE user_id = ?",
                (user_id,),
            ).fetchone()
            if not row:
                now = int(time.time())
                self._conn.execute(
                    """
                    INSERT INTO user_settings (
                        user_id, video_quality, extracted_by, footer_url, footer_label,
                        send_thumbnail, auto_retry, updated_at
                    ) VALUES (?, ?, ?, ?, ?, 1, 1, ?)
                    """,
                    (user_id, DEFAULT_QUALITY, DEFAULT_EXTRACTED_BY, DEFAULT_FOOTER_URL, DEFAULT_FOOTER_LABEL, now),
                )
                self._conn.commit()
                row = self._conn.execute(
                    "SELECT * FROM user_settings WHERE user_id = ?",
                    (user_id,),
                ).fetchone()
            return {
                "user_id": row["user_id"],
                "video_quality": row["video_quality"] or DEFAULT_QUALITY,
                "extracted_by": row["extracted_by"] or DEFAULT_EXTRACTED_BY,
                "footer_url": row["footer_url"] or DEFAULT_FOOTER_URL,
                "footer_label": row["footer_label"] or DEFAULT_FOOTER_LABEL,
                "send_thumbnail": bool(row["send_thumbnail"]),
                "auto_retry": bool(row["auto_retry"]),
            }

    def update_user_settings(self, user_id: int, **updates: Any) -> dict[str, Any]:
        self.get_user_settings(user_id)
        allowed = {"video_quality", "extracted_by", "footer_url", "footer_label", "send_thumbnail", "auto_retry"}
        sets: list[str] = []
        vals: list[Any] = []
        for k, v in updates.items():
            if k in allowed:
                sets.append(f"{k} = ?")
                vals.append(int(v) if isinstance(v, bool) else v)
        if sets:
            sets.append("updated_at = ?")
            vals.append(int(time.time()))
            vals.append(user_id)
            with self._lock:
                self._conn.execute(f"UPDATE user_settings SET {', '.join(sets)} WHERE user_id = ?", vals)
                self._conn.commit()
        return self.get_user_settings(user_id)

    def save_session(
        self,
        user_id: int,
        email: str,
        password: str,
        active_course_id: str,
        active_batch_name: str = "",
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO user_sessions (user_id, email, password, active_course_id, active_batch_name, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    email = excluded.email,
                    password = excluded.password,
                    active_course_id = excluded.active_course_id,
                    active_batch_name = CASE
                        WHEN excluded.active_batch_name != '' THEN excluded.active_batch_name
                        ELSE user_sessions.active_batch_name
                    END,
                    updated_at = excluded.updated_at
                """,
                (user_id, email.strip(), password, active_course_id.strip(), active_batch_name.strip(), int(time.time())),
            )
            self._conn.commit()

    def get_session_record(self, user_id: int) -> Optional[dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM user_sessions WHERE user_id = ?",
                (user_id,),
            ).fetchone()
            return dict(row) if row else None

    def set_active_course(self, user_id: int, course_id: str, batch_name: str = "") -> None:
        with self._lock:
            self._conn.execute(
                """
                UPDATE user_sessions
                SET active_course_id = ?,
                    active_batch_name = CASE WHEN ? != '' THEN ? ELSE active_batch_name END,
                    updated_at = ?
                WHERE user_id = ?
                """,
                (course_id.strip(), batch_name.strip(), batch_name.strip(), int(time.time()), user_id),
            )
            self._conn.commit()

    def get_cached(self, cache_key: str) -> Optional[Any]:
        now = int(time.time())
        with self._lock:
            row = self._conn.execute(
                "SELECT payload_json, expires_at FROM metadata_cache WHERE cache_key = ?",
                (cache_key,),
            ).fetchone()
            if not row:
                return None
            if row["expires_at"] < now:
                self._conn.execute("DELETE FROM metadata_cache WHERE cache_key = ?", (cache_key,))
                self._conn.commit()
                return None
            try:
                return json.loads(row["payload_json"])
            except Exception:
                return None

    def set_cached(self, cache_key: str, payload: Any, ttl_seconds: int = 900) -> None:
        expires_at = int(time.time()) + max(30, ttl_seconds)
        raw = json.dumps(payload)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO metadata_cache (cache_key, payload_json, expires_at)
                VALUES (?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    payload_json = excluded.payload_json,
                    expires_at = excluded.expires_at
                """,
                (cache_key, raw, expires_at),
            )
            self._conn.commit()

    def clear_cache_prefix(self, prefix: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM metadata_cache WHERE cache_key LIKE ?", (f"{prefix}%",))
            self._conn.commit()

    def add_history(
        self,
        user_id: int,
        video_id: str,
        title: str,
        section_name: str,
        batch_name: str,
        quality: str,
        status: str,
        detail: str = "",
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO download_history (
                    user_id, video_id, title, section_name, batch_name, quality, status, detail, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    user_id,
                    video_id,
                    title[:180],
                    section_name[:120],
                    batch_name[:180],
                    quality,
                    status,
                    detail[:240],
                    int(time.time()),
                ),
            )
            self._conn.commit()

    def get_history(self, user_id: int, limit: int = 10) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT title, section_name, batch_name, quality, status, detail, created_at
                FROM download_history
                WHERE user_id = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (user_id, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass
