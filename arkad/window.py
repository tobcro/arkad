"""Arkad's main window."""

from __future__ import annotations

import collections
import glob
import os
import subprocess
import threading
import time
import zlib
from pathlib import Path

from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk, Pango

import json

from . import arcademode, catalog, cheats, gamepad, localpics, mame, scraper
from .catalog import Game
from .config import CACHE_DIR, STATE_DIR, Settings

CONTROL_NAMES = {
    "joy": "Joystick",
    "doublejoy": "Twin joysticks",
    "triplejoy": "Triple joystick",
    "stick": "Analog stick",
    "paddle": "Paddle",
    "dial": "Dial",
    "trackball": "Trackball",
    "lightgun": "Light gun",
    "pedal": "Pedal",
    "keyboard": "Keyboard",
    "keypad": "Keypad",
    "mahjong": "Mahjong panel",
    "hanafuda": "Hanafuda panel",
    "gambling": "Gambling panel",
    "mouse": "Mouse",
    "positional": "Positional",
    "only_buttons": "Buttons",
}

# Sidebar: (id, label, icon)
VIEWS = [
    ("arcade", "Arcade", "io.github.tobcro.Arkad-symbolic"),
    ("favorites", "Favorites", "starred-symbolic"),
    ("recent", "Recently Played", "document-open-recent-symbolic"),
    ("systems", "Computers & Consoles", "computer-symbolic"),
    ("trouble", "Won't Start", "dialog-warning-symbolic"),
]
DECADES = [(1970, "1970s"), (1980, "1980s"), (1990, "1990s"), (2000, "2000s+")]
TOP_MAKERS = 15  # biggest manufacturers get their own row; the rest go under "Others"
OTHER_MAKERS = "m:"  # view id for "Others"; a single maker is "m:<name>"

SHADERS = [
    ("none", "Off (sharp pixels)"),
    ("crt-geom", "CRT"),
    ("crt-geom-deluxe", "CRT Deluxe (glow + curvature)"),
    ("lcd-grid", "LCD grid"),
    ("hlsl", "HLSL-style"),
]


def find_rom_folders() -> list[Path]:
    """Guess where ROMs might be: folders with a roms/ dir full of zips."""
    user = os.environ.get("USER", "")
    patterns = [
        f"/run/media/{user}/*/*",
        f"/run/media/{user}/*",
        f"/media/{user}/*/*",
        f"/media/{user}/*",
        str(Path.home() / "*"),
        str(Path.home() / "Games" / "*"),
        str(Path.home() / ".mame"),
    ]
    found = []
    for pat in patterns:
        for d in glob.glob(pat):
            roms = Path(d) / "roms"
            try:
                if roms.is_dir() and any(n.endswith(".zip") for n in os.listdir(roms)[:200]):
                    found.append(Path(d))
            except OSError:
                pass
    return sorted(set(found))


