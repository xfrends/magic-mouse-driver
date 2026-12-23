#!/usr/bin/env python3
"""magic-mouse-receiver: lets a paired device control this one with its Magic
Mouse and keyboard.

  magic-mouse-receiver          run the receiver (Linux: as a user service)
  magic-mouse-receiver pair     pair with a new controlling device
  magic-mouse-receiver list     show who may control this device
  magic-mouse-receiver remove <fingerprint>

On Windows it opens a small window instead (packaged as an .exe).
"""

import argparse
import logging
import os
import signal
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))

import magicmouse_remote as net  # noqa: E402

log = logging.getLogger("magic-mouse-driver")

BUTTONS = (0x110, 0x111, 0x112, 0x113, 0x114)   # left right middle side extra


# --- Linux: uinput -------------------------------------------------------------
class LinuxInjector:
    def __init__(self):
        import magicmouse_driver as mm
        self.mm = mm
        self.mouse = mm.VirtualMouse()
        self.keyboard = mm.VirtualKeyboard(range(1, 256), "Magic Mouse remote keyboard (magic-mouse-driver)")
        self.down = set()

    def motion(self, dx, dy):
        self.mouse.emit(self.mm.EV_REL, self.mm.REL_X, dx)
        self.mouse.emit(self.mm.EV_REL, self.mm.REL_Y, dy)
        self.mouse.syn()

    def button(self, code, value):
        self.mouse.key(code, 1 if value else 0)
        self.mouse.syn()

    def wheel(self, v, h):
        self.mouse.scroll(v, h)
        self.mouse.syn()

    def key(self, code, value):
        if value == 2 or not 0 < code < 256:   # the desktop does its own key repeat
            return
        (self.down.add if value else self.down.discard)(code)
        self.keyboard.key(code, value)

    def release_all(self):
        for code in list(self.down):
            self.key(code, 0)
        self.mouse.release_all()

    def close(self):
        self.release_all()
        self.mouse.close()
        self.keyboard.close()


# --- Windows: SendInput ----------------------------------------------------------
# evdev codes 1..88 are PC set-1 scan codes; these need the E0 prefix.
EXTENDED = {
    96: 0x1C, 97: 0x1D, 98: 0x35, 99: 0x37, 100: 0x38, 102: 0x47, 103: 0x48, 104: 0x49,
    105: 0x4B, 106: 0x4D, 107: 0x4F, 108: 0x50, 109: 0x51, 110: 0x52, 111: 0x53,
    113: 0x20, 114: 0x2E, 115: 0x30, 125: 0x5B, 126: 0x5C, 127: 0x5D,
    158: 0x6A, 159: 0x69, 163: 0x19, 164: 0x22, 165: 0x10, 166: 0x24,
}
BY_VK = {69: 0x90, 119: 0x13}   # Num Lock and Pause share a scan code
KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP, KEYEVENTF_SCANCODE = 1, 2, 8
MOUSEEVENTF_MOVE, MOUSEEVENTF_WHEEL, MOUSEEVENTF_HWHEEL = 0x0001, 0x0800, 0x1000
# button: (down flag, up flag, mouseData)
WIN_BUTTONS = {
    0x110: (0x0002, 0x0004, 0), 0x111: (0x0008, 0x0010, 0), 0x112: (0x0020, 0x0040, 0),
    0x113: (0x0080, 0x0100, 1), 0x114: (0x0080, 0x0100, 2),
}


def windows_key(code, value):
    """(virtual key, scan code, flags) for SendInput, or None if there is no such key."""
    up = 0 if value else KEYEVENTF_KEYUP
    if code in BY_VK:
        return BY_VK[code], 0, up | (KEYEVENTF_EXTENDEDKEY if code == 69 else 0)
    if code in EXTENDED:
        return 0, EXTENDED[code], up | KEYEVENTF_SCANCODE | KEYEVENTF_EXTENDEDKEY
    if 1 <= code <= 88 and code not in (84, 85):
        return 0, code, up | KEYEVENTF_SCANCODE
    return None


class WindowsInjector:
    def __init__(self):
        import ctypes
        from ctypes import wintypes

        ulong_ptr = ctypes.c_size_t

        class MouseInput(ctypes.Structure):
            _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                        ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ulong_ptr)]

        class KeyInput(ctypes.Structure):
            _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                        ("time", wintypes.DWORD), ("dwExtraInfo", ulong_ptr)]

        class Union(ctypes.Union):
            _fields_ = [("mi", MouseInput), ("ki", KeyInput)]

        class Input(ctypes.Structure):
            _anonymous_ = ("u",)
            _fields_ = [("type", wintypes.DWORD), ("u", Union)]

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        send = user32.SendInput
        send.argtypes = (wintypes.UINT, ctypes.POINTER(Input), ctypes.c_int)
        send.restype = wintypes.UINT

        def mouse(flags, dx=0, dy=0, data=0):
            event = Input(type=0)
            event.mi = MouseInput(dx, dy, data & 0xFFFFFFFF, flags, 0, 0)
            send(1, ctypes.byref(event), ctypes.sizeof(Input))

        def key(vk, scan, flags):
            event = Input(type=1)
            event.ki = KeyInput(vk, scan, flags, 0, 0)
            send(1, ctypes.byref(event), ctypes.sizeof(Input))

        self._mouse, self._key = mouse, key
        self.keys, self.buttons = set(), set()

    def motion(self, dx, dy):
        self._mouse(MOUSEEVENTF_MOVE, dx, dy)

    def button(self, code, value):
        if code in WIN_BUTTONS:
            down, up, data = WIN_BUTTONS[code]
            (self.buttons.add if value else self.buttons.discard)(code)
            self._mouse(down if value else up, data=data)

    def wheel(self, v, h):   # same unit as Linux: 120 = one notch, smaller is smooth
        if v:
            self._mouse(MOUSEEVENTF_WHEEL, data=v)
        if h:
            self._mouse(MOUSEEVENTF_HWHEEL, data=h)

    def key(self, code, value):
        event = windows_key(code, value)
        if event:
            (self.keys.add if value else self.keys.discard)(code)
            self._key(*event)

    def release_all(self):
        for code in list(self.keys):
            self.key(code, 0)
        for code in list(self.buttons):
            self.button(code, 0)

    def close(self):
        self.release_all()


