"""
Entry point for the Alarm Calendar application.

Starts the Piper TTS server and the web server, wiring them together.
Voice announcements are delivered via SSE to browsers and, when no
browser is connected, through desktop speakers via Piper TTS.
Usage:
    python main.py
"""

import logging
import sys

from database import Database
from server import AlarmHTTPServer
from scheduler import AlarmScheduler
from piper_tts import start_piper_server, stop_piper_server
from desktop_audio import speak as desktop_speak
from kill_port import kill_port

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


def _on_alarm_fired(alarm: dict) -> None:
    """Callback invoked when the scheduler fires an alarm.

    Voice delivery (Piper → SSE → browser) is handled by the scheduler.
    """
    logger.info(">>> ALARM FIRED: %s <<<", alarm["name"])


def main():
    """Start the alarm calendar application."""
    logger.info("Starting Alarm Calendar application...")

    # Kill any prior processes on our ports (cross-platform).
    logger.info("Checking for stale processes on port %d (Piper)...", PIPER_PORT)
    kill_port(PIPER_PORT)
    logger.info("Checking for stale processes on port %d (HTTP server)...", HTTP_PORT)
    kill_port(HTTP_PORT)

    # Initialize Piper TTS server
    logger.info("Starting Piper TTS server on port %d...", PIPER_PORT)
    if not start_piper_server(port=PIPER_PORT, model_path=PIPER_MODEL):
        logger.error("Failed to start Piper TTS server. Exiting.")
        sys.exit(1)

    # Initialize database
    db = Database()
    logger.info("Database initialized at %s", db.db_path)

    # Initialize server
    server = AlarmHTTPServer(db=db, on_alarm_fired=_on_alarm_fired)

    # Initialize scheduler (wired to server for SSE push and desktop audio)
    scheduler = AlarmScheduler(
        db=db,
        on_alarm_fired=_on_alarm_fired,
        has_active_browser=server.has_active_browser,
        sse_push=server.sse_push,
        desktop_speak=desktop_speak,
    )

    # Start scheduler (runs in background thread)
    scheduler.start()

    try:
        # Start server (blocks until KeyboardInterrupt)
        server.start()
    except KeyboardInterrupt:
        logger.info("Shutting down...")
        scheduler.stop()
        server.stop()
        stop_piper_server()
        logger.info("Goodbye.")


if __name__ == "__main__":
    main()
