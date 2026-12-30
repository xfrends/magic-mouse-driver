"""The "Perangkat" page of the settings app: devices nearby, pairing, placing
them beside this screen, and letting this computer be controlled."""

import os
import queue
import shlex
import subprocess
import threading
import time

from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk, Pango

import magicmouse_driver as mm
import magicmouse_remote as net
import magicmouse_switch as sw

HERE = os.path.dirname(os.path.realpath(__file__))
ACCESS_HELPER = "/usr/lib/magic-mouse-driver/keyboard-access"   # from the .deb, runs as root
ACCESS_RULE = "/etc/udev/rules.d/71-magic-mouse-remote.rules"
RECEIVER = "magic-mouse-receiver.service"
MEDIA_KEYS = "org.gnome.settings-daemon.plugins.media-keys"
BINDING = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/magic-mouse-remote/"


def install_gnome_shortcut(combo, only_update=False):
    """Bind combo to "switch to the next device" in GNOME. False if there is no GNOME."""
    source = Gio.SettingsSchemaSource.get_default()
    if not source or not source.lookup(MEDIA_KEYS, True):
        return False
    keys = Gio.Settings.new(MEDIA_KEYS)
    paths = keys.get_strv("custom-keybindings")
    if BINDING not in paths:
        if only_update:
            return False
        keys.set_strv("custom-keybindings", paths + [BINDING])
    binding = Gio.Settings.new_with_path(MEDIA_KEYS + ".custom-keybinding", BINDING)
    binding.set_string("name", "Magic Mouse: perangkat berikutnya")
    binding.set_string("command", f"/usr/bin/python3 {shlex.quote(os.path.join(HERE, 'magicmouse_driver.py'))} ctl next")
    binding.set_string("binding", sw.gnome_accelerator(combo))
    Gio.Settings.sync()
    return True


CSS = """
.mm-slot > button { padding: 0; }
.mm-tile { padding: 12px 8px; border-radius: 14px; }
.mm-self { background: alpha(@accent_bg_color, .18); border: 2px solid alpha(@accent_bg_color, .7); }
.mm-placed { background: @card_bg_color; border: 2px solid alpha(currentColor, .18); }
.mm-active { background: alpha(@success_color, .16); border-color: @success_color; }
.mm-empty { background: none; border: 2px dashed alpha(currentColor, .22); }
.mm-tile:drop(active) { border-color: @accent_bg_color; background: alpha(@accent_bg_color, .12); }
"""
SIDES = {"left": "kiri", "right": "kanan", "top": "atas", "bottom": "bawah"}
CELLS = {"top": (1, 0), "left": (0, 1), "right": (2, 1), "bottom": (1, 2)}   # around this computer
TILE_HEIGHT = 104


def text_button(label, callback, *classes):
    button = Gtk.Button(label=label, valign=Gtk.Align.CENTER)
    for name in classes:
        button.add_css_class(name)
    button.connect("clicked", lambda _b: callback())
    return button


def text_label(text, *classes):
    label = Gtk.Label(label=text, wrap=True, justify=Gtk.Justification.CENTER)
    for name in classes:
        label.add_css_class(name)
    return label


def keyboard_access():
    boards = sw.Keyboards()
    found = bool(boards.fds)
    boards.close()
    return found


def own_fingerprint():
    try:   # don't create an identity just to look around
        directory = net.config_dir()
        return net.Identity(directory).fingerprint if os.path.exists(os.path.join(directory, "identity.pem")) else ""
    except (OSError, ValueError):
        return ""


def dock_side():
    """The side where GNOME's dock always is, or None."""
    source = Gio.SettingsSchemaSource.get_default()
    name = "org.gnome.shell.extensions.dash-to-dock"
    if not source or not source.lookup(name, True):
        return None
    dock = Gio.Settings.new(name)
    if not dock.get_boolean("dock-fixed") or not dock.get_boolean("extend-height"):
        return None
    side = dock.get_string("dock-position").lower()
    return side if side in SIDES else None


