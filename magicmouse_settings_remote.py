"""The "Perangkat lain" page of the settings app: pairing, paired devices,
switching, and letting this device be controlled."""

import os
import queue
import shlex
import subprocess
import threading

from gi.repository import Adw, Gio, GLib, Gtk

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


def icon_button(icon, tooltip, callback):
    button = Gtk.Button(icon_name=icon, tooltip_text=tooltip, valign=Gtk.Align.CENTER)
    button.add_css_class("flat")
    button.connect("clicked", lambda _b: callback())
    return button


def text_button(label, callback):
    button = Gtk.Button(label=label, valign=Gtk.Align.CENTER)
    button.connect("clicked", lambda _b: callback())
    return button


class RemotePage(Adw.PreferencesPage):
    def __init__(self, window, systemctl):
        super().__init__()
        self.window, self.systemctl = window, systemctl
        self.store = net.PeerStore()
        self.shown = None
        self.pairing = None   # threading.Event that cancels pairing mode
        self.rows = []

        self.targets = Adw.PreferencesGroup(
            title="Kontrol dari sini",
            description="Pakai mouse dan keyboard ini di perangkat lain di jaringan yang sama")
        self.targets.set_header_suffix(text_button("Tambah…", self.on_add))
        self.state_row = Adw.ActionRow(title="Mode remote")
        self.switch_button = text_button("Pindah", self.on_switch)
        self.state_row.add_suffix(self.switch_button)
        self.targets.add(self.state_row)
        self.access_row = Adw.ActionRow(title="Akses keyboard")
        self.access_button = text_button("Izinkan…", self.on_access)
        self.access_row.add_suffix(self.access_button)
        self.targets.add(self.access_row)
        self.refresh_access()
        self.add(self.targets)

        keys = Adw.PreferencesGroup(
            title="Shortcut",
            description="Pindah ke perangkat berikutnya, lalu kembali ke sini. "
                        "Ctrl+Alt+Shift+Esc selalu kembali ke perangkat ini.")
        entry = Adw.EntryRow(title="Kombinasi tombol", show_apply_button=True)
        entry.set_text(window.cfg.remote_shortcut)
        entry.connect("apply", self.on_shortcut)
        window.setters["remote_shortcut"] = entry.set_text
        keys.add(entry)
        install = Adw.ActionRow(title="Pasang di GNOME", subtitle="Supaya shortcut bekerja dari perangkat ini")
        install.add_suffix(text_button("Pasang", self.on_install_shortcut))
        keys.add(install)
        self.add(keys)

        self.controllers = Adw.PreferencesGroup(
            title="Izinkan perangkat ini dikontrol",
            description="Perangkat yang di-pair bisa mengetik dan mengklik apa pun di sini")
        self.receiver_row = Adw.ActionRow(title="Terima kontrol")
        self.receiver = Gtk.Switch(valign=Gtk.Align.CENTER)
        self.receiver_handler = self.receiver.connect("notify::active", self.on_receiver)
        self.receiver_row.add_suffix(self.receiver)
        self.receiver_row.set_activatable_widget(self.receiver)
        self.controllers.add(self.receiver_row)
        self.pair_row = Adw.ActionRow(title="Pairing baru")
        self.pair_button = text_button("Mulai", self.on_accept)
        self.pair_row.add_suffix(self.pair_button)
        self.controllers.add(self.pair_row)
        self.add(self.controllers)
        self.set_pair_hint()

    @staticmethod
    def keyboard_access():
        boards = sw.Keyboards()
        found = bool(boards.fds)
        boards.close()
        return found

    # --- keyboard access ---
    def refresh_access(self):
        granted, access = os.path.exists(ACCESS_RULE), self.keyboard_access()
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

    # --- state ---
    def refresh(self):
        peers = self.store.all()
        if peers != self.shown:
            self.shown = peers
            self.rebuild(peers)
        try:
            status = sw.ctl("status", timeout=0.3)
        except (OSError, ValueError):
            status = None
        targets = any(p["role"] == "target" for p in peers)
        if status is None:
            text = "Driver tidak berjalan, atau perlu dimulai ulang"
        elif status["state"] == "remote":
            text = f"Mengontrol {status['name']}" + ("" if status["keyboard"] else " (hanya mouse)")
        elif status["state"] != "local":
            text = f"Menghubungkan ke {status['name']}…"
        elif status["error"]:
            text = status["error"]
        else:
            text = "Di perangkat ini" if targets else "Belum ada perangkat"
        self.state_row.set_subtitle(GLib.markup_escape_text(text))
        away = bool(status) and status["state"] != "local"
        self.switch_button.set_label("Kembali" if away else "Pindah")
        self.switch_button.set_sensitive(status is not None and (away or targets))

        state = self.systemctl("is-active", service=RECEIVER)[1]
        enabled = self.systemctl("is-enabled", service=RECEIVER)[1]
        missing = "not-found" in enabled or "No such file" in enabled or not enabled
        self.receiver_row.set_subtitle(
            "Service belum terpasang (install.sh atau paket .deb)" if missing else
            "Gagal berjalan, lihat journalctl --user -u magic-mouse-receiver" if state == "failed" else
            f"Aktif di port {net.PORT}" if state == "active" else "Mati")
        self.receiver.set_sensitive(not missing)
        with self.receiver.handler_block(self.receiver_handler):
            self.receiver.set_active(state == "active")

    def rebuild(self, peers):
        for group, row in self.rows:
            group.remove(row)
        self.rows = []
        for peer in peers:
            group, row = ((self.targets, self.target_row(peer)) if peer["role"] == "target"
                          else (self.controllers, self.controller_row(peer)))
            group.add(row)
            self.rows.append((group, row))

    def target_row(self, peer):
        fp = peer["fingerprint"]
        row = Adw.ExpanderRow(title=GLib.markup_escape_text(peer["name"]),
                              subtitle=GLib.markup_escape_text(f"{peer['platform'].capitalize()} · {peer['host']}"))
        host = Adw.EntryRow(title="Alamat IP atau nama host", show_apply_button=True)
        host.set_text(peer["host"])
        host.connect("apply", lambda r: self.store.update("target", fp, host=r.get_text().strip()))
        row.add_row(host)
        invert = Adw.ActionRow(title="Balik arah scroll", subtitle="Untuk natural scrolling di Windows")
        toggle = Gtk.Switch(valign=Gtk.Align.CENTER, active=peer.get("invert_scroll", False))
        toggle.connect("notify::active", lambda w, _p: self.store.update("target", fp, invert_scroll=w.get_active()))
        invert.add_suffix(toggle)
        invert.set_activatable_widget(toggle)
        row.add_row(invert)
        actions = Adw.ActionRow(title="Perangkat ini")
        actions.add_suffix(text_button("Kontrol sekarang", lambda: self.command(fp)))
        actions.add_suffix(icon_button("user-trash-symbolic", "Hapus pairing", lambda: self.on_remove(peer)))
        row.add_row(actions)
        return row

    def controller_row(self, peer):
        row = Adw.ActionRow(title=GLib.markup_escape_text(peer["name"]), subtitle="Boleh mengontrol perangkat ini")
        row.add_suffix(icon_button("user-trash-symbolic", "Hapus pairing", lambda: self.on_remove(peer)))
        return row

    # --- actions ---
    def command(self, name):
        try:
            sw.ctl(name)
        except (OSError, ValueError) as e:
            self.window.toast(f"Driver tidak bisa dihubungi: {e}")
        self.refresh()

    def on_switch(self):
        self.command("local" if self.switch_button.get_label() == "Kembali" else "next")

    def on_remove(self, peer):
        if peer["role"] == "target":
            try:
                if sw.ctl("status")["peer"] == peer["fingerprint"]:
                    sw.ctl("local")
            except (OSError, ValueError):
                pass
        self.store.remove(peer["role"], peer["fingerprint"])
        self.refresh()

    def on_shortcut(self, row):
        combo = row.get_text().strip()
        if len(mm.parse_combo(combo)) < 2:
            self.window.toast("Pakai minimal dua tombol, mis. super+ctrl+m")
            return
        self.window.set_value("remote_shortcut", combo)
        install_gnome_shortcut(combo, only_update=True)

    def on_install_shortcut(self):
        combo = self.window.cfg.remote_shortcut
        self.window.toast(f"Shortcut {combo} terpasang" if install_gnome_shortcut(combo) else
                          "GNOME tidak ditemukan. Pasang sendiri untuk perintah: magic-mouse-driver ctl next")

    def on_receiver(self, switch, _pspec):
        code, out = self.systemctl(*(("enable", "--now") if switch.get_active() else ("disable", "--now")),
                                   service=RECEIVER)
        if code:
            self.window.toast(out.splitlines()[-1] if out else "systemctl gagal")
        self.refresh()

    # --- pairing ---
    def ask(self, code, name):
        """Called from a worker thread: show the code and wait for the answer."""
        answer = queue.SimpleQueue()

        def show():
            dialog = Adw.MessageDialog(
                transient_for=self.window, modal=True, heading=f"{code[:3]} {code[3:]}",
                body=f"Apakah kode yang sama tampil di “{name}”?\nJika berbeda, jangan lanjutkan.")
            dialog.add_response("no", "Batal")
            dialog.add_response("yes", "Kode sama")
            dialog.set_response_appearance("yes", Adw.ResponseAppearance.SUGGESTED)
            dialog.set_close_response("no")
            dialog.connect("response", lambda _d, r: answer.put(r == "yes"))
            dialog.present()
            return GLib.SOURCE_REMOVE

        GLib.idle_add(show)
        return answer.get()

    def in_background(self, work, done):
        """Run work() in a thread, then done(result, error text) in the UI."""
        def run():
            result, error = None, None
            try:
                result = work()
            except ImportError:
                error = "Paket python3-cryptography belum terpasang"
            except (OSError, ValueError, net.PairingError) as e:
                error = f"Pairing gagal: {e}"
            GLib.idle_add(lambda: done(result, error) and False)

        threading.Thread(target=run, daemon=True).start()

    def on_add(self):
        dialog = Adw.MessageDialog(
            transient_for=self.window, modal=True, heading="Tambah perangkat",
            body="Di perangkat tujuan, mulai mode pairing dulu. Lalu pilih dari daftar atau isi alamatnya.")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        entry = Gtk.Entry(placeholder_text="Alamat IP atau nama host", activates_default=True)
        found = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        found.append(Gtk.Label(label="Mencari…"))
        box.append(found)
        box.append(entry)
        dialog.set_extra_child(box)
        dialog.add_response("cancel", "Batal")
        dialog.add_response("pair", "Pair")
        dialog.set_response_appearance("pair", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("pair")
        dialog.set_close_response("cancel")
        dialog.set_response_enabled("pair", False)
        entry.connect("changed", lambda e: dialog.set_response_enabled("pair", bool(e.get_text().strip())))

        def show_found(devices, _error):
            found.remove(found.get_first_child())
            for host, name, _platform in devices or []:
                found.append(text_button(f"{name} ({host})", lambda host=host: entry.set_text(host)))
            if not devices:
                found.append(Gtk.Label(label="Tidak ada yang ditemukan otomatis"))

        def respond(_dialog, response):
            if response == "pair":
                self.pair_with(entry.get_text().strip())

        dialog.connect("response", respond)
        dialog.present()
        self.in_background(net.discover, show_found)

    def pair_with(self, host):
        def done(peer, error):
            self.window.toast(error or f"{peer['name']} berhasil di-pair")
            self.refresh()
            if peer and not self.has_access and os.path.exists(ACCESS_HELPER):
                self.ask_access()

        self.in_background(lambda: net.pair_with(host, net.Identity(), self.store, self.ask), done)

    def set_pair_hint(self):
        self.pair_row.set_subtitle("Menunggu perangkat utama… (maksimal 2 menit)" if self.pairing else
                                   "Mulai, lalu tekan Tambah di perangkat utama")
        self.pair_button.set_label("Batal" if self.pairing else "Mulai")

    def on_accept(self):
        if self.pairing:
            self.pairing.set()
            return
        cancel = self.pairing = threading.Event()
        self.set_pair_hint()

        def done(peer, error):
            self.pairing = None
            self.set_pair_hint()
            if peer and not self.receiver.get_active():
                self.window.toast(f"{peer['name']} di-pair. Nyalakan “Terima kontrol” untuk memakainya.")
            elif not cancel.is_set():
                self.window.toast(error or (f"{peer['name']} berhasil di-pair" if peer else "Waktu pairing habis"))
            self.refresh()

        self.in_background(lambda: net.accept_pairing(net.Identity(), self.store, self.ask, cancel.is_set), done)
