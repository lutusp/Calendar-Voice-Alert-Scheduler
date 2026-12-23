"""
HTTP server for the alarm/calendar application.

Serves the web UI and provides a REST API for alarm CRUD operations.
Runs on port 8091 by default, accessible on the local network.
TTS is handled by a separate Piper server on port 5002.
"""

import json
import logging
import socketserver
import threading
import time
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Optional

from database import Database

logger = logging.getLogger(__name__)

SCRIPT_DIR = Path(__file__).resolve().parent

# In-memory cache for streaming TTS audio from Piper.
# Values are (bytes, content_type) tuples — always WAV with Piper.
_stream_cache: dict = {}


HTML_PATH = SCRIPT_DIR / "index.html"
LISTEN_HOST = "0.0.0.0"
LISTEN_PORT = 8091

BROWSER_PRESENCE_GRACE = 15  # seconds before declaring no browser present
SSE_HEARTBEAT_INTERVAL = 15  # seconds between SSE keepalive pings


class AlarmAPIHandler(BaseHTTPRequestHandler):
    """HTTP request handler for the alarm API and web UI."""

    # Shared state
    db: Database = None
    on_alarm_fired: Callable[[dict], None] = None
    server_start_time: str = datetime.now().strftime("%Y-%m-%d %H:%M")

    # Browser presence tracking — unique tokens, not request counts
    _browser_lock: threading.RLock = threading.RLock()
    _browser_tokens: dict = {}  # token -> last_seen timestamp  # noqa: RUF012

    def log_message(self, format, *args):
        """Suppress default stderr logging; use module logger instead."""
        logger.debug(
            "%s - - [%s] %s",
            self.client_address[0],
            self.log_date_time_string(),
            format % args,
        )

    # ── Routing ─────────────────────────────────────────────────

    def do_GET(self):
        # Extract browser ID from query string before stripping
        self._browser_id = ""
        if "?" in self.path:
            query = self.path.split("?", 1)[1]
            for param in query.split("&"):
                if param.startswith("browserId="):
                    self._browser_id = urllib.parse.unquote(param.split("=", 1)[1])
        self.path = self.path.split("?", 1)[0]
        if self.path == "/" or self.path == "/index.html":
            self._serve_html()
        elif self.path.startswith("/tts_stream/"):
            self._stream_tts()
        elif self.path == "/api/alarms":
            self._get_alarms()
        elif self.path == "/api/announcements":
            self._get_announcements()
        elif self.path == "/api/browser/ping":
            self._browser_ping()
        elif self.path == "/api/browser/count":
            self._get_browser_count()
        elif self.path == "/api/tts/status":
            self._get_tts_status()
        elif self.path == "/api/settings":
            self._get_settings()
        elif self.path == "/api/sse":
            self._sse_handler()
        else:
            self._send_error(404, "Not Found")

    def do_POST(self):
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length) if content_length else b""
        data = self._parse_json(body)

        # Extract browser ID from query string before stripping
        self._browser_id = ""
        if "?" in self.path:
            query = self.path.split("?", 1)[1]
            for param in query.split("&"):
                if param.startswith("browserId="):
                    self._browser_id = urllib.parse.unquote(param.split("=", 1)[1])
        self.path = self.path.split("?", 1)[0]

        if self.path == "/api/tts/stream":
            self._stream_tts_endpoint(data)
        elif self.path == "/api/alarms":
            self._create_alarm(data)
        elif self.path == "/api/alarms/toggle":
            self._toggle_alarm(data)
        elif self.path.startswith("/api/alarms/") and self.path.endswith("/duplicate"):
            alarm_id = self.path.split("/")[-2]
            self._duplicate_alarm(int(alarm_id))
        elif self.path.startswith("/api/alarms/"):
            alarm_id = self.path.split("/")[-1]
            try:
                logger.info(
                    "UPDATE alarm %s, data keys=%s, data=%s",
                    alarm_id,
                    list(data.keys()),
                    data,
                )
                self.db.update_alarm(int(alarm_id), **data)
                # Reset fire-tracking state whenever an alarm is edited.
                with self.db._get_connection() as conn:
                    conn.execute(
                        "UPDATE alarms SET times_fired = 0, "
                        "last_fired_datetime = NULL, "
                        "last_cycle_start = NULL "
                        "WHERE id = ?",
                        (alarm_id,),
                    )
                    conn.commit()
                # Re-enable "once" alarms that were auto-disabled after
                # their cycle completed, so reprogramming them works.
                alarm = self.db.get_alarm(int(alarm_id))
                if (
                    alarm
                    and alarm.get("alarm_type") == "once"
                    and not alarm.get("enabled")
                ):
                    logger.info("Re-enabling once alarm %d (was disabled)", alarm_id)
                    with self.db._get_connection() as conn2:
                        conn2.execute(
                            "UPDATE alarms SET enabled = 1 WHERE id = ?",
                            (alarm_id,),
                        )
                        conn2.commit()
                self._send_json(200, {"status": "updated", "id": int(alarm_id)})
            except ValueError:
                self._send_error(400, "Invalid alarm ID")
        elif self.path == "/api/settings":
            self._update_settings(data)
        elif self.path.startswith("/api/announcements/"):
            self._register_browser(self._extract_browser_id())
            announcement_id = self.path.split("/")[-1]
            self.db.acknowledge_announcement(int(announcement_id))
            self._send_json(200, {"status": "acknowledged"})
        elif self.path == "/api/browser/ping":
            self._browser_ping()
        elif self.path == "/api/tts/stop":
            logger.info("TTS stop requested")
            self._stop_tts()
            # Exhaust repeat counts so the scheduler stops firing more
            # announcements this cycle.  This prevents a flood of queued
            # messages the browser can't keep up with.  The DB change is
            # temporary — the grace window expires (180 s), then the alarm
            # resets for its next scheduled occurrence.
            if AlarmAPIHandler.db:
                with AlarmAPIHandler.db._get_connection() as conn:
                    conn.execute(
                        "UPDATE alarms SET times_fired = repeat_count "
                        "WHERE enabled = 1 AND times_fired < repeat_count"
                    )
                    conn.commit()
                    logger.info("Exhausted repeat counts for all enabled alarms")
        else:
            self._send_error(404, "Not Found")

    def do_DELETE(self):
        # Extract browser ID from query string before stripping
        self._browser_id = ""
        if "?" in self.path:
            query = self.path.split("?", 1)[1]
            for param in query.split("&"):
                if param.startswith("browserId="):
                    self._browser_id = urllib.parse.unquote(param.split("=", 1)[1])
        self.path = self.path.split("?", 1)[0]

        if self.path.startswith("/api/alarms/"):
            alarm_id = self.path.split("/")[-1]
            self.db.delete_alarm(int(alarm_id))
            self._send_json(200, {"status": "deleted", "id": int(alarm_id)})
        else:
            self._send_error(404, "Not Found")

    # ── Handlers ────────────────────────────────────────────────

    def _get_tts_status(self):
        """Return whether TTS is currently speaking.

        Piper doesn't expose playback state, so we return idle.
        The browser tracks playback locally.
        """
        self._send_json(200, {"speaking": False})

    def _stop_tts(self):
        """Handle TTS stop — browsers stop playback locally.
        No broadcast needed; the requesting browser handles its own audio."""
        self._send_json(200, {"status": "stopped"})

    def _stream_tts_endpoint(self, data):
        """Synthesize TTS via Piper and return a streaming URL.

        POST to /api/tts/stream with {"text": "..."} returns
        {"status": "ready", "url": "/tts_stream/<id>"}.
        The browser then GETs the URL to receive the WAV audio.
        """
        text = data.get("text", "")
        if not text:
            self._send_error(400, "No text provided")
            return
        unique_id = uuid.uuid4().hex[:12]
        url = f"/tts_stream/{unique_id}"

        # Call Piper HTTP server to synthesize (returns WAV bytes)
        audio_data = self._synthesize_via_piper(text)
        if audio_data is None:
            logger.error("Piper synthesis failed for stream %s", unique_id)
            self._send_error(500, "TTS synthesis failed")
            return

        # Cache the WAV with its content type
        _stream_cache[unique_id] = (audio_data, "audio/wav")
        logger.info(
            "Stream ready: %s (%s, %d bytes)", unique_id, "audio/wav", len(audio_data)
        )

        # Schedule cleanup after 60s
        threading.Thread(
            target=self._stream_expire, args=(unique_id,), daemon=True
        ).start()
        self._send_json(200, {"status": "ready", "url": url})

    def _synthesize_via_piper(self, text: str) -> Optional[bytes]:
        """Call the Piper HTTP server to synthesize text → WAV bytes."""
        piper_url = "http://127.0.0.1:5002"
        try:
            data = json.dumps({"text": text}).encode("utf-8")
            req = urllib.request.Request(
                piper_url,
                data=data,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.read()
        except Exception as exc:
            logger.error("Piper HTTP request failed: %s", exc)
            return None

    def _stream_expire(self, unique_id: str):
        """Remove a stream from cache after a grace period."""
        time.sleep(60)
        _stream_cache.pop(unique_id, None)

    def _stream_tts(self):
        """Stream WAV audio bytes to the browser.

        Path is /tts_stream/<id>.  Piper always generates WAV.
        """
        parts = self.path.rstrip("/").split("/")
        stream_id = parts[-1] if len(parts) >= 3 else ""
        entry = _stream_cache.get(stream_id)
        if entry is None:
            self._send_error(404, "Stream not found")
            return

        data, content_type = entry
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
        logger.info(
            "Stream served: %s (%s, %d bytes)", stream_id, content_type, len(data)
        )

    def _serve_html(self):
        """Serve the main HTML page."""
        self._register_browser(self._extract_browser_id())
        try:
            if not HTML_PATH.exists():
                self._send_error(500, "index.html not found")
                return
            try:
                html = HTML_PATH.read_text(encoding="utf-8")
                self._send_response(200, "OK", html, "text/html; charset=utf-8")
            except Exception as exc:
                logger.error("Failed to serve HTML: %s", exc)
                self._send_error(500, "Internal Server Error")
        except Exception as exc:
            logger.error("Failed to serve HTML: %s", exc)
            self._send_error(500, "Internal Server Error")

    def _get_alarms(self):
        self._register_browser(self._extract_browser_id())
        alarms = self.db.get_all_alarms()
        self._send_json(200, {"alarms": alarms})

    def _create_alarm(self, data):
        logger.info("CREATE alarm, data keys=%s, data=%s", list(data.keys()), data)
        alarm_type = data.get("alarm_type", "daily")
        repeat_count = data.get("repeat_count", 5)
        try:
            repeat_count = int(repeat_count) if repeat_count is not None else 5
        except (ValueError, TypeError):
            repeat_count = 5
        alarm_date = data.get("alarm_date", "") or ""
        delay_seconds = data.get("delay_seconds", 0) or 0
        # Timers are created disabled — user must toggle them on to start
        # the countdown. Recurring alarms (daily/weekly/monthly) start
        # enabled by default.
        enabled = True
        if alarm_type == "timer":
            enabled = False

        # For non-timer alarms, if no time is provided, set it to one minute from now
        if alarm_type != "timer" and not data.get("time"):
            from datetime import datetime, timedelta
            now = datetime.now()
            future_time = now + timedelta(minutes=1)
            default_time = future_time.strftime("%H:%M:%S")
            logger.info(f"No time provided, setting default to {default_time} (1 minute from now)")
        else:
            default_time = data.get("time", "08:00:00") if alarm_type != "timer" else "00:00:00"

        alarm_id = self.db.create_alarm(
            name=data.get("name", "Untitled"),
            alarm_type=alarm_type,
            time=default_time,
            description=data.get("description", ""),
            alarm_date=alarm_date,
            days_of_week=data.get("days_of_week", ""),
            days_of_month=data.get("days_of_month", ""),
            delay_seconds=int(delay_seconds),
            repeat_count=repeat_count,
            enabled=int(enabled),
        )
        # Timers are created disabled — user must toggle them on to start
        # the countdown.
        if alarm_type == "timer":
            logger.info("Creating timer alarm %d as disabled (delay=%ds)", alarm_id, delay_seconds)
            self.db.toggle_alarm(alarm_id, False)
        self._send_json(201, {"id": alarm_id, "status": "created"})

    def _toggle_alarm(self, data):
        alarm_id = data.get("id")
        enabled = bool(data.get("enabled", True))
        if alarm_id:
            alarm = self.db.get_alarm(alarm_id)
            if alarm and alarm["alarm_type"] == "timer" and enabled:
                # For timers being re-enabled: reset tracking fields so the
                # countdown starts fresh.  The user re-enabling a timer means
                # they want a new countdown, not a resume of a partial one.
                logger.info(
                    "Timer %d toggle ON: resetting (lc_start=%s, tf=%d, enabled=%s)",
                    alarm_id, alarm.get("last_cycle_start"),
                    alarm.get("times_fired", 0), alarm.get("enabled"),
                )
                with self.db._get_connection() as conn:
                    conn.execute(
                        "UPDATE alarms SET enabled = 1, "
                        "last_fired_datetime = NULL, "
                        "last_cycle_start = NULL, "
                        "times_fired = 0 "
                        "WHERE id = ?",
                        (alarm_id,),
                    )
                    conn.commit()
            else:
                self.db.toggle_alarm(alarm_id, enabled)
        self._send_json(200, {"status": "toggled", "id": alarm_id})

    def _duplicate_alarm(self, alarm_id: int):
        """Duplicate an alarm: copy all fields, set a new name, reset fire state."""
        alarm = self.db.get_alarm(alarm_id)
        if not alarm:
            self._send_error(404, "Alarm not found")
            return
        import copy

        new_alarm = copy.deepcopy(alarm)
        new_id = self.db.create_alarm(
            name=new_alarm.get("name", "Untitled") + " (copy)",
            alarm_type=new_alarm.get("alarm_type", "daily"),
            time=new_alarm.get("time", "08:00:00"),
            description=new_alarm.get("description", ""),
            alarm_date=new_alarm.get("alarm_date", ""),
            days_of_week=new_alarm.get("days_of_week", ""),
            days_of_month=new_alarm.get("days_of_month", ""),
            delay_seconds=new_alarm.get("delay_seconds", 0),
            repeat_count=new_alarm.get("repeat_count", 5),
            enabled=int(new_alarm.get("enabled", 1)),
        )
        self._send_json(201, {"id": new_id, "status": "duplicated"})

    def _get_announcements(self):
        """Return pending announcements for browser-side playback."""
        self._register_browser(self._extract_browser_id())
        announcements = self.db.get_pending_announcements()
        self._send_json(200, {"announcements": announcements})

    def _get_settings(self):
        self._register_browser(self._extract_browser_id())
        self._send_json(200, {"settings": {}})

    def _browser_ping(self):
        """Register that a browser is alive and well."""
        token = self._extract_browser_id()
        if token:
            self._register_browser(token)
        self._send_json(200, {"status": "pong"})

    def _get_browser_count(self):
        """Return the number of active browser connections."""
        self._register_browser(self._extract_browser_id())
        with AlarmAPIHandler._browser_lock:
            count = len(AlarmAPIHandler._browser_tokens)
            now = time.time()
            active = any(
                now - ts < BROWSER_PRESENCE_GRACE
                for ts in AlarmAPIHandler._browser_tokens.values()
            )
        self._send_json(200, {"count": count, "active": active})

    def _sse_handler(self):
        """Server-Sent Events endpoint — pushes announcements to browser."""
        logger.info("SSE client connecting from %s", self.client_address[0])
        sock = self.request
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            wfile = self.wfile

            def flush():
                wfile.flush()
                try:
                    sock.setblocking(True)
                except Exception:
                    pass

            # Register this client
            AlarmAPIHandler.sse_register(wfile, flush)
            logger.info("SSE clients now: %d", len(AlarmAPIHandler._sse_clients))
            try:
                last_heartbeat = time.time()
                while True:
                    # Send heartbeat to keep connection alive
                    now = time.time()
                    if now - last_heartbeat >= SSE_HEARTBEAT_INTERVAL:
                        try:
                            wfile.write(b": heartbeat\n\n")
                            flush()
                            last_heartbeat = now
                        except Exception:
                            break
                    # Wait briefly for new data (non-blocking via small sleep)
                    time.sleep(0.5)
            except Exception:
                pass
            logger.info("SSE handler loop ending for %s", self.client_address[0])
        except Exception as exc:
            logger.warning("SSE handler error: %s", exc)
            logger.info("SSE handler loop ending for %s", self.client_address[0])
        finally:
            try:
                AlarmAPIHandler.sse_unregister(wfile, flush)
            except NameError:
                pass  # wfile was never assigned (send_response failed)
            logger.info(
                "SSE client disconnected from %s, clients now: %d",
                self.client_address[0],
                len(AlarmAPIHandler._sse_clients),
            )

    def _extract_browser_id(self) -> str:
        """Return the browser ID extracted at handler start."""
        return getattr(self, "_browser_id", "")

    def _register_browser(self, token: str) -> None:
        """Register or refresh a browser token."""
        if not token:
            return
        with AlarmAPIHandler._browser_lock:
            AlarmAPIHandler._browser_tokens[token] = time.time()

    # ── SSE (Server-Sent Events) broadcaster ───────────────
    # Thread-safe: scheduler pushes announcements here, SSE
    # handler reads and fans out to connected browsers.
    _sse_lock = threading.Lock()
    _sse_clients: list = []  # list of {"wfile": file, "flush": callable} dicts
    _sse_queue: list = []  # list of message strings

    @classmethod
    def sse_push(cls, text: str, alarm_id: Optional[int] = None,
                 alarm_type: Optional[str] = None) -> None:
        """Push an announcement to all connected SSE clients.

        Control messages (prefixed with __) are sent directly without
        being added to the queue, so they don't linger for new clients.

        Args:
            text: The announcement text to send.
            alarm_id: Optional alarm ID for browser-side scrolling.
            alarm_type: Optional alarm type for browser-side styling.
        """
        payload = {"text": text}
        if alarm_id is not None:
            payload["alarm_id"] = alarm_id
        if alarm_type is not None:
            payload["alarm_type"] = alarm_type
        msg = "data: " + json.dumps(payload) + "\n\n"
        is_control = text.startswith("__")
        with cls._sse_lock:
            if not is_control:
                cls._sse_queue.append(msg)
            alive_count = 0
            dead_indices = []
            for i in range(len(cls._sse_clients) - 1, -1, -1):
                client = cls._sse_clients[i]
                try:
                    client["wfile"].write(msg.encode())
                    client["flush"]()
                    if hasattr(client["wfile"], "raw"):
                        client["wfile"].raw.flush()
                    alive_count += 1
                except Exception:
                    dead_indices.append(i)
            for i in dead_indices:
                cls._sse_clients.pop(i)
            logger.info("SSE push: %d alive, %d dead", alive_count, len(dead_indices))

    @classmethod
    def sse_register(cls, wfile, flush) -> None:
        """Register an SSE client."""
        with cls._sse_lock:
            cls._sse_clients.append({"wfile": wfile, "flush": flush})
            # Send any pending queued messages immediately
            for qmsg in cls._sse_queue:
                try:
                    wfile.write(qmsg.encode())
                    flush()
                except Exception:
                    break
            cls._sse_queue.clear()

    @classmethod
    def sse_unregister(cls, wfile, flush) -> None:
        """Unregister an SSE client."""
        with cls._sse_lock:
            cls._sse_clients = [c for c in cls._sse_clients if c["wfile"] is not wfile]

    @classmethod
    def has_active_browser(cls) -> bool:
        """Return True if at least one browser was seen within the grace window."""
        now = time.time()
        with cls._browser_lock:
            for ts in cls._browser_tokens.values():
                if now - ts < BROWSER_PRESENCE_GRACE:
                    return True
        return False

    @classmethod
    def prune_stale_browsers(cls) -> int:
        """Remove tokens not seen within the grace window. Returns count removed."""
        now = time.time()
        removed = 0
        with cls._browser_lock:
            stale = [
                t
                for t, ts in cls._browser_tokens.items()
                if now - ts >= BROWSER_PRESENCE_GRACE
            ]
            for t in stale:
                del cls._browser_tokens[t]
                removed += 1
        return removed

    # ── Helpers ─────────────────────────────────────────────────

    def _send_response(self, code, message, body, content_type):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body.encode("utf-8"))))
        self.end_headers()
        self.wfile.write(body.encode("utf-8"))

    def _send_json(self, code, data):
        body = json.dumps(data)
        self._send_response(
            code,
            {
                200: "OK",
                201: "Created",
                400: "Bad Request",
                404: "Not Found",
                500: "Internal Server Error",
            }[code],
            body,
            "application/json; charset=utf-8",
        )

    def _send_error(self, code, message):
        self._send_json(code, {"error": message})

    def _parse_json(self, body):
        if not body:
            return {}
        try:
            return json.loads(body)
        except json.JSONDecodeError as exc:
            logger.warning("Invalid JSON: %s", exc)
            return {}

    def _update_settings(self, data):
        """Update settings (key-value pairs)."""
        self._register_browser(self._extract_browser_id())
        settings = data.get("settings", {})
        if settings:
            with self.db._get_connection():
                for key, value in settings.items():
                    self.db.update_setting(key, value)
        self._send_json(200, {"status": "updated"})


