"""Talking to the MAME binary: finding it, listing machines, verifying ROMs, launching."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

CANDIDATE_BINARIES = ("mame", "mame64", "/usr/games/mame")


def find_mame(preferred: str | None = None) -> str | None:
    """Return the path of a usable MAME binary, or None."""
    for cand in ([preferred] if preferred else []) + list(CANDIDATE_BINARIES):
        if not cand:
            continue
        path = cand if os.path.isabs(cand) else shutil.which(cand)
        if path and os.access(path, os.X_OK):
            return path
    return None


def mame_version(binary: str) -> str:
    out = subprocess.run([binary, "-version"], capture_output=True, text=True, timeout=20).stdout
    # e.g. "0.289 (unknown)" or "0.289 (mame0289)"
    return out.strip().split()[0] if out.strip() else "unknown"


@dataclass
class RomHome:
    """A MAME-style folder layout: roms/, samples/, artwork/, cheat/, snap/ ..."""

    roms: Path
    home: Path | None

    @classmethod
    def from_folder(cls, folder: str | os.PathLike) -> "RomHome":
        p = Path(folder).expanduser()
        if (p / "roms").is_dir():
            return cls(roms=p / "roms", home=p)
        # User picked the roms folder itself; the parent may still be a MAME home.
        parent = p.parent
        if (parent / "mame.ini").exists() or (parent / "samples").is_dir():
            return cls(roms=p, home=parent)
        return cls(roms=p, home=None)

    def sub(self, name: str) -> Path | None:
        if self.home and (self.home / name).is_dir():
            return self.home / name
        return None

    def available_sets(self) -> set[str]:
        names = set()
        try:
            with os.scandir(self.roms) as it:
                for e in it:
                    if e.name.endswith((".zip", ".7z")):
                        names.add(e.name.rsplit(".", 1)[0])
                    elif e.is_dir():  # unzipped set or CHD folder
                        names.add(e.name)
        except OSError:
            pass
        return names


# --------------------------------------------------------------------------------------
# Machine list


def _machine_to_dict(m: ET.Element) -> dict | None:
    a = m.attrib
    if a.get("isdevice") == "yes" or a.get("runnable") == "no":
        return None
    has_roms = m.find("rom") is not None
    disks = [d.get("name") for d in m.findall("disk") if d.get("status") != "nodump"]
    if not has_roms and not disks:
        # Nothing to verify/supply; not something a ROM folder adds.
        return None
    # ROMs MAME can live without: optional dumps and non-default BIOS choices.
    # MAME boots the BIOS marked default, or the first one listed when none is marked
    # (e.g. Sega ST-V). Files for that BIOS are required; the other choices are optional.
    biossets = m.findall("biosset")
    default_bios = next((b.get("name") for b in biossets if b.get("default") == "yes"),
                        biossets[0].get("name") if biossets else None)
    optional = sorted(
        r.get("name")
        for r in m.findall("rom")
        if r.get("optional") == "yes" or (r.get("bios") and r.get("bios") != default_bios)
    )
    drv = m.find("driver")
    inp = m.find("input")
    disp = m.find("display")
    controls = []
    players = coins = 0
    if inp is not None:
        players = int(inp.get("players", "0") or 0)
        coins = int(inp.get("coins", "0") or 0)
        for c in inp.findall("control"):
            t = c.get("type")
            if t and t not in controls:
                controls.append(t)
    return {
        "name": a["name"],
        "description": (m.findtext("description") or a["name"]).strip(),
        "year": (m.findtext("year") or "").strip(),
        "manufacturer": (m.findtext("manufacturer") or "").strip(),
        "cloneof": a.get("cloneof"),
        "romof": a.get("romof"),
        "source": a.get("sourcefile", ""),
        "bios": a.get("isbios") == "yes",
        "mechanical": a.get("ismechanical") == "yes",
        "status": drv.get("status", "good") if drv is not None else "good",
        "emulation": drv.get("emulation", "good") if drv is not None else "good",
        "players": players,
        "coins": coins,
        "controls": controls,
        "rotate": int(disp.get("rotate", "0")) if disp is not None else 0,
        "disks": disks,
        "softlist": m.find("softwarelist") is not None,
        "optional": optional,
    }


def list_machines(binary: str, progress: Callable[[int], None] | None = None) -> list[dict]:
    """Stream `mame -listxml` and return compact machine dicts."""
    proc = subprocess.Popen([binary, "-listxml"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    out: list[dict] = []
    count = 0
    try:
        for event, elem in ET.iterparse(proc.stdout, events=("end",)):
            if elem.tag != "machine":
                continue
            count += 1
            d = _machine_to_dict(elem)
            if d:
                out.append(d)
            elem.clear()
            if progress and count % 500 == 0:
                progress(count)
    finally:
        proc.stdout.close()
        proc.wait()
    return out


# --------------------------------------------------------------------------------------
# ROM verification

_SET_RE = re.compile(r"^romset (\S+) (?:\[(\S+)\] )?is (good|bad|best available)")
_FILE_RE = re.compile(r"^(\S+)\s+: (.+?)(?: \((\d+) bytes\))? - (.*?)(?: \(([a-z0-9_]+)\))?$")


def verify_all(binary: str, roms: Path) -> tuple[dict[str, str], dict[str, list[tuple[str, str, str | None]]]]:
    """Run one `mame -verifyroms` over the whole folder (takes seconds).

    Returns (verdicts, problems): verdicts maps set -> "good" | "bad";
    problems maps set -> [(rom file, problem text, set it lives in)].
    """
    res = subprocess.run(
        [binary, "-verifyroms", "-rompath", str(roms)],
        capture_output=True, text=True, errors="replace", cwd=str(Path.home()),
    )
    verdicts: dict[str, str] = {}
    problems: dict[str, list] = {}
    for line in res.stdout.splitlines():
        m = _SET_RE.match(line)
        if m:
            verdicts[m.group(1)] = "good" if m.group(3) != "bad" else "bad"
            continue
        f = _FILE_RE.match(line)
        if f:
            problems.setdefault(f.group(1), []).append((f.group(2), f.group(4), f.group(5)))
    return verdicts, problems


def classify(name: str, verdict: str | None, problems: list, optional_by_set: dict[str, set[str]]) -> str:
    """How a set will behave at launch, mirroring MAME's own rules.

    ready    - verified, runs
    warning  - runs, but some ROMs have wrong checksums/sizes (MAME warns)
    broken   - a required ROM is missing; MAME refuses to start
    missing  - not in the folder at all
    """
    if verdict is None:
        return "missing"
    if verdict == "good":
        return "ready"
    if not problems:
        return "broken"  # MAME said bad without saying why; trust it.
    worst = "ready"
    for rom, text, owner in problems:
        if "NO GOOD DUMP" in text or "NEEDS REDUMP" in text:
            if "NOT FOUND" not in text or "NO GOOD DUMP KNOWN" in text:
                continue
        if "NOT FOUND" in text:
            if rom in optional_by_set.get(owner or name, ()) or rom in optional_by_set.get(name, ()):
                continue
            return "broken"
        if "INCORRECT" in text:
            worst = "warning"
    return worst


# --------------------------------------------------------------------------------------
# Launching


# A tiny MAME plugin that lets Arkad end a game cleanly (high scores and settings saved):
# MAME ignores SIGTERM, so Arkad drops a file at $ARKAD_QUIT and the plugin exits the game.
QUIT_PLUGIN_LUA = r"""-- Arkad companion plugin: quit the game when Arkad asks (e.g. Select + Start held on a pad).
local exports = {
	name = "arkad_quit",
	version = "1.0",
	description = "Arkad: quit the game when Arkad asks",
	license = "GPL-3.0",
	author = { name = "Arkad" } }

