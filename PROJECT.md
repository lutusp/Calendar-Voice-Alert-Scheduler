## Project Overview

A local web-server-based alarm/calendar app written in Python that emits voice announcements. The app runs as a local HTTP server on a local-network address, serving a modern web page with date/time display and a table of appointments.

## Architecture

```
calendar\_scheduler\_webpage\_version/  
├── python\_source/           \# All Python code and web UI  
│   ├── main.py              \# Entry point — wires server + scheduler + Piper TTS  
│   ├── database.py          \# SQLite3 schema + CRUD  
│   ├── scheduler.py         \# Background alarm-checking thread  
│   ├── server.py            \# HTTP server (stdlib http.server, port 8091)  
│   ├── piper\_tts.py         \# Piper TTS HTTP server wrapper (port 5002)  
│   └── index.html           \# Single-page web UI (HTML + CSS + JS)
```

The database (`alarms.db`) is created automatically at `~/.calendar\_scheduler/` at runtime.

## How to Run

**Preferred (launches in a terminal window, opens browser, cleans up on exit):**

```
./server\_launcher\_clickable.sh
```

**Manual:**

```
cd python\_source  
python3 main.py
```

The server starts on `http://0.0.0.0:8091` (port 8091). Access from any device on the local network. Press Ctrl+C to stop (the launcher script also kills the server when its window closes).

## Dependencies

- **No pip install needed for the server** — uses Python stdlib (`http.server`, `sqlite3`, `json`, `threading`)

- **Piper TTS** (offline, local): `piper-tts` Python package + `piper` CLI binary, ONNX voice model (`piper\_voices/amy/en\_US-amy-medium.onnx`)

- **Flask**: used by Piper's HTTP server

- **Audio playback**: browser `\<audio\>` element plays WAV from the server stream

## Module Responsibilities

| Module | Role |
| - | - |
| `main.py` | Entry point. Creates `Database`, `AlarmHTTPServer`, `AlarmScheduler`, and starts the Piper TTS server as a background thread. Handles graceful shutdown on Ctrl+C. |
| `database.py` | `Database` class wrapping SQLite3 (standard journaling mode — no WAL). Three tables: `alarms` (id, name, description, alarm\_type, time, alarm\_date, days\_of\_week, days\_of\_month, repeat\_count, times\_fired, enabled, last\_fired\_datetime, last\_cycle\_start), `settings` (key, value), and `announcements` (id, text, acknowledged). CRUD for alarms; get/set for settings. Auto-migrates old schemas via ALTER TABLE and table rebuild for CHECK constraint fixes. `AlarmType` enum: `DAILY`, `WEEKLY`, `MONTHLY`, `ONCE`, `TIMER`. |
| `scheduler.py` | `AlarmScheduler` runs a background thread checking every 1s. Fires alarms that match current time/date. Fires at 5-second intervals during the grace window until `repeat\_count` is exhausted. Resets `last\_fired\_datetime` and `last\_cycle\_start` at midnight/toggle. Four alarm types: daily, weekly (day-of-week selection), monthly (day-of-month selection including "last"), and once (single-fire at a specific datetime, auto-disables after cycle). Pushes announcements via SSE to connected browsers. |
| `piper\_tts.py` | Wraps Piper TTS as an HTTP server on a dedicated port (default 5002). Accepts `POST /` with `\{"text": "..."\}`, returns WAV audio. Thread-safe — Piper handles concurrent requests natively. `start\_piper\_server()` launches the server in a background thread. `synthesize(text)` calls the HTTP endpoint and returns WAV bytes. |
| `server.py` | `AlarmHTTPServer` wraps `http.server.HTTPServer`. Serves `index.html` on `/` and JSON API on `/api/\*`. Class-level attributes on `AlarmAPIHandler` share `db` and `on\_alarm\_fired` across requests. TTS streams are cached in memory with 60s TTL. |
| `index.html` | Single-page app with dynamic clock, alarm table, CRUD modal, dark mode toggle, and sound indicator. Uses SSE for instant alarm delivery, POST `/api/tts/stream` for voice synthesis, and GET `/tts\_stream/\<id\>` for audio playback via `\<audio\>` element. |


## Alarm Types

- **Daily** — fires every day at the specified time

- **Weekly** — fires on selected days of the week (Mon–Sun) at the specified time

- **Monthly** — fires on selected days of the month (e.g. `1,15,30` or `last`) at the specified time

