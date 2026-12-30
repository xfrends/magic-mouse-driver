#!/usr/bin/env python3
"""magic-mouse-driver: macOS-like smooth scrolling for the Apple Magic Mouse on Linux.

Userspace driver. It grabs the evdev node that the kernel's hid-magicmouse
module exposes, reads the raw multitouch surface data, and re-publishes the
mouse through a uinput virtual device with:

  * high-resolution vertical AND horizontal scrolling (REL_*_HI_RES)
  * velocity-based acceleration
  * momentum (inertia) after the finger lifts
  * soft axis locking, resting-finger and click rejection

Pointer motion and buttons are forwarded untouched. Pure stdlib, no root
needed as long as the user may read /dev/input/event* and write /dev/uinput.
"""

__version__ = "0.5.0"

import argparse
import errno
import fcntl
import glob
import logging
import math
import os
import select
import signal
import struct
import subprocess
import sys
import time
import tomllib
from collections import deque
from dataclasses import dataclass, fields

log = logging.getLogger("magic-mouse-driver")

# --- linux/input-event-codes.h -------------------------------------------
EV_SYN, EV_KEY, EV_REL, EV_ABS = 0, 1, 2, 3
SYN_REPORT, SYN_DROPPED = 0, 3
REL_X, REL_Y, REL_HWHEEL, REL_WHEEL = 0, 1, 6, 8
REL_WHEEL_HI_RES, REL_HWHEEL_HI_RES = 11, 12
BTN_LEFT, BTN_RIGHT, BTN_MIDDLE, BTN_SIDE, BTN_EXTRA = 0x110, 0x111, 0x112, 0x113, 0x114
ABS_MT_SLOT, ABS_MT_POSITION_X, ABS_MT_POSITION_Y, ABS_MT_TRACKING_ID = 0x2F, 0x35, 0x36, 0x39
BUS_VIRTUAL = 0x06
CLOCK_MONOTONIC = 1

EVENT = struct.Struct("llHHi")  # struct input_event on 64-bit


def _ioc(direction, typ, nr, size):
    return (direction << 30) | (size << 16) | (ord(typ) << 8) | nr


_IOC_WRITE, _IOC_READ = 1, 2
EVIOCGID = _ioc(_IOC_READ, "E", 0x02, 8)
EVIOCGRAB = _ioc(_IOC_WRITE, "E", 0x90, 4)
EVIOCSCLOCKID = _ioc(_IOC_WRITE, "E", 0xA0, 4)
UI_DEV_CREATE = _ioc(0, "U", 1, 0)
UI_DEV_DESTROY = _ioc(0, "U", 2, 0)
UI_DEV_SETUP = _ioc(_IOC_WRITE, "U", 3, 92)
UI_SET_EVBIT = _ioc(_IOC_WRITE, "U", 100, 4)
UI_SET_KEYBIT = _ioc(_IOC_WRITE, "U", 101, 4)
UI_SET_RELBIT = _ioc(_IOC_WRITE, "U", 102, 4)
UI_SET_ABSBIT = _ioc(_IOC_WRITE, "U", 103, 4)
UI_ABS_SETUP = _ioc(_IOC_WRITE, "U", 4, 28)


def EVIOCGBIT(ev, length):
    return _ioc(_IOC_READ, "E", 0x20 + ev, length)


APPLE_VENDOR = 0x004C
MAGIC_MOUSE_PRODUCTS = {0x030D, 0x0269, 0x0323}  # MM1, MM2, MM2 USB-C
VIRTUAL_NAME = "Magic Mouse (magic-mouse-driver)"
FORWARD_BUTTONS = (BTN_LEFT, BTN_RIGHT, BTN_MIDDLE, BTN_SIDE, BTN_EXTRA)

DEFAULT_CONFIG = os.path.join(
    os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config")),
    "magic-mouse-driver",
    "config.toml",
)


