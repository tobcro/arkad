"""Paths and persistent settings."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

APP_ID = "io.github.tobcro.Arkad"
VERSION = "0.2.1"

_xdg = lambda var, default: Path(os.environ.get(var) or Path.home() / default)  # noqa: E731
CONFIG_DIR = _xdg("XDG_CONFIG_HOME", ".config") / "arkad"
CACHE_DIR = _xdg("XDG_CACHE_HOME", ".cache") / "arkad"
STATE_DIR = _xdg("XDG_DATA_HOME", ".local/share") / "arkad"

DEFAULTS = {
    "rom_folder": None,
    "mame_binary": None,
    "fullscreen": True,
    "arcade_on_start": False,  # open straight into arcade mode (for a cabinet)
    "shader": "none",
    "online_pictures": True,  # title/gameplay pictures from Arcade Database
    "fetch_all_pictures": True,  # slowly fill the whole library in the background
    "game_cheats": {},  # name -> {cheat key: index (1 = on)}
    "show_variants": False,
    "show_not_working": False,
    "sort": "title",
    "favorites": [],
    "recent": {},  # name -> last played (epoch)
    "plays": {},  # name -> count
}


class Settings:
    def __init__(self):
        self.path = CONFIG_DIR / "settings.json"
        self.data = dict(DEFAULTS)
        try:
            self.data.update(json.loads(self.path.read_text()))
        except (OSError, ValueError):
            pass

    def __getitem__(self, key):
        return self.data.get(key, DEFAULTS.get(key))

    def __setitem__(self, key, value):
        self.data[key] = value
        self.save()

    def save(self):
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=2))
        tmp.replace(self.path)

    # Convenience -----------------------------------------------------------------

    def is_favorite(self, name: str) -> bool:
        return name in self.data["favorites"]

    def toggle_favorite(self, name: str) -> bool:
        favs = list(self["favorites"])
        if name in favs:
            favs.remove(name)
        else:
            favs.append(name)
        self["favorites"] = favs
        return name in favs

    def cheats_for(self, name: str) -> dict:
        return dict(self["game_cheats"].get(name, {}))

    def set_cheat(self, name: str, key: str, index: int):
        allc = dict(self["game_cheats"])
        mine = dict(allc.get(name, {}))
        if index:
            mine[key] = index
        else:
            mine.pop(key, None)
        if mine:
            allc[name] = mine
        else:
            allc.pop(name, None)
        self["game_cheats"] = allc

    def clear_cheats(self, name: str):
        allc = dict(self["game_cheats"])
        allc.pop(name, None)
        self["game_cheats"] = allc

    def record_play(self, name: str):
        recent = dict(self["recent"])
        recent[name] = time.time()
        plays = dict(self["plays"])
        plays[name] = plays.get(name, 0) + 1
        self.data["recent"] = recent
        self.data["plays"] = plays
        self.save()
