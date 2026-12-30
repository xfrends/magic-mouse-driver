"""Switches the main device's mouse and keyboard between this computer and the
paired ones. Runs inside the driver's input loop (Linux only).

    local -> connecting -> arming -> remote -> local

"arming" waits until every key is up before grabbing the keyboard: a key that
is down when the grab starts would look stuck to the desktop.
"""

import collections
import fcntl
import glob
import json
import logging
import os
import socket
import struct
import subprocess
import sys
import threading
import time

import magicmouse_driver as mm
import magicmouse_edge
import magicmouse_remote as net

log = logging.getLogger("magic-mouse-driver")

ARM_TIMEOUT = 3.0
EDGE_RETRY = 5.0        # s between attempts to start the edge helper
AFTER_FAILURE = 3.0     # s the edge stays closed after a device couldn't be reached
SIDES = {"left": net.LEFT, "right": net.RIGHT, "top": net.TOP, "bottom": net.BOTTOM}
# A device placed at our right is entered through its left side, and so on.
BACK = {"left": net.RIGHT, "right": net.LEFT, "top": net.BOTTOM, "bottom": net.TOP}
EMERGENCY = frozenset({29, 56, 42, 1})   # ctrl+alt+shift+esc, always back to this device
_SAME_KEY = {97: 29, 100: 56, 54: 42, 126: 125}   # right-hand modifiers count as left
VIRTUAL_VENDOR = 0x1209   # our own uinput devices
EVIOCGKEY = mm._ioc(mm._IOC_READ, "E", 0x18, 32)
# Swipe defaults are GNOME shortcuts; these do the same on Windows.
WINDOWS_COMBOS = {
    "super+pagedown": "ctrl+super+right", "super+pageup": "ctrl+super+left",
    "super": "super+tab",    # Task View instead of the Start menu
    "super+alt+8": "",       # Windows has no shortcut that toggles its magnifier
}


def socket_path():
    return os.path.join(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"),
                        "magic-mouse-driver.sock")


_GNOME_KEYS = {
    "super": "<Super>", "meta": "<Super>", "ctrl": "<Control>", "control": "<Control>",
    "alt": "<Alt>", "shift": "<Shift>", "pageup": "Page_Up", "pagedown": "Page_Down",
    "left": "Left", "right": "Right", "up": "Up", "down": "Down", "home": "Home", "end": "End",
    "tab": "Tab", "esc": "Escape", "enter": "Return", "leftbracket": "bracketleft",
    "rightbracket": "bracketright", "back": "XF86Back", "forward": "XF86Forward",
}


def gnome_accelerator(combo):
    """"super+ctrl+m" -> "<Super><Control>m"."""
    keys = [k.strip().lower() for k in combo.split("+") if k.strip()]
    names = [_GNOME_KEYS.get(k, k.upper() if len(k) > 1 and k[0] == "f" and k[1:].isdigit() else k) for k in keys]
    return "".join(sorted(names, key=lambda n: not n.startswith("<")))   # modifiers first