# --- configuration ---------------------------------------------------------
@dataclass
class Config:
    # Surface units are the raw touch coordinates (~37 units per mm).
    speed: float = 0.5               # hi-res wheel units per surface unit (120 = one wheel notch)
    horizontal_speed: float = 1.0    # extra multiplier for the horizontal axis
    invert_x: bool = False
    invert_y: bool = False

    acceleration: float = 1.0        # 0 disables acceleration
    accel_threshold: float = 400.0   # finger speed (units/s) where acceleration starts
    accel_scale: float = 1500.0      # units/s of extra finger speed per +1x gain
    max_acceleration: float = 3.5    # cap on the gain multiplier

    start_threshold: float = 20.0    # travel before a touch starts scrolling
    rest_reanchor: float = 0.25      # s; a resting finger's drift is forgotten after this
    touch_min_age: float = 0.04      # s; a touch younger than this can't start a scroll
    motion_block: float = 25.0       # pointer travel (counts, ~80 ms window) that blocks scroll start
    # Touches that land outside [zone_left, zone_right] (x, surface units) are the
    # thumb / ring finger gripping the sides and never scroll.
    zone_left: float = -600.0
    zone_right: float = 950.0

    axis_lock: bool = True
    axis_lock_distance: float = 50.0   # travel used to decide the axis
    axis_lock_ratio: float = 1.4       # dominant/other ratio needed to lock (below = diagonal)
    axis_unlock_distance: float = 80.0  # cross-axis travel that releases the lock

    inertia: bool = True
    inertia_time: float = 0.35           # s; decay time constant (bigger = glides longer)
    inertia_min_velocity: float = 400.0  # hi-res units/s needed to start gliding
    inertia_max_velocity: float = 8000.0
    inertia_stop_velocity: float = 30.0
    inertia_rate: float = 120.0          # Hz
    velocity_window: float = 0.04        # s of motion used to measure the flick
    lift_timeout: float = 0.06           # s; finger must lift this soon after moving

    # Two-finger horizontal swipe -> key combo (default: GNOME workspace switch).
    swipe: bool = True
    swipe_distance: float = 250.0        # travel (units) both fingers must cover
    swipe_left: str = "super+pagedown"   # fingers move left  -> workspace on the right
    swipe_right: str = "super+pageup"    # fingers move right -> workspace on the left

    # Double tap (without clicking), one or two fingers -> action; empty = off.
    double_tap_one: str = "super+alt+8"  # GNOME's magnifier: zoom in at the pointer, or back out
    double_tap_two: str = "super"        # GNOME's overview of all windows
    double_tap_gap: float = 0.35         # s; longest pause between the two taps
    zoom_timeout: float = 5.0            # s without moving, clicking or scrolling until the zoom ends; 0 = never

    # While another device is being controlled: go to the next one, then back here.
    # "remote:next" and "remote:local" also work as swipe and double tap actions.
    remote_shortcut: str = "super+ctrl+m"

    device: str = ""                 # force an event node, e.g. /dev/input/event18


def load_config(path):
    cfg = Config()
    try:
        with open(path, "rb") as f:
            data = tomllib.load(f)
    except FileNotFoundError:
        return cfg
    except (OSError, tomllib.TOMLDecodeError) as e:
        log.error("config %s ignored: %s", path, e)
        return cfg
    known = {f.name: f.type for f in fields(Config)}
    for key, value in data.items():
        if key not in known:
            log.warning("config: unknown key %r", key)
            continue
        default = getattr(cfg, key)
        if isinstance(default, bool):
            ok = isinstance(value, bool)
        elif isinstance(default, float):
            ok = isinstance(value, (int, float)) and not isinstance(value, bool)
            value = float(value) if ok else value
        else:
            ok = isinstance(value, str)
        if not ok:
            log.warning("config: bad value for %r, using default", key)
            continue
        setattr(cfg, key, value)
    return cfg


def format_value(value):
    """A Config value as a TOML literal."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return repr(round(value, 6))
    s = str(value).replace("\\", "\\\\").replace('"', '\\"')
    return '"' + "".join(c if c >= " " else f"\\u{ord(c):04x}" for c in s) + '"'


def _split_comment(rest):
    """Split 'value   # comment' at the first '#' outside a string."""
    quote = None
    escaped = False
    for i, c in enumerate(rest):
        if quote:
            if escaped:
                escaped = False
            elif c == "\\" and quote == '"':
                escaped = True
            elif c == quote:
                quote = None
        elif c in "\"'":
            quote = c
        elif c == "#":
            return rest[:i], rest[i:]
    return rest, ""


def render_config(text, cfg):
    """Rewrite the values of an existing config.toml text to match cfg.

    Comments, ordering and layout are kept; keys missing from the text are
    appended at the end, and unknown keys are left alone.
    """
    values = {f.name: getattr(cfg, f.name) for f in fields(Config)}
    seen = set()
    out = []
    for line in text.splitlines():
        stripped = line.lstrip()
        key, sep, rest = stripped.partition("=")
        key = key.strip()
        if sep and key in values and not stripped.startswith("#"):
            seen.add(key)
            value, comment = _split_comment(rest)
            head = line[: len(line) - len(stripped)] + stripped[: stripped.index("=") + 1]
            head += rest[: len(rest) - len(rest.lstrip())] + format_value(values[key])
            if comment:
                column = len(line) - len(comment)
                head = head.ljust(column - 1) + " " + comment
            line = head
        out.append(line)
    missing = [k for k in values if k not in seen]
    if missing:
        if out and out[-1].strip():
            out.append("")
        out.extend(f"{k} = {format_value(values[k])}" for k in missing)
    return "\n".join(out) + "\n"


def save_config(path, cfg, template=None):
    """Write cfg to path, keeping the existing file's comments (or template's)."""
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except FileNotFoundError:
        text = template or ""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(render_config(text, cfg))
    os.replace(tmp, path)


# --- scroll engine (pure logic, no I/O) --------------------------------------
class Touch:
    __slots__ = ("x", "y", "px", "py", "ax", "ay", "at", "t0", "active", "grip", "spent", "x0", "y0", "tap")

    def __init__(self):
        self.x = self.y = self.px = self.py = None
        self.ax = self.ay = self.at = self.t0 = 0.0
        self.active = self.grip = self.spent = False
        self.x0 = self.y0 = 0.0
        self.tap = True      # could still turn out to be a tap

    def anchor(self, t):
        self.ax, self.ay, self.at = self.x, self.y, t


TAP_TIME = 0.2      # s; a finger that stays down longer isn't tapping
TAP_TRAVEL = 40.0   # surface units a tapping finger may slide
TAP_SPREAD = 300.0  # surface units between the two taps
TAP_QUIET = 0.3     # s without taps around a click


class DoubleTap:
    """Recognises two quick light taps in the same place, with one or two fingers."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.fired = 0          # number of fingers once it happens; consumer clears it
        self.lifted = []        # touches that ended since the last frame
        self.group = []         # fingers of the tap that is going on
        self.open = self.spoiled = False
        self.previous = None    # (fingers, x, time) of a finished first tap
        self.quiet_until = 0.0

    def frame(self, t, touches, gap, disturbed):
        lifted, self.lifted = self.lifted, []
        for touch in [*touches, *lifted]:
            # A gripping finger is no tap, and a finger already found to be
            # resting doesn't get in the way of others that tap.
            if touch.px is None or touch.grip or not touch.tap:
                continue
            if not self.open:
                self.open, self.spoiled, self.group = True, False, []
            if (touch.active or touch.spent or t - touch.t0 > TAP_TIME
                    or math.hypot(touch.px - touch.x0, touch.py - touch.y0) > TAP_TRAVEL):
                touch.tap = False
                self.spoiled = True
        for touch in lifted:
            if touch.px is not None and not touch.grip and touch.tap:
                self.group.append(touch)
        waiting = any(tc.tap and not tc.grip and tc.px is not None for tc in touches)
        if disturbed:
            self.quiet_until = t + TAP_QUIET
        if t < self.quiet_until:
            self.previous = None
            self.spoiled = True
        if not self.open or waiting:
            return
        self.open = False
        if self.spoiled or len(self.group) not in (1, 2):
            self.previous = None
            return
        fingers = len(self.group)
        x = sum(tc.x0 for tc in self.group) / fingers
        start = min(tc.t0 for tc in self.group)
        before, self.previous = self.previous, (fingers, x, t)
        if before and before[0] == fingers and start - before[2] <= gap and abs(x - before[1]) <= TAP_SPREAD:
            self.fired = fingers
            self.previous = None   # a third tap starts over


