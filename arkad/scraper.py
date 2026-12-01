"""Game pictures from Arcade Database (https://adb.arcadeitalia.net) by motoschifo.

Arcade Database asks scrapers to use one connection at a time, keep the load low and
credit the source. It bans clients that exceed its bandwidth limits. So this module:

- sends every request through ``adb``, which allows one request at a time from this
  whole computer, keeps a gap between requests, and makes everyone wait 65 minutes
  (even across restarts) after a refusal;
- fetches what you are looking at first, then favorites/recent, then (optionally) the
  rest of the library slowly in the background;
- caches every picture, and every miss, so nothing is downloaded twice.

The pictures stay in ~/.cache/arkad/media and are never redistributed.
"""

from __future__ import annotations

import json
import shutil
import threading
import time
import traceback
from collections import OrderedDict, deque
from pathlib import Path
from typing import Callable, Iterable

from . import adb
from .adb import SOURCE_NAME, SOURCE_URL  # noqa: F401  (re-exported for the UI)

ATTRIBUTION = f"Scraping using {SOURCE_NAME}"
MEDIA_URL = SOURCE_URL + "/media/mame/machines/{name}/{kind}"

KINDS = ("title", "ingame")
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"

MISS_RECHECK = 30 * 24 * 3600  # look again for missing pictures after a month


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
        self._paused_until = adb.paused_until()  # a pause from an earlier run still counts
        self._dirty = 0
        self._thread: threading.Thread | None = None
        # For the status display
        self._current: tuple[str, float] | None = None  # (game, started)
        self._done_times: deque[float] = deque(maxlen=200)
        self._done_session = 0
        self._last_error: str | None = None
        self._skip: set[str] = set()  # games that failed unexpectedly this session
        # Pictures already on this computer (picture packs) are never fetched: (game, kind) -> True.
        self.have_locally: Callable[[str, str], bool] = lambda name, kind: False

    # ---- Queries (UI thread) -------------------------------------------------------

    def picture(self, name: str, kind: str) -> Path | None:
        p = self.dir / name / f"{kind}.png"
        return p if self.index.get(name, {}).get(kind) and p.exists() else None

    def paused(self) -> bool:
        return time.time() < max(self._paused_until, adb.paused_until())

    def covered(self, name: str) -> bool:
        return all(self.have_locally(name, k) for k in KINDS)

    def checked(self, name: str) -> bool:
        if self.covered(name):
            return True
        entry = self.index.get(name)
        if not entry:
            return False
        if any(entry.get(k) for k in KINDS):
            return True
        return time.time() - entry.get("t", 0) < MISS_RECHECK

    def status(self) -> dict:
        """A snapshot of what the downloader is doing, for the status display."""
        with self.cond:
            bg = list(self._background)
            st = {
                "enabled": self.enabled,
                "background": self.background_enabled,
                "paused_until": max(self._paused_until, adb.paused_until()),
                "current": self._current,
                "queued_on_screen": len(self._focus) + len(self._visible),
                "done_session": self._done_session,
                "last_error": self._last_error,
                "thread_alive": bool(self._thread and self._thread.is_alive()),
            }
            now = time.time()
            st["per_minute"] = sum(1 for t in self._done_times if now - t < 600) / 10
        st["library_total"] = len(bg)
        st["library_checked"] = sum(1 for n in bg if self.checked(n))
        st["with_pictures"] = sum(1 for e in self.index.values() if any(e.get(k) for k in KINDS))
        st["pause_reason"] = adb.state().get("reason") if st["paused_until"] else None
        return st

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
            if not self.checked(n) and n not in self._skip:
                return n, False
        while self._visible:
            n, _ = self._visible.popitem(last=True)  # newest first: what you scrolled to
            if not self.checked(n) and n not in self._skip:
                return n, False
        for n in self._priority:
            if not self.checked(n) and n not in self._skip:
                return n, False
        if self.background_enabled:
            while self._bg_pos < len(self._background):
                n = self._background[self._bg_pos]
                self._bg_pos += 1
                if not self.checked(n) and n not in self._skip:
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
            try:
                ok = self._fetch(name, background)
            except Exception as e:  # noqa: BLE001 — keep the worker alive whatever happens
                ok = False
                with self.cond:
                    self._skip.add(name)
                    self._last_error = f"{name}: {e.__class__.__name__}: {e}"
                traceback.print_exc()
            finally:
                with self.cond:
                    self._current = None
            if ok:
                with self.cond:
                    self._done_session += 1
                    self._done_times.append(time.time())
                self.on_update(name)

    def _fetch(self, name: str, background: bool) -> bool:
        """Download every kind for one game. Returns False if interrupted by a pause."""
        result: dict = {"t": time.time()}
        with self.cond:
            self._current = (name, time.time())
        for kind in KINDS:
            if self.have_locally(name, kind):
                continue
            try:
                status, data = adb.get(MEDIA_URL.format(name=name, kind=kind), background, "image/png")
            except adb.Blocked as e:
                with self.cond:
                    self._paused_until = e.until
                if e.first:
                    self.on_paused(
                        "Arcade Database isn't answering, probably limiting traffic. "
                        f"Pictures resume at {time.strftime('%H:%M', time.localtime(e.until))}."
                    )
                return False
            if status == 200 and data.startswith(PNG_MAGIC):
                target = self.dir / name / f"{kind}.png"
                target.parent.mkdir(parents=True, exist_ok=True)
                tmp = target.with_suffix(".tmp")
                tmp.write_bytes(data)
                tmp.replace(target)
                result[kind] = True
            elif status in (404, 200):  # not there (or not an image)
                result[kind] = False
            else:  # some other server error: skip this game for now, try it again later
                return False
        with self.cond:
            self.index[name] = result
            self._dirty += 1
            if self._dirty >= 25:
                self._save_index_locked()
        return True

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