def ctl(command, timeout=2):
    """Send a command to the running driver and return its status dict."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        s.connect(socket_path())
        s.sendall(command.encode() + b"\n")
        data = b""
        while chunk := s.recv(4096):
            data += chunk
    return json.loads(data)


class NetworkMouse:
    """Same interface as VirtualMouse, but the events go to another device."""

    def __init__(self, link, invert_scroll=False, speed=1.0):
        self.link = link
        self.speed = speed
        self._part = [0.0, 0.0]
        self.sign = -1 if invert_scroll else 1
        self.down = set()
        self._move = [0, 0]
        self._rem = [0.0, 0.0]

    def emit(self, typ, code, value):
        if typ == mm.EV_REL and code in (mm.REL_X, mm.REL_Y):
            self._move[code] += value

    def key(self, code, value):
        if code not in mm.FORWARD_BUTTONS or (not value and code not in self.down):
            return
        self.syn()   # keep movement before the click
        (self.down.add if value else self.down.discard)(code)
        self.link.send(net.BUTTON, code, 1 if value else 0)

    def scroll(self, v, h):
        self._rem[0] += v * self.sign
        self._rem[1] += h * self.sign
        units = [int(r) for r in self._rem]
        if any(units):
            self._rem = [r - u for r, u in zip(self._rem, units)]
            self.link.send(net.WHEEL, *units)

    def syn(self):
        if any(self._move):
            exact = [m * self.speed + p for m, p in zip(self._move, self._part)]
            whole = [int(e) for e in exact]
            self._part = [e - w for e, w in zip(exact, whole)]
            self._move = [0, 0]
            if any(whole):
                self.link.send(net.MOTION, *whole)

    def release_all(self):
        self.down.clear()
        self.link.send(net.RELEASE)

    def close(self):
        pass


class NetworkKeyboard:
    def __init__(self, link, platform):
        self.link = link
        self.platform = platform
        self.down = set()

    def key(self, code, value):
        if not 0 < code < 256 or (value != 1 and code not in self.down):
            return   # e.g. the release of a key pressed before the switch
        (self.down.add if value else self.down.discard)(code)
        self.link.send(net.KEY, code, value)

    def tap(self, combo):
        if self.platform == "windows":
            combo = WINDOWS_COMBOS.get(combo.replace(" ", "").lower(), combo)
        codes = mm.parse_combo(combo)
        for code in codes:
            self.link.send(net.KEY, code, 1)
        for code in reversed(codes):
            self.link.send(net.KEY, code, 0)

    def close(self):
        pass


class Keyboards:
    """The physical keyboards, opened only while switching to another device."""

    def __init__(self):
        self.fds = []
        for path in sorted(glob.glob("/dev/input/event*")):
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
            except OSError:
                continue
            try:
                if self._is_keyboard(fd):
                    self.fds.append(fd)
                    continue
            except OSError:
                pass
            os.close(fd)

    @staticmethod
    def _is_keyboard(fd):
        ident = bytearray(8)
        fcntl.ioctl(fd, mm.EVIOCGID, ident)
        if struct.unpack("HHHH", ident)[1] == VIRTUAL_VENDOR:
            return False
        bits = bytearray(32)
        fcntl.ioctl(fd, mm.EVIOCGBIT(mm.EV_KEY, len(bits)), bits)
        return all(bits[c // 8] & (1 << c % 8) for c in (16, 30, 44, 28, 57))  # q a z enter space

    def any_pressed(self):
        for fd in list(self.fds):
            bits = bytearray(32)
            try:
                fcntl.ioctl(fd, EVIOCGKEY, bits)
            except OSError:
                self.drop(fd)
                continue
            if any(bits):
                return True
        return False

    def grab(self):
        for fd in list(self.fds):
            try:
                fcntl.ioctl(fd, mm.EVIOCGRAB, 1)
            except OSError as e:
                log.warning("keyboard not grabbed: %s", e)
                self.drop(fd)
        return bool(self.fds)

    def read(self, fd):
        """[(code, value)] for key events."""
        try:
            data = os.read(fd, mm.EVENT.size * 64)
        except BlockingIOError:
            return []
        except OSError:
            self.drop(fd)
            return []
        events = (mm.EVENT.unpack_from(data, o) for o in range(0, len(data) - mm.EVENT.size + 1, mm.EVENT.size))
        return [(code, value) for _s, _u, typ, code, value in events if typ == mm.EV_KEY]

    def drop(self, fd):
        self.fds.remove(fd)
        os.close(fd)

    def close(self):   # closing a node also releases its grab
        for fd in list(self.fds):
            self.drop(fd)


class EdgeWatcher:
    """Runs magicmouse_edge.py and keeps track of where the pointer touches an edge."""

    def __init__(self, sides):
        self.sides = sides
        self.at = None   # (side, how far along it) while the pointer is at a watched edge
        self.buffer = b""
        script = os.path.join(os.path.dirname(os.path.realpath(__file__)), "magicmouse_edge.py")
        self.process = subprocess.Popen(
            [sys.executable, script, *sides], env=magicmouse_edge.session_env(),
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.fd = self.process.stdout.fileno()
        os.set_blocking(self.fd, False)

    def read(self):
        """False when the helper has ended."""
        try:
            data = os.read(self.fd, 65536)
        except BlockingIOError:
            return True
        if not data:
            return False
        *lines, self.buffer = (self.buffer + data).split(b"\n")
        for line in lines:
            words = line.decode("ascii", "replace").split()
            if len(words) == 3 and words[0] == "in":
                self.at = (words[1], float(words[2]))
            elif words[:1] == ["out"] and self.at and words[1:] == [self.at[0]]:
                self.at = None
        return True

    def close(self):
        self.process.kill()
        self.process.wait()
        self.process.stdout.close()


def notify(text):
    """A desktop notification, without waiting for it."""
    def run():
        try:
            subprocess.run(["notify-send", "-a", "Magic Mouse", "-i", "io.github.xfrends.MagicMouseDriver",
                            "Magic Mouse", text], timeout=5, check=False, capture_output=True)
        except (OSError, subprocess.TimeoutExpired):
            pass

    threading.Thread(target=run, daemon=True).start()


class RemoteSwitch:
    """State machine. set_output(mouse, keyboard) redirects the driver;
    set_output(None, None) points it back at this device."""

    def __init__(self, set_output, get_config, store=None, link_factory=None,
                 keyboards_factory=Keyboards, clock=time.monotonic, listen=True,
                 watcher_factory=EdgeWatcher, notify=notify):
        self.set_output, self.get_config = set_output, get_config
        self.store = store or net.PeerStore()
        self.link_factory = link_factory or (lambda peer, cb: net.Link(net.Identity(), peer, cb))
        self.keyboards_factory, self.clock = keyboards_factory, clock
        self.state = "local"
        self.peer = self.link = self.keyboards = self.keys = None
        self.error = ""
        self.pressed = set()
        self.arm_until = 0.0
        self.events = collections.deque()   # from link threads
        self.watcher_factory, self.notify = watcher_factory, notify
        self.watcher = None
        self.watch_at = 0.0      # when to try starting the watcher again
        self.closed_until = 0.0  # the edge doesn't react before this
        self.pushed = net.Push()
        self.pushed_side = None
        self.entry = None        # (side, how far along it) if the pointer went over an edge
        self.sides = {}
        self.back = net.NOWHERE  # the side of the peer that leads back here
        self.reload()
        self.wake_r, self.wake_w = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
        self.listener = self._listen() if listen else None

    @staticmethod
    def _listen():
        path = socket_path()
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            if os.path.exists(path):
                os.unlink(path)
            s.bind(path)
            os.chmod(path, 0o600)
            s.listen(4)
            s.setblocking(False)
            return s
        except OSError as e:
            log.warning("no control socket: %s", e)
            s.close()
            return None

    # --- hooks for the input loop ---
    def fds(self):
        fds = [self.wake_r]
        if self.listener:
            fds.append(self.listener.fileno())
        if self.watcher:
            fds.append(self.watcher.fd)
        if self.state == "remote" and self.keyboards:
            fds += self.keyboards.fds
        return fds

    def timeout(self):
        if self.state == "arming":
            return 0.02
        if self.sides and not self.watcher:
            return max(0.0, self.watch_at - self.clock())
        return None

    def wake(self):
        try:
            os.write(self.wake_w, b"x")
        except OSError:
            pass

    def service(self, ready):
        """Handle readable fds, link events and the arming timer."""
        if self.wake_r in ready:
            try:
                os.read(self.wake_r, 4096)
            except BlockingIOError:
                pass
        while self.events:
            self._link_event(*self.events.popleft())
        if self.listener and self.listener.fileno() in ready:
            self._serve_ctl()
        self._watch(ready)
        if self.state == "arming":
            self._arm()
        elif self.state == "remote" and self.keyboards:
            for fd in [f for f in self.keyboards.fds if f in ready]:
                for code, value in self.keyboards.read(fd):
                    if not self._key(code, value):
                        return   # switched away: the fds are closed

    # --- screen edges ---
    def reload(self):
        """Read again which devices are placed at which side."""
        sides = {p["side"]: p["fingerprint"] for p in self.store.role("target") if p.get("side") in SIDES}
        if set(sides) != set(self.sides) and self.watcher:
            self.watcher.close()
            self.watcher = None
        self.sides, self.watch_at = sides, 0.0

    def _watch(self, ready):
        if self.watcher and self.watcher.fd in ready and not self.watcher.read():
            # No desktop yet, or it went away.
            self.watcher.close()
            self.watcher, self.watch_at = None, self.clock() + EDGE_RETRY
        if self.sides and not self.watcher and self.clock() >= self.watch_at:
            try:
                self.watcher = self.watcher_factory(sorted(self.sides))
            except OSError as e:
                log.warning("screen edges are off: %s", e)
                self.watch_at = self.clock() + EDGE_RETRY

    def push(self, dx, dy):
        """Movement on this device, no button held. True if it pushed the
        pointer over an edge, towards the device placed there."""
        at = self.watcher.at if self.watcher and self.state == "local" else None
        open_edge = at is not None and self.clock() >= self.closed_until
        side = at[0] if open_edge else None
        if side != self.pushed_side:   # around a corner: every edge needs its own push
            self.pushed, self.pushed_side = net.Push(), side
        if not self.pushed.add(net.outward(SIDES.get(side), dx, dy)):
            return False
        self.action(self.sides[side], entry=at)
        return True

    def close(self):
        self._leave()
        if self.watcher:
            self.watcher.close()
        os.close(self.wake_r)
        os.close(self.wake_w)
        if self.listener:
            self.listener.close()
            try:
                os.unlink(socket_path())
            except OSError:
                pass

    # --- switching ---
    def action(self, name, entry=None):
        """"next", "local", or the fingerprint of a target. entry: the
        (side, how far along it) where the pointer went over the edge."""
        if name == "local":
            self._leave()
            return
        targets = self.store.role("target")
        if name == "next":
            fps = [p["fingerprint"] for p in targets]
            current = self.peer["fingerprint"] if self.peer else None
            i = fps.index(current) + 1 if current in fps else 0
            target = targets[i] if i < len(targets) else None
        else:
            target = next((p for p in targets if p["fingerprint"] == name), None)
        was_local = self.state == "local"
        self._leave()
        if target is None:
            if was_local or name != "next":
                self._fail("belum ada perangkat yang di-pair")
            return
        self.error, self.entry = "", entry
        self.peer, self.state = target, "connecting"
        try:
            self.link = self.link_factory(target, self._from_link)
            self.link.start()
        except Exception as e:   # e.g. unreadable identity; must not stop the driver
            self._leave()
            self._fail(str(e))

    def _fail(self, reason):
        self.error = reason
        self.closed_until = self.clock() + AFTER_FAILURE
        self.notify(reason)
        log.warning("remote: %s", reason)

    def _from_link(self, link, kind, detail):
        self.events.append((link, kind, detail))
        self.wake()

    def _link_event(self, link, kind, detail):
        if link is not self.link:
            return   # a connection we already left
        if kind == "lost":
            name = self.peer["name"]
            self.link = None
            self._leave()
            self._fail(f"{name}: {detail}")
        elif kind == "moved":
            self.store.update("target", self.peer["fingerprint"], host=detail)
        elif kind == "leave" and self.state == "remote":
            self._leave()
        elif kind == "connected" and self.state == "connecting":
            self.back = BACK.get(self.peer.get("side"), net.NOWHERE)
            if self.back in (net.TOP, net.BOTTOM) and not detail.get("vertical"):
                if self.entry:   # it couldn't lead the pointer back
                    name = self.peer["name"]
                    self._leave()
                    self._fail(f"{name}: perbarui Magic Mouse di sana untuk memakai tepi atas dan bawah")
                    return
                self.back = net.NOWHERE
            self.peer = {**self.peer, "platform": detail["platform"]}
            self.state = "arming"
            self.arm_until = self.clock() + ARM_TIMEOUT
            self.keyboards = self.keyboards_factory()

    def _arm(self):
        if self.keyboards.any_pressed():
            if self.clock() > self.arm_until:
                self._leave()
                self._fail("ada tombol keyboard yang terus tertekan")
            return
        if not self.keyboards.grab():
            # Mouse only. The keyboard stays here, so the desktop shortcut
            # still works to switch back.
            log.warning("no keyboard access, controlling with the mouse only")
        self.pressed.clear()
        self.keys = NetworkKeyboard(self.link, self.peer["platform"])
        self.state = "remote"
        log.info("now controlling %s", self.peer["name"])
        self.link.send(net.ENTER, self.back, 1 if self.entry else 0, round(self.entry[1] * 65535) if self.entry else 0)
        self.set_output(NetworkMouse(self.link, self.peer.get("invert_scroll", False),
                                     self.peer.get("speed", 1.0)), self.keys)

    def _leave(self):
        """Back to this device, from any state."""
        was_remote = self.state == "remote"
        link, self.link = self.link, None
        self.state, self.peer, self.keys = "local", None, None
        if self.keyboards:
            self.keyboards.close()
            self.keyboards = None
        if link:
            link.send(net.RELEASE)
            link.close()
        if was_remote:
            self.set_output(None, None)
            log.info("back to this device")

    def _key(self, code, value):
        """Forward one key. False if it switched us away."""
        same = _SAME_KEY.get(code, code)
        (self.pressed.add if value else self.pressed.discard)(same)
        if value == 1:
            if self.pressed >= EMERGENCY:
                self.action("local")
                return False
            shortcut = {_SAME_KEY.get(c, c) for c in mm.parse_combo(self.get_config().remote_shortcut)}
            if shortcut and self.pressed == shortcut:
                self.action("next")
                return False
        self.keys.key(code, value)
        return True

    # --- control socket ---
    def status(self):
        return {
            "state": self.state,
            "peer": self.peer["fingerprint"] if self.peer else None,
            "name": self.peer["name"] if self.peer else None,
            "keyboard": bool(self.state == "remote" and self.keyboards and self.keyboards.fds),
            "error": self.error,
            "edges": sorted(self.sides) if self.watcher else [],
        }

    def _serve_ctl(self):
        try:
            conn, _ = self.listener.accept()
        except OSError:
            return
        with conn:
            try:
                conn.settimeout(0.2)
                command = conn.recv(256).decode("ascii", "replace").strip()
                if command == "reload":
                    self.reload()
                elif command != "status":
                    self.action(command)
                conn.sendall(json.dumps(self.status()).encode())
            except OSError:
                pass