class AlarmHTTPServer:
    """Wraps the HTTP server with the alarm API handler.

    Args:
        db: Database instance.
        on_alarm_fired: Callback when an alarm fires.
        host: Listen host (default 0.0.0.0 for all interfaces).
        port: Listen port (default 8080).
    """

    def __init__(
        self,
        db: Database,
        on_alarm_fired: Callable[[dict], None],
        host: str = LISTEN_HOST,
        port: int = LISTEN_PORT,
    ):
        self.db = db
        self.on_alarm_fired = on_alarm_fired
        self.host = host
        self.port = port
        self._server: Optional[HTTPServer] = None

    def has_active_browser(self) -> bool:
        """Return True if a browser was seen within the grace window."""
        return AlarmAPIHandler.has_active_browser()

    def sse_push(
        self, text: str, alarm_id: Optional[int] = None,
        alarm_type: Optional[str] = None,
    ) -> None:
        """Push an announcement to all connected SSE clients."""
        AlarmAPIHandler.sse_push(text, alarm_id=alarm_id, alarm_type=alarm_type)

    def start(self):
        """Start the HTTP server (blocks until stopped or KeyboardInterrupt)."""
        # Start background thread to prune stale browser tokens
        self._browser_cleanup_thread = threading.Thread(
            target=self._browser_cleanup_loop, daemon=True, name="browser-cleanup"
        )
        self._browser_cleanup_thread.start()
        AlarmAPIHandler.db = self.db
        AlarmAPIHandler.on_alarm_fired = self.on_alarm_fired
        AlarmAPIHandler.server_start_time = datetime.now().strftime("%Y-%m-%d %H:%M")

        class ThreadedHTTPServer(socketserver.ThreadingMixIn, HTTPServer):
            daemon_threads = True
            allow_reuse_address = True

        self._server = ThreadedHTTPServer((self.host, self.port), AlarmAPIHandler)
        logger.info("Web server starting at http://%s:%d", self.host, self.port)
        print("\n  Calendar Scheduler is running at:")
        print(f"    http://localhost:{self.port}")
        print(f"    http://<your-local-IP>:{self.port}")
        print("\n  Press Ctrl+C to stop.\n")

        self._server.serve_forever()

    def _browser_cleanup_loop(self):
        """Background thread: remove stale browser tokens every 5 seconds."""
        while True:
            time.sleep(5)
            removed = AlarmAPIHandler.prune_stale_browsers()
            if removed:
                logger.info("Pruned %d stale browser token(s)", removed)

    def stop(self):
        """Stop the HTTP server."""
        if self._server:
            self._server.shutdown()
            self._server = None
            logger.info("Web server stopped.")
