# Database Connection Issue - Diagnostic and Fix

## The Problem
The scheduler thread intermittently fails with `sqlite3.OperationalError: unable to open database file` even though:
- The database file exists (`exists=True`)
- The directory exists (`dir_exists=True`)
- The UID is correct (`uid=1000`)
- The CWD is correct
- No lock files exist
- No other processes hold the database

The error happens **only in the `alarm-scheduler` thread**, while the web server thread continues working fine.

## Root Cause Analysis
The most likely cause is a **thread-safety issue** or **filesystem-level race condition**:

1. **Shared Database Object**: The `Database` instance is created once in `main.py` and shared between the scheduler thread and web server threads. While each `_get_connection()` call creates a new SQLite connection, there may be race conditions in connection management.

2. **Filesystem Hiccups**: The `/home` directory is a symlink to `/netbackup/home/`, which is on a network/backup filesystem. Intermittent I/O delays or temporary unavailability could cause `sqlite3.connect()` to fail sporadically.

3. **No Timeout**: The original code used `sqlite3.connect()` without a timeout, so any transient lock or delay would cause immediate failure.

## Fixes Applied

### 1. Increased Retry Logic with Backoff
**File: `python_source/database.py`**

- Retries up to 3 times on `sqlite3.OperationalError`
- Uses increasing backoff: 0.5s, 1.0s, 1.5s
- Logs full diagnostic context on each failure (path, exists, cwd, uid, thread name)
- Raises the last error if all retries fail

### 2. Added Connection Timeout
**File: `python_source/database.py`**

- Changed `sqlite3.connect(str(self.db_path))` to `sqlite3.connect(str(self.db_path), timeout=10)`
- This allows SQLite to wait up to 10 seconds for transient locks to clear

### 3. Scheduler Retry Logic (Already Applied)
**File: `python_source/scheduler.py`**

- `_clear_cycle()` now retries up to 3 times on transient errors
- Prevents the scheduler thread from dying on a single failure

## Expected Behavior After Fixes

### Normal Operation
- Database connections succeed on first attempt
- No warnings or errors in logs
- Scheduler runs smoothly

### Transient Failure
- First attempt fails with warning log
- Second attempt succeeds (or third)
- Operation completes normally
- Scheduler continues running

### Persistent Failure
- All 3 attempts fail
- Error is logged with full diagnostic context
- Exception is raised (scheduler thread may die, but this is rare)

## Monitoring
Check the logs for:
```
sqlite3.connect attempt 1/3 failed for /home/lutusp/.calendar_scheduler/alarms.db: ...
sqlite3.connect attempt 2/3 failed for ...
```

If you see these warnings but operations still succeed, the retry logic is working. If you see "failed after 3 attempts", the issue is persistent and needs further investigation.

## Long-Term Recommendations

1. **Consider Connection Pooling**: Use a thread-local connection pool to avoid shared state issues.

2. **Move Database to Local Storage**: If `/netbackup` is a network filesystem, consider moving the database to a local disk (e.g., `/tmp` or a dedicated local directory) for better reliability.

3. **Use SQLite in WAL Mode with Careful Management**: If you need better concurrency, use WAL mode but ensure proper connection management (one connection per thread, proper cleanup).

4. **Add Health Checks**: Periodically verify database accessibility and log warnings before failures occur.

## Files Modified
- `python_source/database.py` — Added retry logic, timeout, and diagnostics
- `python_source/scheduler.py` — Added retry logic to `_clear_cycle()` (previous fix)