class ScrollEngine:
    """Turns multitouch frames into (vertical, horizontal) hi-res wheel deltas.

    Positive vertical = wheel "up" (same sign convention as the kernel driver,
    so the desktop's natural-scroll setting keeps working as expected).
    """

    def __init__(self, cfg):
        self.cfg = cfg
        self.touches = {}
        self.slot = 0
        self.buttons_down = False
        self.inertia = None  # [v_vertical, v_horizontal, last_tick_time]
        self.swipe = None    # "left" / "right" once a two-finger swipe fires; consumer clears it
        self.taps = DoubleTap()
        self._clicked = False
        self._new_touch = False
        self._lifted = False
        self._in_gesture = False
        self._samples = deque()
        self._speed = None
        self._last_t = 0.0
        self._gesture_t0 = 0.0
        self._axis = "pending"
        self._acc_x = self._acc_y = self._cross = 0.0
        self._motion = 0.0
        self._motion_t = 0.0
        self._held_h = 0.0

    def pointer_motion(self, value):
        """Feed REL_X/REL_Y. A mouse being moved is gripped, not scrolled."""
        self._motion += abs(value)

    def reset(self):
        self.touches.clear()
        self.taps.reset()
        self.inertia = None
        self._in_gesture = False
        self._new_touch = self._lifted = False

    def set_buttons_down(self, down):
        self.buttons_down = down
        self._clicked = True
        if down:
            self.inertia = None

    def abs_event(self, code, value):
        if code == ABS_MT_SLOT:
            self.slot = value
        elif code == ABS_MT_TRACKING_ID:
            if value < 0:
                touch = self.touches.pop(self.slot, None)
                if touch is not None:
                    self._lifted = self._lifted or touch.active
                    self.taps.lifted.append(touch)
            else:
                self.touches[self.slot] = Touch()
                self._new_touch = True
        elif code == ABS_MT_POSITION_X:
            self._touch().x = value
        elif code == ABS_MT_POSITION_Y:
            self._touch().y = value

    def _touch(self):
        touch = self.touches.get(self.slot)
        if touch is None:  # touch that predates us (startup / SYN_DROPPED)
            touch = self.touches[self.slot] = Touch()
        return touch

    def frame(self, t):
        """Call on every SYN_REPORT. Returns (vertical, horizontal) deltas."""
        cfg = self.cfg
        stopped_glide = self._new_touch and self.inertia is not None
        if self._new_touch:
            self._new_touch = False
            self.inertia = None  # touching the surface stops the glide
        self._motion *= math.exp(-min(max(t - self._motion_t, 0.0), 1.0) / 0.08)
        self._motion_t = t
        moving = self._motion > cfg.motion_block

        best = -1.0
        sx = sy = 0.0
        for touch in self.touches.values():
            x, y = touch.x, touch.y
            if x is None or y is None:
                continue
            if touch.px is None:
                touch.px, touch.py = touch.x0, touch.y0 = x, y
                touch.t0 = t
                touch.grip = not cfg.zone_left <= x <= cfg.zone_right
                touch.anchor(t)
                continue
            dx, dy = x - touch.px, y - touch.py
            touch.px, touch.py = x, y
            if self.buttons_down:  # clicking / dragging: never scroll
                touch.active = False
                touch.anchor(t)
                continue
            if not touch.active:
                if touch.grip or touch.spent:
                    pass
                elif moving:
                    touch.anchor(t)
                elif t - touch.t0 < cfg.touch_min_age:
                    pass
                elif math.hypot(x - touch.ax, y - touch.ay) >= cfg.start_threshold:
                    touch.active = True
                elif t - touch.at >= cfg.rest_reanchor:
                    touch.anchor(t)
                continue
            m = dx * dx + dy * dy
            if m > best:  # the fastest finger drives; resting ones don't dilute
                best, sx, sy = m, dx, dy

        self.taps.frame(t, self.touches.values(), cfg.double_tap_gap,
                        moving or self.buttons_down or self._clicked or stopped_glide)
        self._clicked = False

        lifted, self._lifted = self._lifted, False
        if best >= 0 and cfg.swipe and self._swiping():
            self._in_gesture = False  # two fingers going sideways: a swipe, not a scroll
            self._held_h = 0.0
            return 0.0, 0.0
        if best < 0:
            if self._in_gesture and not any(tc.active for tc in self.touches.values()):
                self._in_gesture = False
                held, self._held_h = self._held_h, 0.0
                if lifted and not self.buttons_down:
                    self._start_inertia(t)
                return 0.0, held
            return 0.0, 0.0

        if not self._in_gesture:
            self._in_gesture = True
            self._samples.clear()
            self._speed = None
            self._last_t = t - 0.011
            self._gesture_t0 = t - 0.011
            self._axis = "pending" if cfg.axis_lock else "free"
            self._acc_x = self._acc_y = self._cross = 0.0
            self._held_h = 0.0
        self.inertia = None

        dx, dy = self._axis_lock(sx, sy)
        dt = min(max(t - self._last_t, 0.004), 0.05)
        self._last_t = t
        speed = math.hypot(dx, dy) / dt
        self._speed = speed if self._speed is None else self._speed + 0.5 * (speed - self._speed)
        gain = self._gain(self._speed)
        v = -dy * gain * (-1.0 if cfg.invert_y else 1.0)
        h = dx * gain * cfg.horizontal_speed * (-1.0 if cfg.invert_x else 1.0)

        self._samples.append((t, v, h))
        while self._samples and self._samples[0][0] < t - 0.3:
            self._samples.popleft()
        if cfg.swipe:
            # Hold back the first moments of sideways scroll: the second finger
            # of a swipe usually lands a few frames after the first.
            if t - self._gesture_t0 < 0.08:
                self._held_h += h
                h = 0.0
            elif self._held_h:
                h += self._held_h
                self._held_h = 0.0
        return v, h

    def _swiping(self):
        """True while 2+ fingers travel sideways together; fires self.swipe once."""
        moved = []
        for touch in self.touches.values():
            if touch.spent or touch.px is None:
                continue
            # A swiping finger often lands on the side edge like a grip does, so
            # edge touches count too once they have clearly travelled.
            if touch.active or (touch.grip and abs(touch.x - touch.ax) >= 40.0):
                dx, dy = touch.x - touch.ax, touch.y - touch.ay
                if abs(dx) >= 1.5 * abs(dy):
                    moved.append(dx)
        right = [d for d in moved if d > 0]
        left = [-d for d in moved if d < 0]
        group = right if len(right) >= len(left) else left
        if len(group) < 2:
            return False
        if min(group) >= self.cfg.swipe_distance:
            self.swipe = "right" if group is right else "left"
            for touch in self.touches.values():  # one swipe per touch-down
                touch.spent, touch.active = True, False
        return True

    def _gain(self, speed):
        cfg = self.cfg
        factor = 1.0 + cfg.acceleration * max(0.0, speed - cfg.accel_threshold) / cfg.accel_scale
        return cfg.speed * min(factor, max(cfg.max_acceleration, 1.0))

    def _axis_lock(self, dx, dy):
        cfg = self.cfg
        if self._axis == "free":
            return dx, dy
        if self._axis == "pending":
            self._acc_x += dx
            self._acc_y += dy
            ax, ay = abs(self._acc_x), abs(self._acc_y)
            vertical = ay >= ax
            if max(ax, ay) >= cfg.axis_lock_distance:
                if max(ax, ay) >= cfg.axis_lock_ratio * min(ax, ay):
                    self._axis = "v" if vertical else "h"
                else:
                    self._axis = "free"
                    return dx, dy
            return (0.0, dy) if vertical else (dx, 0.0)
        main, cross = (dy, dx) if self._axis == "v" else (dx, dy)
        self._cross = max(0.0, self._cross + abs(cross) - 0.7 * abs(main))
        if self._cross >= cfg.axis_unlock_distance:
            self._axis = "free"
            return dx, dy
        return (0.0, dy) if self._axis == "v" else (dx, 0.0)

    def _start_inertia(self, t):
        cfg = self.cfg
        if not cfg.inertia or not self._samples:
            return
        t_last = self._samples[-1][0]
        if t - t_last > cfg.lift_timeout:
            return  # finger paused before lifting: no glide
        t0 = t_last - cfg.velocity_window
        sv = sum(s[1] for s in self._samples if s[0] > t0)
        sh = sum(s[2] for s in self._samples if s[0] > t0)
        span = max(min(cfg.velocity_window, t_last - self._gesture_t0), 0.02)
        vv, vh = sv / span, sh / span
        speed = math.hypot(vv, vh)
        if speed < cfg.inertia_min_velocity:
            return
        if speed > cfg.inertia_max_velocity:
            k = cfg.inertia_max_velocity / speed
            vv, vh = vv * k, vh * k
        self.inertia = [vv, vh, t]

    def tick(self, now):
        """Advance the glide. Returns (vertical, horizontal) deltas."""
        if self.inertia is None:
            return 0.0, 0.0
        vv, vh, last = self.inertia
        dt = min(max(now - last, 0.0), 0.1)
        tau = max(self.cfg.inertia_time, 0.01)
        decay = math.exp(-dt / tau)
        travel = tau * (1.0 - decay)  # exact integral of the exponential decay
        dv, dh = vv * travel, vh * travel
        vv, vh = vv * decay, vh * decay
        if math.hypot(vv, vh) < self.cfg.inertia_stop_velocity:
            self.inertia = None
        else:
            self.inertia = [vv, vh, now]
        return dv, dh


