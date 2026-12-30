#!/usr/bin/env python3
"""Tells the driver when the pointer is at an outer edge of the desktop.

    magicmouse_edge.py left right top bottom

Prints "in <side> <position>" (along the edge: 0 = top or left, 1 = bottom or
right), "out <side>" and once
"size <width> <height>". Wayland doesn't tell programs where the pointer is,
so this puts an invisible one-pixel strip on the outer edge of the screens,
through XWayland, and waits for the pointer to enter it. It is a separate
process because Xlib ends the whole program when the X server goes away.

On GNOME 46 the strips are above the top bar and the dock, so the pointer is
seen there too; a click on that outermost pixel doesn't reach them.
"""

import ctypes as C
import ctypes.util
import os
import select
import subprocess
import sys
import time

ENTER, LEAVE, MOTION = 7, 8, 6
EVENTS = (1 << 4) | (1 << 5) | (1 << 6)   # enter, leave, pointer motion


class Attributes(C.Structure):   # XSetWindowAttributes
    _fields_ = [("background_pixmap", C.c_ulong), ("background_pixel", C.c_ulong),
                ("border_pixmap", C.c_ulong), ("border_pixel", C.c_ulong),
                ("bit_gravity", C.c_int), ("win_gravity", C.c_int), ("backing_store", C.c_int),
                ("backing_planes", C.c_ulong), ("backing_pixel", C.c_ulong), ("save_under", C.c_int),
                ("event_mask", C.c_long), ("do_not_propagate_mask", C.c_long),
                ("override_redirect", C.c_int), ("colormap", C.c_ulong), ("cursor", C.c_ulong)]


class Visual(C.Structure):   # XVisualInfo
    _fields_ = [("visual", C.c_void_p), ("visualid", C.c_ulong), ("screen", C.c_int), ("depth", C.c_int),
                ("cls", C.c_int), ("masks", C.c_ulong * 3), ("colormap_size", C.c_int), ("bits", C.c_int)]


class Monitor(C.Structure):   # XRRMonitorInfo
    _fields_ = [("name", C.c_ulong), ("primary", C.c_int), ("automatic", C.c_int), ("noutput", C.c_int),
                ("x", C.c_int), ("y", C.c_int), ("width", C.c_int), ("height", C.c_int),
                ("mwidth", C.c_int), ("mheight", C.c_int), ("outputs", C.c_void_p)]


class Crossing(C.Structure):   # XCrossingEvent and XMotionEvent share these fields
    _fields_ = [("type", C.c_int), ("serial", C.c_ulong), ("send_event", C.c_int), ("display", C.c_void_p),
                ("window", C.c_ulong), ("root", C.c_ulong), ("subwindow", C.c_ulong), ("time", C.c_ulong),
                ("x", C.c_int), ("y", C.c_int), ("x_root", C.c_int), ("y_root", C.c_int)]


class Event(C.Union):
    _fields_ = [("type", C.c_int), ("crossing", Crossing), ("pad", C.c_long * 24)]


def bounds(monitors):
    """(x, y, width, height) around all monitors."""
    x, y = min(m[0] for m in monitors), min(m[1] for m in monitors)
    return x, y, max(m[0] + m[2] for m in monitors) - x, max(m[1] + m[3] for m in monitors) - y


def strips(monitors, side):
    """One-pixel rectangles on the monitors' edges that lead off the desktop."""
    if side in ("top", "bottom"):   # the same with x and y swapped
        flipped = [(y, x, h, w) for x, y, w, h in monitors]
        return [(x, y, w, h) for y, x, h, w in strips(flipped, "left" if side == "top" else "right")]
    out = []
    for x, y, w, h in monitors:
        edge = x if side == "left" else x + w
        # The parts of this edge that touch no other monitor.
        free = [(y, y + h)]
        for ox, oy, ow, oh in monitors:
            if edge == (ox + ow if side == "left" else ox):
                free = [part for a, b in free
                        for part in ((a, min(b, oy)), (max(a, oy + oh), b)) if part[0] < part[1]]
        out += [(edge if side == "left" else edge - 1, a, 1, b - a) for a, b in free]
    return out


def along(monitors, side, x, y):
    """How far along that side of the desktop (x, y) is, 0..1."""
    left, top, width, height = bounds(monitors)
    return round((x - left) / width if side in ("top", "bottom") else (y - top) / height, 4)


def session_env():
    """The environment with the desktop's display. A user service can start
    before the desktop does; GNOME then only tells systemd."""
    env = dict(os.environ)
    if "DISPLAY" not in env:
        try:
            out = subprocess.run(["systemctl", "--user", "show-environment"],
                                 capture_output=True, text=True, timeout=3, check=False).stdout
        except (OSError, subprocess.TimeoutExpired):
            out = ""
        for line in out.splitlines():
            key, _, value = line.partition("=")
            if key in ("DISPLAY", "XAUTHORITY", "WAYLAND_DISPLAY"):
                env[key] = value
    return env


