"""Arcade mode: a fullscreen front-end for the couch or a cabinet, driven by a gamepad,
an arcade stick or the keyboard.

Layout: the selected game's CRT screen with its attract loop on the left, a list of games on
the right, the collection on top and the controls along the bottom.
"""

from __future__ import annotations

import random
import time
from typing import TYPE_CHECKING

from gi.repository import Gdk, Gio, GLib, Gtk, Pango

from .catalog import Game

if TYPE_CHECKING:
    from .window import ArkadWindow

STATE_TEXT = {"ready": "READY", "warning": "STARTS, WITH ROM WARNINGS", "broken": "WON'T START"}

# What the hint bar shows, for a gamepad / for a keyboard. Plain joysticks and arcade sticks
# number their buttons, so they get numbers.
HINTS_PAD = [("A", "Play"), ("B", "Exit"), ("Y", "Favorite"), ("X", "Random"), ("LB RB", "Collection"), ("◀ ▶", "Letter")]
HINTS_STICK = [("1", "Play"), ("2", "Exit"), ("3", "Favorite"), ("4", "Random"), ("5 6", "Collection"), ("◀ ▶", "Letter")]
HINTS_KEYS = [("Enter", "Play"), ("Esc", "Exit"), ("F", "Favorite"), ("R", "Random"), ("Tab", "Collection"), ("← →", "Letter")]

KEYS = {
    Gdk.KEY_Up: "up", Gdk.KEY_Down: "down", Gdk.KEY_Left: "left", Gdk.KEY_Right: "right",
    Gdk.KEY_Return: "accept", Gdk.KEY_KP_Enter: "accept", Gdk.KEY_space: "accept",
    Gdk.KEY_Escape: "back", Gdk.KEY_BackSpace: "back",
    Gdk.KEY_f: "favorite", Gdk.KEY_r: "random",
    Gdk.KEY_Tab: "next", Gdk.KEY_ISO_Left_Tab: "prev",
    Gdk.KEY_Page_Up: "page_up", Gdk.KEY_Page_Down: "page_down",
    Gdk.KEY_Home: "home", Gdk.KEY_End: "end",
}


