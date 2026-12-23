# Arkad

**Insert coin. Your MAME collection, in a launcher that actually fits on GNOME.**

Arkad is a MAME launcher for GNOME. Point it at your ROM folder and it shows
every game as a glowing little arcade screen, tells you straight away which ones
will run, and starts them with one click. The window is stock GTK 4 and
libadwaita, so it looks like it belongs on your desktop. The games inside look
like they belong in an arcade.

> [!NOTE]
> **Made with AI.** Arkad was built in collaboration with
> [Claude Code](https://claude.com/claude-code), Anthropic's AI coding
> assistant. I came up with the ideas, tried every change on my own desktop and
> sent it back when it wasn't right; Claude wrote most of the code. If you'd
> rather keep your arcade free of AI-written code, no hard feelings, this is
> your exit sign. 👋

![Arkad showing the 1980s, with Galaga selected](docs/hero.png)

## Why Arkad?

You have a folder with thousands of zip files called things like `sf2.zip`,
`bublbobl.zip` and `1943kai.zip`. Somewhere in there are the games you played
after school. Finding them shouldn't mean squinting at short names in a
terminal, and starting one shouldn't mean guessing whether your set still
matches your MAME.

Most MAME front-ends are built for cabinets and TVs, or they look like a
spreadsheet from 2003. Arkad is for sitting at your desktop, scrolling through
the decades and going "oh, *that* one".

## What you get

- **It knows what will actually run.** Arkad checks your whole folder with MAME
  in about ten seconds and puts a light on every game: green for ready, amber
  for "starts, but some ROMs don't match", red for "won't start".
- **One card per game.** Japanese, US and bootleg versions fold into a single
  card. If the original set is broken but a variant works, the card starts the
  one that works.
- **Pictures you'll recognize.** Title screens and gameplay shots from
  `titles/` and `snaps/` folders next to `roms/`, or downloaded from
  [Arcade Database](https://adb.arcadeitalia.net) by motoschifo. The details
  screen flips between them like an arcade attract loop.
- **Favorites, recently played, decades and search.** Start typing anywhere to
  search.
- **Your saves stay put.** Settings, high scores and snapshots go in your home
  folder, never into the ROM folder. Coming from MAME on Windows? Your old
  settings and high scores are imported on the first scan.

### Cheats, without the menus

Open **Choose Cheats** for a game, flip the switches you want (infinite lives,
free play) or pick from a dropdown (starting stage, character). Arkad
remembers your picks per game and switches them on by itself about 20 seconds
after the game starts. Many arcade boards check their memory when they power
on and refuse to run if a cheat has already changed it, so Arkad waits until
that check is done, and again after a reset. Games with cheats on get a yellow
**CHEATS** badge. Cheats come from the
`cheat.7z` or `cheat/` folder you already have.

![Street Fighter II with three cheats on](docs/cheats.png)

### Tells you why a game won't start

ROM sets are made for one MAME version, and your distribution ships a newer
one. Most of an older set still runs: a MAME 0.209 set on MAME 0.289 had about
9,200 arcade games ready to play. The games that don't run show up under
**Won't Start**, with the exact files MAME is missing, so you know what to
update.

Arkad follows MAME's real launch rules here, not just `mame -verifyroms`.
Neo-Geo games missing only the optional UniBIOS, for example, count as
playable, because they are.

![The Won't Start view explaining that 1943 needs a file added after MAME 0.209](docs/wontstart.png)

### Dark or light, like the rest of GNOME

Arkad follows your style and accent color. The arcade screens stay dark either
way, because CRTs were.

![Arkad in light style](docs/light.png)

### Arcade mode: for the couch or a cabinet

Press <kbd>F11</kbd>, the fullscreen button in the header bar, or **Start** on
a gamepad, and Arkad turns into a fullscreen front-end: the selected game's CRT
screen on the left, the list on the right, everything readable from the sofa.

| Gamepad | Arcade stick | Keyboard | |
|---|---|---|---|
| D-pad or stick | Stick | <kbd>↑</kbd> <kbd>↓</kbd> | Move (hold to scroll) |
| ◀ ▶ | ◀ ▶ | <kbd>←</kbd> <kbd>→</kbd> | Jump to the next letter |
| LB / RB | Buttons 5 / 6 | <kbd>Tab</kbd> | All games, favorites, recent, decades, makers |
| A | Button 1 | <kbd>Enter</kbd> | Play |
| B | Button 2 | <kbd>Esc</kbd> | Leave arcade mode |
| Y | Button 3 | <kbd>F</kbd> | Favorite |
| X | Button 4 | <kbd>R</kbd> | Random game |
| Hold Select + Start | Hold buttons 9 + 10 | <kbd>Esc</kbd> in the game | Quit the game |

Arkad reads gamepads and arcade-stick encoders (like the "Zero Delay" USB
boards) straight from Linux, with nothing extra to install, and notices them
when you plug them in. Games started from arcade mode always run fullscreen,
and quitting with Select + Start saves high scores like <kbd>Esc</kbd> does.
For a cabinet, turn on **Start in Arcade Mode** in Preferences.

### Small windows too

Make the window narrow and the side panels fold away, down to phone width.

<p align="center"><img src="docs/narrow.png" alt="Arkad in a narrow window, one game per row" width="320"></p>

## Settings

Under **Preferences**:

- **MAME Folder.** The folder that *contains* `roms/`, so Arkad also finds
  `samples/`, `artwork/` and `cheat/`.
- **Show Regional Variants** and **Show Games That Don't Work Yet**.
- **Start in Arcade Mode**, **Fullscreen** and **Screen Filter** (MAME's CRT and LCD shaders).
- **Game Pictures**: see what Arkad found in `titles/` and `snaps/`, turn downloads off,
  or stop the slow background fetch of the whole library, and see or clear
  what's been downloaded.

Keys: <kbd>Enter</kbd> plays, <kbd>F11</kbd> opens arcade mode, <kbd>Ctrl</kbd>+<kbd>F</kbd> searches,
<kbd>Ctrl</kbd>+<kbd>D</kbd> toggles a favorite, <kbd>F5</kbd> rescans.
In a game: <kbd>5</kbd> inserts a coin, <kbd>1</kbd> starts,
<kbd>Tab</kbd> opens MAME's menu, <kbd>F12</kbd> takes a snapshot (which
becomes the game's picture in Arkad), <kbd>Esc</kbd> quits back to Arkad.

## Install

Arkad is tested on Ubuntu 26.10 with MAME 0.289. You need MAME and GTK 4 with
libadwaita for Python, all in Ubuntu's archive:

```bash
sudo apt install mame mame-tools python3-gi gir1.2-gtk-4.0 gir1.2-adw-1
```

Then clone and install it for your user (no root needed, adds Arkad to
Activities):

```bash
git clone https://github.com/tobcro/arkad.git
```

```bash
cd arkad && ./install.sh
```

On first start Arkad looks for MAME folders on your drives and in your home
folder, or you can pick one yourself. Arkad doesn't include any ROMs or game
pictures; bring your own ROMs.

## Develop

Run it straight from the source folder:

```bash
python3 -m arkad
```

| File | What it does |
|---|---|
| `arkad/mame.py` | Finds MAME, reads its machine list, verifies ROMs, builds the launch command |
| `arkad/catalog.py` | Joins MAME's machine list with your folder, groups variants, caches both |
| `arkad/cheats.py` | Cheat index and the small MAME plugin that switches picked cheats on |
| `arkad/adb.py` | The only way Arkad talks to Arcade Database: one request at a time, pacing, back-off |
| `arkad/scraper.py` | The picture downloader (what to fetch first, caching) |
| `arkad/localpics.py` | Finds pictures in the `titles/` and `snaps/` folders |
| `arkad/sevenzip.py` | A tiny 7-Zip reader, so `cheat.7z` works without extra tools |
| `arkad/window.py` | The UI |
| `arkad/arcademode.py` | Arcade mode: the fullscreen front-end |
| `arkad/gamepad.py` | Gamepads and arcade sticks, read straight from Linux |
| `arkad/style.css` | The arcade look: CRT screens, scanlines, neon, blinking INSERT COIN |

Caches live in `~/.cache/arkad`, settings in `~/.config/arkad` and saves in
`~/.local/share/arkad`.

## Game pictures

### The fast way: picture folders

Put title screens in `titles/` and gameplay pictures in `snaps/` (or `snap/`),
next to `roms/`, one PNG per game named after its ROM: `titles/1942.png`,
`snaps/1942.png`. [progetto-SNAPS](https://www.progettosnaps.net/snapshots/) by
AntoPISA has both for every MAME game, updated with each MAME release. Press
<kbd>F5</kbd> and Arkad uses them, and only goes online for games your folders
don't cover. A game without any pictures shows a link to progetto-SNAPS.

### Downloading, politely

Arcade Database is run by one person, asks for one connection per computer, and
temporarily bans clients that use too much bandwidth. Everything in Arkad that contacts
it goes through one small module that:

- allows **one request at a time from your whole computer**, even with several Arkad
  windows or helper scripts running;
- keeps at least 1 second between requests, and 5 seconds while it fills your library in
  the background (a big library takes most of a day);
- fetches what's on screen first, then your favorites, then (if you let it) the rest;
- gives every request 30 seconds in total, so a stalled connection can't hold things up;
- on any refusal, failure to connect or too-slow answer, **stops for 65 minutes** and
  remembers that across restarts, instead of knocking again, which would make a ban longer.

The **download button** in the header bar (next to Search) shows what's happening: a
spinner while it fetches, a pause sign while it waits. Click it to see which game it's on,
how much of your library is done, roughly how long is left, and why it's paused if it is.

Every picture is downloaded once and kept on your computer, about 27 KB per game. Your
own F12 snapshots always win.

All game names and pictures belong to their respective owners. They're for
your personal use and never redistributed, which is also why the
screenshots above show Arkad's own title art instead.

## Not done yet

- Choosing which arcade-stick button does what. Arcade mode uses buttons 1–10
  in order, which depends on how the encoder is wired.
- A Flatpak.
- Marquees, flyers and cabinet art. Arcade Database has them; Arkad only shows
  title screens and gameplay so far.

## Credits

Game pictures: [progetto-SNAPS](https://www.progettosnaps.net) by AntoPISA, and
scraping using [Arcade Database](https://adb.arcadeitalia.net) by motoschifo.
Emulation by [MAME](https://www.mamedev.org) and its contributors.

## License

GPL-3.0-or-later. See [LICENSE](LICENSE).
