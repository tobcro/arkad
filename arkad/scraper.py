"""Game pictures from Arcade Database (https://adb.arcadeitalia.net) by motoschifo.

Arcade Database asks scrapers to use one connection at a time, keep the load low and
credit the source. It now bans clients that exceed its bandwidth limits. So this module:

- runs a single worker thread, one request at a time, with pauses between requests;
- fetches what you are looking at first, then favorites/recent, then (optionally) the
  rest of the library slowly in the background;
- caches every picture, and every miss, so nothing is downloaded twice;
- backs off for an hour if the server signals overload.

The pictures stay in ~/.cache/arkad/media and are never redistributed.
"""

from __future__ import annotations

import json
import shutil
import threading
import time
import urllib.error
import urllib.request
from collections import OrderedDict
from pathlib import Path
from typing import Callable, Iterable

from .config import VERSION

SOURCE_NAME = "Arcade Database by motoschifo"
SOURCE_URL = "https://adb.arcadeitalia.net"
ATTRIBUTION = f"Scraping using {SOURCE_NAME}"
MEDIA_URL = SOURCE_URL + "/media/mame/machines/{name}/{kind}"
USER_AGENT = f"Arkad/{VERSION} (MAME launcher for Linux)"

KINDS = ("title", "ingame")
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"

FOREGROUND_GAP = 0.6  # seconds between requests for things on screen
BACKGROUND_GAP = 3.0  # seconds between games when filling the library
MISS_RECHECK = 30 * 24 * 3600  # look again for missing pictures after a month
OVERLOAD_PAUSE = 65 * 60  # server said "too much": wait just over its one-hour ban
OFFLINE_PAUSE = 10 * 60


class MediaScraper:
    def __init__(self, cache_dir: Path, on_update: Callable[[str], None], on_paused: Callable[[str], None]):
        self.dir = cache_dir / "media"
        self.index_path = self.dir / "index.json"
        self.on_update = on_update
        self.on_paused = on_paused
        self.cond = threading.Condition()
        self.index: dict[str, dict] = {}
        try:
            self.index = json.loads(self.index_path.read_text())
        except (OSError, ValueError):
            pass
        self.enabled = True
        self.background_enabled = True
        self._focus: list[str] = []
        self._visible: OrderedDict[str, None] = OrderedDict()
        self._priority: list[str] = []
        self._background: list[str] = []
        self._bg_pos = 0
        self._paused_until = 0.0
        self._dirty = 0
        self._thread: threading.Thread | None = None

    # ---- Queries (UI thread) -------------------------------------------------------

    def picture(self, name: str, kind: str) -> Path | None:
        p = self.dir / name / f"{kind}.png"
        return p if self.index.get(name, {}).get(kind) and p.exists() else None

    def checked(self, name: str) -> bool:
        entry = self.index.get(name)
        if not entry:
            return False
        if any(entry.get(k) for k in KINDS):
            return True
        return time.time() - entry.get("t", 0) < MISS_RECHECK

    def stats(self) -> tuple[int, int]:
        """(games with pictures, bytes on disk)."""
        games = sum(1 for e in self.index.values() if any(e.get(k) for k in KINDS))
        size = 0
        if self.dir.exists():
            size = sum(p.stat().st_size for p in self.dir.rglob("*.png"))
        return games, size

    # ---- Wishes (UI thread) --------------------------------------------------------

    def focus(self, names: Iterable[str]):
        """Pictures for the game in the details panel: fetched before anything else."""
        with self.cond:
            self._focus = [n for n in names if not self.checked(n)]
            self.cond.notify()

    def show(self, name: str):
        if self.checked(name):
            return
        with self.cond:
            self._visible[name] = None
            self._visible.move_to_end(name)
            self.cond.notify()

    def hide(self, name: str):
        with self.cond:
            self._visible.pop(name, None)

    def set_priority(self, names: list[str]):
        with self.cond:
            self._priority = list(names)
            self.cond.notify()

    def set_background(self, names: list[str]):
        with self.cond:
            self._background = list(names)
            self._bg_pos = 0
            self.cond.notify()

    def configure(self, enabled: bool, background: bool):
        with self.cond:
            self.enabled = enabled
            self.background_enabled = background
            self.cond.notify()

    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="arkad-pictures", daemon=True)
            self._thread.start()

    def clear(self):
        with self.cond:
            self.index = {}
            shutil.rmtree(self.dir, ignore_errors=True)
            self._bg_pos = 0

    # ---- Worker --------------------------------------------------------------------

    def _next(self) -> tuple[str | None, bool]:
        """(name, is_background). Called with the lock held."""
        if not self.enabled or time.time() < self._paused_until:
            return None, False
        while self._focus:
            n = self._focus.pop(0)
            if not self.checked(n):
                return n, False
        while self._visible:
            n, _ = self._visible.popitem(last=True)  # newest first: what you scrolled to
            if not self.checked(n):
                return n, False
        for n in self._priority:
            if not self.checked(n):
                return n, False
        if self.background_enabled:
            while self._bg_pos < len(self._background):
                n = self._background[self._bg_pos]
                self._bg_pos += 1
                if not self.checked(n):
                    return n, True
        return None, False

    def _run(self):
        while True:
            with self.cond:
                name, background = self._next()
                if name is None:
                    self._save_index_locked()
                    wait = max(1.0, self._paused_until - time.time()) if time.time() < self._paused_until else None
                    self.cond.wait(timeout=wait)
                    continue
            ok = self._fetch(name)
            if ok:
                self.on_update(name)
            time.sleep(BACKGROUND_GAP if background else FOREGROUND_GAP)

    def _fetch(self, name: str) -> bool:
        """Download every kind for one game. Returns False if interrupted by a pause."""
        result: dict = {"t": time.time()}
        for i, kind in enumerate(KINDS):
            if i:
                time.sleep(FOREGROUND_GAP)
            status, data = self._get(MEDIA_URL.format(name=name, kind=kind))
            if status == 200 and data.startswith(PNG_MAGIC):
                target = self.dir / name / f"{kind}.png"
                target.parent.mkdir(parents=True, exist_ok=True)
                tmp = target.with_suffix(".tmp")
                tmp.write_bytes(data)
                tmp.replace(target)
                result[kind] = True
            elif status in (404, 200):  # not there (or not an image)
                result[kind] = False
            elif status in (403, 429, 503, 509):
                self._pause(OVERLOAD_PAUSE, "Arcade Database asked Arkad to slow down. Pictures resume in an hour.")
                return False
            elif status == 0:
                self._pause(OFFLINE_PAUSE, "")
                return False
            else:
                self._pause(5 * 60, "")
                return False
        with self.cond:
            self.index[name] = result
            self._dirty += 1
            if self._dirty >= 25:
                self._save_index_locked()
        return True

    def _pause(self, seconds: float, message: str):
        with self.cond:
            self._paused_until = time.time() + seconds
        if message:
            self.on_paused(message)

    @staticmethod
    def _get(url: str) -> tuple[int, bytes]:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "image/png"})
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return resp.status, resp.read(4 * 1024 * 1024)
        except urllib.error.HTTPError as e:
            return e.code, b""
        except (urllib.error.URLError, TimeoutError, OSError):
            return 0, b""

    def _save_index_locked(self):
        if not self._dirty:
            return
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            tmp = self.index_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.index, separators=(",", ":")))
            tmp.replace(self.index_path)
            self._dirty = 0
        except OSError:
            pass
