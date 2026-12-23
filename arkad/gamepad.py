"""Gamepads and arcade sticks, read straight from Linux's input devices (no extra libraries).

GNOME gives the logged-in user read access to game controllers (udev's ``uaccess`` tag on
``ID_INPUT_JOYSTICK`` devices), so Arkad can read ``/dev/input/event*`` itself. Devices are
picked up when they're plugged in and dropped when they go away.

Everything a controller does is turned into a few actions:

    up, down, left, right   d-pad, hat or left stick (repeats while held)
    accept   A / south / first button          back     B / east / second button
    favorite Y / north / third button          random   X / west / fourth button
    prev     LB (left shoulder)                next     RB (right shoulder)
    page_up  LT (left trigger button)          page_down RT (right trigger button)
    select, start, guide
    quit_game  Select and Start held together for a second

Generic joysticks and arcade encoders without gamepad buttons use their buttons in order:
1 accept, 2 back, 3 favorite, 4 random, 5 prev, 6 next, 7 page_up, 8 page_down, 9 select,
10 start.
"""

from __future__ import annotations

import errno
import fcntl
import os
import struct
from pathlib import Path
from typing import Callable

from gi.repository import Gio, GLib

EV_KEY, EV_ABS = 0x01, 0x03
ABS_X, ABS_Y, ABS_HAT0X, ABS_HAT0Y = 0x00, 0x01, 0x10, 0x11

_EVENT = struct.Struct("llHHi")  # struct input_event on 64-bit Linux
_ABSINFO = struct.Struct("iiiiii")  # value, minimum, maximum, fuzz, flat, resolution

BUTTONS = {
    0x130: "accept",    # BTN_SOUTH (A)
    0x131: "back",      # BTN_EAST (B)
    0x133: "favorite",  # BTN_NORTH (Y on Xbox-style pads)
    0x134: "random",    # BTN_WEST (X on Xbox-style pads)
    0x136: "prev",      # BTN_TL
    0x137: "next",      # BTN_TR
    0x138: "page_up",   # BTN_TL2
    0x139: "page_down", # BTN_TR2
    0x13A: "select",    # BTN_SELECT
    0x13B: "start",     # BTN_START
    0x13C: "guide",     # BTN_MODE
    0x220: "up", 0x221: "down", 0x222: "left", 0x223: "right",  # BTN_DPAD_*
}
# BTN_TRIGGER..BTN_BASE6: plain joysticks and arcade encoders, in button order.
JOYSTICK_BUTTONS = ["accept", "back", "favorite", "random", "prev", "next", "page_up", "page_down", "select", "start"]
DIRECTIONS = ("up", "down", "left", "right")
REPEAT_FIRST, REPEAT_NEXT, REPEAT_FAST = 380, 110, 55  # ms
QUIT_HOLD = 1000  # ms that Select + Start must be held to quit a game


def _ioc_read(nr: int, size: int) -> int:
    return (2 << 30) | (size << 16) | (ord("E") << 8) | nr