# --- uinput virtual mouse ----------------------------------------------------
class VirtualMouse:
    def __init__(self):
        self.fd = os.open("/dev/uinput", os.O_WRONLY | os.O_NONBLOCK)
        fcntl.ioctl(self.fd, UI_SET_EVBIT, EV_KEY)
        fcntl.ioctl(self.fd, UI_SET_EVBIT, EV_REL)
        for code in FORWARD_BUTTONS:
            fcntl.ioctl(self.fd, UI_SET_KEYBIT, code)
        for code in (REL_X, REL_Y, REL_WHEEL, REL_HWHEEL, REL_WHEEL_HI_RES, REL_HWHEEL_HI_RES):
            fcntl.ioctl(self.fd, UI_SET_RELBIT, code)
        setup = struct.pack("HHHH80sI", BUS_VIRTUAL, 0x1209, 0x4D4D, 1, VIRTUAL_NAME.encode(), 0)
        fcntl.ioctl(self.fd, UI_DEV_SETUP, setup)
        fcntl.ioctl(self.fd, UI_DEV_CREATE)
        self._buf = bytearray()
        self._rem = [0.0, 0.0]   # fractional hi-res remainder (v, h)
        self._notch = [0, 0]     # hi-res units not yet turned into a full notch
        self.down = set()

    def emit(self, typ, code, value):
        self._buf += EVENT.pack(0, 0, typ, code, value)

    def key(self, code, value):
        if code not in FORWARD_BUTTONS:
            return
        (self.down.add if value else self.down.discard)(code)
        self.emit(EV_KEY, code, value)

    def scroll(self, v, h):
        for i, (delta, hi, lo) in enumerate(
            ((v, REL_WHEEL_HI_RES, REL_WHEEL), (h, REL_HWHEEL_HI_RES, REL_HWHEEL))
        ):
            if not delta:
                continue
            self._rem[i] += delta
            units = int(self._rem[i])
            if not units:
                continue
            self._rem[i] -= units
            self.emit(EV_REL, hi, units)
            self._notch[i] += units
            notches = int(self._notch[i] / 120)
            if notches:
                self._notch[i] -= notches * 120
                self.emit(EV_REL, lo, notches)

    def syn(self):
        if not self._buf:
            return
        self._buf += EVENT.pack(0, 0, EV_SYN, SYN_REPORT, 0)
        try:
            os.write(self.fd, self._buf)
        except BlockingIOError:
            pass
        self._buf.clear()

    def release_all(self):
        for code in list(self.down):
            self.key(code, 0)
        self.syn()

    def close(self):
        try:
            fcntl.ioctl(self.fd, UI_DEV_DESTROY)
        except OSError:
            pass
        os.close(self.fd)


