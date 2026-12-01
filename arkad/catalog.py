"""The game library: MAME's machine list joined with what is in the ROM folder."""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Callable

from gi.repository import GObject

from . import mame
from .config import CACHE_DIR

ProgressFn = Callable[[str, float | None], None]

CACHE_FORMAT = 2


def split_title(description: str) -> tuple[str, str]:
    """'1943: The Battle of Midway (Euro)' -> ('1943: The Battle of Midway', 'Euro')."""
    m = re.match(r"^(.*?)\s*\((.*)\)\s*$", description)
    if m and m.group(1):
        return m.group(1), m.group(2)
    return description, ""


# Same company, different spellings in MAME's machine list.
_MAKER_ALIASES = {
    "atari games": "Atari",
    "bally midway": "Midway",
    "data east": "Data East",
    "tehkan": "Tecmo",
    "video system": "Video System",
    "<unknown>": "",
    "unknown": "",
    "bootleg": "Bootleg",
}
_MAKER_SUFFIX = re.compile(
    r"(,?\s+(corporation|corp\.?|co\.?,?\s*ltd\.?|co\.?|ltd\.?|inc\.?|industry|enterprises|"
    r"of america|america|u\.?s\.?a\.?|europe|japan|deutschland|u\.k\.|license))+$",
    re.I,
)


def short_maker(manufacturer: str) -> str:
    """The company behind a game, as one stable name: "Data East USA" and "Data East
    Corporation" are both "Data East", "Konami (Nintendo license)" is "Konami", and for
    joint credits ("Coreland / Sega") the first company. "" when unknown."""
    m = re.sub(r"\s*\(.*?\)\s*", " ", manufacturer).strip()
    m = re.split(r"\s+/\s+|\s*\+\s*|,\s+(?!ltd|inc)", m, flags=re.I)[0].strip()
    m = _MAKER_SUFFIX.sub("", m).strip(" ,.")
    if not m or m.startswith("?"):
        return ""
    if m.casefold().startswith("bootleg"):
        return "Bootleg"
    return _MAKER_ALIASES.get(m.casefold(), m)


class Game(GObject.Object):
    __gtype_name__ = "ArkadGame"

    def __init__(self, d: dict, state: str, problems: list):
        super().__init__()
        self.name: str = d["name"]
        self.description: str = d["description"]
        self.title, self.variant = split_title(d["description"])
        self.year: str = d["year"]
        self.manufacturer: str = d["manufacturer"]
        self.maker: str = short_maker(self.manufacturer)
        self.cloneof: str | None = d["cloneof"]
        self.romof: str | None = d["romof"]
        self.source: str = d["source"]
        self.status: str = d["status"]  # driver: good | imperfect | preliminary
        self.emulation: str = d["emulation"]
        self.players: int = d["players"]
        self.controls: list[str] = d["controls"]
        self.rotate: int = d["rotate"]
        self.disks: list[str] = d["disks"]
        self.state = state  # ready | warning | broken | missing
        self.problems = problems
        if d["bios"] or d["mechanical"]:
            self.kind = "other"
        elif d["coins"] > 0 and not d["softlist"]:
            self.kind = "arcade"
        else:
            self.kind = "system"
        self.family = self.cloneof or self.name
        self.sort_key = self.title.casefold().lstrip("'\"")
        self.search_text = f"{self.description} {self.name} {self.manufacturer} {self.year}".casefold()
        self.variants: list[Game] = []  # filled for family representatives

    @property
    def playable(self) -> bool:
        return self.state in ("ready", "warning")

    @property
    def emulation_works(self) -> bool:
        return self.status != "preliminary"

    @property
    def decade(self) -> int | None:
        m = re.match(r"(\d{3})", self.year)
        return int(m.group(1)) * 10 if m else None

    @property
    def vertical(self) -> bool:
        return self.rotate in (90, 270)


# --------------------------------------------------------------------------------------


def _load_machines(binary: str, version: str, progress: ProgressFn) -> list[dict]:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    # Bump CACHE_FORMAT when the fields read from -listxml change, so old caches are rebuilt.
    cache = CACHE_DIR / f"machines-{version}-v{CACHE_FORMAT}.json"
    if cache.exists():
        try:
            return json.loads(cache.read_text())
        except (OSError, ValueError):
            pass
    progress("Reading MAME's machine list…", None)
    machines = mame.list_machines(binary, lambda n: progress(f"Reading MAME's machine list… {n:,}", None))
    tmp = cache.with_suffix(".tmp")
    tmp.write_text(json.dumps(machines, separators=(",", ":")))
    tmp.replace(cache)
    return machines


def _verify(binary: str, version: str, roms: Path, force: bool, progress: ProgressFn):
    key = re.sub(r"[^A-Za-z0-9]+", "_", str(roms)).strip("_")
    cache = CACHE_DIR / f"verify-{version}-{key}.json"
    try:
        stamp = os.stat(roms).st_mtime
    except OSError:
        stamp = 0
    if not force and cache.exists():
        try:
            data = json.loads(cache.read_text())
            if data.get("stamp") == stamp:
                return data["verdicts"], data["problems"]
        except (OSError, ValueError, KeyError):
            pass
    progress("Checking ROMs against MAME…", None)
    verdicts, problems = mame.verify_all(binary, roms)
    cache.write_text(json.dumps({"stamp": stamp, "time": time.time(), "verdicts": verdicts, "problems": problems}))
    return verdicts, problems


def build_library(binary: str, home: mame.RomHome, force: bool, progress: ProgressFn) -> tuple[str, list[Game]]:
    version = mame.mame_version(binary)
    machines = _load_machines(binary, version, progress)
    verdicts, problems = _verify(binary, version, home.roms, force, progress)
    progress("Building library…", None)
    optional = {d["name"]: set(d["optional"]) for d in machines if d.get("optional")}
    games = []
    for d in machines:
        state = mame.classify(d["name"], verdicts.get(d["name"]), problems.get(d["name"], []), optional)
        if state == "missing":
            continue
        games.append(Game(d, state, problems.get(d["name"], [])))
    # Group families so one card can stand for a game and its regional variants.
    by_family: dict[str, list[Game]] = {}
    for g in games:
        by_family.setdefault(g.family, []).append(g)
    for members in by_family.values():
        members.sort(key=lambda g: (g.cloneof is not None, g.name))
        for g in members:
            g.variants = members
    return version, games


def representative(members: list[Game], include_not_working: bool) -> Game | None:
    """The best card for a family: the original if it runs, otherwise the first variant that does."""

    def ok(g: Game) -> bool:
        return g.playable and (include_not_working or g.emulation_works)

    for g in members:  # parent first
        if ok(g) and g.state == "ready":
            return g
    for g in members:
        if ok(g):
            return g
    return None