def _is_controller(node: str) -> bool:
    """A joystick or gamepad according to udev (falls back to "has joystick buttons")."""
    try:
        minor = os.minor(os.stat(node).st_rdev)
        data = Path(f"/run/udev/data/c13:{minor}").read_text()
        return "E:ID_INPUT_JOYSTICK=1" in data
    except OSError:
        pass
    try:
        fd = os.open(node, os.O_RDONLY | os.O_NONBLOCK)
    except OSError:
        return False
    try:
        bits = bytearray(96)
        fcntl.ioctl(fd, _ioc_read(0x20 + EV_KEY, len(bits)), bits)
        return any(bits[code // 8] & (1 << (code % 8)) for code in range(0x120, 0x140))
    except OSError:
        return False
    finally:
        os.close(fd)


class _Device:
    def __init__(self, node: str, fd: int):
        self.node = node
        self.fd = fd
        self.name = node
        try:
            buf = bytearray(256)
            fcntl.ioctl(fd, _ioc_read(0x06, len(buf)), buf)  # EVIOCGNAME
            self.name = buf.split(b"\0", 1)[0].decode("utf-8", "replace") or node
        except OSError:
            pass
        self.axes: dict[int, tuple[int, int]] = {}  # code -> (center, threshold)
        for code in (ABS_X, ABS_Y):
            try:
                buf = bytearray(_ABSINFO.size)
                fcntl.ioctl(fd, _ioc_read(0x40 + code, len(buf)), buf)  # EVIOCGABS
                _value, lo, hi, *_ = _ABSINFO.unpack(buf)
                if hi > lo:
                    self.axes[code] = ((lo + hi) // 2, max(1, (hi - lo) * 3 // 10))
            except OSError:
                pass
        self.watch = 0
        self.dirs = {"stick": set(), "hat": set(), "dpad": set()}  # which source holds which direction
        self.pressed: set[str] = set()


class Gamepads:
    """Watches all controllers and calls ``on_action(action)`` on the GLib main loop."""

    def __init__(self, on_action: Callable[[str], None], on_change: Callable[[], None] | None = None):
        self.on_action = on_action
        self.on_change = on_change or (lambda: None)
        self.devices: dict[str, _Device] = {}
        self._held: str | None = None  # direction being repeated
        self._repeat = 0
        self._repeats = 0
        self._quit_timer = 0
        self._monitor: Gio.FileMonitor | None = None

    # ---- Devices ---------------------------------------------------------------------

    def start(self):
        try:
            self._monitor = Gio.File.new_for_path("/dev/input").monitor_directory(Gio.FileMonitorFlags.NONE, None)
            self._monitor.connect("changed", self._on_dev_changed)
        except GLib.Error:
            self._monitor = None
        for node in sorted(Path("/dev/input").glob("event*")):
            self._try_open(str(node))
        return self

    def names(self) -> list[str]:
        return [d.name for d in self.devices.values()]

    def _on_dev_changed(self, _mon, file, _other, event):
        node = file.get_path()
        if not node or not Path(node).name.startswith("event"):
            return
        if event == Gio.FileMonitorEvent.CREATED:
            # udev sets the permissions a moment after the node appears
            GLib.timeout_add(700, lambda: (self._try_open(node), GLib.SOURCE_REMOVE)[1])
        elif event == Gio.FileMonitorEvent.DELETED:
            self._close(node)

    def _try_open(self, node: str):
        if node in self.devices or not _is_controller(node):
            return
        try:
            fd = os.open(node, os.O_RDONLY | os.O_NONBLOCK)
        except OSError:
            return  # not ours to read
        dev = _Device(node, fd)
        dev.watch = GLib.unix_fd_add_full(GLib.PRIORITY_DEFAULT, fd, GLib.IOCondition.IN | GLib.IOCondition.HUP
                                          | GLib.IOCondition.ERR, self._on_readable, dev)
        self.devices[node] = dev
        self.on_change()

    def _close(self, node: str):
        dev = self.devices.pop(node, None)
        if not dev:
            return
        if dev.watch:
            GLib.source_remove(dev.watch)
        try:
            os.close(dev.fd)
        except OSError:
            pass
        if self._held and not self._any_holds(self._held):
            self._stop_repeat()
        self.on_change()

    # ---- Events ----------------------------------------------------------------------

    def _on_readable(self, fd, cond, dev: _Device):
        if cond & (GLib.IOCondition.HUP | GLib.IOCondition.ERR):
            dev.watch = 0
            self._close(dev.node)
            return GLib.SOURCE_REMOVE
        try:
            data = os.read(fd, _EVENT.size * 64)
        except OSError as e:
            if e.errno == errno.EAGAIN:
                return GLib.SOURCE_CONTINUE
            dev.watch = 0
            self._close(dev.node)
            return GLib.SOURCE_REMOVE
        for off in range(0, len(data) - _EVENT.size + 1, _EVENT.size):
            _s, _us, etype, code, value = _EVENT.unpack_from(data, off)
            if etype == EV_KEY:
                self._key(dev, code, value)
            elif etype == EV_ABS:
                self._abs(dev, code, value)
        return GLib.SOURCE_CONTINUE

    def _key(self, dev: _Device, code: int, value: int):
        action = BUTTONS.get(code)
        if action is None and 0x120 <= code < 0x120 + len(JOYSTICK_BUTTONS):
            action = JOYSTICK_BUTTONS[code - 0x120]
        if action is None or value == 2:  # value 2 is the kernel's own key repeat
            return
        if action in DIRECTIONS:
            self._direction(dev, "dpad", {action} if value else set())
            return
        if value:
            dev.pressed.add(action)
            self.on_action(action)
        else:
            dev.pressed.discard(action)
        self._check_quit_combo()

    def _abs(self, dev: _Device, code: int, value: int):
        if code in (ABS_HAT0X, ABS_HAT0Y):
            axis = ("left", "right") if code == ABS_HAT0X else ("up", "down")
            keep = {d for d in dev.dirs["hat"] if d not in axis}
            if value:
                keep.add(axis[0] if value < 0 else axis[1])
            self._direction(dev, "hat", keep)
        elif code in dev.axes:
            center, threshold = dev.axes[code]
            axis = ("left", "right") if code == ABS_X else ("up", "down")
            keep = {d for d in dev.dirs["stick"] if d not in axis}
            if value <= center - threshold:
                keep.add(axis[0])
            elif value >= center + threshold:
                keep.add(axis[1])
            self._direction(dev, "stick", keep)

    def _direction(self, dev: _Device, source: str, now: set[str]):
        before = dev.dirs[source]
        dev.dirs[source] = now
        for d in now - before:
            self._start_repeat(d)
        if self._held and not self._any_holds(self._held):
            self._stop_repeat()

    def _any_holds(self, direction: str) -> bool:
        return any(direction in dirs for dev in self.devices.values() for dirs in dev.dirs.values())

    # ---- Repeat while held -----------------------------------------------------------

    def _start_repeat(self, direction: str):
        self._stop_repeat()
        self._held = direction
        self._repeats = 0
        self.on_action(direction)
        self._repeat = GLib.timeout_add(REPEAT_FIRST, self._tick)

    def _tick(self):
        if not self._held:
            self._repeat = 0
            return GLib.SOURCE_REMOVE
        self.on_action(self._held)
        self._repeats += 1
        self._repeat = GLib.timeout_add(REPEAT_FAST if self._repeats > 8 else REPEAT_NEXT, self._tick)
        return GLib.SOURCE_REMOVE

    def _stop_repeat(self):
        self._held = None
        if self._repeat:
            GLib.source_remove(self._repeat)
            self._repeat = 0

    # ---- Select + Start: quit the running game ---------------------------------------

    def _check_quit_combo(self):
        both = any({"select", "start"} <= dev.pressed for dev in self.devices.values())
        if both and not self._quit_timer:
            self._quit_timer = GLib.timeout_add(QUIT_HOLD, self._quit_fire)
        elif not both and self._quit_timer:
            GLib.source_remove(self._quit_timer)
            self._quit_timer = 0

    def _quit_fire(self):
        self._quit_timer = 0
        if any({"select", "start"} <= dev.pressed for dev in self.devices.values()):
            self.on_action("quit_game")
        return GLib.SOURCE_REMOVE