KEY_CODES = {
    "super": 125, "meta": 125, "ctrl": 29, "control": 29, "alt": 56, "shift": 42,
    "pageup": 104, "pagedown": 109, "left": 105, "right": 106, "up": 103, "down": 108,
    "home": 102, "end": 107, "tab": 15, "esc": 1, "space": 57, "enter": 28,
    "leftbracket": 26, "rightbracket": 27, "back": 158, "forward": 159,
    **{f"f{i}": c for i, c in zip(range(1, 13), (59, 60, 61, 62, 63, 64, 65, 66, 67, 68, 87, 88))},
    **{ch: c for ch, c in zip("qwertyuiop", range(16, 26))},
    **{ch: c for ch, c in zip("asdfghjkl", range(30, 39))},
    **{ch: c for ch, c in zip("zxcvbnm", range(44, 51))},
    **{ch: c for ch, c in zip("1234567890", range(2, 12))},
}


def parse_combo(combo):
    """Key codes of a combo such as "super+pagedown"; empty if it has unknown keys."""
    try:
        return [KEY_CODES[k.strip().lower()] for k in combo.split("+") if k.strip()]
    except KeyError as e:
        log.warning("unknown key %s in combo %r", e, combo)
        return []


class VirtualKeyboard:
    """Sends key combos such as "super+pagedown" for swipe gestures."""

    def __init__(self, codes=frozenset(KEY_CODES.values()), name="Magic Mouse gestures (magic-mouse-driver)"):
        self.fd = os.open("/dev/uinput", os.O_WRONLY | os.O_NONBLOCK)
        fcntl.ioctl(self.fd, UI_SET_EVBIT, EV_KEY)
        for code in codes:
            fcntl.ioctl(self.fd, UI_SET_KEYBIT, code)
        setup = struct.pack("HHHH80sI", BUS_VIRTUAL, 0x1209, 0x4D4B, 1, name.encode(), 0)
        fcntl.ioctl(self.fd, UI_DEV_SETUP, setup)
        fcntl.ioctl(self.fd, UI_DEV_CREATE)

    def tap(self, combo):
        codes = parse_combo(combo)
        self._write([(c, 1) for c in codes] + [(c, 0) for c in reversed(codes)])

    def key(self, code, value):
        self._write([(code, value)])

    def _write(self, keys):
        syn = EVENT.pack(0, 0, EV_SYN, SYN_REPORT, 0)
        buf = b"".join(EVENT.pack(0, 0, EV_KEY, c, v) + syn for c, v in keys)
        try:
            os.write(self.fd, buf)
        except BlockingIOError:
            pass

    def close(self):
        try:
            fcntl.ioctl(self.fd, UI_DEV_DESTROY)
        except OSError:
            pass
        os.close(self.fd)


