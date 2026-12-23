"""
Alarm scheduler: background thread that checks for due alarms.

Runs every 1 second, compares each enabled alarm against the current
date and time, and fires matching alarms. Fires at 5-second intervals
until repeat_count is exhausted.

Alarm types:
  - daily / weekly / monthly: recurring, resets at midnight each day
  - once: fires at the given datetime, then auto-disables
  - timer: countdown from user-provided delay; fires once when elapsed
"""

import logging
import threading
from collections.abc import Callable
from datetime import datetime
from datetime import time as dt_time

from database import AlarmType, Database

logger = logging.getLogger(__name__)

CHECK_INTERVAL = 1  # seconds between alarm checks

# 5-second interval between repeat firings
REPEAT_INTERVAL = 5  # seconds

# Grace window for initial alarm fire (seconds after scheduled time)
GRACE_WINDOW = 180  # 3 minutes


# Days of week mapping: Monday=0 ... Sunday=6
DOW_MAP = {
    "sunday": 0,
    "monday": 1,
    "tuesday": 2,
    "wednesday": 3,
    "thursday": 4,
    "friday": 5,
    "saturday": 6,
}


class AlarmScheduler:
    """Periodically checks alarms and fires matching ones at 5-second intervals.

    Args:
        db: Database instance for reading alarms and writing state.
        on_alarm_fired: Callback(alarm_dict) called when an alarm fires.
                        The callback should handle the voice announcement.
        check_interval: Seconds between checks (default 1).
    """

    def __init__(
        self,
        db: Database,
        on_alarm_fired: Callable[[dict], None],
        check_interval: int = CHECK_INTERVAL,
        has_active_browser: Callable[[], bool] | None = None,
        sse_push: Callable[[str], None] | None = None,
        desktop_speak: Callable[[str], None] | None = None,
    ):
        # sse_push signature: (text, alarm_id=None, alarm_type=None)
        # The Callable type is intentionally loose since the server adds
        # optional kwargs beyond the base signature.
        self.db = db
        self.on_alarm_fired = on_alarm_fired
        self.check_interval = check_interval
        self.has_active_browser = has_active_browser
        self.sse_push = sse_push
        self.desktop_speak = desktop_speak
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._midnight_check_time: datetime | None = None

    def start(self) -> None:
        """Start the scheduler background thread."""
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run, daemon=True, name="alarm-scheduler"
        )
        self._thread.start()
        logger.info("Alarm scheduler started (interval=%ds)", self.check_interval)

    def stop(self) -> None:
        """Signal the scheduler to stop."""
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=5)
        logger.info("Alarm scheduler stopped.")

    def _run(self) -> None:
        """Main scheduler loop."""
        while not self._stop_event.is_set():
            self._check_midnight_reset()
            self._check_alarms()
            self._stop_event.wait(self.check_interval)

    def _check_midnight_reset(self) -> None:
        """Reset all fire-tracking fields for recurring alarms at
        00:00:01 so they can fire again the next day.  "once" alarms
        and "timer" alarms are not reset -- they manage their own
        lifecycle.
        """
        now = datetime.now()
        if now.hour == 0 and now.minute == 0 and now.second == 1:  # noqa: SIM102
            if self._midnight_check_time != now:
                self._midnight_check_time = now
                with self.db._get_connection() as conn:
                    conn.execute(
                        "UPDATE alarms SET last_fired_datetime = NULL, "
                        "last_cycle_start = NULL, times_fired = 0 "
                        "WHERE alarm_type NOT IN ('once', 'timer')"
                    )
                    conn.commit()
                logger.info(
                    "Midnight reset: cleared fire tracking for recurring alarms."
                )

    # ── Alarm checking ────────────────────────────────────────

    def _check_alarms(self) -> None:
        """Check all enabled alarms against the current time."""
        now = datetime.now()
        current_time = now.strftime("%H:%M")
        current_dt = now.strftime("%Y-%m-%d %H:%M:%S")

        alarms = self.db.get_all_alarms()
        for alarm in alarms:
            if not alarm["enabled"]:
                continue

            # ── Timer alarms ─────────────────────────────────
            if alarm["alarm_type"] == AlarmType.TIMER.value:
                self._check_timer(alarm, now, current_dt)
                continue

            # ── "once" alarms ────────────────────────────────
            if alarm["alarm_type"] == AlarmType.ONCE.value:
                self._check_once(alarm, now, current_time, current_dt)
                continue

            # ── Recurring alarms ─────────────────────────────
            if not self._is_today(alarm, now):
                continue  # Wrong day for this alarm

            if self._is_in_grace_window(alarm, now):
                # We are within the 3-minute window for this alarm.
                # Fire at 5-second intervals until repeat_count is exhausted.
                self._fire_recurring(alarm, current_dt, now)
            else:
                # Outside grace window — cycle has ended.
                # Clear tracking so next day starts fresh.
                self._clear_cycle(alarm["id"])

    def _is_today(self, alarm: dict, now: datetime) -> bool:
        """Return True if the alarm should fire on the current day."""
        alarm_type = alarm["alarm_type"]

        if alarm_type == "daily":
            return True

        if alarm_type == "weekly":
            days_str = alarm.get("days_of_week", "") or ""
            if not days_str:
                return False
            selected = {d.strip().lower() for d in days_str.split(",")}
            today_name = now.strftime("%A").lower()
            return today_name in selected

        if alarm_type == "monthly":
            days_str = alarm.get("days_of_month", "") or ""
            if not days_str:
                return False
            import calendar

            selected = set()
            for part in days_str.split(","):
                part = part.strip().lower()
                if part == "last":
                    # Last day of month
                    last_day = calendar.monthrange(now.year, now.month)[1]
                    selected.add(last_day)
                else:
                    try:
                        selected.add(int(part))
                    except ValueError:
                        pass
            return now.day in selected

        return False

    def _is_in_grace_window(self, alarm: dict, now: datetime) -> bool:
        """Return True if the current time is within the grace window
        of the alarm's scheduled time (i.e., the alarm time has passed
        but is still within GRACE_WINDOW seconds).
        """
        alarm_time = alarm["time"]  # "HH:MM:SS"
        try:
            alarm_dt = datetime.combine(now.date(), dt_time.fromisoformat(alarm_time))
        except (ValueError, TypeError):
            return False
        elapsed = (now - alarm_dt).total_seconds()
        # Must have passed the alarm time AND be within the grace window
        return 0 <= elapsed <= GRACE_WINDOW

    def _seconds_since_last_fire(self, alarm: dict, now: datetime) -> float:
        """Return seconds elapsed since the last fire.  Returns infinity
        if the alarm has never fired (or the cycle was cleared).
        """
        if not alarm["last_fired_datetime"]:
            return float("inf")
        try:
            fired_dt = datetime.fromisoformat(alarm["last_fired_datetime"])
            return (now - fired_dt).total_seconds()
        except (ValueError, TypeError):
            return float("inf")

    def _fire_recurring(self, alarm: dict, current_dt: str, now: datetime) -> None:
        """Fire a recurring alarm at 5-second intervals until repeat_count
        is exhausted.  Fires at most once per scheduler cycle — the next
        check will fire again if the interval has elapsed.
        """
        # Read fresh state — the passed-in alarm dict may be stale from
        # the get_all_alarms() call, so its times_fired / last_fired
        # values could be out of date after a previous _fire in this
        # same _check_alarms pass.
        alarm = self.db.get_alarm(alarm["id"])

        repeat_count = alarm["repeat_count"]
        times_fired = alarm["times_fired"]
        if times_fired >= repeat_count:
            # Repeats exhausted — stop firing for this cycle.
            # Do NOT clear the cycle here; let _check_alarms clear it
            # when the grace window expires (prevents re-firing loop).
            return

        # How long since the last fire?
        elapsed = self._seconds_since_last_fire(alarm, now)

        if elapsed < REPEAT_INTERVAL:
            return  # Not enough time has passed since the last fire

        self._fire(alarm, current_dt)

    def _fire(self, alarm: dict, current_dt: str) -> None:
        """Fire an alarm: call the callback, update the database,
        and deliver the voice announcement via browser or desktop TTS.
        """
        logger.info(
            "Alarm fired: %s at %s (id=%d, repeat %d/%d)",
            alarm["name"],
            current_dt,
            alarm["id"],
            alarm["times_fired"] + 1,
            alarm["repeat_count"],
        )
        self.on_alarm_fired(alarm)

        message = alarm.get("description", "") or alarm.get("name", "Alarm!")

        # Push announcement to all connected browsers via SSE.
        # The browser handles voice playback (Piper → WAV stream).
        if self.sse_push:
            self.sse_push(message, alarm_id=alarm["id"], alarm_type=alarm["alarm_type"])

        # If no browser is connected, play the announcement through
        # desktop speakers so the alarm is still audible.
        if self.desktop_speak:
            try:
                has_browser = (
                    self.has_active_browser() if self.has_active_browser else False
                )
            except Exception:  # noqa: BLE001
                has_browser = False
            if not has_browser:
                self.desktop_speak(message)

        with self.db._get_connection() as conn:
            conn.execute(
                "UPDATE alarms SET last_fired_datetime = ?, "
                "last_cycle_start = COALESCE(last_cycle_start, ?), "
                "times_fired = times_fired + 1 "
                "WHERE id = ?",
                (current_dt, current_dt, alarm["id"]),
            )
            conn.commit()

    def _clear_cycle(self, alarm_id: int) -> None:
        """Clear fire-tracking fields so the alarm can fire again next day.

        Also resets times_fired when the cycle has ended (either because
        the alarm exhausted its repeats or because we moved past the
        grace window without firing).  This lets the alarm re-fire if
        its time is changed later.
        """
        with self.db._get_connection() as conn:
            conn.execute(
                "UPDATE alarms SET last_fired_datetime = NULL, "
                "last_cycle_start = NULL, times_fired = 0 "
                "WHERE id = ?",
                (alarm_id,),
            )

    # ── Timer alarm logic ─────────────────────────────────────

    def _check_timer(
        self, alarm: dict, now: datetime, current_dt: str
    ) -> None:
        """Handle a "timer" alarm: countdown from delay_seconds.

        When first enabled (last_cycle_start is NULL), record the start
        time.  Each check computes remaining seconds.  When remaining
        <= 0, fire the alarm and repeat at 5-second intervals until
        repeat_count is exhausted, then auto-disable.
        """
        delay = alarm.get("delay_seconds") or 0
        if delay <= 0:
            return  # No delay configured

        # Read fresh state to avoid stale values
        alarm = self.db.get_alarm(alarm["id"])
        if not alarm or not alarm["enabled"]:
            return

        repeat_count = alarm.get("repeat_count", 5) or 5
        times_fired = alarm.get("times_fired", 0) or 0

        # If already exhausted its repeats, disable.
        if times_fired >= repeat_count:
            if alarm["enabled"]:
                self._disable_timer_alarm(alarm["id"], current_dt)
            return

        # If not yet started (last_cycle_start NULL), record the start
        if not alarm["last_cycle_start"]:
            with self.db._get_connection() as conn:
                conn.execute(
                    "UPDATE alarms SET last_cycle_start = ? WHERE id = ?",
                    (current_dt, alarm["id"]),
                )
                conn.commit()
            logger.info(
                "Timer %d: last_cycle_start set (delay=%ds, repeat=%d)",
                alarm["id"], delay, repeat_count,
            )
            # Notify browser that timer state changed so the countdown
            # display can refresh immediately.
            if self.sse_push:
                self.sse_push(
                    "__timer_started__",
                    alarm_id=alarm["id"],
                    alarm_type="timer",
                )
            return

        # Compute elapsed and remaining time
        try:
            start_dt = datetime.fromisoformat(alarm["last_cycle_start"])
            elapsed = (now - start_dt).total_seconds()
            remaining = delay - elapsed

            if remaining <= 0:
                # Read fresh state after _fire may have changed DB values
                # in a previous check this cycle.
                alarm = self.db.get_alarm(alarm["id"])
                if not alarm or not alarm["enabled"]:
                    return
                times_fired = alarm.get("times_fired", 0) or 0

                if remaining <= 0 and times_fired == 0:
                    # First fire — countdown complete.
                    logger.info(
                        "Timer %d: countdown complete, remaining=%.1f, firing (1/%d)",
                        alarm["id"], remaining, repeat_count,
                    )
                    self._fire(alarm, current_dt)
                    if self.sse_push:
                        self.sse_push(
                            "__timer_fired__",
                            alarm_id=alarm["id"],
                            alarm_type="timer",
                        )
                elif times_fired >= repeat_count:
                    # Exhausted — disable.
                    self._disable_timer_alarm(alarm["id"], current_dt)
                else:
                    # Subsequent fires at REPEAT_INTERVAL (5 s) intervals.
                    elapsed_since_last = self._seconds_since_last_fire(alarm, now)
                    if elapsed_since_last >= REPEAT_INTERVAL:
                        logger.info(
                            "Timer %d: repeat fire (%d/%d)",
                            alarm["id"], times_fired + 1, repeat_count,
                        )
                        self._fire(alarm, current_dt)
                        if self.sse_push:
                            self.sse_push(
                                "__timer_fired__",
                                alarm_id=alarm["id"],
                                alarm_type="timer",
                            )
        except (ValueError, TypeError) as exc:
            logger.error(
                "Timer %d: bad last_cycle_start=%r: %s",
                alarm["id"], alarm["last_cycle_start"], exc,
            )

    def _disable_timer_alarm(self, alarm_id: int, current_dt: str) -> None:
        """Disable a timer alarm (cycle complete) and clear tracking."""
        with self.db._get_connection() as conn:
            conn.execute(
                "UPDATE alarms SET enabled = 0, last_fired_datetime = ?, "
                "last_cycle_start = NULL WHERE id = ?",
                (current_dt, alarm_id),
            )
            conn.commit()
        logger.info("Timer alarm disabled (cycle complete): id=%d", alarm_id)
        # Notify browser so the row updates to disabled state
        if self.sse_push:
            self.sse_push(
                "__timer_disabled__",
                alarm_id=alarm_id,
                alarm_type="timer",
            )

    # ── "once" alarm logic ────────────────────────────────────

    def _check_once(
        self, alarm: dict, now: datetime, current_time: str, current_dt: str
    ) -> None:
        """Handle a "once" alarm: fire at the exact datetime, then repeat
        every 5 seconds until repeat_count is exhausted.  After that,
        disable the alarm permanently.
        """
        alarm_date = alarm.get("alarm_date", "") or ""
        alarm_time = alarm["time"]  # "HH:MM:SS"

        if not alarm_date:
            return

        # ── First fire: match the exact datetime ───────────
        # Only fire at the exact time (±2 s).  Do NOT retroactively fire
        # a "once" alarm whose scheduled moment has already passed.
        if alarm["times_fired"] == 0:
            try:
                alarm_dt = datetime.fromisoformat(f"{alarm_date} {alarm_time}")
                diff = (now - alarm_dt).total_seconds()
                if -2 <= diff <= 2:
                    self._fire(alarm, current_dt)
                else:
                    return  # Not yet time for first fire
            except (ValueError, TypeError):
                return
            # After first fire, read fresh state — the stale dict still
            # has times_fired=0, which would cause a double-fire below.
            alarm = self.db.get_alarm(alarm["id"])

        # ── Repeat fires: 5-second intervals ───────────────
        repeat_count = alarm["repeat_count"]
        times_fired = alarm["times_fired"]

        if times_fired < repeat_count:
            elapsed = self._seconds_since_last_fire(alarm, now)
            if elapsed >= REPEAT_INTERVAL:
                self._fire(alarm, current_dt)
                # Check if we've now exhausted the cycle
                alarm = self.db.get_alarm(alarm["id"])
                if alarm["times_fired"] >= repeat_count:
                    self._disable_once_alarm(alarm["id"], current_dt)

    def _disable_once_alarm(self, alarm_id: int, current_dt: str) -> None:
        """Disable a "once" alarm and clear its tracking fields."""
        with self.db._get_connection() as conn:
            conn.execute(
                "UPDATE alarms SET enabled = 0, last_fired_datetime = ?, "
                "last_cycle_start = NULL WHERE id = ?",
                (current_dt, alarm_id),
            )
            conn.commit()
        logger.info("Once alarm disabled (cycle complete): id=%d", alarm_id)
