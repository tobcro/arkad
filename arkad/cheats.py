"""Cheat discovery: reads MAME XML cheats (loose files or cheat.7z) into a per-game index.

Cheats are switched on in-game by MAME's own Lua cheat plugin. Arkad ships a tiny
companion plugin (``arkad_cheats``) that, at boot, turns on the cheats you picked.
"""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

from . import sevenzip
from .config import CACHE_DIR

MAX_RANGE_OPTIONS = 256

PLUGIN_JSON = {
    "plugin": {
        "name": "arkad_cheats",
        "description": "Arkad: switch on the cheats picked in Arkad when a game starts",
        "version": "1.0",
        "author": "Arkad",
        "type": "plugin",
        "start": "false",
    }
}

PLUGIN_LUA = r"""-- Arkad companion plugin: switches on the cheats chosen in Arkad.
--
-- Many boards test their RAM and ROM at power-on and after every reset, and stop with
-- "ROM NO GOOD" or "RAM NO GOOD" if a cheat has already changed them. So the cheats wait
-- until the game has run for a while, go off on every reset, and come back on after it.
local exports = {
	name = "arkad_cheats",
	version = "1.1",
	description = "Arkad: switch on chosen cheats once the game is running",
	license = "GPL-3.0",
	author = { name = "Arkad" } }

local plugin = exports
local subs = {}

function plugin.startplugin()
	local path = os.getenv("ARKAD_CHEATS")
	if not path then return end
	local f = io.open(path, "r")
	if not f then return end
	local ok, data = pcall(require("json").parse, f:read("a"))
	f:close()
	if not ok or type(data) ~= "table" then return end
	-- {"on": {key: index}, "delay": seconds}, or (older Arkad) just {key: index}
	local wanted = data.on or data
	local delay = tonumber(data.delay) or 20

	local found = nil      -- key -> cheat interface, once the cheat engine has loaded them
	local frames = 0
	local reset_at = 0     -- emulated seconds at the last reset
	local on, told = false, false
	local count, plural = 0, "s"

	local function switch(c, want, state)
		if c.parameter then c.set_index(state and (math.tointeger(want) or 1) or 0) else c.set_enabled(state) end
	end

	local function find()
		local ce = emu.plugin.cheat
		if not ce then return frames > 600 and {} or nil end
		local list = ce.list()
		if next(list) == nil and frames < 120 then return nil end
		local out, seen = {}, {}
		for i, desc in ipairs(list) do
			seen[desc] = (seen[desc] or 0) + 1
			local key = desc .. "#" .. seen[desc]
			if wanted[key] then
				local c = ce.get(i)
				if c then out[key] = c end
			end
		end
		return out
	end

	subs.reset = emu.add_machine_reset_notifier(function()
		reset_at = manager.machine.time.seconds
		if on then
			for key, c in pairs(found) do switch(c, wanted[key], false) end
			on = false
		end
		if subs.frame then return end
		subs.frame = emu.add_machine_frame_notifier(function()
			if not found then
				frames = frames + 1
				found = find()
				if not found then return end
				if next(found) == nil then subs.frame:unsubscribe() return end
				for _ in pairs(found) do count = count + 1 end
				plural = count == 1 and "" or "s"
			end
			if not told then
				told = true
				manager.machine:popmessage(string.format("Arkad: %d cheat%s on once the game has started", count, plural))
			end
			if not on and manager.machine.time.seconds - reset_at >= delay then
				on = true
				for key, c in pairs(found) do
					switch(c, wanted[key], true)
					print("arkad_cheats: on: " .. key)
				end
				manager.machine:popmessage(string.format("Arkad: %d cheat%s on", count, plural))
			end
		end)
	end)
end

return exports
"""


def install_plugin(state_dir: Path) -> Path:
    """Write the companion plugin into Arkad's data dir; returns the plugins dir."""
    plugins = state_dir / "plugins"
    target = plugins / "arkad_cheats"
    target.mkdir(parents=True, exist_ok=True)
    for name, content in (("init.lua", PLUGIN_LUA), ("plugin.json", json.dumps(PLUGIN_JSON, indent=2))):
        p = target / name
        if not p.exists() or p.read_text() != content:
            p.write_text(content)
    return plugins


def cheat_key(desc: str, occurrence: int) -> str:
    return f"{desc}#{occurrence}"


# Seconds after start (and after every reset) before chosen cheats switch on: long enough
# for the slowest power-on RAM/ROM tests seen (Namco's Galaga and Xevious take about 14 s).
CHEAT_DELAY = 20


