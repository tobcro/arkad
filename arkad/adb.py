"""The single way Arkad talks to Arcade Database (https://adb.arcadeitalia.net) by motoschifo.

Arcade Database asks for one connection per IP address and limits bandwidth, banning
clients that go over (one hour, longer for repeat offenders). Everything on this computer
that contacts it, Arkad and any helper script, goes through this module, which shares
two small files in ~/.cache/arkad between all processes:

- ``adb.lock``: held for the duration of each request, so only one request is ever in
  flight from this computer, however many programs are running;
- ``adb-state.json``: when the last request was made (to keep a minimum gap between
  requests across processes) and, after a refusal, the time until which nobody may
  try again. It survives restarts.

Any refusal, failure to connect or too-slow answer is treated as a possible ban: everyone
waits 65 minutes rather than knocking again, because retrying during a ban makes it longer.
Each request has a hard deadline as a whole, not just per network read, so a server that
trickles data can't hold the shared lock (and stall every program) for hours.
"""

from __future__ import annotations

import fcntl
import gzip
import json
import os
import threading
import time
import urllib.error
import urllib.request

from .config import CACHE_DIR, VERSION

SOURCE_NAME = "Arcade Database by motoschifo"
SOURCE_URL = "https://adb.arcadeitalia.net"
USER_AGENT = f"Arkad/{VERSION} (MAME launcher for Linux)"

FOREGROUND_GAP = 1.0  # seconds between any two requests, for things you are looking at
BACKGROUND_GAP = 5.0  # seconds between requests when filling the library in the background
BLOCK_PAUSE = 65 * 60  # just over the server's one-hour ban
REQUEST_DEADLINE = 30.0  # seconds for a whole request, connect to last byte
MAX_BODY = 4 * 1024 * 1024
BLOCK_STATUSES = (403, 429, 503, 509)

LOCK_PATH = CACHE_DIR / "adb.lock"
STATE_PATH = CACHE_DIR / "adb-state.json"


class Blocked(Exception):
    """Arcade Database can't be used right now; try again after ``until`` (epoch seconds)."""

    def __init__(self, until: float, first: bool):
        super().__init__(f"Arcade Database paused until {time.strftime('%H:%M', time.localtime(until))}")
        self.until = until
        self.first = first  # True for the request that triggered the pause


def _read_state() -> dict:
    try:
        return json.loads(STATE_PATH.read_text())
    except (OSError, ValueError):
        return {}


def _write_state(state: dict) -> None:
    tmp = STATE_PATH.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(state))
    tmp.replace(STATE_PATH)


# What this process is doing right now, for status displays: (url, started) or None.
_current: tuple[str, float] | None = None
_current_lock = threading.Lock()


def current_request() -> tuple[str, float] | None:
    with _current_lock:
        return _current


def _set_current(value):
    global _current
    with _current_lock:
        _current = value


def state() -> dict:
    """The shared state (last_request, paused_until, reason), for status displays."""
    return _read_state()


def paused_until() -> float:
    """Epoch time until which no one should contact Arcade Database (0 if not paused)."""
    until = _read_state().get("paused_until", 0)
    return until if until > time.time() else 0


def get(url: str, background: bool = False, accept: str = "*/*") -> tuple[int, bytes]:
    """Fetch ``url`` from Arcade Database, politely. Returns (HTTP status, body).

    Raises Blocked when a pause is active or this request ran into a refusal.
    """
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    with open(LOCK_PATH, "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # one request at a time, across all processes
        state = _read_state()
        now = time.time()
        if state.get("paused_until", 0) > now:
            raise Blocked(state["paused_until"], first=False)
        wait = state.get("last_request", 0) + (BACKGROUND_GAP if background else FOREGROUND_GAP) - now
        if wait > 0:
            time.sleep(wait)
        status, body = _fetch(url, accept)
        state["last_request"] = time.time()
        blocked = status in BLOCK_STATUSES or status == 0
        if blocked:
            state["paused_until"] = time.time() + BLOCK_PAUSE
            state["reason"] = f"HTTP {status}" if status else "no usable answer (refused, failed or too slow)"
        _write_state(state)
    if blocked:
        raise Blocked(state["paused_until"], first=True)
    return status, body


def _fetch(url: str, accept: str) -> tuple[int, bytes]:
    """One HTTP GET with a hard deadline for the whole request. Never raises; 0 means failed."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept, "Accept-Encoding": "gzip"})
    started = time.monotonic()
    _set_current((url, time.time()))
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            chunks, size = [], 0
            while True:
                if time.monotonic() - started > REQUEST_DEADLINE:
                    return 0, b""  # far too slow: treat like a refusal
                chunk = resp.read(64 * 1024)
                if not chunk:
                    break
                chunks.append(chunk)
                size += len(chunk)
                if size > MAX_BODY:
                    return 0, b""
            body = b"".join(chunks)
            if body[:2] == b"\x1f\x8b":
                body = gzip.decompress(body)
            return resp.status, body
    except urllib.error.HTTPError as e:
        return e.code, b""
    except Exception:  # noqa: BLE001 — refused, reset, unreachable, timed out, truncated, corrupt
        return 0, b""
    finally:
        _set_current(None)


def game_info(name: str, background: bool = False) -> dict | None:
    """Arcade Database's record for a MAME set (title, genre, rate, …), or None if unknown."""
    status, body = get(f"{SOURCE_URL}/service_scraper.php?ajax=query_mame&game_name={name}", background, "application/json")
    if status != 200:
        return None
    try:
        result = json.loads(body).get("result") or []
    except ValueError:
        return None
    return result[0] if result else None
