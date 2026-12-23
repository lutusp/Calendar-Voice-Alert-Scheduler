"""
Desktop audio playback — synthesizes text via Piper and plays WAV
through the system speakers.

Uses `aplay` (ALSA) as the primary player, with `paplay` (PulseAudio)
as a fallback.  All synthesis goes through the already-running Piper
HTTP server (piper_server.synthesize).

Public API:
    speak(text)          — synthesize + play on desktop speakers
    speak_async(text)    — non-blocking wrapper around speak()
    beep()               — play a short test tone on desktop speakers
"""

import logging
import subprocess
import threading
import uuid
from pathlib import Path

import piper_server

logger = logging.getLogger(__name__)

# Temporary directory for synthesized WAV files.
# Created on first use so we don't touch the filesystem until needed.
_temp_dir: Path | None = None
_temp_lock = threading.Lock()


def _get_temp_dir() -> Path:
    """Return (and lazily create) a temp directory for WAV files."""
    global _temp_dir
    if _temp_dir is not None:
        return _temp_dir
    with _temp_lock:
        if _temp_dir is None:
            _temp_dir = Path.home() / ".cache" / "alarm-scheduler-tts"
            _temp_dir.mkdir(parents=True, exist_ok=True)
        return _temp_dir


def _find_player() -> str | None:
    """Return the path to the first available audio player."""
    candidates = ["aplay", "paplay", "speaker-playback"]
    for name in candidates:
        try:
            path = subprocess.check_output(
                ["which", name],
                stderr=subprocess.DEVNULL,
                text=True,
            ).strip()
            if path:
                return path
        except (subprocess.CalledProcessError, FileNotFoundError):
            continue
    return None


# Player path is resolved once at import time and cached.
_player_path = _find_player()

def _play_via_subprocess(wav_path: Path) -> bool:
    """Play a WAV file using aplay/paplay subprocess."""
    global _player_path
    if _player_path is None:
        _player_path = _find_player()
        if _player_path is None:
            logger.warning("No CLI audio player found (aplay/paplay)")
            return False
    try:
        # -q: quiet; the command returns 0 on success.
        subprocess.run(
            [_player_path, str(wav_path)],
            check=True,
            timeout=120,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return True
    except subprocess.TimeoutExpired:
        logger.error("Audio playback timed out: %s", wav_path.name)
        return False
    except subprocess.CalledProcessError as exc:
        logger.error("Audio playback failed (rc=%d): %s", exc.returncode, wav_path.name)
        return False


def _play_wav(wav_path: Path) -> bool:
    """Play a WAV file on desktop speakers using aplay/paplay.

    If no CLI audio player is available or playback fails, logs a
    warning and returns False.  (Pygame fallback was removed because
    pygame-ce is not installed and its SDL dependency produces a
    confusing RuntimeError when missing.)
    """
    if _play_via_subprocess(wav_path):
        return True
    logger.warning("No audio backend available — sound will not play")
    return False


def speak(text: str) -> bool:
    """Synthesize *text* via Piper and play it through desktop speakers.

    Returns True if playback succeeded (or was skipped due to no
    audio backend), False if synthesis failed.
    """
    if not text:
        return False

    # Synthesize via the running Piper HTTP server.
    wav_bytes = piper_server.synthesize(text)
    if wav_bytes is None:
        logger.error("Desktop TTS: Piper returned no WAV for %r", text[:60])
        return False

    # Write to a temporary WAV file.
    tmp_dir = _get_temp_dir()
    wav_path = tmp_dir / f"alarm_{uuid.uuid4().hex[:8]}.wav"
    try:
        wav_path.write_bytes(wav_bytes)
    except OSError as exc:
        logger.error("Failed to write temp WAV: %s", exc)
        return False

    # Play.
    success = _play_wav(wav_path)

    # Clean up the temp file after a short delay so the player has
    # time to finish reading it (some players keep the file open).
    def _cleanup() -> None:
        import time
        time.sleep(2)  # Give player time to finish reading
        try:
            wav_path.unlink(missing_ok=True)
        except OSError:
            pass

    threading.Thread(target=_cleanup, daemon=True).start()

    if success:
        logger.info("Desktop audio played: %d bytes for %r", len(wav_bytes), text[:40])
    return success


def speak_async(text: str) -> threading.Thread:
    """Non-blocking wrapper around speak().

    Returns the background thread so the caller can optionally join it.
    """
    t = threading.Thread(target=speak, args=(text,), daemon=True, name="desktop-audio")
    t.start()
    return t


def beep() -> bool:
    """Play a short test beep through desktop speakers.

    Synthesises "Sound enabled." via Piper and plays it.
    Returns True if playback succeeded.
    """
    return speak("Sound enabled.")
