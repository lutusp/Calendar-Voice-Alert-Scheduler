"""
Piper TTS server — wraps piper.http_server as a background thread.

Piper is a fast, local, offline neural TTS engine that is thread-safe.
The HTTP server runs on a dedicated port and provides WAV output via
a POST / endpoint.

Public API:
    start_piper_server(port, model_path)  — start the Piper HTTP server
    stop_piper_server()                   — shut it down
    synthesize(text)                      — POST text, return WAV bytes
"""

import json
import logging
import threading
import urllib.request
from pathlib import Path

logger = logging.getLogger(__name__)

# ── Global state ──────────────────────────────────────────────────

_piper_thread: threading.Thread | None = None
_piper_stop_event: threading.Event = None
_piper_port: int = 5002
_piper_base_url: str = ""
_initialized = False


def _default_model_path() -> str:
    """Return the path to the default voice model."""
    script_dir = Path(__file__).resolve().parent
    # the "amy" voice is by far the best
    model_path = script_dir / "piper_voices" / "amy" / "en_US-amy-medium.onnx"
    # model_path = script_dir / "piper_voices" / "bryce" / "en_US-bryce-medium.onnx"
    # model_path = script_dir / "piper_voices" / "kathleen" / "en_US-kathleen-low.onnx"
    return str(model_path)


def synthesize(text: str) -> bytes | None:
    """Synthesize text via the Piper HTTP server. Returns WAV bytes, or None on failure.

    Calls POST / with JSON {"text": "..."}, receives WAV response.
    Piper is thread-safe — no locking needed.
    """
    global _piper_base_url  # noqa: PLW0602
    if not _piper_base_url:
        logger.warning(
            "Piper server not initialized; skipping synthesis: %s", text[:50]
        )
        return None

    try:
        data = json.dumps({"text": text}).encode("utf-8")
        req = urllib.request.Request(
            _piper_base_url,
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            wav_data = resp.read()
        if wav_data[:4] != b"RIFF":
            logger.warning("Piper returned non-WAV data (%d bytes)", len(wav_data))
            return None
        logger.info(
            "Piper: synthesized %d chars → %d WAV bytes", len(text), len(wav_data)
        )
        return wav_data
    except Exception as exc:  # noqa: BLE001
        logger.error("Piper synthesize failed: %s", exc)
        return None


def _piper_server_main(
    port: int, model_path: str, ready_event: threading.Event
) -> None:
    """Run the Piper HTTP server in this thread."""
    global _piper_stop_event
    import time

    _piper_stop_event = threading.Event()
    _piper_ready_event = ready_event  # share with start_piper_server

    try:
        import io as pyio
        import wave as pywave
        from pathlib import Path

        from flask import Flask
        from piper_tts import PiperVoice, SynthesisConfig

        model = Path(model_path)
        logger.info("Piper loading model: %s", model_path)
        voice = PiperVoice.load(model)
        logger.info("Piper model loaded successfully")

        app = Flask(__name__)

        from flask import request

        @app.route("/", methods=["POST"])
        def synthesize_endpoint():
            data = json.loads(request.data)
            text = data.get("text", "").strip()
            if not text:
                from flask import abort
                abort(400, "No text provided")
            with pyio.BytesIO() as wav_io:
                wav_file = pywave.open(wav_io, "wb")  # noqa: SIM115
                with wav_file:
                    params_set = False
                    for audio_chunk in voice.synthesize(text, SynthesisConfig()):
                        if not params_set:
                            wav_file.setframerate(audio_chunk.sample_rate)
                            wav_file.setsampwidth(audio_chunk.sample_width)
                            wav_file.setnchannels(audio_chunk.sample_channels)
                            params_set = True
                        wav_file.writeframes(audio_chunk.audio_int16_bytes)
                return wav_io.getvalue()

        from werkzeug.serving import make_server

        # Retry logic for port binding
        max_retries = 3
        for retry in range(max_retries):
            try:
                httpd = make_server("0.0.0.0", port, app)
                break
            except OSError as e:
                if "Address already in use" in str(e):
                    logger.warning(f"Port {port} still in use, retry {retry + 1}/{max_retries}...")
                    if retry < max_retries - 1:
                        time.sleep(2)  # Wait 2 seconds between retries
                        continue
                    else:
                        logger.error(f"Failed to bind to port {port} after {max_retries} attempts")
                        raise
                else:
                    raise
        server_thread = threading.Thread(
            target=httpd.serve_forever,
            daemon=True,
            name="piper-http-server",
        )
        server_thread.start()

        # Wait a moment for the server thread to accept connections,
        # then signal readiness.
        time.sleep(0.5)
        _piper_ready_event.set()
        logger.info("Piper HTTP server running on port %d (model=%s)", port, model_path)

        while not _piper_stop_event.is_set():
            _piper_stop_event.wait(0.5)

        httpd.shutdown()
        logger.info("Piper HTTP server stopped.")

    except Exception:
        logger.exception("Piper server main thread crashed")
        _piper_stop_event = None
        _piper_ready_event.set()  # Prevent infinite wait in start_piper_server


def start_piper_server(port: int = 5002, model_path: str | None = None) -> bool:
    """Start the Piper TTS HTTP server in a background thread.

    Args:
        port: Port for the Piper HTTP server (default 5002).
        model_path: Path to the Piper ONNX voice model.
                     Defaults to python_source/piper_voices/amy/en_US-amy-medium.onnx.

    Returns:
        True if the server started successfully.
    """
    global _piper_thread, _piper_port, _piper_base_url, _initialized

    if _initialized:
        return True

    _piper_port = port
    if model_path is None:
        model_path = _default_model_path()

    _piper_base_url = f"http://127.0.0.1:{port}"

    # Create the event here and pass it to the thread so the thread
    # sets it only when make_server has genuinely succeeded.
    ready = threading.Event()

    def _run_main():
        _piper_server_main(port, model_path, ready)

    _piper_thread = threading.Thread(
        target=_run_main,
        daemon=True,
        name="piper-server",
    )
    _piper_thread.start()

    # Wait for the thread to signal make_server succeeded.
    # Piper must load the ONNX model into memory, which can take several
    # seconds.  Wait up to 90 seconds.
    import time

    if ready.wait(timeout=90):
        # Thread called ready.set() — make_server succeeded.
        # Do a final smoke test to confirm the server is actually
        # responding (it can crash between make_server and first request
        # if the model fails to fully load).
        time.sleep(0.5)
        try:
            req = urllib.request.Request(
                _piper_base_url,
                method="POST",
                data=json.dumps({"text": "ready"}).encode(),
            )
            req.add_header("Content-Type", "application/json")
            resp = urllib.request.urlopen(req, timeout=5)
            if resp.status == 200:
                _initialized = True
                logger.info("Piper server ready on port %d", port)
                return True
        except Exception:  # noqa: BLE001
            logger.warning("Smoke test failed after make_server succeeded, retrying...")

    logger.error("Piper server failed to start on port %d", port)
    return False


def stop_piper_server() -> None:
    """Stop the Piper TTS HTTP server."""
    global _piper_stop_event, _initialized  # noqa: PLW0602
    if _piper_stop_event is not None:
        _piper_stop_event.set()
    if _piper_thread and _piper_thread.is_alive():
        _piper_thread.join(timeout=5)
    _initialized = False
    logger.info("Piper server stopped.")