class Zoom:
    """GNOME's screen magnifier, switched off again by itself.

    GNOME's shortcut only toggles and the setting survives a logout, so an
    accidental double tap would leave the screen enlarged for good. Setting it
    directly lets us end exactly the zoom we started.
    """

    COMBO = {KEY_CODES[k] for k in ("super", "alt", "8")}
    SETTING = ("org.gnome.desktop.a11y.applications", "screen-magnifier-enabled")

    def __init__(self):
        self.on = False      # we switched it on
        self.used = 0.0      # last time the mouse was used

    def _gsettings(self, command, *value):
        """Output of gsettings, or None if it (or GNOME's setting) isn't there."""
        try:
            r = subprocess.run(["gsettings", command, *self.SETTING, *value],
                               capture_output=True, text=True, timeout=1.0)
        except (OSError, subprocess.TimeoutExpired) as e:
            log.warning("gsettings: %s", e)
            return None
        if r.returncode:
            log.warning("gsettings: %s", r.stderr.strip())
            return None
        return r.stdout.strip()

    def toggle(self, now):
        """False if the magnifier can't be set directly."""
        state = self._gsettings("get")
        if state not in ("true", "false"):
            return False
        on = state == "false"
        if self._gsettings("set", "true" if on else "false") is None:
            return False
        self.on, self.used = on, now
        return True

    def remaining(self, now, timeout):
        """Seconds until the zoom ends, or None if it doesn't."""
        if not self.on or timeout <= 0:
            return None
        return max(0.0, self.used + timeout - now)

    def end(self):
        if self.on:
            self.on = False
            log.info("zoom off")
            self._gsettings("set", "false")


class AbsolutePointer:
    """Places the pointer at a position on the desktop, 0..65535 each way."""

    def __init__(self):
        self.fd = os.open("/dev/uinput", os.O_WRONLY | os.O_NONBLOCK)
        fcntl.ioctl(self.fd, UI_SET_EVBIT, EV_KEY)
        fcntl.ioctl(self.fd, UI_SET_KEYBIT, BTN_LEFT)   # without a button it isn't seen as a mouse
        fcntl.ioctl(self.fd, UI_SET_EVBIT, EV_ABS)
        for axis in (0, 1):   # ABS_X, ABS_Y
            fcntl.ioctl(self.fd, UI_SET_ABSBIT, axis)
            fcntl.ioctl(self.fd, UI_ABS_SETUP, struct.pack("HHiiiiii", axis, 0, 0, 0, 65535, 0, 0, 0))
        name = b"Magic Mouse remote pointer (magic-mouse-driver)"
        fcntl.ioctl(self.fd, UI_DEV_SETUP, struct.pack("HHHH80sI", BUS_VIRTUAL, 0x1209, 0x4D50, 1, name, 0))
        fcntl.ioctl(self.fd, UI_DEV_CREATE)

    def place(self, x, y):
        try:
            os.write(self.fd, EVENT.pack(0, 0, EV_ABS, 0, x) + EVENT.pack(0, 0, EV_ABS, 1, y)
                     + EVENT.pack(0, 0, EV_SYN, SYN_REPORT, 0))
        except BlockingIOError:
            pass

    def close(self):
        try:
            fcntl.ioctl(self.fd, UI_DEV_DESTROY)
        except OSError:
            pass
        os.close(self.fd)


