"""Game pictures you already have, in folders next to roms/.

Arkad looks in the MAME folder for:

- ``titles/<set>.png``: title screens
- ``snaps/<set>.png`` (or ``snap/``, MAME's own name): gameplay pictures

That's the layout of the progetto-SNAPS packs (https://www.progettosnaps.net) by AntoPISA,
which have pictures for every MAME set. Only flat ``<set>.png`` files count: MAME's own F12
snapshots live in ``snap/<set>/`` subfolders and are handled as "your snapshots".
"""

from __future__ import annotations

import os
import re
from pathlib import Path

SOURCE_NAME = "progetto-SNAPS"
SOURCE_URL = "https://www.progettosnaps.net"

FOLDERS = {"title": ("titles",), "ingame": ("snaps", "snap")}
_SET_NAME = re.compile(r"^[a-z0-9_]+$")


class LocalPictures:
    def __init__(self):
        self.index: dict[str, dict[str, Path]] = {k: {} for k in FOLDERS}  # kind -> set name -> file
        self.sources: list[Path] = []

    def scan(self, home: Path | None) -> "LocalPictures":
        """Look for picture folders in the MAME folder. Safe to call from a worker thread."""
        self.index = {k: {} for k in FOLDERS}
        self.sources = []
        if not home:
            return self
        for kind, names in FOLDERS.items():
            for name in names:
                folder = home / name
                if folder.is_dir():
                    self._scan_folder(folder, kind)
        return self

    def _scan_folder(self, folder: Path, kind: str):
        found = 0
        try:
            with os.scandir(folder) as it:
                for e in it:
                    if e.name.endswith(".png") and e.is_file():
                        name = e.name[:-4]
                        if _SET_NAME.match(name):
                            self.index[kind].setdefault(name, Path(e.path))
                            found += 1
        except OSError:
            return
        if found:
            self.sources.append(folder)

    # ---- Queries -----------------------------------------------------------------------

    def counts(self) -> dict[str, int]:
        return {k: len(v) for k, v in self.index.items()}

    def has(self, name: str, kind: str) -> bool:
        return name in self.index[kind]

    def picture(self, name: str, kind: str) -> str | None:
        p = self.index[kind].get(name)
        return str(p) if p else None