local plugin = exports
local subs = {}

function plugin.startplugin()
	local path = os.getenv("ARKAD_QUIT")
	if not path then return end
	local frames = 0
	subs.frame = emu.add_machine_frame_notifier(function()
		frames = frames + 1
		if frames % 15 ~= 0 then return end
		local f = io.open(path, "r")
		if f then
			f:close()
			os.remove(path)
			manager.machine:exit()
		end
	end)
end

return exports
"""

QUIT_PLUGIN_JSON = {
    "plugin": {
        "name": "arkad_quit",
        "description": "Arkad: quit the game when Arkad asks",
        "version": "1.0",
        "author": "Arkad",
        "type": "plugin",
        "start": "false",
    }
}


def install_quit_plugin(state_dir: Path) -> Path:
    """Write the quit plugin into Arkad's data dir; returns the plugins dir."""
    plugins = state_dir / "plugins"
    target = plugins / "arkad_quit"
    target.mkdir(parents=True, exist_ok=True)
    for name, content in (("init.lua", QUIT_PLUGIN_LUA), ("plugin.json", json.dumps(QUIT_PLUGIN_JSON, indent=2))):
        p = target / name
        if not p.exists() or p.read_text() != content:
            p.write_text(content)
    return plugins


def build_command(binary: str, game: str, home: RomHome, state_dir: Path, prefs: dict,
                  cheat_sources: list[Path] | None = None, cheat_file: Path | None = None) -> list[str]:
    snap = state_dir / "snap"
    cmd = [
        binary,
        game,
        "-rompath", str(home.roms),
        "-cfg_directory", str(state_dir / "cfg"),
        "-nvram_directory", str(state_dir / "nvram"),
        "-snapshot_directory", str(snap),
        "-state_directory", str(state_dir / "sta"),
        "-input_directory", str(state_dir / "inp"),
        "-skip_gameinfo",
    ]
    # Combine the folder's extras with MAME's packaged ones.
    for opt, sub, system in (
        ("-samplepath", "samples", "/usr/share/games/mame/samples"),
        ("-artpath", "artwork", "/usr/share/games/mame/artwork"),
    ):
        paths = [str(p) for p in (home.sub(sub),) if p]
        if os.path.isdir(system):
            paths.append(system)
        if paths:
            cmd += [opt, ";".join(paths)]
    if cheat_sources:
        # Arkad's own folder goes first: MAME's cheat plugin writes files into the first
        # cheat path, and that must never be the user's ROM drive.
        dirs = [str(state_dir / "cheat")]
        for src in cheat_sources:
            # A cheat.7z is found by MAME through the folder of the same name.
            d = src.with_suffix("") if src.suffix == ".7z" else src
            if str(d) not in dirs:
                dirs.append(str(d))
        cmd += ["-cheatpath", ";".join(dirs)]
    plugins = ["arkad_quit"]
    if cheat_sources:
        plugins += ["cheat"] + (["arkad_cheats"] if cheat_file else [])
    system_plugins = "/usr/share/games/mame/plugins"
    cmd += [
        "-pluginspath", ";".join(p for p in (system_plugins, str(state_dir / "plugins")) if os.path.isdir(p)),
        "-plugin", ",".join(plugins),
    ]
    if prefs.get("fullscreen", True):
        cmd.append("-nowindow")
    else:
        cmd.append("-window")
    shader = prefs.get("shader", "none")
    if shader and shader != "none":
        cmd += ["-video", "bgfx", "-bgfx_screen_chains", shader]
    return cmd


def ensure_state_dirs(state_dir: Path, home: RomHome) -> None:
    """Create state dirs; import cfg/nvram from a Windows MAME folder once."""
    for sub in ("cfg", "nvram", "snap", "sta", "inp", "cheat", "cheats"):
        (state_dir / sub).mkdir(parents=True, exist_ok=True)
    marker = state_dir / ".imported"
    if home.home and not marker.exists():
        for sub in ("cfg", "nvram"):
            src = home.sub(sub)
            if not src:
                continue
            for item in src.iterdir():
                dst = state_dir / sub / item.name
                if dst.exists():
                    continue
                try:
                    if item.is_dir():
                        shutil.copytree(item, dst)
                    else:
                        shutil.copy2(item, dst)
                except OSError:
                    pass
        marker.write_text(str(home.home))
