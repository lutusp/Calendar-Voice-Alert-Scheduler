"""
In-memory alarm cache that mediates all database access.

Loads all alarm records from the database ONCE at startup.
Serves all reads from RAM — no DB access for get_all() or get().
Writes to the database ONLY when data actually changes (create, update,
delete, toggle, or scheduler state updates).  After each DB write, the
RAM cache is updated to stay in sync.

Thread safety: uses an RLock so that the scheduler thread and HTTP
handler threads can safely read/write the cache concurrently.
"""

import logging
import threading
from typing import Optional

from database import Database

logger = logging.getLogger(__name__)

# Sort order matching the original SQL query:
# daily → weekly → monthly → once → timer, then by date, time, name.
_TYPE_ORDER = {"daily": 1, "weekly": 2, "monthly": 3, "once": 4, "timer": 5}


class AlarmCache:
    """In-memory cache of all alarm records with mediated DB access.

    All reads are served from RAM.  All writes go through this class,
    which writes to the DB and then updates the RAM cache.
    """

    def __init__(self, db: Database):
        self._db = db
        self._cache: dict[int, dict] = {}
        self._lock = threading.RLock()
        self._db_write_count = 0
        self._db_skip_count = 0  # Writes skipped due to no-change check
        self._load_all()

    def _record_db_write(self, operation: str) -> None:
        """Track and log every actual DB write."""
        self._db_write_count += 1
        logger.info("DB WRITE #%d: %s", self._db_write_count, operation)

    def _record_db_skip(self, operation: str, reason: str) -> None:
        """Track writes that were skipped (no change needed)."""
        self._db_skip_count += 1
        logger.debug("DB SKIP #%d: %s (%s)", self._db_skip_count, operation, reason)

    def get_write_stats(self) -> dict:
        """Return write statistics for monitoring."""
        with self._lock:
            return {
                "db_writes": self._db_write_count,
                "db_skips": self._db_skip_count,
            }

    def _load_all(self) -> None:
        """Load all alarms from DB into RAM.  Called once at startup."""
        with self._lock:
            rows = self._db.get_all_alarms()
            self._cache = {r["id"]: r for r in rows}
            logger.info("Alarm cache loaded: %d alarms from DB", len(self._cache))

    # ── Read operations (RAM only, no DB access) ────────────────

    def get_all(self) -> list[dict]:
        """Return all alarms sorted consistently (from RAM)."""
        with self._lock:
            alarms = list(self._cache.values())
            alarms.sort(key=lambda a: (
                _TYPE_ORDER.get(a.get("alarm_type", ""), 99),
                a.get("alarm_date") or "",
                a.get("time") or "",
                a.get("name") or "",
            ))
            return [dict(a) for a in alarms]  # Return copies to prevent mutation

    def get(self, alarm_id: int) -> Optional[dict]:
        """Return a single alarm by ID (from RAM), or None."""
        with self._lock:
            alarm = self._cache.get(alarm_id)
            return dict(alarm) if alarm else None

    # ── Write operations (DB + RAM update) ──────────────────────

    def create(self, **kwargs) -> int:
        """Create a new alarm in DB, then add to RAM cache.
        Returns the new alarm ID.
        """
        alarm_id = self._db.create_alarm(**kwargs)
        self._record_db_write(f"create alarm {alarm_id}")
        with self._lock:
            alarm = self._db.get_alarm(alarm_id)
            if alarm:
                self._cache[alarm_id] = alarm
        logger.info("Cache: created alarm %d", alarm_id)
        return alarm_id

    def update(self, alarm_id: int, **kwargs) -> bool:
        """Update an alarm in DB, then refresh RAM cache.

        Skips the DB write if none of the provided fields differ from
        what's already in the cache.
        """
        with self._lock:
            existing = self._cache.get(alarm_id)
            if existing is None:
                logger.warning("Cache: update for unknown alarm %d", alarm_id)
                return False
            # Check if any field actually changed
            changed = False
            for key, value in kwargs.items():
                if existing.get(key) != value:
                    changed = True
                    break
            if not changed:
                self._record_db_skip("update", "no field changes")
                return True  # Already in desired state

        result = self._db.update_alarm(alarm_id, **kwargs)
        if result:
            self._record_db_write(f"update alarm {alarm_id}")
            with self._lock:
                alarm = self._db.get_alarm(alarm_id)
                if alarm:
                    self._cache[alarm_id] = alarm
        logger.info("Cache: updated alarm %d (changed=%s)", alarm_id, result)
        return result

    def delete(self, alarm_id: int) -> bool:
        """Delete an alarm from DB, then remove from RAM cache."""
        result = self._db.delete_alarm(alarm_id)
        if result:
            self._record_db_write(f"delete alarm {alarm_id}")
            with self._lock:
                self._cache.pop(alarm_id, None)
        logger.info("Cache: deleted alarm %d (existed=%s)", alarm_id, result)
        return result

    def toggle(self, alarm_id: int, enabled: bool) -> bool:
        """Toggle alarm enabled/disabled in DB, then refresh RAM cache.

        Skips the DB write if the alarm is already in the desired state.
        """
        with self._lock:
            existing = self._cache.get(alarm_id)
            if existing is None:
                return False
            if bool(existing.get("enabled")) == enabled:
                self._record_db_skip("toggle", f"already enabled={enabled}")
                return True  # Already in desired state

        result = self._db.toggle_alarm(alarm_id, enabled)
        if result:
            self._record_db_write(f"toggle alarm {alarm_id} -> {enabled}")
            with self._lock:
                alarm = self._db.get_alarm(alarm_id)
                if alarm:
                    self._cache[alarm_id] = alarm
        logger.info("Cache: toggled alarm %d enabled=%s", alarm_id, enabled)
        return result

    # ── Scheduler state updates (DB + RAM) ──────────────────────

    def update_fire_state(
        self,
        alarm_id: int,
        last_fired_dt: str,
        cycle_start: str,
        increment_fired: bool = True,
    ) -> None:
        """Update fire tracking in RAM only (no DB write).

        times_fired is ephemeral runtime state — it lives only in the
        cache and resets when the cycle ends.  last_fired_datetime and
        last_cycle_start are also RAM-only; they don't need to persist
        because they're cleared at midnight or when the cycle ends.
        """
        with self._lock:
            alarm = self._cache.get(alarm_id)
            if alarm:
                alarm["last_fired_datetime"] = last_fired_dt
                if cycle_start and not alarm.get("last_cycle_start"):
                    alarm["last_cycle_start"] = cycle_start
                if increment_fired:
                    alarm["times_fired"] = alarm.get("times_fired", 0) + 1

    def set_cycle_start(self, alarm_id: int, cycle_start: str) -> None:
        """Set last_cycle_start in RAM only (for timer alarms).

        Runtime state — no DB write needed.
        """
        with self._lock:
            alarm = self._cache.get(alarm_id)
            if alarm:
                alarm["last_cycle_start"] = cycle_start

    def clear_cycle(self, alarm_id: int) -> None:
        """Clear fire tracking fields in RAM only.

        Runtime state — no DB write needed.  Skips if already clear.
        """
        with self._lock:
            existing = self._cache.get(alarm_id)
            if existing is None:
                return
            if (existing.get("last_fired_datetime") is None
                    and existing.get("last_cycle_start") is None
                    and (existing.get("times_fired") or 0) == 0):
                return
            existing["last_fired_datetime"] = None
            existing["last_cycle_start"] = None
            existing["times_fired"] = 0

    def disable_alarm(self, alarm_id: int, current_dt: str) -> None:
        """Disable an alarm and update fire tracking in RAM.

        Only writes enabled=0 to DB (that's persistent state).
        last_fired_datetime and last_cycle_start are RAM-only.
        Skips if already disabled.
        """
        with self._lock:
            existing = self._cache.get(alarm_id)
            if existing is None:
                return
            if not existing.get("enabled"):
                self._record_db_skip("disable", "already disabled")
                return
            existing["enabled"] = False
            existing["last_fired_datetime"] = current_dt
            existing["last_cycle_start"] = None

        # Only the enabled flag is persistent — write just that
        self._db.disable_alarm(alarm_id, current_dt)
        self._record_db_write(f"disable alarm {alarm_id}")

    def midnight_reset(self) -> None:
        """Reset fire tracking for all recurring alarms in RAM only.

        Runtime state — no DB write needed.
        """
        with self._lock:
            for alarm in self._cache.values():
                if alarm.get("alarm_type") not in ("once", "timer"):
                    alarm["last_fired_datetime"] = None
                    alarm["last_cycle_start"] = None
                    alarm["times_fired"] = 0
        logger.info("Cache: midnight reset completed")

    def reload_all(self) -> None:
        """Reload the entire cache from DB.  Used after bulk DB updates
        that affect multiple alarms (e.g. TTS stop, midnight reset)."""
        self._load_all()

    def exhaust_all_repeats(self) -> None:
        """Set times_fired = repeat_count for all enabled alarms in RAM.

        Used by TTS stop to prevent further fires this cycle.
        """
        with self._lock:
            for alarm in self._cache.values():
                if alarm.get("enabled") and (alarm.get("times_fired", 0) or 0) < (alarm.get("repeat_count", 9999) or 9999):
                    alarm["times_fired"] = alarm.get("repeat_count", 9999)
        logger.info("Cache: exhausted repeat counts for all enabled alarms")