- **Once** — fires at a specific datetime, then repeats every 5s until `repeat\_count` exhausted; auto-disables after cycle

## Alarm Firing Mechanics

- Scheduler checks every **1 second** (`CHECK\_INTERVAL = 1`)

- During the grace window (180s / 3 minutes after scheduled time), alarms fire at **5-second intervals** (`REPEAT\_INTERVAL = 5`)

- `last\_fired\_datetime` prevents duplicate firings within the same cycle; cleared at midnight for recurring alarms

- `last\_cycle\_start` tracks the start of a firing cycle for repeat logic

- `repeat\_count` limits total firings (0 = unlimited); `times\_fired` tracks progress

- Toggling an alarm on resets `last\_fired\_datetime`, `last\_cycle\_start`, and `times\_fired` to 0

- "Once" alarms auto-disable when their repeat count is exhausted

- Recurring alarms reset at 00:00:01 (clears `last\_fired\_datetime` and `last\_cycle\_start`)

## API Endpoints

| Method | Path | Action |
| - | - | - |
| `GET` | `/` | Serve web UI (index.html) |
| `GET` | `/api/alarms` | List all alarms |
| `POST` | `/api/alarms` | Create a new alarm |
| `POST` | `/api/alarms/toggle` | Toggle alarm enabled state (body: `\{id, enabled\}`) |
| `POST` | `/api/alarms/\<id\>` | Update an existing alarm |
| `POST` | `/api/alarms/\<id\>/duplicate` | Duplicate an alarm (copy all fields, new name + "(copy)") |
| `DELETE` | `/api/alarms/\<id\>` | Delete an alarm |
| `GET` | `/api/announcements` | Get pending browser-side voice announcements |
| `POST` | `/api/announcements/\<id\>` | Acknowledge (consume) an announcement |
| `GET` | `/api/settings` | Get program settings |
| `POST` | `/api/settings` | Update program settings |
| `GET` | `/api/tts/status` | Return whether TTS is currently speaking |
| `POST` | `/api/tts/stop` | Stop any currently playing TTS announcement |
| `POST` | `/api/tts/stream` | Synthesize text via Piper, return streaming URL |
| `GET` | `/tts\_stream/\<id\>` | Get cached WAV audio for playback |


Route order: specific paths (`/api/alarms/toggle`, `/api/alarms/\*/duplicate`) are checked before prefix matches (`/api/alarms/`).

Settings keys: `dark\_mode`, `tts\_voice\_index`, `check\_interval`.

## Web UI Features

- Dynamic clock (updates every second)

- Alarm table with time, name, type badge, days, repeat count, announcement text, on/off toggle, edit/delete buttons

- Add/Edit modal with Repeat field (number input, default 5, 0 = unlimited)

- Remaining repeats shown in table (decremented after each firing; turns red at 0)

- Dark mode (persisted in localStorage)

- Sound indicator — click the page to activate AudioContext for `\<audio\>` playback

- Auto-refreshes alarm list every 10 seconds

- Voice announcements delivered via SSE → POST `/api/tts/stream` → GET `/tts\_stream/\<id\>` → browser `\<audio\>` element

## Voice Announcement Flow

1. Scheduler fires an alarm → calls `sse\_push(message)`

2. SSE delivers the text to all connected browsers instantly

3. Each browser calls `POST /api/tts/stream` with the text

4. Server calls the Piper HTTP server (`http://127.0.0.1:5002`) to synthesize text → WAV

5. Server caches the WAV with a unique ID and returns the URL

6. Browser GETs `/tts\_stream/\<id\>` to receive the WAV audio

7. Browser plays the WAV via `\<audio\>` element

## Key Implementation Details

- Server uses class-level attributes on `AlarmAPIHandler` to share `db` and `on\_alarm\_fired` across requests (no subclass per request)

- Piper TTS runs as a separate HTTP server (port 5002) — thread-safe, no fallback logic needed

- TTS streams are cached in memory (`\_stream\_cache`) with 60s TTL, stored as `(bytes, "audio/wav")` tuples

- The web page uses SSE for instant alarm delivery and `\<audio\>` element for playback (no SpeechSynthesis API)

- Browser presence is tracked via `\_browser\_tokens` (updated on every browser request including pings) with a 15-second grace window

- The browser sends a `POST /api/browser/ping` every 5 seconds to prove it's alive

- No test suite, linter, or build system — this is a simple single-machine local app