def desktop_size():
    """(width, height) of all screens together, or None."""
    try:
        out = subprocess.run([sys.executable, os.path.realpath(__file__), "size"], env=session_env(),
                             capture_output=True, text=True, timeout=2, check=False).stdout.split()
        return (int(out[1]), int(out[2])) if len(out) == 3 and int(out[1]) > 1 and int(out[2]) > 1 else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


class Edges:
    def __init__(self, sides):
        self.sides = sides
        self.x = x = C.CDLL(ctypes.util.find_library("X11") or "libX11.so.6")
        self.randr = C.CDLL(ctypes.util.find_library("Xrandr") or "libXrandr.so.2")
        ptr, ulong, integer = C.c_void_p, C.c_ulong, C.c_int
        for f, res, args in (
            (x.XOpenDisplay, ptr, [C.c_char_p]), (x.XDefaultRootWindow, ulong, [ptr]),
            (x.XDefaultScreen, integer, [ptr]), (x.XConnectionNumber, integer, [ptr]),
            (x.XMatchVisualInfo, integer, [ptr, integer, integer, integer, C.POINTER(Visual)]),
            (x.XCreateColormap, ulong, [ptr, ulong, ptr, integer]),
            (x.XCreateWindow, ulong, [ptr, ulong, integer, integer, C.c_uint, C.c_uint, C.c_uint, integer,
                                      C.c_uint, ptr, ulong, C.POINTER(Attributes)]),
            (x.XMapRaised, integer, [ptr, ulong]), (x.XDestroyWindow, integer, [ptr, ulong]),
            (x.XPending, integer, [ptr]), (x.XNextEvent, integer, [ptr, C.POINTER(Event)]),
            (x.XFlush, integer, [ptr]), (x.XFree, integer, [ptr]),
            (self.randr.XRRGetMonitors, C.POINTER(Monitor), [ptr, ulong, integer, C.POINTER(integer)]),
        ):
            f.restype, f.argtypes = res, args
        self.display = x.XOpenDisplay(None)
        if not self.display:
            raise SystemExit("no X display")
        self.root = x.XDefaultRootWindow(self.display)
        visual = Visual()
        if not x.XMatchVisualInfo(self.display, x.XDefaultScreen(self.display), 32, 4, C.byref(visual)):
            raise SystemExit("no transparent visual")
        self.visual = visual.visual
        self.colormap = x.XCreateColormap(self.display, self.root, self.visual, 0)
        self.windows = {}
        self.monitors = None

    def layout(self):
        """(Re)create the strips if the screens changed."""
        n = C.c_int()
        info = self.randr.XRRGetMonitors(self.display, self.root, 1, C.byref(n))
        monitors = [(info[i].x, info[i].y, info[i].width, info[i].height) for i in range(n.value)]
        self.x.XFree(info)
        if monitors == self.monitors or not monitors:
            return
        self.monitors = monitors
        for window in self.windows:
            self.x.XDestroyWindow(self.display, window)
        self.windows = {}
        attributes = Attributes(background_pixel=0, border_pixel=0, override_redirect=1,
                                event_mask=EVENTS, colormap=self.colormap)
        mask = (1 << 1) | (1 << 3) | (1 << 9) | (1 << 11) | (1 << 13)
        for side in self.sides:
            for x, y, w, h in strips(monitors, side):
                window = self.x.XCreateWindow(self.display, self.root, x, y, w, h, 0, 32, 1,
                                              self.visual, mask, C.byref(attributes))
                self.x.XMapRaised(self.display, window)
                self.windows[window] = side
        self.x.XFlush(self.display)
        print("size", *bounds(monitors)[2:], flush=True)

    def run(self):
        fd = self.x.XConnectionNumber(self.display)
        event = Event()
        next_layout = 0.0
        while True:
            if time.monotonic() >= next_layout:
                self.layout()
                next_layout = time.monotonic() + 3
            while self.x.XPending(self.display):
                self.x.XNextEvent(self.display, C.byref(event))
                side = self.windows.get(event.crossing.window)
                if side and event.type in (ENTER, MOTION):
                    at = along(self.monitors, side, event.crossing.x_root, event.crossing.y_root)
                    print("in", side, at, flush=True)
                elif side and event.type == LEAVE:
                    print("out", side, flush=True)
            select.select([fd], [], [], max(0.0, next_layout - time.monotonic()))


if __name__ == "__main__":
    if sys.argv[1:] == ["size"]:
        Edges([]).layout()
        sys.exit()
    if not sys.argv[1:] or set(sys.argv[1:]) - {"left", "right", "top", "bottom"}:
        sys.exit("usage: magicmouse_edge.py left|right|top|bottom ...")
    try:
        Edges(sys.argv[1:]).run()
    except (KeyboardInterrupt, BrokenPipeError):
        pass