class NullMouse:
    """Output used by --dry-run."""

    down = set()

    def emit(self, *a): pass
    def key(self, *a): pass
    def scroll(self, *a): pass
    def syn(self): pass
    def release_all(self): pass
    def close(self): pass


# --- source device -----------------------------------------------------------
def _is_magic_mouse(fd):
    buf = bytearray(8)
    fcntl.ioctl(fd, EVIOCGID, buf)
    _bus, vendor, product, _ver = struct.unpack("HHHH", buf)
    if vendor != APPLE_VENDOR or product not in MAGIC_MOUSE_PRODUCTS:
        return False
    bits = bytearray(8)
    fcntl.ioctl(fd, EVIOCGBIT(EV_ABS, len(bits)), bits)
    return bool(bits[ABS_MT_POSITION_X // 8] & (1 << (ABS_MT_POSITION_X % 8)))


def open_source(cfg, grab):
    paths = [cfg.device] if cfg.device else sorted(glob.glob("/dev/input/event*"))
    for path in paths:
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        except OSError:
            continue
        try:
            if cfg.device or _is_magic_mouse(fd):
                fcntl.ioctl(fd, EVIOCSCLOCKID, struct.pack("i", CLOCK_MONOTONIC))
                if grab:
                    fcntl.ioctl(fd, EVIOCGRAB, 1)
                log.info("using %s", path)
                return fd
        except OSError as e:
            log.debug("%s: %s", path, e)
        os.close(fd)
    return None


# --- main loop ---------------------------------------------------------------
class Driver:
    def __init__(self, args):
        self.args = args
        self.cfg = load_config(args.config)
        self.engine = ScrollEngine(self.cfg)
        self.out = NullMouse() if args.dry_run else VirtualMouse()
        self.keys = None if args.dry_run else VirtualKeyboard()
        self.local = (self.out, self.keys)
        self.zoom = Zoom()
        self.remote = None if args.dry_run else self._make_remote()
        self.src = None
        self.reload = False
        self.buttons = set()
        self.stats = [0.0, 0.0, 0, 0]  # ours v/h, kernel v/h (debug)
        self.stats_t = 0.0

    def _make_remote(self):
        """Control of other devices; the driver works without it."""
        try:
            from magicmouse_switch import RemoteSwitch
            return RemoteSwitch(self._set_output, lambda: self.cfg)
        except Exception as e:
            log.warning("control of other devices is off: %s", e)
            return None

    def _set_output(self, mouse, keys):
        """Send events to another device, or back to this one (None, None)."""
        self.zoom.end()
        self.out.release_all()
        self.engine.reset()
        self.out, self.keys = (mouse, keys) if mouse else self.local

    def _wait(self, timeout):
        """Sleep until the mouse has data (True) or the timeout (s) passes,
        serving the remote switch meanwhile."""
        fds = [] if self.src is None else [self.src]
        if self.remote:
            fds += self.remote.fds()
            limit = self.remote.timeout()
            if limit is not None:
                timeout = limit if timeout is None else min(timeout, limit)
        poller = select.poll()
        for fd in fds:
            poller.register(fd, select.POLLIN)
        ready = {fd for fd, _ in poller.poll(None if timeout is None else timeout * 1000.0)}
        if self.remote:
            self.remote.service(ready)
        return self.src in ready

    def request_reload(self):
        self.reload = True
        if self.remote:
            self.remote.wake()

    def run(self):
        try:
            while True:
                if self.reload:
                    self.reload = False
                    self.cfg = self.engine.cfg = load_config(self.args.config)
                    log.info("config reloaded")
                if self.src is None:
                    self.src = open_source(self.cfg, grab=not self.args.dry_run)
                    if self.src is None:
                        self._wait(1.0)
                        continue
                self._pump()
        finally:
            self.zoom.end()
            if self.remote:
                self.remote.close()
            self.out.release_all()
            self.out.close()
            if self.keys is not None:
                self.keys.close()
            if self.src is not None:
                os.close(self.src)

    def _pump(self):
        interval = 1.0 / max(self.cfg.inertia_rate, 10.0)
        next_tick = 0.0
        while not self.reload:
            now = time.monotonic()
            if self.engine.inertia is not None:
                timeout = max(0.0, next_tick - now)
            elif any(self.stats):
                timeout = 0.4
            else:
                timeout = None
            zoom_left = self.zoom.remaining(now, self.cfg.zoom_timeout)
            if zoom_left is not None:
                timeout = zoom_left if timeout is None else min(timeout, zoom_left)
            if self._wait(timeout):
                try:
                    data = os.read(self.src, EVENT.size * 128)
                except BlockingIOError:
                    data = b""
                except OSError as e:
                    if e.errno not in (errno.ENODEV, errno.EIO, errno.EBADF):
                        raise
                    data = None
                if data is None:
                    log.info("mouse disconnected, waiting for it to come back")
                    os.close(self.src)
                    self.src = None
                    self.zoom.end()
                    self.engine.reset()
                    self.buttons.clear()
                    self.engine.set_buttons_down(False)
                    self.out.release_all()
                    return
                was_gliding = self.engine.inertia is not None
                self._handle(data)
                if not was_gliding and self.engine.inertia is not None:
                    next_tick = time.monotonic() + interval
            now = time.monotonic()
            if self.zoom.remaining(now, self.cfg.zoom_timeout) == 0.0:
                self.zoom.end()
            if self.engine.inertia is not None and now >= next_tick:
                v, h = self.engine.tick(now)
                self._scroll(v, h)
                self.out.syn()
                next_tick = now + interval
            if self.args.debug and any(self.stats) and now - self.stats_t > 0.4:
                log.debug(
                    "scroll  ours: v=%+7.0f h=%+7.0f   kernel: v=%+6d h=%+6d",
                    *self.stats,
                )
                self.stats = [0.0, 0.0, 0, 0]

    def _scroll(self, v, h):
        if v or h:
            self.out.scroll(v, h)
            self.stats[0] += v
            self.stats[1] += h
            self.stats_t = self.zoom.used = time.monotonic()

    def _act(self, gesture, action):
        """Run a gesture's action: a key combo or "remote:next" / "remote:local"."""
        if not action:
            return
        log.info("%s -> %s", gesture, action)
        if action.startswith("remote:"):
            if self.remote:
                self.remote.action(action.removeprefix("remote:"))
        elif self.keys is not None:
            if (self.keys is self.local[1] and set(parse_combo(action)) == Zoom.COMBO
                    and self.zoom.toggle(time.monotonic())):
                return
            self.keys.tap(action)

    def _handle(self, data):
        engine, out = self.engine, self.out
        # A finger or hand resting on the mouse keeps sending touches, so only
        # moving, clicking and scrolling (see _scroll) count as using it.
        for off in range(0, len(data) - EVENT.size + 1, EVENT.size):
            sec, usec, typ, code, value = EVENT.unpack_from(data, off)
            if typ == EV_ABS:
                engine.abs_event(code, value)
            elif typ == EV_REL:
                if code in (REL_X, REL_Y):
                    out.emit(EV_REL, code, value)
                    self.zoom.used = time.monotonic()
                    engine.pointer_motion(value)
                    if self.remote and not self.buttons:
                        if self.remote.push(*((value, 0) if code == REL_X else (0, value))):   # over the edge, to another device
                            out = self.out
                elif code == REL_WHEEL_HI_RES:  # kernel's own scroll: replaced by ours
                    self.stats[2] += value
                elif code == REL_HWHEEL_HI_RES:
                    self.stats[3] += value
            elif typ == EV_KEY:
                if code in FORWARD_BUTTONS:
                    out.key(code, value)
                    self.zoom.used = time.monotonic()
                    (self.buttons.add if value else self.buttons.discard)(code)
                    engine.set_buttons_down(bool(self.buttons))
            elif typ == EV_SYN:
                if code == SYN_REPORT:
                    v, h = engine.frame(sec + usec / 1e6)
                    self._scroll(v, h)
                    if engine.swipe:
                        self._act(f"swipe {engine.swipe}",
                                  self.cfg.swipe_left if engine.swipe == "left" else self.cfg.swipe_right)
                        engine.swipe = None
                    if engine.taps.fired:
                        fingers, engine.taps.fired = engine.taps.fired, 0
                        self._act(f"double tap, {fingers} finger(s)",
                                  self.cfg.double_tap_one if fingers == 1 else self.cfg.double_tap_two)
                    out = self.out   # an action may have switched to another device
                    out.syn()
                elif code == SYN_DROPPED:
                    engine.reset()


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("-c", "--config", default=DEFAULT_CONFIG, help="config file (default: %(default)s)")
    parser.add_argument("--debug", action="store_true", help="log scroll output next to the kernel's own")
    parser.add_argument("--dry-run", action="store_true",
                        help="don't grab the mouse or create a device; just observe (implies --debug)")
    parser.add_argument("command", nargs="*", metavar="ctl next|local|status",
                        help="switch the running driver to the next paired device, or back to this one")
    args = parser.parse_args()
    if args.command:
        if len(args.command) != 2 or args.command[0] != "ctl":
            parser.error("expected: ctl next | ctl local | ctl status")
        from magicmouse_switch import ctl
        try:
            print(ctl(args.command[1]))
            return 0
        except (OSError, ValueError) as e:
            print(f"driver tidak bisa dihubungi: {e}", file=sys.stderr)
            return 1
    args.debug = args.debug or args.dry_run
    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.INFO,
        format="%(levelname)s %(message)s",
        stream=sys.stderr,
    )

    try:
        driver = Driver(args)
    except PermissionError as e:
        log.error("%s — add yourself to the 'input' group (see README)", e)
        return 1

    def stop(*_):
        raise SystemExit(0)

    def hup(*_):
        driver.request_reload()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGHUP, hup)
    driver.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
