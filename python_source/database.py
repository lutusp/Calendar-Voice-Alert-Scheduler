"""
Database module for the alarm/calendar application.

Manages SQLite3 storage for alarm definitions and program settings.
All tables use standard journaling mode (no WAL) for simplicity and
compatibility with backup/restore operations.
"""

import logging
import sqlite3
import os
import threading
from enum import Enum
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

DB_DIR = Path.home() / ".calendar_scheduler"
DB_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DB_DIR / "alarms.db"


class AlarmType(Enum):
    """Types of alarms supported by the application."""

    DAILY = "daily"
    WEEKLY = "weekly"
    MONTHLY = "monthly"
    ONCE = "once"
    TIMER = "timer"


class _NonClosingConnection:
    """Wrapper around sqlite3.Connection that commits/rollbacks on
    context-manager exit but does NOT close the underlying connection.

    This allows thread-local connection reuse: the ``with`` blocks
    throughout the codebase get automatic commit/rollback semantics
    without closing the shared connection.
    """

    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn

    def __enter__(self):
        return self._conn

    def __exit__(self, exc_type, exc_val, exc_tb):
        if exc_type is None:
            self._conn.commit()
        else:
            self._conn.rollback()
        # Do NOT close — the connection is thread-local and reused
        return False

    # Proxy all other attributes to the underlying connection
    def __getattr__(self, name):
        return getattr(self._conn, name)