class ArcadeMode(Gtk.Box):
    def __init__(self, win: "ArkadWindow"):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, css_classes=["arcade-mode"], focusable=True)
        self.win = win
        self.collections: list[tuple[str, str]] = []
        self.coll_i = 0
        self.games: list[Game] = []
        self._cursor_timeout = 0

        # ---- Top: brand, collection, clock --------------------------------------------
        top = Gtk.CenterBox(css_classes=["am-top"])
        brand = Gtk.Label(label="ARKAD", css_classes=["wordmark", "am-wordmark"])
        top.set_start_widget(brand)
        coll = Gtk.Box(spacing=18, halign=Gtk.Align.CENTER)
        self.prev_hint = Gtk.Label(css_classes=["am-key"])
        self.coll_label = Gtk.Label(css_classes=["am-collection"])
        self.next_hint = Gtk.Label(css_classes=["am-key"])
        for w in (self.prev_hint, self.coll_label, self.next_hint):
            coll.append(w)
        top.set_center_widget(coll)
        self.clock = Gtk.Label(css_classes=["am-clock"])
        top.set_end_widget(self.clock)
        self.append(top)

        # ---- Middle: screen and info | game list -----------------------------------------
        body = Gtk.Box(spacing=36, vexpand=True, css_classes=["am-body"])
        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14, hexpand=True)
        self.screen = win._make_screen(big=True)
        self.screen.set_size_request(-1, -1)
        crt = Gtk.Box(css_classes=["crt", "am-crt"])
        self.screen.set_hexpand(True)
        crt.append(self.screen)
        screen_click = Gtk.GestureClick()
        screen_click.connect("released", lambda *_: self.handle("accept"))
        crt.add_controller(screen_click)
        left.append(Gtk.AspectFrame(ratio=4 / 3, obey_child=False, child=crt, vexpand=True, xalign=0))
        self.title = Gtk.Label(css_classes=["am-title"], xalign=0, wrap=True, lines=2, ellipsize=Pango.EllipsizeMode.END)
        self.meta = Gtk.Label(css_classes=["am-meta"], xalign=0, ellipsize=Pango.EllipsizeMode.END)
        badges = Gtk.Box(spacing=14)
        self.state = Gtk.Label(css_classes=["am-badge"])
        self.fav = Gtk.Label(label="★ FAVORITE", css_classes=["am-badge", "am-fav"])
        self.cheats = Gtk.Label(css_classes=["am-badge", "am-cheats"])
        self.pos = Gtk.Label(css_classes=["am-pos"], hexpand=True, xalign=1)
        for w in (self.state, self.fav, self.cheats, self.pos):
            badges.append(w)
        for w in (self.title, self.meta, badges):
            left.append(w)
        body.append(left)

        self.store = Gio.ListStore(item_type=Game)
        self.selection = Gtk.SingleSelection(model=self.store, autoselect=True, can_unselect=False)
        self.selection.connect("notify::selected", self._on_selected)
        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", self._row_setup)
        factory.connect("bind", self._row_bind)
        self.list = Gtk.ListView(model=self.selection, factory=factory, css_classes=["am-list"], can_focus=False)
        # Mouse: clicking the selected game (or the screen) plays it, clicking another selects it.
        click = Gtk.GestureClick(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        click.connect("pressed", self._on_list_pressed)
        click.connect("released", self._on_list_released)
        self.list.add_controller(click)
        self._pressed_on = None
        scroll = Gtk.ScrolledWindow(child=self.list, hscrollbar_policy=Gtk.PolicyType.NEVER, width_request=560,
                                    css_classes=["am-list-scroll"])
        body.append(scroll)
        self.append(body)

        # ---- Bottom: controls ---------------------------------------------------------------
        self.hints = Gtk.Box(spacing=30, halign=Gtk.Align.CENTER, css_classes=["am-hints"])
        self.append(self.hints)

        motion = Gtk.EventControllerMotion()
        motion.connect("motion", self._on_motion)
        self.add_controller(motion)
        self._last_motion = None

    # ---- Entering and leaving ------------------------------------------------------------

    def enter(self, focus_game: Game | None = None):
        w = self.win
        colls = [("arcade", "All Games"), ("favorites", "Favorites"), ("recent", "Recently Played")]
        colls += [(f"d{d}", label) for d, label in ((1970, "1970s"), (1980, "1980s"), (1990, "1990s"), (2000, "2000s+"))]
        colls += [(f"m:{m}", m) for m in w.top_makers] + [("m:", "Other Makers")]
        self.collections = [(vid, label) for vid, label in colls if vid == "arcade" or w._pool(vid)]
        current = self.collections[self.coll_i][0] if self.coll_i < len(self.collections) else "arcade"
        self.coll_i = next((i for i, (vid, _l) in enumerate(self.collections) if vid == current), 0)
        self._fill(focus_game)
        self.update_hints()
        self._tick_clock()
        self.set_cursor_from_name("none")
        self.grab_focus()

    def leave(self):
        self.set_cursor(None)
        return self.selected()

    def selected(self) -> Game | None:
        return self.selection.get_selected_item()

    def _fill(self, focus_game: Game | None = None):
        vid, label = self.collections[self.coll_i]
        pool = self.win._pool(vid)
        self.games = pool if vid == "recent" else self.win._sorted(pool)
        self.store.splice(0, self.store.get_n_items(), self.games)
        n = len(self.collections)
        self.prev_hint.set_label(f"◀ {self.collections[(self.coll_i - 1) % n][1]}")
        self.next_hint.set_label(f"{self.collections[(self.coll_i + 1) % n][1]} ▶")
        self.coll_label.set_label(label.upper())
        pos = 0
        if focus_game is not None:
            pos = next((i for i, g in enumerate(self.games) if g is focus_game or g.family == focus_game.family), 0)
        self._select(pos)
        self._on_selected()

    # ---- Actions ---------------------------------------------------------------------------

    def handle(self, action: str) -> bool:
        n = len(self.games)
        i = self.selection.get_selected()
        if action in ("up", "down"):
            if n:
                self._select((i + (-1 if action == "up" else 1)) % n)
        elif action in ("page_up", "page_down"):
            if n:
                self._select(max(0, min(n - 1, i + (-10 if action == "page_up" else 10))))
        elif action in ("home", "end"):
            if n:
                self._select(0 if action == "home" else n - 1)
        elif action in ("left", "right"):
            self._jump_letter(-1 if action == "left" else 1)
        elif action in ("prev", "next"):
            self.coll_i = (self.coll_i + (-1 if action == "prev" else 1)) % len(self.collections)
            self._fill()
        elif action == "random":
            if n:
                self._select(random.randrange(n))
        elif action == "favorite":
            g = self.selected()
            if g:
                self.win.toggle_favorite(g)
                self._show(g)
                self._refresh_row(i)
        elif action in ("accept", "start"):
            g = self.selected()
            if g and g.playable:
                self.win.launch(g, arcade=True)
            elif g:
                self.win.toast(f"{g.title} won't start: files are missing (see Won't Start outside arcade mode)")
        elif action in ("back", "select", "guide"):
            self.win.leave_arcade()
        else:
            return False
        return True

    def _select(self, pos: int):
        self.selection.set_selected(pos)
        self.list.scroll_to(pos, Gtk.ListScrollFlags.NONE, None)
        GLib.idle_add(self._center, pos)

    def _center(self, pos: int):
        """Keep the selected row in the middle of the list, so you see what's coming both ways."""
        adj = self.list.get_vadjustment()
        n = self.store.get_n_items()
        if adj is None or not n or adj.get_upper() <= adj.get_page_size():
            return GLib.SOURCE_REMOVE
        row = adj.get_upper() / n  # rows are all the same height
        adj.set_value(max(0, min(adj.get_upper() - adj.get_page_size(), (pos + 0.5) * row - adj.get_page_size() / 2)))
        return GLib.SOURCE_REMOVE

    def _jump_letter(self, step: int):
        """Next/previous first letter (or year, when sorted by year)."""
        n = len(self.games)
        if not n:
            return
        key = self._group_key
        i = self.selection.get_selected()
        here = key(self.games[i])
        if step > 0:
            j = next((k for k in range(i + 1, n) if key(self.games[k]) != here), 0)
        else:
            start = i
            if i > 0 and key(self.games[i - 1]) == here:  # go to the start of this letter first
                while start > 0 and key(self.games[start - 1]) == here:
                    start -= 1
                self._select(start)
                return
            prev = key(self.games[i - 1]) if i > 0 else key(self.games[-1])
            j = i - 1 if i > 0 else n - 1
            while j > 0 and key(self.games[j - 1]) == prev:
                j -= 1
        self._select(j)

    def _group_key(self, g: Game) -> str:
        sort = self.win.settings["sort"]
        if sort == "year":
            return g.year[:4]
        if sort == "manufacturer":
            return self.win._maker(g)
        c = g.sort_key[:1].upper()
        return c if c.isalpha() else "#"

    # ---- Showing the selected game --------------------------------------------------------

    def _on_selected(self, *_):
        g = self.selected()
        if g is not None:
            self._show(g)
        else:
            self.title.set_label("No games here")
            self.meta.set_label("Press ◀ ▶ on the shoulder buttons for another collection")
            for w in (self.state, self.fav, self.cheats):
                w.set_visible(False)

    def _show(self, g: Game):
        w = self.win
        w._paint_screen(self.screen, g)
        self.title.set_label(g.title)
        bits = [b for b in (g.variant, g.year, w._maker(g) or g.manufacturer) if b]
        if g.players:
            bits.append(f"{g.players} player{'s' if g.players != 1 else ''}")
        self.meta.set_label("  ·  ".join(bits))
        state = w._effective_state(g)
        self.state.set_label(STATE_TEXT.get(state, state.upper()) if g.emulation_works else "MAME: NOT WORKING YET")
        self.state.set_css_classes(["am-badge", f"am-{state}"])
        self.state.set_visible(True)
        self.fav.set_visible(w.settings.is_favorite(g.name))
        n = len(w.settings["game_cheats"].get(g.name, {}))
        self.cheats.set_label(f"CHEATS: {n} ON")
        self.cheats.set_visible(bool(n))
        self.pos.set_label(f"{self.selection.get_selected() + 1:,} / {len(self.games):,}")
        if w.settings["online_pictures"] and not w._covered_locally(g.name):
            w.scraper.focus([g.name] + ([g.cloneof] if g.cloneof else []))

    def media_arrived(self, name: str):
        g = self.selected()
        if g and (g.name == name or g.cloneof == name):
            self.win._paint_screen(self.screen, g)

    def attract_tick(self):
        s = self.screen
        if len(s.pics) > 1:
            self.win._show_pic(s, (s.pic_i + 1) % len(s.pics))

    # ---- List rows ---------------------------------------------------------------------------

    def _row_setup(self, _f, item):
        row = Gtk.Box(spacing=12, css_classes=["am-row"])
        led = Gtk.Box(css_classes=["led"], valign=Gtk.Align.CENTER)
        title = Gtk.Label(xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END, css_classes=["am-row-title"])
        star = Gtk.Label(label="★", css_classes=["am-row-star"])
        year = Gtk.Label(css_classes=["am-row-year"])
        for w in (led, title, star, year):
            row.append(w)
        row.parts = (led, title, star, year)
        item.set_child(row)

    def _row_bind(self, _f, item):
        g: Game = item.get_item()
        led, title, star, year = item.get_child().parts
        led.set_css_classes(["led", self.win._effective_state(g)])
        title.set_label(g.title)
        star.set_visible(self.win.settings.is_favorite(g.name))
        year.set_label(g.year[:4])

    def _refresh_row(self, i: int):
        g = self.store.get_item(i)
        if g is not None:
            self.store.splice(i, 1, [g])
            self.selection.set_selected(i)

    # ---- Hints, clock, keys, mouse ----------------------------------------------------------

    def update_hints(self):
        names = " ".join(self.win.pads.names()).casefold() if self.win.pads else ""
        if not names:
            hints = HINTS_KEYS
        elif "joystick" in names and "x-box" not in names and "xbox" not in names:
            hints = HINTS_STICK  # arcade encoders call themselves "... USB Joystick"
        else:
            hints = HINTS_PAD
        child = self.hints.get_first_child()
        while child:
            nxt = child.get_next_sibling()
            self.hints.remove(child)
            child = nxt
        for key, what in hints:
            box = Gtk.Box(spacing=8)
            box.append(Gtk.Label(label=key, css_classes=["am-key"]))
            box.append(Gtk.Label(label=what, css_classes=["am-hint"]))
            self.hints.append(box)
        if self.win.pads and self.win.pads.names():
            box = Gtk.Box(spacing=8)
            box.append(Gtk.Label(label="SELECT + START", css_classes=["am-key"]))
            box.append(Gtk.Label(label="Quit game (hold)", css_classes=["am-hint"]))
            self.hints.append(box)

    def _tick_clock(self):
        self.clock.set_label(time.strftime("%H:%M"))

    def on_key(self, keyval: int, state: Gdk.ModifierType) -> bool:
        """Keys while arcade mode is showing; the window sends them all here, wherever the
        keyboard focus is (a closing menu puts it back on a hidden button)."""
        if state & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.ALT_MASK) or keyval == Gdk.KEY_F11:
            return False  # shortcuts (F11 leaves arcade mode, Ctrl+Q quits)
        action = KEYS.get(keyval)
        if action is not None:
            self.handle(action)
        return True  # swallow the rest, so typing doesn't open the hidden search bar

    def _on_list_pressed(self, _gesture, _n, x, y):
        w = self.list.pick(x, y, Gtk.PickFlags.DEFAULT)
        while w is not None and w is not self.list and not hasattr(w, "parts"):
            w = w.get_parent()
        on_row = w is not None and w is not self.list
        self._pressed_on = self.selection.get_selected() if on_row else None

    def _on_list_released(self, _gesture, _n, _x, _y):
        before = self._pressed_on
        self._pressed_on = None

        def check():  # after the list has handled the click and moved the selection
            if before is not None and self.selection.get_selected() == before:
                self.handle("accept")
            return GLib.SOURCE_REMOVE

        GLib.idle_add(check)

    def _on_motion(self, _ctl, x, y):
        if self._last_motion is not None and abs(x - self._last_motion[0]) + abs(y - self._last_motion[1]) < 3:
            return
        self._last_motion = (x, y)
        self.set_cursor(None)
        if self._cursor_timeout:
            GLib.source_remove(self._cursor_timeout)

        def hide():
            self._cursor_timeout = 0
            self.set_cursor_from_name("none")
            return GLib.SOURCE_REMOVE

        self._cursor_timeout = GLib.timeout_add_seconds(3, hide)
