"""
Entry point for the Alarm Calendar application.

Starts the Piper TTS server and the web server, wiring them together.
Voice announcements are delivered via SSE to browsers and, when no
browser is connected, through desktop speakers via Piper TTS.
Usage:
    python main.py
"""

import logging
import os
import signal
import sys
import time
from pathlib import Path

from database import Database
from alarm_cache import AlarmCache
from desktop_audio import speak as desktop_speak
from kill_port import kill_port
from piper_server import start_piper_server, stop_piper_server
from scheduler import AlarmScheduler
from server import AlarmHTTPServer

# ── Logging ────────────────────────────────────────────────────────

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger(__name__)

# ── Configuration ─────────────────────────────────────────────────

PIPER_PORT = 5002
PIPER_MODEL = None  # Defaults to python_source/piper_voices/amy/en_US-amy-medium.onnx
HTTP_PORT = 8091
PID_FILE = Path.home() / ".calendar_scheduler" / "main.pid"


def _enforce_single_instance() -> None:
    """Kill any prior instance of this application before starting.

    Uses a PID file to detect and terminate old processes.  This prevents
    multiple instances from running simultaneously, which can cause database
    contention and unpredictable behavior.
    """
    if PID_FILE.exists():
        try:
            old_pid = int(PID_FILE.read_text().strip())
            # Check if the process is still alive
            os.kill(old_pid, 0)
            # Process exists — kill it
            logger.warning("Killing prior instance (PID %d)", old_pid)
            os.kill(old_pid, signal.SIGTERM)
            # Wait up to 5 seconds for clean shutdown
            for _ in range(50):
                try:
                    os.kill(old_pid, 0)
                    time.sleep(0.1)
                except OSError:
                    break
            else:
                # Still alive after 5s — force kill
                logger.warning("Prior instance (PID %d) did not exit, sending SIGKILL", old_pid)
                os.kill(old_pid, signal.SIGKILL)
                time.sleep(1)
        except (ValueError, OSError):
            # PID file was invalid or process already gone — that's fine
            pass

    # Write our PID
    PID_FILE.write_text(str(os.getpid()))
    logger.info("Single-instance lock acquired (PID %d)", os.getpid())


def _cleanup_pid_file(signum=None, frame=None) -> None:
    """Remove PID file on shutdown."""
    try:
        if PID_FILE.exists():
            pid = int(PID_FILE.read_text().strip())
            if pid == os.getpid():
                PID_FILE.unlink()
    except (ValueError, OSError):
        pass


def _on_alarm_fired(alarm: dict) -> None:
    """Callback invoked when the scheduler fires an alarm.

    Voice delivery (Piper → SSE → browser) is handled by the scheduler.
    """
    logger.info(">>> ALARM FIRED: %s <<<", alarm["name"])


def main():
    """Start the alarm calendar application."""
    logger.info("Starting Alarm Calendar application...")

    # Enforce single instance — kill any prior process before starting.
    _enforce_single_instance()

    # Kill any prior processes on our ports (cross-platform).
    # Wrapped in try/except so a failure here doesn't crash the server —
    # the port-bind retry in piper_server.py and the HTTP server will
    # handle stale ports as a safety net.
    try:
        logger.info("Checking for stale processes on port %d (Piper)...", PIPER_PORT)
        kill_port(PIPER_PORT)
        logger.info("Checking for stale processes on port %d (HTTP server)...", HTTP_PORT)
        kill_port(HTTP_PORT)
    except Exception as e:
        logger.warning("Port cleanup failed (non-fatal): %s", e)

    # Delay to ensure ports are fully released
    time.sleep(2)  # Wait 2 seconds for ports to be released

    # Initialize Piper TTS server
    logger.info("Starting Piper TTS server on port %d...", PIPER_PORT)
    if not start_piper_server(port=PIPER_PORT, model_path=PIPER_MODEL):
        logger.error("Failed to start Piper TTS server. Exiting.")
        sys.exit(1)

    # Initialize database
    db = Database()
    logger.info("Database initialized at %s", db.db_path)

    # Initialize in-memory alarm cache (loads all records from DB once)
    cache = AlarmCache(db)
    logger.info("Alarm cache loaded: %d alarms", len(cache.get_all()))

    # Initialize server
    server = AlarmHTTPServer(db=db, cache=cache, on_alarm_fired=_on_alarm_fired)

    # Initialize scheduler (wired to server for SSE push and desktop audio)
    scheduler = AlarmScheduler(
        db=db,
        cache=cache,
        on_alarm_fired=_on_alarm_fired,
        has_active_browser=server.has_active_browser,
        sse_push=server.sse_push,
        desktop_speak=desktop_speak,
    )

    # Start scheduler (runs in background thread)
    scheduler.start()

    def _shutdown(signum=None, frame=None):
        """Clean shutdown: stop scheduler, HTTP server, and Piper server,
        then exit so the OS releases ports 5002/8091 immediately."""
        logger.info("Shutting down...")
        _cleanup_pid_file()
        try:
            scheduler.stop()
        except Exception:
            logger.exception("Error stopping scheduler")
        try:
            server.stop()
        except Exception:
            logger.exception("Error stopping HTTP server")
        try:
            stop_piper_server()
        except Exception:
            logger.exception("Error stopping Piper server")
        logger.info("Goodbye.")
        # os._exit guarantees process termination even if a non-daemon
        # thread is stuck — this is what releases the ports for the
        # next launch.  (Skips atexit handlers and buffer flushing;
        # logging already flushed to stdout above.)
        os._exit(0)

    # SIGTERM (e.g. `kill <pid>`) must shut down cleanly too, otherwise
    # the process survives and keeps holding ports 5002/8091.
    signal.signal(signal.SIGTERM, _shutdown)

    try:
        # Start server (blocks until KeyboardInterrupt)
        server.start()
    except KeyboardInterrupt:
        _shutdown()


if __name__ == "__main__":
    main()
