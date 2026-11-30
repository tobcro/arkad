# Arkad

A retro arcade launcher for MAME, built for GNOME. The window chrome is stock GTK 4 and libadwaita, so it follows your light/dark mode, accent color and the GNOME HIG. The library inside looks like a wall of glowing CRT screens.

## Running

Requirements (all in Ubuntu's archive):

```bash
sudo apt install mame mame-tools python3-gi gir1.2-gtk-4.0 gir1.2-adw-1
```

Run from the source folder:

```bash
python3 -m arkad
```

Or install for your user (adds Arkad to Activities, no root needed):

```bash
./install.sh
```

On first start Arkad looks for MAME folders on mounted drives and in your home folder, or you can pick one. Point it at the folder that *contains* `roms/` so it also finds `samples/`, `artwork/` and `cheat/`.

## What it does

- **Knows what will actually run.** On every scan it runs `mame -verifyroms` on the folder (about 10 seconds for 12k zips) and sorts each set into *ready*, *ROM warnings* (starts, but MAME warns about checksums) or *won't start*. That last one follows MAME's own launch rule: a required file is missing. Missing optional BIOS files (such as Neo-Geo's UniBIOS) don't count against a game.
- **One card per game.** Regional versions and bootlegs fold into one card. If the original set is broken but a variant works, the card launches the working variant. The *Version* picker switches between them.
- **Explains failures.** The *Won't Start* view lists every broken set with the exact files MAME is missing.
- Favorites, recently played, decades, search (start typing anywhere), sorting.
- **Game pictures** (title screens and gameplay shots) from [Arcade Database](https://adb.arcadeitalia.net) by motoschifo, so you can spot the games you remember. The details screen alternates between them like an arcade attract loop. Arkad fetches what's on screen first, then your favorites and recent games, then (optional) the rest of the library slowly in the background. It uses one connection with pauses between requests, and backs off for an hour if the server asks it to. Everything is cached in `~/.cache/arkad/media` (about 27 KB per game) and never redistributed. Your own F12 snapshots take priority. You can turn it off in Preferences.
- **Per-game cheats.** Open *Cheats* in a game's details and flip the switches (infinite lives, free play) or pick from dropdowns (starting stage, character). Your picks are saved per game and switch on by themselves at boot. Games with cheats on get a yellow CHEATS badge. One-time cheats such as "finish this round now" stay in MAME's in-game menu (Tab → Plugin Options → Cheat). Cheats come from `cheat/*.xml` or `cheat.7z` in your MAME folder.
- Fullscreen or windowed, optional BGFX CRT/LCD shaders.
- Press **F12** in a game to take a snapshot. It becomes that game's picture in Arkad.
- Saves MAME config, NVRAM (high scores), snapshots and cheat files to `~/.local/share/arkad`, never into the ROM folder. On first scan it imports the `cfg/` and `nvram/` folders from a Windows MAME install.

Keys: `Enter` plays, `Ctrl+F` searches, `Ctrl+D` toggles a favorite, `F5` rescans, `Ctrl+,` opens Preferences.

## Code layout

| File | Purpose |
|---|---|
| `arkad/mame.py` | Finding MAME, parsing `-listxml`, verifying ROMs, the launch rules and command line |
| `arkad/cheats.py` | Cheat index (from XML / `cheat.7z`) and the `arkad_cheats` MAME plugin that switches picked cheats on at boot |
| `arkad/scraper.py` | Polite picture downloader for Arcade Database (one connection, priority queue, cache, back-off) |
| `arkad/sevenzip.py` | A small LZMA-only 7-Zip reader so `cheat.7z` works without extra tools |
| `arkad/catalog.py` | Joins MAME's machine list with the folder, caches both, groups families |
| `arkad/window.py` | The UI |
| `arkad/style.css` | The retro look (CRT screens, scanlines, neon, blinking INSERT COIN) |
| `arkad/config.py` | Settings in `~/.config/arkad/settings.json` |

Caches live in `~/.cache/arkad` and are rebuilt when MAME's version or the ROM folder changes.

---

## Using an older ROM set

ROM sets are tied to the MAME version they were made for, and distributions ship a recent MAME. Arkad handles a mismatch gracefully:

- Most of an older set runs as-is on a newer MAME. In testing, a MAME 0.209 set on MAME 0.289 had about 9,200 working arcade machines ready to play.
- Games that need files added or re-dumped since your set was made show up under **Won't Start**, listing the exact missing files. A ROM manager can rebuild just those sets for your MAME version.
- `mame -verifyroms` flags many sets as "bad" that still run, for example Neo-Geo games missing only the optional UniBIOS. Arkad follows MAME's real launch rule (a *required* file is missing) instead.

## Credits

Game pictures: scraping using Arcade Database by motoschifo (https://adb.arcadeitalia.net). All game names and images are the property of their respective owners. They are fetched for personal, informational use and stored only on your computer.