class RemotePage(Adw.PreferencesPage):
    def __init__(self, window, systemctl):
        super().__init__()
        self.window, self.systemctl = window, systemctl
        self.store = net.PeerStore()
        self.nearby = {}      # fingerprint -> discovered device
        self.status = None    # the driver's answer, None if it doesn't run
        self.connecting = None
        self.shown = None
        self.rows = []
        self.me = own_fingerprint()
        self.dock = dock_side()

        css = Gtk.CssProvider()
        css.load_from_data(CSS.encode())
        Gtk.StyleContext.add_provider_for_display(window.get_display(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

        layout = Adw.PreferencesGroup(title="Susunan layar")
        self.layout = layout
        self.desk = Gtk.Grid(column_spacing=12, row_spacing=12, column_homogeneous=True, margin_top=6)
        layout.add(self.desk)
        self.hint = text_label("", "dim-label", "caption")
        self.hint.set_margin_top(10)
        layout.add(self.hint)
        self.add(layout)

        self.devices = Adw.PreferencesGroup(title="Komputer di sekitar")
        self.searching = Gtk.Spinner(spinning=True)
        self.devices.set_header_suffix(self.searching)
        self.add(self.devices)
        self.address = Adw.EntryRow(title="Tidak muncul? Isi alamat IP-nya", show_apply_button=True)
        self.address.connect("apply", lambda r: self.connect_to(r.get_text().strip()))
        by_address = Adw.PreferencesGroup()
        by_address.add(self.address)
        self.add(by_address)

        self.mine = Adw.PreferencesGroup(title="Komputer ini")
        row = Adw.ActionRow(title="Izinkan komputer ini dikontrol")
        self.receiver_row = row
        self.receiver = Gtk.Switch(valign=Gtk.Align.CENTER)
        self.receiver_handler = self.receiver.connect("notify::active", self.on_receiver)
        row.add_suffix(self.receiver)
        row.set_activatable_widget(self.receiver)
        self.mine.add(row)
        self.access_row = Adw.ActionRow(title="Akses keyboard")
        self.access_button = text_button("Izinkan…", self.on_access)
        self.access_row.add_suffix(self.access_button)
        self.mine.add(self.access_row)
        self.refresh_access()
        keys = Adw.ExpanderRow(title="Pindah dengan shortcut",
                               subtitle="Opsional. Ctrl+Alt+Shift+Esc selalu kembali ke komputer ini.")
        entry = Adw.EntryRow(title="Kombinasi tombol", show_apply_button=True)
        entry.set_text(window.cfg.remote_shortcut)
        entry.connect("apply", self.on_shortcut)
        window.add_setter("remote_shortcut", entry.set_text)
        keys.add_row(entry)
        install = Adw.ActionRow(title="Aktifkan di komputer ini", subtitle="Menambahkan shortcut ke pengaturan GNOME")
        install.add_suffix(text_button("Aktifkan", self.on_install_shortcut))
        keys.add_row(install)
        self.mine.add(keys)
        self.add(self.mine)

        self.connect("map", lambda _w: threading.Thread(target=self.look_around, daemon=True).start())
        self.rebuild()

    # --- data ---
    def look_around(self):
        """Keep the list of devices current while the page is visible."""
        while self.get_mapped():
            found = net.discover(1.5)
            GLib.idle_add(self.on_nearby, found)
            time.sleep(2.5)

    def on_nearby(self, found):
        self.nearby = {d["fingerprint"]: d for d in found if d["fingerprint"] != self.me}
        for peer in self.store.role("target"):
            device = self.nearby.get(peer["fingerprint"])
            if device and device["host"] != peer["host"]:
                self.store.update("target", peer["fingerprint"], host=device["host"])
        self.rebuild()
        return GLib.SOURCE_REMOVE

    @staticmethod
    def collect(systemctl):
        """Slow lookups, called outside the UI thread."""
        try:
            status = sw.ctl("status", timeout=0.5)
        except (OSError, ValueError):
            status = None
        return status, systemctl("is-active", service=RECEIVER)[1], systemctl("is-enabled", service=RECEIVER)[1]

    def refresh(self, data):
        self.status, state, enabled = data
        missing = "not-found" in enabled or "No such file" in enabled or not enabled
        self.receiver_row.set_subtitle(
            "Service belum terpasang (install.sh atau paket .deb)" if missing else
            "Gagal berjalan, lihat journalctl --user -u magic-mouse-receiver" if state == "failed" else
            "Komputer ini muncul di komputer lain. Permintaan baru tetap harus kamu setujui di sini."
            if state == "active" else "Nyalakan supaya komputer ini muncul di komputer lain")
        self.receiver.set_sensitive(not missing)
        with self.receiver.handler_block(self.receiver_handler):
            self.receiver.set_active(state == "active")
        self.rebuild()

    def presence(self, peer):
        """(text, is being controlled)"""
        if self.status and self.status["peer"] == peer["fingerprint"]:
            return ("Sedang dikontrol", True) if self.status["state"] == "remote" else ("Menghubungkan…", False)
        return ("Siap" if peer["fingerprint"] in self.nearby else "Tidak terlihat di jaringan"), False

    # --- view ---
    def rebuild(self):
        peers = self.store.all()
        state = (peers, sorted(self.nearby.items()), self.status, self.connecting)
        if repr(state) == self.shown:
            return
        self.shown = repr(state)
        open_rows = {fp for _g, row, fp in self.rows if fp and row.get_expanded()}
        for group, row, _fp in self.rows:
            group.remove(row)
        self.rows = []
        targets = [p for p in peers if p["role"] == "target"]

        while child := self.desk.get_first_child():
            self.desk.remove(child)
        placed = {p["side"]: p for p in targets if p.get("side")}
        for side, cell in CELLS.items():
            self.desk.attach(self.tile(side, placed.get(side)), *cell, 1, 1)
        me = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, valign=Gtk.Align.FILL)
        for name in ("mm-tile", "mm-self"):
            me.add_css_class(name)
        me.set_size_request(-1, TILE_HEIGHT)
        me.append(Gtk.Image(icon_name="video-display-symbolic", pixel_size=32, vexpand=True))
        me.append(text_label("Komputer ini", "heading"))
        self.desk.attach(me, 1, 1, 1, 1)
        self.layout.set_visible(bool(targets))
        self.hint.set_label(self.hint_text(placed))

        for peer in targets:
            self.put(self.devices, self.device_row(peer, peer["fingerprint"] in open_rows), peer["fingerprint"])
        known = {p["fingerprint"] for p in targets}
        new = [d for d in self.nearby.values() if d["fingerprint"] not in known]
        for device in sorted(new, key=lambda d: d["name"]):
            row = Adw.ActionRow(title=GLib.markup_escape_text(device["name"]),
                                subtitle="Windows" if device["platform"] == "windows" else "Linux")
            row.add_prefix(Gtk.Image(icon_name="computer-symbolic"))
            busy = self.connecting == device["host"]
            button = text_button("Menunggu…" if busy else "Hubungkan",
                                 lambda host=device["host"]: self.connect_to(host), "suggested-action")
            button.set_sensitive(not self.connecting)
            row.add_suffix(button)
            self.put(self.devices, row)
        if not new and not targets:
            row = Adw.ActionRow(
                title="Mencari komputer lain…",
                subtitle="Linux: buka Magic Mouse di sana, lalu nyalakan “Izinkan komputer ini dikontrol”.\n"
                         "Windows: buka magic-mouse-receiver.exe.")
            row.add_prefix(Gtk.Image(icon_name="network-workgroup-symbolic"))
            self.put(self.devices, row)
        for peer in peers:
            if peer["role"] == "controller":
                row = Adw.ActionRow(title=GLib.markup_escape_text(peer["name"]), subtitle="Boleh mengontrol komputer ini")
                row.add_suffix(text_button("Cabut", lambda peer=peer: self.forget(peer), "flat"))
                self.put(self.mine, row)

    def put(self, group, row, fp=None):
        group.add(row)
        self.rows.append((group, row, fp))

    def hint_text(self, placed):
        if "edges" not in (self.status or {}):
            return "Driver mouse tidak berjalan, atau perlu dimulai ulang setelah pembaruan."
        if not placed:
            return "Klik salah satu sisi untuk meletakkan perangkat di sana."
        if not self.status.get("edges"):
            return "Tepi layar belum aktif. Tunggu sebentar, atau tekan “Kontrol” di bawah."
        *names, last = [name for side, name in SIDES.items() if side in placed]
        sides = f"{', '.join(names)} atau {last}" if names else last
        text = f"Dorong kursor ke tepi {sides} layar untuk pindah. Dorong balik dari sana untuk kembali."
        if self.dock in placed:
            text += (f" Kalau dock di tepi {SIDES[self.dock]} menghalangi, pindahkan perangkat ke sisi lain atau "
                     "aktifkan sembunyi otomatis untuk dock.")
        return text

    def tile(self, side, peer):
        button = Gtk.MenuButton(has_frame=False)
        button.add_css_class("mm-slot")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.set_size_request(-1, TILE_HEIGHT)
        if peer:
            text, active = self.presence(peer)
            box.append(Gtk.Image(icon_name="computer-symbolic", pixel_size=28, vexpand=True))
            name = text_label(peer["name"], "heading")
            name.set_wrap(False)
            name.set_ellipsize(Pango.EllipsizeMode.END)
            name.set_max_width_chars(16)
            box.append(name)
            state = text_label(text, "caption", "dim-label")
            state.set_wrap(False)
            state.set_ellipsize(Pango.EllipsizeMode.END)
            box.append(state)
            source = Gtk.DragSource(actions=Gdk.DragAction.MOVE)
            source.connect("prepare", lambda *_a: Gdk.ContentProvider.new_for_value(peer["fingerprint"]))
            source.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
            button.add_controller(source)
        else:
            active = False
            box.append(Gtk.Image(icon_name="list-add-symbolic", pixel_size=20, vexpand=True))
            box.append(text_label(f"Letakkan di {SIDES[side]}", "caption", "dim-label"))
        for name in ("mm-tile", "mm-placed" if peer else "mm-empty", *(["mm-active"] if active else [])):
            box.add_css_class(name)
        button.set_child(box)
        drop = Gtk.DropTarget.new(GObject.TYPE_STRING, Gdk.DragAction.MOVE)
        drop.connect("drop", lambda _t, fp, _x, _y: self.place(fp, side) or True)
        button.add_controller(drop)
        button.set_create_popup_func(lambda b: b.set_popover(self.tile_menu(side, peer, active)))
        return button

    def tile_menu(self, side, peer, active):
        popover = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)

        def item(label, callback):
            def run():
                popover.popdown()
                callback()
            button = text_button(label, run, "flat")
            button.get_child().set_xalign(0)
            box.append(button)

        if peer:
            fp = peer["fingerprint"]
            item("Kembali ke sini" if active else "Kontrol sekarang", lambda: self.command("local" if active else fp))
            for other, name in SIDES.items():
                if other != side:
                    item(f"Pindahkan ke {name}", lambda other=other: self.place(fp, other))
            item("Lepaskan dari sisi ini", lambda: self.place(fp, None))
        else:
            for p in self.store.role("target"):
                item(p["name"], lambda fp=p["fingerprint"]: self.place(fp, side))
        popover.set_child(box)
        return popover

    def device_row(self, peer, expanded):
        fp = peer["fingerprint"]
        text, active = self.presence(peer)
        row = Adw.ExpanderRow(title=GLib.markup_escape_text(peer["name"]), subtitle=text, expanded=expanded)
        row.add_prefix(Gtk.Image(icon_name="computer-symbolic"))
        control = text_button("Kembali" if active else "Kontrol", lambda: self.command("local" if active else fp))
        control.set_sensitive(self.status is not None)
        row.add_action(control)
        speed = Adw.ActionRow(title="Kecepatan kursor")
        scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0.3, 3.0, 0.1)
        scale.set_value(peer.get("speed", 1.0))
        scale.set_hexpand(True)
        scale.set_size_request(220, -1)
        scale.add_mark(1.0, Gtk.PositionType.BOTTOM, None)
        scale.connect("value-changed", lambda w: self.save_later(fp, speed=round(w.get_value(), 1)))
        speed.add_suffix(scale)
        row.add_row(speed)
        invert = Adw.ActionRow(title="Balik arah scroll")
        toggle = Gtk.Switch(valign=Gtk.Align.CENTER, active=peer.get("invert_scroll", False))
        toggle.connect("notify::active", lambda w, _p: self.save_later(fp, invert_scroll=w.get_active()))
        invert.add_suffix(toggle)
        invert.set_activatable_widget(toggle)
        row.add_row(invert)
        forget = Adw.ActionRow(title="Lupakan komputer ini", subtitle="Untuk memakainya lagi, hubungkan ulang")
        forget.add_suffix(text_button("Lupakan", lambda: self.forget(peer), "destructive-action"))
        row.add_row(forget)
        return row

    # --- actions ---
    def save_later(self, fp, **changes):
        """Store a device setting without rebuilding the row being used."""
        self.store.update("target", fp, **changes)
        self.shown = repr((self.store.all(), sorted(self.nearby.items()), self.status, self.connecting))

    def command(self, name):
        try:
            self.status = sw.ctl(name)
        except (OSError, ValueError):
            self.window.toast("Driver mouse tidak berjalan, atau perlu dimulai ulang")
        self.rebuild()

    def place(self, fp, side):
        """Put a device at a side; whatever was there swaps or moves out."""
        targets = self.store.role("target")
        old = next((p.get("side") for p in targets if p["fingerprint"] == fp), None)
        for p in targets:
            if side and p.get("side") == side and p["fingerprint"] != fp:
                self.store.update("target", p["fingerprint"], side=old)
        self.store.update("target", fp, side=side)
        self.command("reload")

    def forget(self, peer):
        if self.status and self.status["peer"] == peer["fingerprint"]:
            self.command("local")
        self.store.remove(peer["role"], peer["fingerprint"])
        self.command("reload")

    def on_shortcut(self, row):
        combo = row.get_text().strip()
        if len(mm.parse_combo(combo)) < 2:
            self.window.toast("Pakai minimal dua tombol, mis. super+ctrl+m")
            return
        self.window.set_value("remote_shortcut", combo)
        install_gnome_shortcut(combo, only_update=True)

    def on_install_shortcut(self):
        combo = self.window.cfg.remote_shortcut
        self.window.toast(f"Shortcut {combo} aktif" if install_gnome_shortcut(combo) else
                          "GNOME tidak ditemukan. Pasang sendiri untuk perintah: magic-mouse-driver ctl next")

    def on_receiver(self, switch, _pspec):
        code, out = self.systemctl(*(("enable", "--now") if switch.get_active() else ("disable", "--now")),
                                   service=RECEIVER)
        if code:
            self.window.toast(out.splitlines()[-1] if out else "systemctl gagal")
        self.window.refresh_soon()

    # --- pairing ---
    def ask(self, code, name):
        """Called from a worker thread: show the code and wait for the answer."""
        answer = queue.SimpleQueue()

        def show():
            dialog = Adw.MessageDialog(
                transient_for=self.window, modal=True, heading=f"{code[:3]} {code[3:]}",
                body=f"Kode yang sama harus tampil di “{name}”. Setujui juga di sana.\n"
                     "Kalau kodenya berbeda, batalkan.")
            dialog.add_response("no", "Batal")
            dialog.add_response("yes", "Kode sama")
            dialog.set_response_appearance("yes", Adw.ResponseAppearance.SUGGESTED)
            dialog.set_close_response("no")
            dialog.connect("response", lambda _d, r: answer.put(r == "yes"))
            dialog.present()
            return GLib.SOURCE_REMOVE

        GLib.idle_add(show)
        return answer.get()

    def connect_to(self, host):
        if not host or self.connecting:
            return
        self.connecting = host
        self.rebuild()

        def run():
            peer, error = None, None
            try:
                peer = net.pair_with(host, net.Identity(), self.store, self.ask)
            except ImportError:
                error = "Paket python3-cryptography belum terpasang"
            except net.PairingError as e:
                error = {"cancelled": "Dibatalkan", "rejected on the other device": "Ditolak di komputer tujuan"}.get(
                    str(e), f"Gagal terhubung: {e}")
            except (OSError, ValueError):
                error = f"{host} tidak bisa dihubungi. Pastikan komputer itu mengizinkan dirinya dikontrol."
            GLib.idle_add(self.on_connected, peer, error)

        threading.Thread(target=run, daemon=True).start()

    def on_connected(self, peer, error):
        self.connecting = None
        if error:
            self.window.toast(error)
            self.rebuild()
            return GLib.SOURCE_REMOVE
        self.address.set_text("")
        taken = {p.get("side") for p in self.store.role("target")}
        order = sorted(("right", "left", "top", "bottom"), key=lambda s: s == self.dock)
        side = next((s for s in order if s not in taken), None)
        if side:
            self.place(peer["fingerprint"], side)
            self.window.toast(f"{peer['name']} terhubung. Dorong kursor ke tepi {SIDES[side]} layar untuk pindah.")
        else:
            self.window.toast(f"{peer['name']} terhubung")
        self.rebuild()
        if not self.has_access and os.path.exists(ACCESS_HELPER):
            self.ask_access()
        return GLib.SOURCE_REMOVE

    # --- keyboard access ---
    def refresh_access(self):
        granted, access = os.path.exists(ACCESS_RULE), keyboard_access()
        helper = os.path.exists(ACCESS_HELPER)
        self.has_access = access
        if granted and access:
            text = "Diizinkan"
        elif access:
            text = "Sudah punya akses lewat grup input"
        elif granted:
            text = "Diizinkan, tetapi belum aktif. Coba login ulang."
        elif helper:
            text = "Belum diizinkan, jadi hanya mouse yang ikut pindah"
        else:
            text = "Tidak ada akses. Tambahkan user ke grup input (lihat README)."
        self.access_row.set_subtitle(text)
        self.access_button.set_label("Cabut izin" if granted else "Izinkan…")
        self.access_button.set_visible(helper and (granted or not access))
        self.access_row.set_visible(granted or not access)   # nothing to decide otherwise

    def on_access(self):
        if os.path.exists(ACCESS_RULE):
            try:
                sw.ctl("local")   # stop using the keyboard before losing it
            except (OSError, ValueError):
                pass
            self.change_access("revoke")
        else:
            self.ask_access()

    def ask_access(self):
        dialog = Adw.MessageDialog(
            transient_for=self.window, modal=True, heading="Izinkan akses keyboard?",
            body="Supaya ketikanmu bisa dikirim ke perangkat lain, driver harus bisa membaca keyboard.\n\n"
                 "Izin ini berlaku untuk semua program yang kamu jalankan, bukan hanya Magic Mouse. "
                 "Program-program itu jadi bisa membaca semua ketikan, termasuk password.\n\n"
                 "Tanpa izin ini, mouse tetap bisa dipakai di perangkat lain. Izin bisa dicabut kapan saja di sini.")
        dialog.add_response("no", "Hanya mouse")
        dialog.add_response("yes", "Izinkan")
        dialog.set_default_response("no")
        dialog.set_close_response("no")
        dialog.connect("response", lambda _d, r: self.change_access("grant") if r == "yes" else None)
        dialog.present()

    def change_access(self, verb):
        """Run the helper as root; the desktop asks for the admin password."""
        self.access_button.set_sensitive(False)

        def done(code, error):
            self.access_button.set_sensitive(True)
            self.refresh_access()
            if code == 0:
                self.window.toast("Akses keyboard diizinkan" if verb == "grant" else "Izin keyboard dicabut")
            elif code != 126:   # 126: the password prompt was closed
                self.window.toast(f"Izin tidak berubah: {error or 'tidak diotorisasi'}")
            return GLib.SOURCE_REMOVE

        def run():
            try:
                r = subprocess.run(["pkexec", ACCESS_HELPER, verb], capture_output=True, text=True)
                result = r.returncode, (r.stderr.strip().splitlines() or [""])[-1]
            except OSError as e:
                result = 1, str(e)
            GLib.idle_add(done, *result)

        threading.Thread(target=run, daemon=True).start()