class ArkadWindow(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application):
        super().__init__(application=app, title="Arkad")
        self.set_default_size(1360, 860)
        self.set_size_request(360, 400)
        self.settings = Settings()
        self.binary: str | None = None
        self.mame_ver = ""
        self.home: mame.RomHome | None = None
        self.games: list[Game] = []
        self.by_name: dict[str, Game] = {}
        self.reps: list[Game] = []
        self.view = "arcade"
        self.current: Game | None = None
        self.running: dict[str, subprocess.Popen] = {}
        self._pic_cache: dict[str, list[str]] = {}
        self._pic_sources: dict[str, set[str]] = {}  # game -> {"local", "online"}
        self.scraper = scraper.MediaScraper(
            CACHE_DIR,
            on_update=lambda name: GLib.idle_add(self._media_arrived, name),
            on_paused=lambda msg: GLib.idle_add(self.toast, msg),
        )
        self.scraper.configure(self.settings["online_pictures"], self.settings["fetch_all_pictures"])
        self.local = localpics.LocalPictures()
        self.scraper.have_locally = self._have_locally
        self.cheat_index = cheats.CheatIndex([])
        self.cheat_sources: list[Path] = []
        self._cheats_expanded = False
        self._bound: dict[str, tuple] = {}  # game name -> card widgets currently showing it
        self._search_timeout = 0

        self.pads: gamepad.Gamepads | None = None
        self._was_fullscreen = False
        self._arcade_started = False
        self._build_actions()
        self._build_ui()
        self.pads = gamepad.Gamepads(self._on_pad, self._on_pads_changed).start()
        GLib.timeout_add_seconds(4, self._attract_tick)
        GLib.timeout_add_seconds(1, self._update_status)
        self.start()

    # ================================================================== actions ====

    def _build_actions(self):
        def add(name, cb, accels=None):
            act = Gio.SimpleAction.new(name, None)
            act.connect("activate", lambda *_: cb())
            self.add_action(act)
            if accels:
                self.get_application().set_accels_for_action(f"win.{name}", accels)

        add("rescan", lambda: self.start(force=True), ["<primary>r", "F5"])
        add("preferences", self.show_preferences, ["<primary>comma"])
        add("choose-folder", self.choose_folder)
        add("search", lambda: self.search_bar.set_search_mode(True), ["<primary>f"])
        add("play", lambda: self.current and self.launch(self.current))
        add("favorite", lambda: self.current and self.toggle_favorite(self.current), ["<primary>d"])
        add("arcade-mode", self.toggle_arcade, ["F11"])

        for key in ("show_variants", "show_not_working"):
            act = Gio.SimpleAction.new_stateful(key.replace("_", "-"), None, GLib.Variant.new_boolean(self.settings[key]))
            act.connect("change-state", self._on_toggle_setting, key)
            self.add_action(act)

        sort = Gio.SimpleAction.new_stateful("sort", GLib.VariantType.new("s"), GLib.Variant.new_string(self.settings["sort"]))
        sort.connect("change-state", self._on_sort)
        self.add_action(sort)

    def _on_toggle_setting(self, action, value, key):
        action.set_state(value)
        self.settings[key] = value.get_boolean()
        self.rebuild_reps()
        self.refresh()

    def _on_sort(self, action, value):
        action.set_state(value)
        self.settings["sort"] = value.get_string()
        self.refresh()

    # ======================================================================= UI ====

    def _build_ui(self):
        self.toasts = Adw.ToastOverlay()
        self.set_content(self.toasts)
        # Desktop mode (the normal window) and arcade mode (fullscreen, for gamepads)
        self.mode = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, transition_duration=250)
        self.toasts.set_child(self.mode)

        # ---- Left: collections -------------------------------------------------
        self.outer = Adw.OverlaySplitView(min_sidebar_width=220, max_sidebar_width=260, sidebar_width_fraction=0.18)
        self.mode.add_named(self.outer, "desktop")

        side_tv = Adw.ToolbarView()
        side_hb = Adw.HeaderBar()
        brand = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER)
        brand.append(Gtk.Label(label="ARKAD", css_classes=["wordmark"]))
        self.brand_sub = Gtk.Label(label="ARCADE LAUNCHER", css_classes=["wordmark-sub"])
        brand.append(self.brand_sub)
        side_hb.set_title_widget(brand)
        side_tv.add_top_bar(side_hb)

        self.nav = Gtk.ListBox(css_classes=["navigation-sidebar"])
        self.nav.connect("row-selected", self._on_nav)
        self.nav_rows: dict[str, tuple[Gtk.ListBoxRow, Gtk.Label]] = {}
        for vid, label, icon in VIEWS:
            self._add_nav_row(vid, label, icon)
        heading = Gtk.ListBoxRow(selectable=False, activatable=False)
        heading.set_child(Gtk.Label(label="DECADES", xalign=0, css_classes=["sidebar-heading"]))
        self.nav.append(heading)
        for dec, label in DECADES:
            self._add_nav_row(f"d{dec}", label, "x-office-calendar-symbolic")
        heading = Gtk.ListBoxRow(selectable=False, activatable=False)
        heading.set_child(Gtk.Label(label="MANUFACTURERS", xalign=0, css_classes=["sidebar-heading"]))
        self.nav.append(heading)
        self.top_makers: list[str] = []  # filled once the library is loaded
        side_tv.set_content(Gtk.ScrolledWindow(child=self.nav, hscrollbar_policy=Gtk.PolicyType.NEVER))
        self.outer.set_sidebar(side_tv)

        # ---- Center: header + grid ----------------------------------------------
        content_tv = Adw.ToolbarView()
        hb = Adw.HeaderBar()
        side_btn = Gtk.ToggleButton(icon_name="sidebar-show-symbolic", tooltip_text="Toggle Sidebar", active=True)
        side_btn.bind_property("active", self.outer, "show-sidebar", GObject.BindingFlags.BIDIRECTIONAL | GObject.BindingFlags.SYNC_CREATE)
        hb.pack_start(side_btn)
        self.title = Adw.WindowTitle(title="Arcade")
        hb.set_title_widget(self.title)

        menu = Gio.Menu()
        view_sec = Gio.Menu()
        view_sec.append("Show Regional Variants", "win.show-variants")
        view_sec.append("Show Games That Don't Work Yet", "win.show-not-working")
        menu.append_section(None, view_sec)
        sort_sec = Gio.Menu()
        for key, label in (("title", "Title"), ("year", "Year"), ("manufacturer", "Manufacturer"), ("plays", "Most Played")):
            sort_sec.append(f"Sort by {label}", f"win.sort::{key}")
        menu.append_section(None, sort_sec)
        app_sec = Gio.Menu()
        app_sec.append("Arcade Mode", "win.arcade-mode")
        app_sec.append("Rescan ROMs", "win.rescan")
        app_sec.append("Preferences", "win.preferences")
        app_sec.append("About Arkad", "app.about")
        menu.append_section(None, app_sec)
        hb.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu, primary=True, tooltip_text="Main Menu"))

        self.details_btn = Gtk.ToggleButton(icon_name="sidebar-show-right-symbolic", tooltip_text="Toggle Game Info", active=True)
        hb.pack_end(self.details_btn)
        search_btn = Gtk.ToggleButton(icon_name="system-search-symbolic", tooltip_text="Search")
        hb.pack_end(search_btn)
        hb.pack_end(self._build_status_button())
        hb.pack_end(Gtk.Button(icon_name="view-fullscreen-symbolic", action_name="win.arcade-mode",
                               tooltip_text="Arcade Mode (F11): fullscreen, for a gamepad or arcade stick"))
        content_tv.add_top_bar(hb)

        self.search_entry = Gtk.SearchEntry(placeholder_text="Search games, makers, years…", hexpand=True)
        self.search_entry.connect("search-changed", self._on_search)
        self.search_entry.connect("activate", lambda *_: self._activate_first())
        clamp = Adw.Clamp(maximum_size=520, child=self.search_entry)
        self.search_bar = Gtk.SearchBar(child=clamp, show_close_button=False)
        self.search_bar.connect_entry(self.search_entry)
        self.search_bar.set_key_capture_widget(self)
        search_btn.bind_property("active", self.search_bar, "search-mode-enabled", GObject.BindingFlags.BIDIRECTIONAL)
        content_tv.add_top_bar(self.search_bar)

        # Grid
        self.store = Gio.ListStore(item_type=Game)
        self.selection = Gtk.SingleSelection(model=self.store, autoselect=True)
        self.selection.connect("notify::selected-item", self._on_selected)
        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", self._card_setup)
        factory.connect("bind", self._card_bind)
        factory.connect("unbind", self._card_unbind)
        self.grid = Gtk.GridView(model=self.selection, factory=factory, max_columns=12, min_columns=1, css_classes=["arcade-grid"])
        self.grid.connect("activate", self._on_grid_activate)
        grid_scroll = Gtk.ScrolledWindow(child=self.grid, vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)

        # Stack of states
        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.stack.add_named(grid_scroll, "library")
        self.stack.add_named(self._build_loading(), "loading")
        self.stack.add_named(self._build_welcome(), "welcome")
        self.stack.add_named(self._build_no_mame(), "nomame")
        self.empty_page = Adw.StatusPage(icon_name="system-search-symbolic", title="No Games Here")
        self.stack.add_named(self.empty_page, "empty")

        # ---- Right: details -----------------------------------------------------
        self.inner = Adw.OverlaySplitView(sidebar_position=Gtk.PackType.END, min_sidebar_width=330, max_sidebar_width=400, sidebar_width_fraction=0.3)
        self.inner.set_content(self.stack)
        self.inner.set_sidebar(self._build_details())
        self.details_btn.bind_property("active", self.inner, "show-sidebar", GObject.BindingFlags.BIDIRECTIONAL | GObject.BindingFlags.SYNC_CREATE)
        content_tv.set_content(self.inner)
        self.outer.set_content(content_tv)

        # Adaptive layout
        bp1 = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 1100sp"))
        bp1.add_setter(self.inner, "collapsed", True)
        bp1.add_setter(self.details_btn, "active", False)
        self.add_breakpoint(bp1)
        bp2 = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 720sp"))
        bp2.add_setter(self.inner, "collapsed", True)
        bp2.add_setter(self.details_btn, "active", False)
        bp2.add_setter(self.outer, "collapsed", True)
        bp2.add_setter(side_btn, "active", False)
        self.add_breakpoint(bp2)

        self.arcade = arcademode.ArcadeMode(self)
        self.mode.add_named(self.arcade, "arcade")
        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", lambda _c, keyval, _code, state:
                     self.mode.get_visible_child_name() == "arcade" and self.arcade.on_key(keyval, state))
        self.add_controller(keys)

    def _rebuild_maker_rows(self):
        """One sidebar row per big manufacturer in this library, then "Others"."""
        for vid in [v for v in self.nav_rows if v.startswith("m:")]:
            self.nav.remove(self.nav_rows.pop(vid)[0])
        counts = collections.Counter(m for g in self.reps if g.kind == "arcade" and (m := self._maker(g)))
        self.top_makers = sorted((m for m, _n in counts.most_common(TOP_MAKERS)), key=str.casefold)
        for maker in self.top_makers:
            self._add_nav_row(f"m:{maker}", maker, "applications-games-symbolic")
        self._add_nav_row(OTHER_MAKERS, "Others", "view-more-horizontal-symbolic")
        if self.view.startswith("m:") and self.view not in self.nav_rows:
            self.view = OTHER_MAKERS  # that maker dropped out of the top list

    def _maker(self, g: Game) -> str:
        """Who made the game: the original's maker, so a Sega game whose only working
        version is a bootleg still counts as Sega."""
        parent = self.by_name.get(g.family)
        return parent.maker if parent and parent.maker else g.maker

    def _add_nav_row(self, vid, label, icon):
        row = Gtk.ListBoxRow()
        box = Gtk.Box(spacing=12)
        box.append(Gtk.Image(icon_name=icon))
        box.append(Gtk.Label(label=label, xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END))
        count = Gtk.Label(css_classes=["count"])
        box.append(count)
        row.set_child(box)
        row.view_id = vid
        self.nav.append(row)
        self.nav_rows[vid] = (row, count)

    def _build_loading(self):
        page = Adw.StatusPage(title="LOADING")
        page.add_css_class("loading-title")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.append(Adw.Spinner(width_request=48, height_request=48, halign=Gtk.Align.CENTER))
        self.loading_label = Gtk.Label(css_classes=["dim-label"])
        box.append(self.loading_label)
        page.set_child(box)
        return page

    def _build_welcome(self):
        page = Adw.StatusPage(
            icon_name="io.github.tobcro.Arkad",
            title="Welcome to Arkad",
            description="Point Arkad at your MAME folder (the one with a <b>roms</b> folder inside) and it will work out which games run.",
        )
        self.welcome_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, halign=Gtk.Align.CENTER)
        page.set_child(self.welcome_box)
        return page

    def _refresh_welcome(self):
        while child := self.welcome_box.get_first_child():
            self.welcome_box.remove(child)
        for folder in find_rom_folders():
            btn = Gtk.Button(css_classes=["pill", "suggested-action"])
            btn.set_child(Adw.ButtonContent(icon_name="folder-symbolic", label=f"Use {folder}"))
            btn.connect("clicked", lambda _b, f=folder: self.set_rom_folder(str(f)))
            self.welcome_box.append(btn)
        other = Gtk.Button(label="Choose Folder…", css_classes=["pill"])
        other.connect("clicked", lambda *_: self.choose_folder())
        self.welcome_box.append(other)

    def _build_no_mame(self):
        page = Adw.StatusPage(
            icon_name="dialog-warning-symbolic",
            title="MAME Isn't Installed",
            description="Arkad uses the native Linux build of MAME to run games. Install it from a terminal:",
        )
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, halign=Gtk.Align.CENTER)
        cmd = "sudo apt install mame mame-tools"
        row = Gtk.Box(spacing=6, css_classes=["card"], margin_bottom=6)
        row.append(Gtk.Label(label=cmd, selectable=True, css_classes=["monospace"], margin_start=12, margin_end=6, margin_top=8, margin_bottom=8))
        copy = Gtk.Button(icon_name="edit-copy-symbolic", tooltip_text="Copy", css_classes=["flat"], valign=Gtk.Align.CENTER, margin_end=6)
        copy.connect("clicked", lambda *_: (self.get_clipboard().set(cmd), self.toast("Copied")))
        row.append(copy)
        box.append(row)
        again = Gtk.Button(label="Check Again", css_classes=["pill", "suggested-action"])
        again.connect("clicked", lambda *_: self.start())
        box.append(again)
        page.set_child(box)
        return page

    # ---- Cards -------------------------------------------------------------------

    def _make_screen(self, big: bool = False):
        """A little CRT: a game picture (or generated title art), with scanlines on top."""
        overlay = Gtk.Overlay(css_classes=["screen"], overflow=Gtk.Overflow.HIDDEN)
        stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, transition_duration=700 if big else 0)
        art = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, css_classes=["screen"])
        marquee = Gtk.Label(
            css_classes=["marquee"], wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, justify=Gtk.Justification.CENTER,
            lines=4 if big else 3, ellipsize=Pango.EllipsizeMode.END, max_width_chars=16 if big else 12, vexpand=True,
        )
        maker = Gtk.Label(css_classes=["marquee-maker"], ellipsize=Pango.EllipsizeMode.END, max_width_chars=20, margin_start=10, margin_end=10)
        art.append(marquee)
        art.append(maker)
        stack.add_named(art, "art")
        frames = []
        for i in range(2 if big else 1):  # two slots so the attract loop can crossfade
            # Arcade monitors are 4:3 (3:4 turned on its side), whatever the game's pixel grid.
            pic = Gtk.Picture(content_fit=Gtk.ContentFit.FILL, can_shrink=True)
            frame = Gtk.AspectFrame(ratio=4 / 3, obey_child=False, child=pic)
            stack.add_named(frame, f"pic{i}")
            frames.append((frame, pic))
        overlay.set_child(stack)
        overlay.add_overlay(Gtk.Box(css_classes=["scanlines"], can_target=False))
        if big:
            overlay.set_size_request(-1, 230)
        else:
            overlay.set_size_request(184, 138)
        overlay.parts = (stack, art, marquee, maker, frames)
        overlay.hue = None
        overlay.game = None
        overlay.pics = []
        overlay.pic_i = 0
        overlay.slot = 0
        return overlay

    def _paint_screen(self, screen, game: Game):
        stack, art, marquee, maker, _frames = screen.parts
        hue = f"hue-{zlib.crc32(game.family.encode()) % 12}"
        if screen.hue:
            art.remove_css_class(screen.hue)
        art.add_css_class(hue)
        screen.hue = hue
        marquee.set_label(game.title.upper())
        maker.set_label(game.manufacturer.upper())
        same_game = screen.game is game
        screen.game = game
        pics = self.pictures_for(game)
        if same_game and pics == screen.pics:
            return
        screen.pics = pics
        screen.pic_i = 0
        if pics:
            self._show_pic(screen, 0)
        else:
            for _frame, pic in _frames:
                pic.set_paintable(None)
            stack.set_visible_child_name("art")

    def _show_pic(self, screen, i: int):
        stack, *_rest, frames = screen.parts
        screen.slot = (screen.slot + 1) % len(frames)
        frame, pic = frames[screen.slot]
        frame.set_ratio(3 / 4 if screen.game.vertical else 4 / 3)
        pic.set_filename(screen.pics[i])
        stack.set_visible_child(frame)
        screen.pic_i = i

    # ---- Download status --------------------------------------------------------

    def _build_status_button(self):
        """Header button showing what the picture downloader is doing, with details in a popover."""
        self.st_icon = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.st_icon.add_named(Gtk.Image(icon_name="folder-download-symbolic"), "idle")
        self.st_icon.add_named(Adw.Spinner(), "busy")
        self.st_icon.add_named(Gtk.Image(icon_name="media-playback-pause-symbolic"), "paused")
        self.st_icon.add_named(Gtk.Image(icon_name="dialog-warning-symbolic"), "problem")

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=12, margin_bottom=12,
                      margin_start=12, margin_end=12, width_request=320)
        box.append(Gtk.Label(label="Game Pictures", xalign=0, css_classes=["heading"]))
        # max_width_chars keeps wrapped text from stretching the popover across the screen
        self.st_headline = Gtk.Label(xalign=0, wrap=True, max_width_chars=40)
        self.st_detail = Gtk.Label(xalign=0, wrap=True, max_width_chars=48, css_classes=["dim-label", "caption"])
        box.append(self.st_headline)
        box.append(self.st_detail)
        self.st_bar = Gtk.ProgressBar()
        box.append(self.st_bar)
        self.st_progress = Gtk.Label(xalign=0, wrap=True, max_width_chars=48, css_classes=["caption"])
        box.append(self.st_progress)
        self.st_speed = Gtk.Label(xalign=0, wrap=True, max_width_chars=48, css_classes=["dim-label", "caption"])
        box.append(self.st_speed)
        self.st_error = Gtk.Label(xalign=0, wrap=True, max_width_chars=48, css_classes=["error", "caption"], selectable=True)
        box.append(self.st_error)

        group = Adw.PreferencesGroup()
        self.st_fill = Adw.SwitchRow(title="Fetch Whole Library", subtitle="Slowly, in the background",
                                     active=self.settings["fetch_all_pictures"])
        self.st_fill.connect("notify::active", self._on_status_fill)
        group.add(self.st_fill)
        box.append(group)
        prefs = Gtk.Button(label="Picture Preferences…", css_classes=["flat"], halign=Gtk.Align.END)
        prefs.connect("clicked", lambda *_: (self.st_popover.popdown(), self.show_preferences()))
        box.append(prefs)

        self.st_popover = Gtk.Popover(child=box)
        self.st_popover.connect("show", lambda *_: self._update_status())
        btn = Gtk.MenuButton(child=self.st_icon, popover=self.st_popover, tooltip_text="Download Status")
        self.st_button = btn
        return btn

    def _on_status_fill(self, row, _pspec):
        if row.get_active() == self.settings["fetch_all_pictures"]:
            return
        self.settings["fetch_all_pictures"] = row.get_active()
        self.scraper.configure(self.settings["online_pictures"], row.get_active())
        self._update_status()

    def _update_status(self):
        st = self.scraper.status()
        now = time.time()
        title = lambda n: self.by_name[n].title if n in self.by_name else n  # noqa: E731
        total, checked = st["library_total"], st["library_checked"]
        left = max(0, total - checked)

        if not st["enabled"]:
            icon, head, detail = "idle", "Picture downloads are off", "Turn them on in Preferences."
        elif st["paused_until"]:
            icon = "paused"
            head = f"Paused until {time.strftime('%H:%M', time.localtime(st['paused_until']))}"
            detail = ("Arcade Database gave " + (st["pause_reason"] or "no usable answer") +
                      ". Arkad waits instead of retrying, because retrying during a block makes it longer.")
        elif not st["thread_alive"] and self.games:
            icon, head, detail = "problem", "The downloader stopped", "Restart Arkad to start it again."
        elif st["current"]:
            name, started = st["current"]
            secs = int(now - started)
            icon = "busy"
            head = f"Fetching {title(name)}"
            detail = f"Waiting {secs} seconds for an answer…" if secs >= 5 else (
                "Games on screen come first." if st["queued_on_screen"] else "Working through your library.")
        elif st["queued_on_screen"]:
            icon, head, detail = "busy", "Fetching pictures for games on screen", ""
        elif st["background"] and left:
            icon, head, detail = "busy", "Working through your library", "One game every 10 seconds, to stay friendly to Arcade Database."
        elif left:
            icon, head, detail = "idle", "Fetching only what you look at", "Turn on Fetch Whole Library to get the rest."
        else:
            icon, head, detail = "idle", "All done", "Every game in your library has been checked."
        self.st_icon.set_visible_child_name(icon)
        self.st_button.set_tooltip_text(f"Download Status: {head}")

        if not self.st_popover.get_visible():
            return GLib.SOURCE_CONTINUE
        self.st_headline.set_label(head)
        self.st_detail.set_label(detail)
        self.st_detail.set_visible(bool(detail))
        self.st_bar.set_fraction(checked / total if total else 0)
        progress = f"{checked:,} of {total:,} games checked · {st['with_pictures']:,} downloaded"
        local = sum(1 for g in self.reps if self._covered_locally(g.name))
        if local:
            progress += f" · {local:,} from your picture folders"
        self.st_progress.set_label(progress)
        speed = f"This session: {st['done_session']:,} games"
        if st["per_minute"]:
            speed += f" · about {st['per_minute']:.0f} a minute"
        if left and st["background"] and st["enabled"]:
            rate = 6  # background pace: one game per 10 s
            hours = left / rate / 60
            speed += f" · about {hours:.0f} hours left" if hours >= 1.5 else f" · about {left / rate:.0f} minutes left"
        self.st_progress.set_visible(total > 0)
        self.st_bar.set_visible(total > 0)
        self.st_speed.set_label(speed)
        self.st_error.set_label(f"Last problem: {st['last_error']}" if st["last_error"] else "")
        self.st_error.set_visible(bool(st["last_error"]))
        if self.st_fill.get_active() != st["background"]:
            self.st_fill.set_active(st["background"])
        self.st_fill.set_sensitive(st["enabled"])
        return GLib.SOURCE_CONTINUE

    def _attract_tick(self):
        if self.mode.get_visible_child_name() == "arcade":
            self.arcade.attract_tick()
            self.arcade._tick_clock()
            return GLib.SOURCE_CONTINUE
        screen = self.d_screen
        if len(screen.pics) > 1 and self.is_visible():
            self._show_pic(screen, (screen.pic_i + 1) % len(screen.pics))
        return GLib.SOURCE_CONTINUE

    def _card_setup(self, _factory, item):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, css_classes=["cabinet"])
        screen = self._make_screen()
        led = Gtk.Box(css_classes=["led"], halign=Gtk.Align.END, valign=Gtk.Align.START, can_target=False)
        fav = Gtk.Image(icon_name="starred-symbolic", css_classes=["fav-badge"], halign=Gtk.Align.START, valign=Gtk.Align.START)
        cheat = Gtk.Label(label="CHEATS", css_classes=["cheat-badge"], halign=Gtk.Align.START, valign=Gtk.Align.END, can_target=False)
        screen.add_overlay(led)
        screen.add_overlay(fav)
        screen.add_overlay(cheat)
        title = Gtk.Label(css_classes=["card-title"], xalign=0, ellipsize=Pango.EllipsizeMode.END, max_width_chars=18)
        meta = Gtk.Label(css_classes=["card-meta"], xalign=0, ellipsize=Pango.EllipsizeMode.END, max_width_chars=22)
        box.append(screen)
        box.append(title)
        box.append(meta)
        box.parts = (screen, led, fav, cheat, title, meta)
        item.set_child(box)

    def _card_bind(self, _factory, item):
        g: Game = item.get_item()
        parts = item.get_child().parts
        screen, led, fav, cheat, title, meta = parts
        self._bound[g.name] = (g, parts)
        if self.settings["online_pictures"] and not self._covered_locally(g.name):
            self.scraper.show(g.name)
        cheat.set_visible(bool(self.settings["game_cheats"].get(g.name)))
        self._paint_screen(screen, g)
        led.set_css_classes(["led", self._effective_state(g)])
        fav.set_visible(self.settings.is_favorite(g.name))
        title.set_label(g.title)
        title.set_tooltip_text(g.description)
        bits = [b for b in (g.year, g.manufacturer) if b]
        if not self.settings["show_variants"] and len(g.variants) > 1 and self.view not in ("trouble",):
            bits.append(f"+{len(g.variants) - 1}")
        meta.set_label(" · ".join(bits))

    def _card_unbind(self, _factory, item):
        g = item.get_item()
        if g and self._bound.get(g.name, (None, None))[1] is item.get_child().parts:
            del self._bound[g.name]
            self.scraper.hide(g.name)

    def _refresh_card(self, name: str):
        """Update one visible card in place (badges, snapshot) without touching the model."""
        bound = self._bound.get(name)
        if not bound:
            return
        g, (screen, _led, fav, cheat, _title, _meta) = bound
        fav.set_visible(self.settings.is_favorite(name))
        cheat.set_visible(bool(self.settings["game_cheats"].get(name)))
        self._paint_screen(screen, g)

    @staticmethod
    def _effective_state(g: Game) -> str:
        if g.state == "broken" or not g.emulation_works:
            return "broken"
        return g.state

    # ---- Details -----------------------------------------------------------------

    def _build_details(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14, margin_top=18, margin_bottom=24, margin_start=18, margin_end=18)
        crt = Gtk.Box(css_classes=["crt"])
        self.d_screen = self._make_screen(big=True)
        self.d_screen.set_hexpand(True)
        crt.append(self.d_screen)
        box.append(crt)
        self.d_credit = Gtk.Label(
            use_markup=True, xalign=1, wrap=True, css_classes=["caption", "dim-label"],
        )
        box.append(self.d_credit)

        self.d_title = Gtk.Label(css_classes=["details-title"], xalign=0, wrap=True)
        self.d_variant = Gtk.Label(css_classes=["details-variant"], xalign=0, wrap=True)
        self.d_pill = Gtk.Label(css_classes=["status-pill"], halign=Gtk.Align.START)
        box.append(self.d_title)
        box.append(self.d_variant)
        box.append(self.d_pill)

        actions = Gtk.Box(spacing=8)
        self.d_play = Gtk.Button(css_classes=["pill", "suggested-action", "play-button"], hexpand=True, action_name="win.play")
        play_box = Gtk.Box(spacing=10, halign=Gtk.Align.CENTER)
        play_box.append(Gtk.Image(icon_name="media-playback-start-symbolic"))
        self.d_play_label = Gtk.Label(label="INSERT COIN", css_classes=["coin-blink"])
        play_box.append(self.d_play_label)
        self.d_play.set_child(play_box)
        self.d_fav = Gtk.Button(icon_name="non-starred-symbolic", css_classes=["circular", "flat"], valign=Gtk.Align.CENTER, action_name="win.favorite")
        actions.append(self.d_play)
        actions.append(self.d_fav)
        box.append(actions)

        self.d_versions = Adw.ComboRow(title="Version")
        self.d_versions.connect("notify::selected", self._on_version)
        self._versions_list: list[Game] = []
        self._updating_versions = False
        vgroup = Adw.PreferencesGroup()
        vgroup.add(self.d_versions)
        self.d_versions_group = vgroup
        box.append(vgroup)

        self.d_cheats = Adw.PreferencesGroup(title="Cheats", description="The ones you pick switch on by themselves about 20 seconds after the game starts, once it has checked its memory.")
        self.d_cheats_list = Gtk.ListBox(css_classes=["boxed-list"], selection_mode=Gtk.SelectionMode.NONE)
        self.d_cheats.add(self.d_cheats_list)
        box.append(self.d_cheats)

        info = Adw.PreferencesGroup(title="Machine")
        self.d_rows = {}
        for key, label in (("year", "Year"), ("maker", "Manufacturer"), ("players", "Players"), ("controls", "Controls"),
                           ("screen", "Screen"), ("emulation", "Emulation"), ("romset", "ROM Set"), ("driver", "Driver")):
            row = Adw.ActionRow(title=label, css_classes=["property"])
            row.set_subtitle_selectable(True)
            info.add(row)
            self.d_rows[key] = row
        box.append(info)

        self.d_problems = Adw.PreferencesGroup(title="Why It Won't Start")
        self.d_problems_text = Gtk.Label(xalign=0, wrap=True, css_classes=["dim-label"])
        self.d_problems.add(self.d_problems_text)
        self.d_problems_list = Gtk.Label(xalign=0, wrap=True, selectable=True, css_classes=["problem-line"], margin_top=8)
        self.d_problems.add(self.d_problems_list)
        box.append(self.d_problems)

        self.d_empty = Adw.StatusPage(icon_name="io.github.tobcro.Arkad-symbolic", title="Pick a Game", css_classes=["compact"])
        self.d_stack = Gtk.Stack()
        self.d_stack.add_named(self.d_empty, "empty")
        self.d_stack.add_named(Gtk.ScrolledWindow(child=box, hscrollbar_policy=Gtk.PolicyType.NEVER), "game")
        return self.d_stack

    def show_details(self, g: Game | None, keep_versions: bool = False):
        self.current = g
        self.lookup_action("play").set_enabled(bool(g and g.playable))
        self.lookup_action("favorite").set_enabled(g is not None)
        if g is None:
            self.d_stack.set_visible_child_name("empty")
            return
        self.d_stack.set_visible_child_name("game")
        if self.settings["online_pictures"] and not self._covered_locally(g.name):
            self.scraper.focus([g.name] + ([g.cloneof] if g.cloneof else []))
        self._paint_screen(self.d_screen, g)
        self._show_credit(g)
        self.d_title.set_label(g.title)
        self.d_variant.set_label(g.variant)
        self.d_variant.set_visible(bool(g.variant))

        state = self._effective_state(g)
        if not g.emulation_works and g.playable:
            pill, cls = "NOT WORKING IN MAME", "nonworking"
        else:
            pill, cls = {"ready": ("READY", "ready"), "warning": ("ROM WARNINGS", "warning"), "broken": ("WON'T START", "broken")}[state]
        self.d_pill.set_label(pill)
        self.d_pill.set_css_classes(["status-pill", cls])
        running = g.name in self.running
        self.d_play_label.set_label("RUNNING…" if running else ("INSERT COIN" if g.playable else "CAN'T START"))
        self.d_play.set_sensitive(g.playable and not running)
        fav = self.settings.is_favorite(g.name)
        self.d_fav.set_icon_name("starred-symbolic" if fav else "non-starred-symbolic")
        self.d_fav.set_tooltip_text("Remove from Favorites" if fav else "Add to Favorites")

        if not keep_versions:
            self._updating_versions = True
            self._versions_list = list(g.variants) if len(g.variants) > 1 else [g]
            labels = []
            for v in self._versions_list:
                mark = {"ready": "", "warning": " ⚠", "broken": " ✕"}[self._effective_state(v)]
                labels.append(f"{v.variant or v.title}{mark}")
            self.d_versions.set_model(Gtk.StringList.new(labels))
            self.d_versions.set_selected(self._versions_list.index(g) if g in self._versions_list else 0)
            self.d_versions_group.set_visible(len(self._versions_list) > 1)
            self._updating_versions = False

        r = self.d_rows
        r["year"].set_subtitle(g.year or "Unknown")
        r["maker"].set_subtitle(g.manufacturer or "Unknown")
        r["players"].set_subtitle(str(g.players) if g.players else "—")
        r["controls"].set_subtitle(", ".join(CONTROL_NAMES.get(c, c) for c in g.controls) or "—")
        r["screen"].set_subtitle("Vertical" if g.vertical else "Horizontal")
        r["emulation"].set_subtitle({"good": "Good", "imperfect": "Imperfect (some glitches)", "preliminary": "Not working yet"}.get(g.status, g.status))
        parent = f" (in {g.romof}.zip)" if g.cloneof else ""
        r["romset"].set_subtitle(f"{g.name}{parent}")
        r["driver"].set_subtitle(g.source)

        self._fill_cheats(g)

        explain, lines = self._explain(g)
        self.d_problems.set_visible(bool(explain))
        self.d_problems.set_title("Why It Won't Start" if state == "broken" and g.playable is False else "Notes")
        self.d_problems_text.set_label(explain)
        self.d_problems_list.set_label("\n".join(lines))
        self.d_problems_list.set_visible(bool(lines))

    # ---- Cheats ----------------------------------------------------------------

    def _fill_cheats(self, g: Game):
        self.d_cheats_list.remove_all()
        all_cheats = self.cheat_index.for_game(g.name)
        self.d_cheats.set_visible(bool(all_cheats))
        if not all_cheats:
            return
        exp = Adw.ExpanderRow(title="Choose Cheats", expanded=self._cheats_expanded)
        exp.add_prefix(Gtk.Image(icon_name="starred-symbolic"))
        self.d_cheats_list.append(exp)
        state = {"filled": False}

        def update_summary():
            on = self.settings.cheats_for(g.name)
            names = [c["desc"] for c in all_cheats if c["key"] in on]
            usable = sum(1 for c in all_cheats if c["kind"] in ("toggle", "choice"))
            if names:
                shown = ", ".join(names[:3]) + (f" +{len(names) - 3}" if len(names) > 3 else "")
                exp.set_subtitle(f"{len(names)} on: {GLib.markup_escape_text(shown)}")
            else:
                exp.set_subtitle(f"None on · {usable} available")
            if state.get("off_row"):
                state["off_row"].set_visible(bool(names))

        def changed(key, index):
            self.settings.set_cheat(g.name, key, index)
            update_summary()
            self._refresh_card(g.name)

        def fill():
            if state["filled"]:
                return
            state["filled"] = True
            on = self.settings.cheats_for(g.name)
            usable = [c for c in all_cheats if c["kind"] in ("toggle", "choice")]
            rows = []
            if len(usable) > 10:
                search = Adw.EntryRow(title="Search cheats")
                search.add_prefix(Gtk.Image(icon_name="system-search-symbolic"))
                exp.add_row(search)

                def filt(entry):
                    q = entry.get_text().casefold()
                    for row, text in rows:
                        row.set_visible(q in text)

                search.connect("changed", filt)
            for c in usable:
                if c["kind"] == "toggle":
                    row = Adw.SwitchRow(title=GLib.markup_escape_text(c["desc"]), active=bool(on.get(c["key"])))
                    row.connect("notify::active", lambda r, _p, k=c["key"]: changed(k, 1 if r.get_active() else 0))
                else:
                    row = Adw.ComboRow(title=GLib.markup_escape_text(c["desc"]),
                                       model=Gtk.StringList.new(["Off"] + c["options"]))
                    row.set_selected(min(on.get(c["key"], 0), len(c["options"])))
                    row.connect("notify::selected", lambda r, _p, k=c["key"]: changed(k, r.get_selected()))
                if c.get("comment"):
                    row.set_subtitle(GLib.markup_escape_text(c["comment"]))
                exp.add_row(row)
                rows.append((row, c["desc"].casefold()))
            extra = len(all_cheats) - len(usable)
            if extra:
                hint = Adw.ActionRow(title=f"{extra} one-time cheat{'s' if extra != 1 else ''} in the in-game menu",
                                     subtitle="Like “finish this round now”. In a game, press Tab → Plugin Options → Cheat.")
                hint.add_css_class("dim-label")
                exp.add_row(hint)
            off = Adw.ButtonRow(title="Turn All Off")
            off.add_css_class("destructive-action")

            def all_off(*_):
                self.settings.clear_cheats(g.name)
                self._refresh_card(g.name)
                self._cheats_expanded = True
                self._fill_cheats(g)

            off.connect("activated", all_off)
            exp.add_row(off)
            state["off_row"] = off
            update_summary()

        def on_expanded(row, _p):
            self._cheats_expanded = row.get_expanded()
            if row.get_expanded():
                fill()

        exp.connect("notify::expanded", on_expanded)
        if self._cheats_expanded:
            fill()
        update_summary()

    def _cheat_launch_args(self, g: Game):
        """(cheat sources, selection file, env) for launching g."""
        if not self.cheat_index.for_game(g.name):
            return None, None, None
        picked = self.settings.cheats_for(g.name)
        if not picked:
            return self.cheat_sources, None, None
        path = STATE_DIR / "cheats" / f"{g.name}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        # The plugin waits until the game is past its power-on RAM/ROM test before switching them on.
        path.write_text(json.dumps({"on": picked, "delay": cheats.CHEAT_DELAY}))
        return self.cheat_sources, path, dict(os.environ, ARKAD_CHEATS=str(path))

    def _explain(self, g: Game) -> tuple[str, list[str]]:
        lines = []
        for rom, text, owner in g.problems:
            if "NO GOOD DUMP KNOWN" in text:
                continue
            where = f" ({owner})" if owner and owner != g.name else ""
            lines.append(f"{rom}{where}: {text.split(' - ')[0].lower()}")
        lines = lines[:12] + ([f"…and {len(lines) - 12} more"] if len(lines) > 12 else [])
        if g.state == "broken":
            if g.disks:
                msg = f"This game needs a hard disk/CD image (CHD) that isn't in your ROM folder: {', '.join(g.disks)}."
            else:
                msg = (f"MAME {self.mame_ver} needs files this set doesn't have. Your ROMs were made for MAME 0.209 "
                       f"and the game was re-dumped or fixed since then. A {self.mame_ver} version of this set will fix it.")
            return msg, lines
        if g.state == "warning":
            return (f"Some ROMs don't match what MAME {self.mame_ver} expects. The game will start, "
                    "but MAME shows a warning first and there may be glitches.", lines)
        if not g.emulation_works:
            return "MAME can't fully emulate this machine yet. It may not boot or may be unplayable.", []
        return "", []

    def _on_version(self, row, _pspec):
        if self._updating_versions:
            return
        i = row.get_selected()
        if 0 <= i < len(self._versions_list):
            self.show_details(self._versions_list[i], keep_versions=True)

    # ================================================================ loading =======

    def start(self, force: bool = False):
        self.binary = mame.find_mame(self.settings["mame_binary"])
        if not self.binary:
            self.stack.set_visible_child_name("nomame")
            return
        folder = self.settings["rom_folder"]
        if not folder or not os.path.isdir(folder):
            self._refresh_welcome()
            self.stack.set_visible_child_name("welcome")
            return
        self.home = mame.RomHome.from_folder(folder)
        self.stack.set_visible_child_name("loading")
        self.loading_label.set_label("Starting up…")

        def progress(text, _frac):
            GLib.idle_add(self.loading_label.set_label, text)

        def work():
            try:
                mame.ensure_state_dirs(STATE_DIR, self.home)
                ver, games = catalog.build_library(self.binary, self.home, force, progress)
                cheats.install_plugin(STATE_DIR)
                mame.install_quit_plugin(STATE_DIR)
                progress("Finding cheats…", None)
                sources = cheats.sources_for(self.home)
                try:
                    index = cheats.CheatIndex(sources).load({g.name for g in games})
                except Exception as e:  # noqa: BLE001 — cheats are a bonus, never block the library
                    print(f"arkad: couldn't read cheats: {e}")
                    index = cheats.CheatIndex([])
                progress("Looking for pictures…", None)
                local = localpics.LocalPictures().scan(self.home.home)
                GLib.idle_add(self._loaded, ver, games, force, index, sources, local)
            except Exception as e:  # noqa: BLE001 — surface anything to the user
                GLib.idle_add(self._load_failed, e)

        threading.Thread(target=work, daemon=True).start()

    def _load_failed(self, err):
        self.stack.set_visible_child_name("welcome")
        self._refresh_welcome()
        self.toast(f"Couldn't load library: {err}")

    def _loaded(self, ver, games, force, index, sources, local):
        self.local = local
        self.cheat_index = index
        self.cheat_sources = sources
        self.mame_ver = ver
        self.games = games
        self.by_name = {g.name: g for g in games}
        self.brand_sub.set_label(f"MAME {ver}")
        self._pic_cache.clear()
        self.rebuild_reps()
        self._rebuild_maker_rows()
        self._queue_library_pictures()
        if not self.nav.get_selected_row():
            self.nav.select_row(self.nav_rows[self.view][0])
        self.refresh()
        if self.settings["arcade_on_start"] and not self._arcade_started:
            self.enter_arcade()
        self._arcade_started = True
        if self.mode.get_visible_child_name() == "arcade":
            self.arcade.enter(self.arcade.selected())
        if force:
            ready = sum(1 for g in self.reps if g.kind == "arcade")
            self.toast(f"Rescanned: {ready:,} arcade games ready")

    def rebuild_reps(self):
        fams: dict[str, list[Game]] = {}
        for g in self.games:
            if g.kind in ("arcade", "system"):
                fams.setdefault(g.family, g.variants)
        nw = self.settings["show_not_working"]
        self.reps = [r for m in fams.values() if (r := catalog.representative(m, nw))]

    # ================================================================ filtering ====

    def _pool(self, view: str) -> list[Game]:
        variants = self.settings["show_variants"]
        nw = self.settings["show_not_working"]
        if view == "favorites":
            favs = self.settings["favorites"]
            return [self.by_name[n] for n in favs if n in self.by_name]
        if view == "recent":
            recent = self.settings["recent"]
            gs = [self.by_name[n] for n in recent if n in self.by_name]
            return sorted(gs, key=lambda g: -recent[g.name])
        if view == "trouble":
            return [g for g in self.games if g.kind in ("arcade", "system")
                    and g.state == "broken" and (variants or g.cloneof is None)]
        kind = "system" if view == "systems" else "arcade"
        if variants:
            pool = [g for g in self.games if g.kind == kind and g.playable and (nw or g.emulation_works)]
        else:
            pool = [g for g in self.reps if g.kind == kind]
        if view.startswith("d"):
            dec = int(view[1:])
            pool = [g for g in pool if g.decade and (g.decade >= dec if dec == 2000 else g.decade == dec)]
        elif view == OTHER_MAKERS:
            top = set(self.top_makers)
            pool = [g for g in pool if self._maker(g) not in top]
        elif view.startswith("m:"):
            pool = [g for g in pool if self._maker(g) == view[2:]]
        return pool

    def _sorted(self, games: list[Game]) -> list[Game]:
        key = self.settings["sort"]
        if key == "year":
            return sorted(games, key=lambda g: (g.year or "9999", g.sort_key))
        if key == "manufacturer":
            return sorted(games, key=lambda g: (g.manufacturer.casefold() or "~", g.sort_key))
        if key == "plays":
            plays = self.settings["plays"]
            return sorted(games, key=lambda g: (-plays.get(g.name, 0), g.sort_key))
        return sorted(games, key=lambda g: (g.sort_key, g.name))

    def refresh(self):
        if not self.games:
            return
        for vid, (_row, label) in self.nav_rows.items():
            n = len(self._pool(vid))
            label.set_label(f"{n:,}" if n else "")
        pool = self._pool(self.view)
        query = self.search_entry.get_text().strip().casefold()
        if query:
            words = query.split()
            pool = [g for g in pool if all(w in g.search_text for w in words)]
        if self.view != "recent":
            pool = self._sorted(pool)
        prev = self.current
        self.store.splice(0, self.store.get_n_items(), pool)
        label = dict((v[0], v[1]) for v in VIEWS) | {f"d{d}": l for d, l in DECADES}
        label |= {f"m:{m}": m for m in self.top_makers} | {OTHER_MAKERS: "Other Manufacturers"}
        self.title.set_title(label.get(self.view, "Arkad"))
        n = len(pool)
        self.title.set_subtitle(f"{n:,} game{'' if n == 1 else 's'}" + (f" matching “{query}”" if query else ""))
        if pool:
            self.stack.set_visible_child_name("library")
            if prev in pool:
                self.selection.set_selected(pool.index(prev))
            self.show_details(self.selection.get_selected_item())
        else:
            self._show_empty(query)
            self.show_details(None)

    def _show_empty(self, query):
        msgs = {
            "favorites": ("No Favorites Yet", "Press the ☆ next to a game, or Ctrl+D, to keep it here."),
            "recent": ("Nothing Played Yet", "Games you launch from Arkad show up here."),
            "trouble": ("Everything Runs", "No broken sets in your folder."),
        }
        title, desc = ("No Matches", f"Nothing matches “{query}”.") if query else msgs.get(self.view, ("No Games Here", ""))
        self.empty_page.set_title(title)
        self.empty_page.set_description(desc)
        self.stack.set_visible_child_name("empty")

    def _on_nav(self, _lb, row):
        if row is None or not hasattr(row, "view_id"):
            return
        self.view = row.view_id
        self.refresh()
        self.grid.scroll_to(0, Gtk.ListScrollFlags.NONE, None) if self.store.get_n_items() else None
        if self.outer.get_collapsed():
            self.outer.set_show_sidebar(False)

    def _on_search(self, _entry):
        if self._search_timeout:
            GLib.source_remove(self._search_timeout)
        self._search_timeout = GLib.timeout_add(120, self._do_search)

    def _do_search(self):
        self._search_timeout = 0
        self.refresh()
        return GLib.SOURCE_REMOVE

    def _activate_first(self):
        if self.store.get_n_items():
            self.selection.set_selected(0)
            self.grid.scroll_to(0, Gtk.ListScrollFlags.FOCUS | Gtk.ListScrollFlags.SELECT, None)

    def _on_selected(self, sel, _pspec):
        self.show_details(sel.get_selected_item())

    def _on_grid_activate(self, _grid, position):
        g = self.store.get_item(position)
        if g and g.playable:
            self.launch(g)
        elif g:
            self.inner.set_show_sidebar(True)

    # ================================================================ actions =======

    def toggle_favorite(self, g: Game):
        on = self.settings.toggle_favorite(g.name)
        self.toast(f"Added {g.title} to Favorites" if on else f"Removed {g.title} from Favorites")
        self.show_details(g, keep_versions=True)
        self._refresh_card(g.name)
        if self.view == "favorites":
            self.refresh()
        self._queue_library_pictures()

    def _own_snapshot(self, g: Game) -> str | None:
        """A snapshot you took with F12 (or one in the MAME folder's snap/)."""
        dirs = [STATE_DIR / "snap"]
        if self.home and self.home.sub("snap"):
            dirs.append(self.home.sub("snap"))
        for d in dirs:
            for name in (g.name, g.cloneof):
                if not name:
                    continue
                shots = sorted(glob.glob(str(d / name / "*.png")))
                if shots:
                    return shots[-1]
                if d == STATE_DIR / "snap" and (d / f"{name}.png").exists():
                    return str(d / f"{name}.png")
        return None

    def _picture(self, g: Game, kind: str) -> tuple[str | None, str | None]:
        """(path, where from) for one kind of picture: titles/ or snaps/ first, then Arcade Database."""
        for name in (g.name, g.cloneof):
            if name and (p := self.local.picture(name, kind)):
                return p, "local"
        if self.settings["online_pictures"]:
            for name in (g.name, g.cloneof):
                if name and (p := self.scraper.picture(name, kind)):
                    return str(p), "online"
        return None, None

    def _have_locally(self, name: str, kind: str) -> bool:
        """True when titles/ or snaps/ has this kind of picture for the game (or its parent),
        so it never needs fetching from Arcade Database. Called from the downloader thread too."""
        g = self.by_name.get(name)
        parent = g.cloneof if g else None
        return self.local.has(name, kind) or bool(parent and self.local.has(parent, kind))

    def _covered_locally(self, name: str) -> bool:
        return all(self._have_locally(name, k) for k in scraper.KINDS)

    def pictures_for(self, g: Game) -> list[str]:
        """Pictures for a game, best first: your own snapshot, then title screen, then gameplay."""
        if g.name not in self._pic_cache:
            own = self._own_snapshot(g)
            pics, sources = ([own] if own else []), set()
            for kind in scraper.KINDS:  # title screen first: it has the logo you remember
                p, where = self._picture(g, kind)
                if p:
                    pics.append(p)
                    sources.add(where)
            self._pic_cache[g.name] = pics
            self._pic_sources[g.name] = sources
        return self._pic_cache[g.name]

    def _credit_for(self, g: Game) -> str:
        self.pictures_for(g)
        links = []
        if "local" in self._pic_sources.get(g.name, ()):
            links.append("your MAME folder")
        if "online" in self._pic_sources.get(g.name, ()):
            links.append(f'<a href="{scraper.SOURCE_URL}">{scraper.SOURCE_NAME}</a>')
        return ("Pictures: " + " and ".join(links)) if links else ""

    def _show_credit(self, g: Game):
        """Under the screen: where the pictures came from, or how to get some."""
        credit = self._credit_for(g)
        if not credit:
            names = [n for n in (g.name, g.cloneof) if n]
            searching = (self.settings["online_pictures"] and not self.scraper.paused()
                         and not any(self.scraper.checked(n) for n in names))
            link = f'<a href="{localpics.SOURCE_URL}/snapshots/">{localpics.SOURCE_NAME}</a>'
            if searching:
                credit = "Looking for pictures…"
            elif self.local.sources:
                credit = f"No pictures for this game in your titles or snaps folders. {link} has pictures for every MAME game."
            else:
                credit = f"No pictures yet. {link} has title screens and snaps for every MAME game."
            self.d_credit.set_xalign(0)
        else:
            self.d_credit.set_xalign(1)
        self.d_credit.set_markup(credit)
        self.d_credit.set_visible(True)

    def _media_arrived(self, name: str):
        for key in [k for k in self._pic_cache if k == name or getattr(self.by_name.get(k), "cloneof", None) == name]:
            del self._pic_cache[key]
        for bound_name, (g, _parts) in list(self._bound.items()):
            if g.name == name or g.cloneof == name:
                self._refresh_card(bound_name)
        g = self.current
        if g and (g.name == name or g.cloneof == name):
            self._paint_screen(self.d_screen, g)
            self._show_credit(g)
        self.arcade.media_arrived(name)

    def _queue_library_pictures(self):
        favs = [n for n in self.settings["favorites"] if n in self.by_name]
        recent = sorted(self.settings["recent"], key=lambda n: -self.settings["recent"][n])
        self.scraper.set_priority(favs + [n for n in recent if n in self.by_name])
        arcade = sorted((g for g in self.reps if g.kind == "arcade"), key=lambda g: g.sort_key)
        systems = sorted((g for g in self.reps if g.kind == "system"), key=lambda g: g.sort_key)
        self.scraper.set_background([g.name for g in arcade + systems])
        self.scraper.start()

    # ============================================================ arcade mode =====

    def toggle_arcade(self):
        if self.mode.get_visible_child_name() == "arcade":
            self.leave_arcade()
        else:
            self.enter_arcade()

    def enter_arcade(self):
        if not self.games or self.mode.get_visible_child_name() == "arcade":
            return
        self._was_fullscreen = self.is_fullscreen()
        self.fullscreen()
        self.mode.set_visible_child_name("arcade")
        self.arcade.enter(self.current)

    def leave_arcade(self):
        if self.mode.get_visible_child_name() != "arcade":
            return
        g = self.arcade.leave()
        self.mode.set_visible_child_name("desktop")
        if not self._was_fullscreen:
            self.unfullscreen()
        if g is not None:
            for i in range(self.store.get_n_items()):
                if self.store.get_item(i) is g:
                    self.selection.set_selected(i)
                    self.grid.scroll_to(i, Gtk.ListScrollFlags.FOCUS, None)
                    break
            self.show_details(g)

    def _on_pad(self, action: str):
        if action == "quit_game":
            for name in list(self.running):
                self._quit_file(self.by_name[name]).write_text("quit")
            return
        if self.running or not self.is_active():
            return  # the game (or another window) has the controls
        if self.mode.get_visible_child_name() == "arcade":
            self.arcade.handle(action)
        elif action in ("start", "guide"):
            self.enter_arcade()

    def _on_pads_changed(self):
        if self.mode.get_visible_child_name() == "arcade":
            self.arcade.update_hints()

    def _activation_token(self) -> str | None:
        try:
            return self.get_display().get_app_launch_context().get_startup_notify_id(None, []) or None
        except (TypeError, GLib.Error):
            return None

    @staticmethod
    def _quit_file(g: Game) -> Path:
        """Arkad writes this file to ask the running game to quit (see mame.QUIT_PLUGIN_LUA)."""
        folder = STATE_DIR / "quit"
        folder.mkdir(parents=True, exist_ok=True)
        return folder / g.name

    def launch(self, g: Game, arcade: bool = False):
        if not g.playable or g.name in self.running or not self.binary or not self.home:
            print(f"arkad: not starting {g.name}: playable={g.playable} running={g.name in self.running} "
                  f"mame={bool(self.binary)} folder={bool(self.home)}", flush=True)
            return
        sources, cheat_file, env = self._cheat_launch_args(g)
        prefs = dict(self.settings.data, fullscreen=True) if arcade else self.settings.data
        cmd = mame.build_command(self.binary, g.name, self.home, STATE_DIR, prefs, sources, cheat_file)
        quit_file = self._quit_file(g)
        quit_file.unlink(missing_ok=True)
        env = dict(env or os.environ, ARKAD_QUIT=str(quit_file))
        # Vouch for MAME's window, so GNOME lets it take the screen and the keyboard.
        token = self._activation_token()
        if token:
            env["XDG_ACTIVATION_TOKEN"] = token
            env["DESKTOP_STARTUP_ID"] = token
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace",
                                    cwd=STATE_DIR, env=env)
        except OSError as e:
            self.toast(f"Couldn't start MAME: {e}")
            return
        self.running[g.name] = proc
        self.settings.record_play(g.name)
        n = len(self.settings.cheats_for(g.name))
        with_cheats = f" with {n} cheat{'s' if n != 1 else ''}" if n else ""
        quit_how = "hold Select + Start or press Esc to quit" if self.pads and self.pads.names() else "Esc quits"
        self.toast(f"Starting {g.title}{with_cheats}… Tab opens MAME's menu, {quit_how}")
        self.show_details(self.current, keep_versions=True)
        started = time.monotonic()

        def wait():
            out, _ = proc.communicate()
            GLib.idle_add(self._game_exited, g, proc.returncode, out or "", time.monotonic() - started)

        threading.Thread(target=wait, daemon=True).start()

    def _game_exited(self, g: Game, rc: int, out: str, secs: float):
        self.running.pop(g.name, None)
        self._quit_file(g).unlink(missing_ok=True)
        if self.mode.get_visible_child_name() == "arcade":
            self.arcade.enter(self.arcade.selected())  # Recently Played and play counts changed
            self.present()
        self._pic_cache.pop(g.name, None)
        if self.current:
            self.show_details(self.current, keep_versions=True)
        self._refresh_card(g.name)
        if rc != 0:
            last = next((l for l in reversed(out.strip().splitlines()) if l.strip()), f"exit code {rc}")
            toast = Adw.Toast(title=f"{g.title} stopped: {GLib.markup_escape_text(last[:90])}", timeout=8, button_label="Details")
            toast.connect("button-clicked", lambda *_: self._show_output(g, out))
            self.toasts.add_toast(toast)
        if self.view == "recent":
            self.refresh()

    def _show_output(self, g: Game, out: str):
        dlg = Adw.AlertDialog(heading=f"MAME output for {g.title}")
        view = Gtk.TextView(editable=False, monospace=True, wrap_mode=Gtk.WrapMode.WORD_CHAR)
        view.get_buffer().set_text(out.strip()[-8000:])
        dlg.set_extra_child(Gtk.ScrolledWindow(child=view, min_content_height=260, min_content_width=520))
        dlg.add_response("close", "Close")
        dlg.present(self)

    def toast(self, text: str):
        self.toasts.add_toast(Adw.Toast(title=GLib.markup_escape_text(text)))

    # ============================================================== preferences ====

    def choose_folder(self):
        dlg = Gtk.FileDialog(title="Choose Your MAME Folder")
        if self.settings["rom_folder"]:
            dlg.set_initial_folder(Gio.File.new_for_path(self.settings["rom_folder"]))

        def done(d, res):
            try:
                f = d.select_folder_finish(res)
            except GLib.Error:
                return
            if f:
                self.set_rom_folder(f.get_path())

        dlg.select_folder(self, None, done)

    def set_rom_folder(self, path: str):
        self.settings["rom_folder"] = path
        if getattr(self, "_prefs_folder_row", None):
            self._prefs_folder_row.set_subtitle(path)
        self.start()

    def show_preferences(self):
        prefs = Adw.PreferencesDialog()
        page = Adw.PreferencesPage(title="General", icon_name="preferences-system-symbolic")
        prefs.add(page)

        lib = Adw.PreferencesGroup(title="Library")
        folder = Adw.ActionRow(title="MAME Folder", subtitle=self.settings["rom_folder"] or "Not set")
        folder.set_subtitle_selectable(True)
        btn = Gtk.Button(icon_name="folder-open-symbolic", valign=Gtk.Align.CENTER, css_classes=["flat"], tooltip_text="Choose Folder")
        btn.connect("clicked", lambda *_: self.choose_folder())
        folder.add_suffix(btn)
        self._prefs_folder_row = folder
        lib.add(folder)
        lib.add(Adw.ActionRow(title="MAME", subtitle=f"{self.binary or 'Not found'}  ·  {self.mame_ver or '?'}"))
        for key, title, sub in (
            ("show-variants", "Show Regional Variants", "List every version (Japan, US, bootlegs…) as its own game"),
            ("show-not-working", "Show Games That Don't Work Yet", "Include machines MAME marks as not working"),
        ):
            row = Adw.SwitchRow(title=title, subtitle=sub, action_name=f"win.{key}")
            lib.add(row)
        page.add(lib)

        disp = Adw.PreferencesGroup(title="Playing")
        arcade = Adw.SwitchRow(title="Start in Arcade Mode", subtitle="Open Arkad fullscreen, ready for a gamepad or arcade stick",
                               active=self.settings["arcade_on_start"])
        arcade.connect("notify::active", lambda r, _p: self.settings.__setitem__("arcade_on_start", r.get_active()))
        disp.add(arcade)
        full = Adw.SwitchRow(title="Fullscreen", active=self.settings["fullscreen"])
        full.connect("notify::active", lambda r, _p: self.settings.__setitem__("fullscreen", r.get_active()))
        disp.add(full)
        shader = Adw.ComboRow(title="Screen Filter", subtitle="Emulate an arcade monitor with MAME's BGFX shaders",
                              model=Gtk.StringList.new([label for _k, label in SHADERS]))
        keys = [k for k, _l in SHADERS]
        shader.set_selected(keys.index(self.settings["shader"]) if self.settings["shader"] in keys else 0)
        shader.connect("notify::selected", lambda r, _p: self.settings.__setitem__("shader", keys[r.get_selected()]))
        disp.add(shader)
        page.add(disp)

        pics = Adw.PreferencesGroup(
            title="Game Pictures",
            description="Title screens and gameplay shots from the titles and snaps folders next to roms, "
                        f'or else downloaded from <a href="{scraper.SOURCE_URL}">{scraper.SOURCE_NAME}</a>. '
                        f'<a href="{localpics.SOURCE_URL}/snapshots/">{localpics.SOURCE_NAME}</a> has both for every MAME game.',
        )
        counts = self.local.counts()
        found = [f.name + "/" for f in self.local.sources]
        packs = Adw.ActionRow(
            title="Picture Folders",
            subtitle=(f"{counts['title']:,} title screens · {counts['ingame']:,} gameplay pictures in "
                      f"{' and '.join(found)}. Games these cover are never downloaded.") if found else
                     "None found. Put titles and snaps folders next to roms, then press F5.",
        )
        packs.set_subtitle_lines(0)
        online = Adw.SwitchRow(title="Download Game Pictures", subtitle="For games your picture folders don't cover",
                               active=self.settings["online_pictures"])
        fill = Adw.SwitchRow(title="Fetch Pictures for the Whole Library",
                             subtitle="Slowly in the background, to stay friendly to Arcade Database. A big library takes most of a day.",
                             active=self.settings["fetch_all_pictures"])
        fill.set_sensitive(online.get_active())
        games, size = self.scraper.stats()
        usage = Adw.ActionRow(title="Downloaded", subtitle=f"{games:,} games · {size / 1e6:.0f} MB")
        clear = Gtk.Button(label="Clear", valign=Gtk.Align.CENTER)
        usage.add_suffix(clear)

        def apply(*_):
            self.settings["online_pictures"] = online.get_active()
            self.settings["fetch_all_pictures"] = fill.get_active()
            fill.set_sensitive(online.get_active())
            self.scraper.configure(online.get_active(), fill.get_active())
            self._pic_cache.clear()
            for name in list(self._bound):
                self._refresh_card(name)
            if self.current:
                self.show_details(self.current, keep_versions=True)

        def do_clear(*_):
            self.scraper.clear()
            usage.set_subtitle("0 games · 0 MB")
            apply()
            self._queue_library_pictures()

        online.connect("notify::active", apply)
        fill.connect("notify::active", apply)
        clear.connect("clicked", do_clear)
        for row in (packs, online, fill, usage):
            pics.add(row)
        page.add(pics)

        keys_grp = Adw.PreferencesGroup(title="In-Game Keys", description="MAME's defaults")
        for k, what in (("5", "Insert coin (player 1)"), ("1", "Start (player 1)"), ("Arrows / Ctrl / Alt / Space", "Move / buttons"),
                        ("Tab", "MAME menu (remap controls here)"), ("P", "Pause"), ("F12", "Take a snapshot. It becomes the game's picture in Arkad."),
                        ("Esc", "Quit back to Arkad")):
            keys_grp.add(Adw.ActionRow(title=what, subtitle=k))
        page.add(keys_grp)
        prefs.present(self)
