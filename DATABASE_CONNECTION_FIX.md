# Database Connection Issue — Resolution

## The Problem
The scheduler thread intermittently failed with `sqlite3.OperationalError: unable to open database file` due to:
- Intermittent filesystem issues on the SATA drive (sda) causing system-wide I/O stalls
- High frequency of DB reads (every 1 second) and writes (on every alarm fire)
- Thread-safety issues with shared database connections

## Resolution: RAM Cache Architecture

The issue was resolved by introducing `alarm_cache.py`, which eliminates nearly all database access during normal operation:

### How It Works
1. **Startup**: All alarm records loaded from DB into RAM once
2. **Reads**: All queries served from RAM — zero DB access
3. **Writes**: DB only touched when persistent data changes (create/edit/delete/toggle)
4. **Fire tracking**: `times_fired`, timestamps, and cycle state live entirely in RAM — no DB writes during alarm firing

### Key Features
- **Dirty checks**: Skip DB write if data hasn't actually changed
- **Write tracking**: Log every DB write with counter (`DB WRITE #N`) for monitoring
- **Thread-safe**: RLock protects cache; DB writes happen outside lock
- **Graceful degradation**: If DB unavailable, reads still work from cache

### Files Modified
- `python_source/alarm_cache.py` — **NEW** in-memory cache class
- `python_source/database.py` — Removed `times_fired` from schema; added helper methods
- `python_source/scheduler.py` — Uses cache for all reads/writes
- `python_source/server.py` — Uses cache for all alarm CRUD
- `python_source/main.py` — Creates and wires `AlarmCache`

### Database Schema Change
The `times_fired` column was removed from the `alarms` table via:
```sql
ALTER TABLE alarms DROP COLUMN times_fired;
```
This field is now purely ephemeral runtime state managed by the cache.

## Expected Behavior After Fix

### Normal Operation
- Zero DB writes during steady-state alarm firing
- All reads served from RAM (instant response)
- No "unable to open database file" errors
- Log shows `DB WRITE #N` only for create/edit/delete/toggle operations

### Transient DB Failure
- Reads continue working from RAM cache
- Writes fail gracefully (logged but don't crash)
- App degrades to read-only until DB recovers

### Monitoring
Check logs for write activity:
```bash
grep "DB WRITE" error.log | wc -l    # Count actual DB writes
grep "DB SKIP" error.log | wc -l     # Count skipped (redundant) writes
```

During normal operation, `DB WRITE` count should be near zero. Only user-initiated CRUD operations should trigger writes.

## Historical Notes

Previous fix attempts (now superseded):
- Retry logic with backoff → replaced by circuit breaker → replaced by RAM cache
- Connection timeout → no longer relevant (reads don't hit DB)
- Thread-local connection pooling → still used for persistent writes, but not for reads

The RAM cache architecture addresses the root cause by eliminating the need for frequent DB access entirely.