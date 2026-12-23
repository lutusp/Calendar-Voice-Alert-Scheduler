# Calendar Scheduler — Maintenance Changelog (December 2026)

This document records the fixes applied during the December 23, 2026
debugging session. It replaces the many individual troubleshooting
documents that were created and removed during the session.

## 1. Orphaned Server Processes (Root Cause of Most Failures)

**Symptoms:**
- "Address already in use" on port 5002 when restarting the server
- Database errors ("unable to open database file", "disk I/O error")
  appearing seconds after a healthy start
- WAL files reappearing after deletion

**Root cause:** `server_launcher_clickable.sh` launched the server with
`python main.py &` (backgrounded) and never killed it on exit. Closing
the terminal window or pressing Enter orphaned the process, which kept
holding ports 5002/8091 and continued running old code (WAL-enabled,
stale database paths). Every subsequent launch conflicted with the
orphan.

**Fixes:**
- `server_launcher_clickable.sh`: added a `cleanup` trap on
  `EXIT INT TERM` that sends SIGTERM (then SIGKILL after 1s) to the
  server process, guaranteeing ports are released on window close.
  Also switched the launch command from `python` to `python3`.
- `python_source/main.py`: added a `_shutdown()` handler registered for
  both SIGTERM and KeyboardInterrupt. It stops the scheduler, HTTP
  server, and Piper server, then calls `os._exit(0)` to guarantee
  process termination even if a thread is stuck.

## 2. WAL Mode Removed

**Symptoms:**
- `alarms.db-wal` and `alarms.db-shm` files created next to the database
- "disk I/O error" when the WAL file was deleted while the (old) server
  still had it open
- "unable to open database file" when SQLite tried to re-open a WAL file
  that had been deleted mid-operation

**Root cause:** The database was created with WAL journal mode, which
SQLite persists in the database file header. The old code explicitly
enabled WAL on every connection. WAL files are fragile under the user's
backup method (exact filesystem copies that delete "missing" files).

**Fixes:**
- `python_source/database.py`: removed `PRAGMA journal_mode=WAL` from
  `_get_connection()`. The database now uses the default journaling mode.
- The database file's persisted journal mode was changed from WAL to
  DELETE via `sqlite3 ~/.calendar_scheduler/alarms.db "PRAGMA journal_mode=DELETE;"`
  (run with no server running, after deleting stale WAL/SHM files).
- Docstrings updated to reflect the change.

**Note:** No WAL files should ever be created again. If `-wal` or `-shm`
files appear, a process running old code is still active.

## 3. Add Alarm Dialog: Future Time and Date Preset

**Symptoms:**
- New alarms defaulted to 08:00:00, which was often in the past
- "Once" alarms defaulted to tomorrow's date, so they wouldn't fire soon

**Fixes:**
- `python_source/index.html`:
  - Added `setDefaultTime()`: pre-fills the time inputs with current
    time + 1 minute (clamped to 23:59 if it would roll past midnight).
  - Changed `resetOnceDate()`: now sets the date to **today** instead
    of tomorrow, so a "once" alarm created now fires within about a
    minute.

## 4. Database Location (Unchanged — Clarification)

The database remains at `~/.calendar_scheduler/alarms.db`
(`Path.home() / ".calendar_scheduler"`), which is the intended design.
During debugging the path was briefly pointed at a project-local
`database_temp/` directory; that change was reverted. The user's account
has full read/write access to `~/.calendar_scheduler/`; the DSH sandbox
does not, which caused confusing test results but is not a program issue.

## Files Modified

| File | Change |
|---|---|
| `server_launcher_clickable.sh` | Cleanup trap; `python3`; updated comments |
| `python_source/main.py` | SIGTERM/KeyboardInterrupt shutdown with `os._exit(0)` |
| `python_source/database.py` | Removed WAL mode; updated docstrings |
| `python_source/index.html` | `setDefaultTime()`; `resetOnceDate()` uses today |
| `python_source/piper_server.py` | Bind retry logic (safety net, kept) |

## Verification Checklist

After applying these fixes:

1. Launch via `./server_launcher_clickable.sh` — server starts, browser opens.
2. Create a "once" alarm — date shows today, time shows ~1 minute ahead.
3. Let the alarm fire — voice announcement plays.
4. Close the window — verify ports are released:
   `ss -tulpn | grep -E ':(5002|8091)'` should show nothing.
5. Relaunch — should start immediately with no port conflict.
6. Check `~/.calendar_scheduler/` — only `alarms.db` should exist
   (no `-wal` or `-shm` files).