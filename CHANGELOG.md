# Calendar Scheduler — Maintenance Changelog (December 2026)

This document records the fixes applied during the December 23–24, 2026
debugging and refactoring sessions. It replaces the many individual
troubleshooting documents that were created and removed during the session.

## 1. RAM Cache Architecture (Major Refactor)

**Problem:** The scheduler read all alarms from SQLite every 1 second,
and wrote fire-tracking state (`times_fired`, `last_fired_datetime`,
`last_cycle_start`) to the database on every alarm fire. This caused
recurring "unable to open database file" errors on pl-epsilon due to
intermittent filesystem issues on the SATA drive.

**Solution:** Introduced `alarm_cache.py` — an in-memory cache that
loads all alarm records once at startup and mediates all database access:

- **Reads**: All `get_all()` and `get()` calls served from RAM. Zero DB
  access for alarm queries during normal operation.
- **Writes**: DB is only touched when persistent data changes (create,
  edit, delete, toggle enabled flag). Fire tracking (`times_fired`,
  timestamps) lives entirely in RAM — no DB writes during alarm firing.
- **Dirty checks**: Write methods skip the DB write if the data hasn't
  actually changed (e.g., toggling an already-enabled alarm, clearing
  an already-cleared cycle).
- **Write tracking**: Every DB write is logged with a counter
  (`DB WRITE #N: operation`) for monitoring. Skipped writes are also
  tracked (`DB SKIP #N`).

**Files added/modified:**
- `python_source/alarm_cache.py` (new) — `AlarmCache` class
- `python_source/database.py` — Added `disable_alarm()`, `exhaust_all_repeats()` (no-op); removed dead scheduler-state methods
- `python_source/scheduler.py` — Now takes `cache` parameter; all DB reads/writes go through cache
- `python_source/server.py` — Now takes `cache` parameter; all alarm CRUD goes through cache
- `python_source/main.py` — Creates `AlarmCache(db)` and passes to server + scheduler

## 2. Removed `times_fired` from Database Schema

**Problem:** The `times_fired` column was written to SQLite on every
alarm fire, creating unnecessary DB writes and contributing to the
"unable to open database file" errors.

**Solution:** `times_fired` is now purely ephemeral runtime state in RAM.
The column was removed from the database schema via
`ALTER TABLE alarms DROP COLUMN times_fired`. The `_row_to_dict()` method
defaults to 0 for backward compatibility with old databases.

**Impact:** Zero DB writes for fire tracking. The database is only touched
when persistent data changes (create, edit, delete, toggle).

## 3. "Once" Alarm Auto-Disable Fix

**Problem:** After stopping a "once" alarm via click-to-stop (which exhausts
repeat counts in RAM), the alarm never disabled itself because the
exhaustion check was inside the repeat-interval gate.

**Solution:** Moved the exhaustion check outside the repeat-interval block
in `_check_once()`. Now when `times_fired >= repeat_count` (whether from
natural exhaustion or via stop), the next scheduler tick disables the alarm.

## 4. Click-to-Stop Responsiveness

**Problem:** Stopping alarms required multiple clicks and sometimes didn't
work at all. The global click handler had a first-click sound activation
gate that returned early, and `stopAllAlarms()` had an early-return guard
that skipped if no TTS was playing and no row had `active-alarm` class.

**Solution:** Simplified all click handlers:
- Global click: activates audio on first click (with "Sound enabled"
  announcement), then **always** calls `stopAllAlarms()`
- Row click: always calls `stopAllAlarms()` (removed `clickable-alarm` gate)
- Toolbar-right click: always calls `stopAllAlarms()`
- `stopAllAlarms()`: removed early-return guard — always executes

## 5. Previous Fixes (December 23 Session)

### 5.1 Orphaned Server Processes
- `server_launcher_clickable.sh`: cleanup trap on EXIT/INT/TERM
- `python_source/main.py`: SIGTERM/KeyboardInterrupt shutdown with `os._exit(0)`

### 5.2 WAL Mode Removed
- `python_source/database.py`: removed `PRAGMA journal_mode=WAL`
- Database journal mode set to DELETE on both machines

### 5.3 Add Alarm Dialog Defaults
- `python_source/index.html`: `setDefaultTime()` pre-fills time + 1 minute
- `resetOnceDate()` uses today instead of tomorrow

### 5.4 Database Location
- Remains at `~/.calendar_scheduler/alarms.db` (intended design)

## Files Modified (Summary)

| File | Change |
|---|---|
| `python_source/alarm_cache.py` | **NEW** — In-memory cache mediating all DB access |
| `python_source/database.py` | Removed `times_fired` from schema; added `disable_alarm()`; removed dead methods |
| `python_source/scheduler.py` | Uses cache for all reads/writes; fixed "once" alarm auto-disable |
| `python_source/server.py` | Uses cache for all alarm CRUD |
| `python_source/main.py` | Creates and wires `AlarmCache` |
| `python_source/index.html` | Simplified click-to-stop; restored "Sound enabled" announcement |
| `server_launcher_clickable.sh` | Cleanup trap; foreground execution |

## Verification Checklist

After applying these changes:

1. Launch via `./server_launcher_clickable.sh` — server starts, browser opens.
2. Check log: "Alarm cache loaded: N alarms from DB" appears.
3. Create/edit/delete/toggle an alarm — verify `DB WRITE #N` entries appear.
4. Let an alarm fire — verify **no** `DB WRITE` entries (fire tracking is RAM-only).
5. Click anywhere to stop — should work on first click.
6. Create a "once" alarm — verify it auto-disables after cycle completes or is stopped.
7. Check `~/.calendar_scheduler/` — only `alarms.db` (no `-wal` or `-shm`).
8. Verify DB schema: `times_fired` column should not exist.