class Database:
    """SQLite3 database handler for alarms and settings.

    Uses standard journaling mode (no WAL) for simplicity and
    compatibility with backup/restore operations.
    Provides CRUD operations for alarm definitions and key-value settings.

    Uses thread-local connection caching to avoid the file-descriptor
    exhaustion that occurs when the scheduler thread opens and closes
    a new connection every second.  Each thread gets its own persistent
    connection, which is reused across calls.
    """

    def __init__(self, db_path: Optional[Path] = None):
        self.db_path = db_path or DB_PATH
        self._local = threading.local()
        self._init_tables()

    def _get_connection(self) -> sqlite3.Connection:
        """Return a thread-local database connection, creating it if needed.

        Reuses the existing connection for the current thread instead of
        opening a new one each time.  This prevents file-descriptor
        exhaustion in long-running threads like the alarm scheduler,
        which previously opened and closed a connection every second.

        The returned connection is wrapped so that ``with`` blocks
        commit/rollback but do NOT close the underlying connection.
        """
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            # Verify the connection is still usable
            try:
                conn.execute("SELECT 1")
                return _NonClosingConnection(conn)
            except sqlite3.ProgrammingError:
                # Connection was closed externally — create a new one
                self._local.conn = None

        conn = sqlite3.connect(str(self.db_path), timeout=10)
        conn.execute("PRAGMA foreign_keys=ON")
        conn.row_factory = sqlite3.Row
        self._local.conn = conn
        return _NonClosingConnection(conn)
    


    def _init_tables(self) -> None:
        """Create tables if they don't exist, and migrate old schemas."""
        with self._get_connection() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS alarms (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    description TEXT DEFAULT '',
                    alarm_type TEXT NOT NULL CHECK(alarm_type IN ('daily', 'weekly', 'monthly', 'once', 'timer')),
                    time TEXT NOT NULL,
                    alarm_date TEXT DEFAULT NULL,
                    days_of_week TEXT DEFAULT '',
                    days_of_month TEXT DEFAULT '',
                    delay_seconds INTEGER NOT NULL DEFAULT 0,
                    repeat_count INTEGER NOT NULL DEFAULT 5,
                    times_fired INTEGER NOT NULL DEFAULT 0,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    last_fired_datetime TEXT DEFAULT NULL,
                    last_cycle_start TEXT DEFAULT NULL
                );


                CREATE TABLE IF NOT EXISTS announcements (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    text TEXT NOT NULL,
                    acknowledged INTEGER NOT NULL DEFAULT 0
                );
            """)
            # Migrate: add new columns if missing
            for col, default in [
                ("repeat_count", "1"),
                ("times_fired", "0"),
                ("alarm_date", "NULL"),
                ("last_fired_datetime", "NULL"),
                ("last_cycle_start", "NULL"),
            ]:
                try:
                    conn.execute(f"ALTER TABLE alarms ADD COLUMN {col} {default}")
                except sqlite3.OperationalError:
                    pass  # column already exists

            # Migrate: disable "timer" alarms that are enabled but have
            # never fired (times_fired = 0) and have no countdown in
            # progress (last_cycle_start is NULL).  Older code never
            # Normalize "time" to HH:MM:SS format so the browser
            # display always shows seconds.  Old alarms may have
            # "HH:MM" without seconds.
            try:
                conn.execute(
                    "UPDATE alarms SET time = time || ':00' "
                    "WHERE length(time) = 5"
                )
            except Exception:
                pass

            # Migrate: ensure all "timer" alarms start disabled.

            # Migrate: fix CHECK constraint to include 'once'.
            # SQLite can't ALTER CHECK constraints, so we rebuild the table.
            try:
                # Check if the current table has the old constraint (only 4 types)
                col_info = conn.execute(
                    "SELECT sql FROM sqlite_master WHERE type='table' AND name='alarms'"
                ).fetchone()
                if col_info and ("monthly', 'once'" not in col_info[0] or "delay_seconds" not in col_info[0]):
                    # Need to rebuild — save old data first
                    old_data = conn.execute("SELECT * FROM alarms").fetchall()
                    old_columns = [
                        desc[1]
                        for desc in conn.execute("PRAGMA table_info(alarms)").fetchall()
                    ]

                    conn.execute("DROP TABLE alarms")
                    conn.executescript("""
                        CREATE TABLE alarms (
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            name TEXT NOT NULL,
                            description TEXT DEFAULT '',
                            alarm_type TEXT NOT NULL CHECK(alarm_type IN ('daily', 'weekly', 'monthly', 'once', 'timer')),
                            time TEXT NOT NULL,
                            alarm_date TEXT DEFAULT NULL,
                            days_of_week TEXT DEFAULT '',
                            days_of_month TEXT DEFAULT '',
                            delay_seconds INTEGER NOT NULL DEFAULT 0,
                            repeat_count INTEGER NOT NULL DEFAULT 5,
                            times_fired INTEGER NOT NULL DEFAULT 0,
                            enabled INTEGER NOT NULL DEFAULT 1,
                            last_fired_datetime TEXT DEFAULT NULL,
                            last_cycle_start TEXT DEFAULT NULL
                        );
                    """)

                    # Map old columns to new ones
                    col_map = {
                        "last_fired_date": "last_fired_datetime",
                        "alarm_date": "alarm_date",
                    }
                    new_cols = []
                    for c in old_columns:
                        new_cols.append(col_map.get(c, c))

                    placeholders = ", ".join(["?"] * len(old_columns))
                    col_list = ", ".join(new_cols)
                    for row in old_data:
                        conn.execute(
                            f"INSERT INTO alarms ({col_list}) VALUES ({placeholders})",
                            list(row),
                        )
            except Exception:
                pass  # migration failed, table may be in old state
            conn.commit()

    # ── Alarm CRUD ──────────────────────────────────────────────

    def get_all_alarms(self) -> list[dict]:
        """Return all alarms ordered by type then time, then name.

        Order: daily → weekly → monthly → once → timer.
        """
        with self._get_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM alarms "
                "ORDER BY "
                "  CASE alarm_type "
                "    WHEN 'daily' THEN 1 "
                "    WHEN 'weekly' THEN 2 "
                "    WHEN 'monthly' THEN 3 "
                "    WHEN 'once' THEN 4 "
                "    WHEN 'timer' THEN 5 "
                "  END, "
                "  alarm_date, "
                "  time, "
                "  name"
            ).fetchall()
            return [self._row_to_dict(row) for row in rows]

    def get_alarm(self, alarm_id: int) -> Optional[dict]:
        """Return a single alarm by ID, or None."""
        with self._get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM alarms WHERE id = ?", (alarm_id,)
            ).fetchone()
            return self._row_to_dict(row) if row else None

    def create_alarm(
        self,
        name: str,
        alarm_type: str,
        time: str,
        description: str = "",
        alarm_date: str = "",
        days_of_week: str = "",
        days_of_month: str = "",
        delay_seconds: int = 0,
        repeat_count: int = 5,
        enabled: int = 1,
    ) -> int:
        """Create a new alarm. Returns the new alarm ID.

        Args:
            delay_seconds: Countdown duration in seconds (for "timer" alarms).
            repeat_count: How many times the alarm should fire total (minimum 1).
            alarm_date: Date for "once" alarms in YYYY-MM-DD format.
            enabled: 1 to enable, 0 to disable (timers default to disabled).
        """
        with self._get_connection() as conn:
            cursor = conn.execute(
                """INSERT INTO alarms
                   (name, description, alarm_type, time, alarm_date, days_of_week,
                    days_of_month, delay_seconds, repeat_count, enabled, times_fired)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)""",
                (
                    name,
                    description,
                    alarm_type,
                    time,
                    alarm_date,
                    days_of_week,
                    days_of_month,
                    delay_seconds,
                    repeat_count,
                    int(enabled),
                ),
            )
            conn.commit()
            return cursor.lastrowid

    def update_alarm(self, alarm_id: int, **kwargs) -> bool:
        """Update fields of an existing alarm. Returns True if updated."""
        allowed = {
            "name",
            "description",
            "alarm_type",
            "time",
            "alarm_date",
            "days_of_week",
            "days_of_month",
            "delay_seconds",
            "repeat_count",
        }
        fields = {k: v for k, v in kwargs.items() if k in allowed}
        if not fields:
            return False

        set_clause = ", ".join(f"{k} = ?" for k in fields)
        values = list(fields.values()) + [alarm_id]

        with self._get_connection() as conn:
            cursor = conn.execute(
                f"UPDATE alarms SET {set_clause} WHERE id = ?", values
            )
            conn.commit()
            return cursor.rowcount > 0

    def delete_alarm(self, alarm_id: int) -> bool:
        """Delete an alarm by ID. Returns True if deleted."""
        with self._get_connection() as conn:
            cursor = conn.execute("DELETE FROM alarms WHERE id = ?", (alarm_id,))
            conn.commit()
            return cursor.rowcount > 0

    def toggle_alarm(self, alarm_id: int, enabled: bool) -> bool:
        """Enable or disable an alarm. Also clears last_fired_datetime, last_cycle_start, and times_fired."""
        with self._get_connection() as conn:
            conn.execute(
                "UPDATE alarms SET enabled = ?, last_fired_datetime = NULL, "
                "last_cycle_start = NULL, times_fired = 0 WHERE id = ?",
                (int(enabled), alarm_id),
            )
            conn.commit()
            return True

    def _row_to_dict(self, row: sqlite3.Row) -> dict:
        """Convert a sqlite3.Row to a plain dict with proper types."""
        if row is None:
            return {}
        d = dict(row)
        d["last_fired_datetime"] = d.get("last_fired_datetime") or None
        d["last_cycle_start"] = d.get("last_cycle_start") or None
        d["alarm_date"] = d.get("alarm_date") or ""
        d["delay_seconds"] = d.get("delay_seconds") or 0
        d["enabled"] = bool(d["enabled"])
        d["repeat_count"] = d.get("repeat_count", 1) or 1
        d["times_fired"] = d.get("times_fired", 0)
        return d

    # ── Announcements (for browser-side voice playback) ───────

    def add_announcement(self, text: str) -> int:
        """Add a pending announcement for browser-side playback."""
        with self._get_connection() as conn:
            cursor = conn.execute(
                "INSERT INTO announcements (text, acknowledged) VALUES (?, 0)",
                (text,),
            )
            conn.commit()
            return cursor.lastrowid

    def get_pending_announcements(self) -> list[dict]:
        """Return all unacknowledged announcements."""
        with self._get_connection() as conn:
            rows = conn.execute(
                "SELECT id, text FROM announcements WHERE acknowledged = 0 ORDER BY id"
            ).fetchall()
            return [dict(row) for row in rows]

    def acknowledge_announcement(self, announcement_id: int) -> None:
        """Delete an acknowledged announcement (consumed by browser)."""
        with self._get_connection() as conn:
            conn.execute(
                "DELETE FROM announcements WHERE id = ?",
                (announcement_id,),
            )
            conn.commit()