def windows_app():
    import queue
    import tkinter as tk
    from tkinter import messagebox, ttk

    identity, store = net.Identity(), net.PeerStore()
    calls = queue.SimpleQueue()   # work for the Tk thread
    root = tk.Tk()
    root.title("Magic Mouse Receiver")
    root.geometry("400x320")
    status = tk.StringVar(value="Menunggu koneksi")
    frame = ttk.Frame(root, padding=16)
    frame.pack(fill="both", expand=True)
    ttk.Label(frame, text=net.device_name(), font=("Segoe UI", 14, "bold")).pack(anchor="w")
    ttk.Label(frame, textvariable=status, wraplength=360).pack(anchor="w", pady=(0, 12))
    ttk.Label(frame, text="Boleh mengontrol komputer ini:").pack(anchor="w")
    listing = tk.Listbox(frame, height=6)
    listing.pack(fill="both", expand=True, pady=4)
    buttons = ttk.Frame(frame)
    buttons.pack(fill="x", pady=(8, 0))
    peers = []

    def refresh():
        peers[:] = store.role("controller")
        listing.delete(0, "end")
        for p in peers:
            listing.insert("end", p["name"])

    def ask(code, name):
        answer = queue.SimpleQueue()
        calls.put(lambda: answer.put(messagebox.askyesno(
            "Pairing", f"{name} ingin mengontrol komputer ini.\n\nKode: {code[:3]} {code[3:]}\n\n"
                       "Apakah kode yang sama tampil di sana?", default="no", parent=root)))
        return answer.get()

    def pair():
        pair_button.config(state="disabled")
        status.set("Mode pairing (2 menit). Di komputer Linux: Magic Mouse > Perangkat lain > Tambah.")

        def work():
            try:
                peer = net.accept_pairing(identity, store, ask)
                text = f"{peer['name']} berhasil di-pair" if peer else "Waktu pairing habis"
            except (OSError, net.PairingError) as e:
                text = f"Pairing gagal: {e}"
            calls.put(lambda: (status.set(text), pair_button.config(state="normal"), refresh()))

        threading.Thread(target=work, daemon=True).start()

    def remove():
        for i in listing.curselection():
            store.remove("controller", peers[i]["fingerprint"])
        refresh()

    pair_button = ttk.Button(buttons, text="Pairing baru", command=pair)
    pair_button.pack(side="left")
    ttk.Button(buttons, text="Hapus", command=remove).pack(side="left", padx=8)

    def pump():
        while not calls.empty():
            calls.get()()
        root.after(100, pump)

    try:
        receiver = net.Receiver(identity, store, WindowsInjector(), on_status=lambda name: calls.put(
            lambda: status.set(f"Dikontrol oleh {name}" if name else "Menunggu koneksi")))
    except OSError as e:
        messagebox.showerror("Magic Mouse Receiver", f"Tidak bisa membuka port {net.PORT}: {e}")
        return 1
    server = threading.Thread(target=receiver.serve_forever, daemon=True)
    server.start()
    refresh()
    pump()
    root.mainloop()
    receiver.stop()
    server.join(2)
    return 0


# --- command line ------------------------------------------------------------------
def pair_on_terminal(identity, store):
    def ask(code, name):
        print(f"\n{name} ingin mengontrol perangkat ini.\nKode: {code[:3]} {code[3:]}")
        return input("Apakah kode yang sama tampil di sana? [y/T] ").strip().lower() in ("y", "ya", "yes")

    print("Mode pairing aktif 2 menit. Di perangkat utama: Magic Mouse > Perangkat lain > Tambah.")
    try:
        peer = net.accept_pairing(identity, store, ask)
    except (OSError, net.PairingError) as e:
        print(f"Pairing gagal: {e}", file=sys.stderr)
        return 1
    print(f"{peer['name']} berhasil di-pair." if peer else "Waktu pairing habis.")
    return 0 if peer else 1


def main():
    parser = argparse.ArgumentParser(description="Let a paired device control this one.")
    parser.add_argument("command", nargs="?", choices=["run", "pair", "list", "remove"])
    parser.add_argument("fingerprint", nargs="?")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    if sys.platform == "win32" and args.command is None:
        return windows_app()

    store = net.PeerStore()
    if args.command == "list":
        for p in store.role("controller"):
            print(p["fingerprint"], p["name"])
        return 0
    if args.command == "remove":
        if not args.fingerprint:
            parser.error("remove needs a fingerprint (see list)")
        store.remove("controller", args.fingerprint)
        return 0

    identity = net.Identity()
    if args.command == "pair":
        return pair_on_terminal(identity, store)
    injector = WindowsInjector() if sys.platform == "win32" else LinuxInjector()
    receiver = net.Receiver(identity, store, injector)
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: receiver.stop())
    log.info("listening on port %d", receiver.port)
    try:
        receiver.serve_forever()
    finally:
        injector.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