def parse_cheat_xml(data: bytes) -> list[dict]:
    """Turn a MAME cheat XML file into simple descriptions for the UI.

    kind: toggle   - on/off (runs every frame, or has on+off scripts)
          choice   - pick one of `options` (index 1..n; 0 is off)
          oneshot  - does something once (e.g. "Finish this round"); in-game menu only
    """
    try:
        root = ET.fromstring(data.decode("utf-8", "replace").lstrip("﻿"))
    except ET.ParseError:
        return []
    out: list[dict] = []
    seen: dict[str, int] = {}
    for c in root.iter("cheat"):
        desc = c.get("desc", "")
        seen[desc] = seen.get(desc, 0) + 1
        states = {s.get("state", "run") for s in c.findall("script")}
        if not desc.strip() or not states:
            continue  # separators and headings
        comment = (c.findtext("comment") or "").strip()
        entry = {"desc": desc, "key": cheat_key(desc, seen[desc]), "comment": comment}
        param = c.find("parameter")
        oneshot = "run" not in states and "off" not in states
        if param is not None:
            items = param.findall("item")
            if items:
                options = [(i.text or i.get("value", "")).strip() for i in items]
            else:
                lo, hi, step = (_num(param.get(k), d) for k, d in (("min", 0), ("max", 0), ("step", 1)))
                count = (hi - lo) // step + 1 if step > 0 else 0
                if count <= 0 or count > MAX_RANGE_OPTIONS:
                    entry["kind"] = "oneshot" if oneshot else "menu"
                    out.append(entry)
                    continue
                options = [str(lo + i * step) for i in range(count)]
            entry["kind"] = "choice_oneshot" if oneshot else "choice"
            entry["options"] = options
        else:
            entry["kind"] = "oneshot" if oneshot else "toggle"
        out.append(entry)
    return out


def _num(text: str | None, default: int) -> int:
    if not text:
        return default
    text = text.strip()
    try:
        return int(text, 16) if text.lower().startswith("0x") else int(text)
    except ValueError:
        return default


class CheatIndex:
    """game name -> list of cheats, built from every cheat source and cached."""

    def __init__(self, sources: list[Path]):
        self.sources = [p for p in sources if p.exists()]
        self.games: dict[str, list[dict]] = {}

    def _stamp(self) -> str:
        parts = []
        for p in self.sources:
            st = p.stat()
            parts.append(f"{p}:{st.st_size}:{int(st.st_mtime)}")
        return "|".join(parts)

    def load(self, wanted: set[str] | None = None) -> "CheatIndex":
        stamp = self._stamp()
        key = re.sub(r"[^A-Za-z0-9]+", "_", stamp)[-80:]
        cache = CACHE_DIR / f"cheats-{key}.json"
        if cache.exists():
            try:
                data = json.loads(cache.read_text())
                if data.get("stamp") == stamp:
                    self.games = data["games"]
                    return self
            except (OSError, ValueError, KeyError):
                pass
        games: dict[str, list[dict]] = {}
        # Same precedence as MAME: earlier sources win.
        for src in self.sources:
            for name, blob in self._files(src):
                if name in games or (wanted is not None and name not in wanted):
                    continue
                cheats = parse_cheat_xml(blob)
                if cheats:
                    games[name] = cheats
        self.games = games
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps({"stamp": stamp, "games": games}, separators=(",", ":")))
        return self

    @staticmethod
    def _files(src: Path):
        if src.is_dir():
            for p in sorted(src.glob("*.xml")):
                yield p.stem, p.read_bytes()
        elif src.suffix.lower() == ".7z":
            for name, blob in sevenzip.read_all(src).items():
                if "/" not in name and name.endswith(".xml"):  # skip software-list cheats
                    yield name[:-4], blob

    def for_game(self, name: str) -> list[dict]:
        return self.games.get(name, [])


def sources_for(home) -> list[Path]:
    """Cheat sources in a MAME folder: cheat/*.xml, then cheat.7z / cheat.zip next to it."""
    out = []
    if home and home.home:
        cheat_dir = home.home / "cheat"
        if cheat_dir.is_dir():
            out.append(cheat_dir)
        for ext in (".7z",):
            if (home.home / f"cheat{ext}").exists():
                out.append(home.home / f"cheat{ext}")
    system = Path("/usr/share/games/mame/cheat")
    if system.is_dir():
        out.append(system)
    return out
