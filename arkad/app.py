"""Application entry point."""

from __future__ import annotations

import sys
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, Gtk  # noqa: E402

from .config import APP_ID, VERSION  # noqa: E402

HERE = Path(__file__).resolve().parent


class ArkadApp(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        self.window = None

    def do_startup(self):
        Adw.Application.do_startup(self)
        display = Gdk.Display.get_default()
        css = Gtk.CssProvider()
        css.load_from_path(str(HERE / "style.css"))
        Gtk.StyleContext.add_provider_for_display(display, css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        # Running from a source checkout: make the app icon findable.
        icons = HERE.parent / "data" / "icons"
        if icons.is_dir():
            Gtk.IconTheme.get_for_display(display).add_search_path(str(icons))

        about = Gio.SimpleAction.new("about", None)
        about.connect("activate", self._about)
        self.add_action(about)
        quit_ = Gio.SimpleAction.new("quit", None)
        quit_.connect("activate", lambda *_: self.quit())
        self.add_action(quit_)
        self.set_accels_for_action("app.quit", ["<primary>q"])
        self.set_accels_for_action("window.close", ["<primary>w"])

    def do_activate(self):
        from .window import ArkadWindow

        if not self.window:
            self.window = ArkadWindow(self)
        self.window.present()

    def _about(self, *_):
        from . import localpics
        from .scraper import SOURCE_NAME, SOURCE_URL

        about = Adw.AboutDialog(
            application_name="Arkad",
            application_icon=APP_ID,
            version=VERSION,
            comments="A retro arcade launcher for MAME",
            license_type=Gtk.License.GPL_3_0,
            developer_name="Arkad contributors",
        )
        about.add_credit_section("Game Pictures", [f"{localpics.SOURCE_NAME} by AntoPISA {localpics.SOURCE_URL}",
                                                   f"{SOURCE_NAME} {SOURCE_URL}"])
        about.add_legal_section(
            "Game Pictures",
            "All game names and images are the property of their respective owners. "
            f"Pictures come from titles and snaps folders you fill yourself (for example from {localpics.SOURCE_NAME}), "
            f"or are fetched from {SOURCE_NAME}, "
            "for personal, informational use and stored only on this computer.",
            Gtk.License.UNKNOWN, None,
        )
        about.present(self.window)


def main() -> int:
    return ArkadApp().run(sys.argv)
