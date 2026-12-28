#!/usr/bin/env python3
"""Settings window for magic-mouse-driver (GTK 4 + libadwaita).

Edits ~/.config/magic-mouse-driver/config.toml in place (comments are kept),
reloads the user service after every change, and starts/stops it. Only
widgets available in libadwaita 1.2 (Debian 12) are used.
"""

import os
import subprocess
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

import magicmouse_driver as mm  # noqa: E402
from magicmouse_settings_remote import RemotePage  # noqa: E402

APP_ID = "io.github.xfrends.MagicMouseDriver"
SERVICE = "magic-mouse-driver.service"
HERE = os.path.dirname(os.path.realpath(__file__))
EXAMPLE = os.path.join(HERE, "config.example.toml")
PRODUCT_NAMES = {0x030D: "Magic Mouse", 0x0269: "Magic Mouse 2", 0x0323: "Magic Mouse (USB-C)"}

# (key, title, subtitle, widget, lower, upper, step, digits)
# widget: "scale" | "spin" | "switch" | "entry"; "plain" is a scale without numbers
BASIC = [
    ("Scroll", None, [
        ("speed", "Kecepatan scroll", None, "plain", 0.1, 1.5, 0.05, 2),
        ("acceleration", "Percepatan", "Gerakan jari yang cepat men-scroll lebih jauh", "plain", 0.0, 3.0, 0.05, 2),
        ("inertia", "Momentum", "Tetap meluncur setelah jari diangkat", "switch"),
        ("inertia_time", "Lama meluncur", None, "plain", 0.05, 1.0, 0.01, 2),
        ("invert_y", "Balik arah scroll", "Kebalikan dari Natural Scrolling di pengaturan GNOME", "switch"),
    ]),
]
ADVANCED = [
    ("Scroll", "input-mouse-symbolic", [
        ("Scroll", None, [
            ("horizontal_speed", "Pengali horizontal", "Kecepatan tambahan untuk scroll ke samping",
             "scale", 0.1, 3.0, 0.05, 2),
            ("invert_x", "Balik arah horizontal", None, "switch"),
        ]),
        ("Akselerasi", None, [
            ("max_acceleration", "Batas pengali", None, "scale", 1.0, 8.0, 0.1, 1),
            ("accel_threshold", "Mulai dipercepat dari", "Kecepatan jari, unit/detik",
             "spin", 0, 3000, 10, 0),
            ("accel_scale", "Skala akselerasi", "Tambahan kecepatan per +1× gain", "spin", 100, 10000, 50, 0),
        ]),
        ("Momentum", None, [
            ("inertia_min_velocity", "Kecepatan minimal untuk meluncur", "hi-res unit/detik",
             "spin", 0, 5000, 10, 0),
            ("inertia_max_velocity", "Kecepatan maksimal", "hi-res unit/detik", "spin", 500, 50000, 100, 0),
            ("inertia_stop_velocity", "Berhenti di bawah", "hi-res unit/detik", "spin", 1, 500, 1, 0),
            ("inertia_rate", "Laju update", "Hz", "spin", 30, 500, 10, 0),
            ("velocity_window", "Jendela flick", "Detik gerakan terakhir yang diukur", "spin", 0.01, 0.2, 0.005, 3),
            ("lift_timeout", "Batas diam sebelum angkat", "Detik; lebih lama = tanpa momentum",
             "spin", 0.01, 0.5, 0.01, 2),
        ]),
    ]),
    ("Gesture", "input-touchpad-symbolic", [
        ("Swipe dua jari", "Kombinasi tombol, atau remote:next dan remote:local untuk pindah perangkat", [
            ("swipe", "Aktif", None, "switch"),
            ("swipe_distance", "Jarak swipe", "Lebih kecil = lebih peka", "scale", 50, 800, 10, 0),
            ("swipe_left", "Jari ke kiri", None, "entry"),
            ("swipe_right", "Jari ke kanan", None, "entry"),
        ]),
        ("Ketuk dua kali", "Isi aksi sama seperti swipe; kosongkan untuk mematikan", [
            ("double_tap_one", "Satu jari", None, "entry"),
            ("double_tap_two", "Dua jari", None, "entry"),
            ("double_tap_gap", "Jeda antar ketukan", "Detik; naikkan jika sering tidak terbaca",
             "spin", 0.1, 0.8, 0.05, 2),
            ("zoom_timeout", "Zoom kembali normal setelah", "Detik mouse tidak dipakai; 0 = tidak otomatis",
             "spin", 0, 60, 1, 0),
        ]),
        ("Deteksi sentuhan", "Menolak genggaman, jari diam, dan sentuhan saat klik", [
            ("start_threshold", "Jarak awal scroll", "Unit permukaan (~37 per mm)", "spin", 0, 200, 1, 0),
            ("touch_min_age", "Umur sentuhan minimal", "Detik", "spin", 0, 0.3, 0.005, 3),
            ("rest_reanchor", "Abaikan geser jari diam setelah", "Detik", "spin", 0.05, 2.0, 0.05, 2),
            ("motion_block", "Blok saat pointer bergerak", "Naikkan jika scroll sering tertolak",
             "spin", 0, 500, 1, 0),
            ("zone_left", "Batas zona kiri", "Sentuhan di luar zona dianggap genggaman",
             "spin", -1200, 0, 10, 0),
            ("zone_right", "Batas zona kanan", None, "spin", 0, 1400, 10, 0),
        ]),
        ("Kunci sumbu", "Scroll mengikuti satu sumbu kecuali gerakannya jelas diagonal", [
            ("axis_lock", "Kunci sumbu", None, "switch"),
            ("axis_lock_distance", "Jarak penentu sumbu", None, "spin", 5, 300, 5, 0),
            ("axis_lock_ratio", "Rasio dominan", "Di bawah ini dianggap diagonal", "spin", 1.0, 5.0, 0.1, 1),
            ("axis_unlock_distance", "Jarak pelepas kunci", None, "spin", 5, 500, 5, 0),
        ]),
    ]),
]
# Gestures on the Mouse page: (title, subtitle, [(label, settings)])
GESTURES = [
    ("Swipe dua jari", "Geser dua jari ke samping di atas mouse", [
        ("Pindah workspace", {"swipe": True, "swipe_left": "super+pagedown", "swipe_right": "super+pageup"}),
        ("Pindah perangkat", {"swipe": True, "swipe_left": "remote:next", "swipe_right": "remote:local"}),
        ("Tidak ada", {"swipe": False}),
    ]),
    ("Ketuk dua kali, satu jari", "Ketukan ringan, bukan klik", [
        ("Zoom di sekitar kursor", {"double_tap_one": "super+alt+8"}),
        ("Tidak ada", {"double_tap_one": ""}),
    ]),
    ("Ketuk dua kali, dua jari", "Ketukan ringan, bukan klik", [
        ("Lihat semua jendela", {"double_tap_two": "super"}),
        ("Pindah perangkat", {"double_tap_two": "remote:next"}),
        ("Tidak ada", {"double_tap_two": ""}),
    ]),
]


def systemctl(*args, service=SERVICE):
    try:
        r = subprocess.run(["systemctl", "--user", *args, service],
                           capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, str(e)
    return r.returncode, (r.stdout + r.stderr).strip()


def find_mouse():
    """Name of a connected Magic Mouse, from /proc/bus/input/devices (no permissions needed)."""
    try:
        with open("/proc/bus/input/devices", encoding="utf-8", errors="replace") as f:
            for line in f:
                if line.startswith("I:"):
                    parts = dict(p.split("=", 1) for p in line[3:].split() if "=" in p)
                    try:
                        vendor, product = int(parts["Vendor"], 16), int(parts["Product"], 16)
                    except (KeyError, ValueError):
                        continue
                    if vendor == mm.APPLE_VENDOR and product in mm.MAGIC_MOUSE_PRODUCTS:
                        return PRODUCT_NAMES[product]
    except OSError:
        pass
    return None


def short_log_line(line):
    """'2026-12-19T00:19:36+07:00 host python3[1]: INFO msg' -> '12-19 00:19:36  INFO msg'."""
    parts = line.split(" ", 3)
    if len(parts) == 4 and "T" in parts[0] and parts[2].endswith(":"):
        date, _, clock = parts[0].partition("T")
        return f"{date[5:]} {clock[:8]}  {parts[3]}"
    return line


def read_log():
    try:
        r = subprocess.run(["journalctl", "--user", "-u", SERVICE, "-n", "15", "--no-pager", "-o", "short-iso", "-q"],
                           capture_output=True, text=True, timeout=5)
        return "\n".join(map(short_log_line, r.stdout.strip().splitlines())) or "(belum ada log)"
    except (OSError, subprocess.TimeoutExpired) as e:
        return str(e)


def combo_ok(combo):
    if combo.strip() in ("remote:next", "remote:local"):
        return True
    keys = [k.strip().lower() for k in combo.split("+")]
    return all(k in mm.KEY_CODES for k in keys) if combo.strip() else True


class SettingsWindow(Adw.ApplicationWindow):
    def __init__(self, app, path):
        super().__init__(application=app, title="Magic Mouse")
        self.set_default_size(640, 720)
        self.path = path
        self.cfg = mm.load_config(path)
        self.setters = {}
        self.loading = False
        self.save_source = 0
        self.checking = False
        self.toasts = Adw.ToastOverlay()

        stack = Adw.ViewStack(vexpand=True)
        stack.add_titled_with_icon(self.make_mouse_page(), "mouse", "Mouse", "input-mouse-symbolic")
        self.remote_page = RemotePage(self, systemctl)
        stack.add_titled_with_icon(self.remote_page, "devices", "Perangkat", "video-joined-displays-symbolic")
        self.advanced = self.make_advanced()

        header = Adw.HeaderBar()
        header.set_title_widget(Adw.ViewSwitcher(stack=stack, policy=Adw.ViewSwitcherPolicy.WIDE))
        menu = Gio.Menu()
        menu.append("Pengaturan lanjutan", "win.advanced")
        menu.append("Kembalikan default", "win.reset")
        menu.append("Buka file config", "win.open-config")
        menu.append("Tentang", "app.about")
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu, tooltip_text="Menu"))

        for name, cb in (("reset", self.on_reset), ("open-config", self.on_open_config),
                         ("advanced", lambda *_: self.advanced.present())):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", cb)
            self.add_action(action)

        # Only visible when something needs attention.
        self.problem = Gtk.Label(xalign=0, wrap=True, hexpand=True)
        self.problem_button = Gtk.Button(valign=Gtk.Align.CENTER)
        self.problem_button.connect("clicked", lambda _b: self.service("restart"))
        bar = Gtk.Box(spacing=12, margin_top=8, margin_bottom=8, margin_start=16, margin_end=16)
        bar.append(Gtk.Image(icon_name="dialog-warning-symbolic"))
        bar.append(self.problem)
        bar.append(self.problem_button)
        self.problem_bar = Gtk.Revealer(child=bar)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        for child in (header, self.problem_bar, stack):
            box.append(child)
        self.toasts.set_child(box)
        self.set_content(self.toasts)

        self.refresh_status()
        GLib.timeout_add_seconds(2, self.refresh_status)

    # --- pages ------------------------------------------------------------
    def fill(self, page, groups):
        for title, description, rows in groups:
            group = Adw.PreferencesGroup(title=title)
            if description:
                group.set_description(description)
            for spec in rows:
                group.add(self.make_row(*spec))
            page.add(group)

    def make_mouse_page(self):
        page = Adw.PreferencesPage()
        self.fill(page, BASIC)
        group = Adw.PreferencesGroup(title="Gesture")
        for choice in GESTURES:
            group.add(self.make_choice(*choice))
        page.add(group)

        more = Adw.PreferencesGroup()
        link = Adw.ActionRow(title="Pengaturan lanjutan", subtitle="Deteksi sentuhan, kunci sumbu, status driver",
                             activatable=True, action_name="win.advanced")
        link.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
        more.add(link)
        page.add(more)
        return page

    def make_choice(self, title, subtitle, options):
        """A row that picks between ready-made values for some settings."""
        labels = [label for label, _ in options] + ["Kustom (di pengaturan lanjutan)"]
        row = Adw.ComboRow(title=title, subtitle=subtitle, model=Gtk.StringList.new(labels))

        def show(*_):
            current = next((i for i, (_, values) in enumerate(options)
                            if all(getattr(self.cfg, k) == v for k, v in values.items())), len(options))
            if row.get_selected() != current:
                with row.handler_block(handler):
                    row.set_selected(current)

        def choose(*_):
            if row.get_selected() == len(options):
                self.advanced.present()
                return
            for key, value in options[row.get_selected()][1].items():
                self.set_value(key, value)
                self.show_value(key)

        handler = row.connect("notify::selected", choose)
        show()
        for key in {k for _, values in options for k in values}:
            self.add_setter(key, show)
        return row

    def make_advanced(self):
        window = Adw.PreferencesWindow(title="Pengaturan lanjutan", transient_for=self, hide_on_close=True,
                                       default_width=640, default_height=640)
        for title, icon, groups in ADVANCED:
            page = Adw.PreferencesPage(title=title, icon_name=icon)
            self.fill(page, groups)
            window.add(page)
        driver = self.make_driver_page()
        driver.set_title("Driver")
        driver.set_icon_name("emblem-system-symbolic")
        window.add(driver)
        return window

    def add_setter(self, key, setter):
        """setter(value) shows a changed value; a key can be in several places."""
        self.setters.setdefault(key, []).append(setter)

    def show_value(self, key):
        loading, self.loading = self.loading, True
        for setter in self.setters.get(key, []):
            setter(getattr(self.cfg, key))
        self.loading = loading

    # --- rows -------------------------------------------------------------
    def make_row(self, key, title, subtitle, kind, lower=0, upper=1, step=1, digits=0):
        if kind == "entry":
            row = Adw.EntryRow(title=title, show_apply_button=True)
            row.set_text(getattr(self.cfg, key))

            def check(r, *_):
                ok = combo_ok(r.get_text())
                (r.remove_css_class if ok else r.add_css_class)("error")

            def apply(r):
                if combo_ok(r.get_text()):
                    self.set_value(key, r.get_text().strip())
                    self.show_value(key)
                else:
                    self.toast("Nama tombol tidak dikenal, mis. super+pagedown atau ctrl+alt+right")

            row.connect("changed", check)
            row.connect("apply", apply)
            self.add_setter(key, row.set_text)
            return row

        row = Adw.ActionRow(title=title)
        if subtitle:
            row.set_subtitle(subtitle)
        if kind == "switch":
            widget = Gtk.Switch(valign=Gtk.Align.CENTER, active=getattr(self.cfg, key))
            widget.connect("notify::active", lambda w, _p: self.set_value(key, w.get_active()))
            row.set_activatable_widget(widget)
            self.add_setter(key, widget.set_active)
        else:
            adj = Gtk.Adjustment(lower=lower, upper=upper, step_increment=step, page_increment=step * 10)
            adj.set_value(getattr(self.cfg, key))
            if kind in ("scale", "plain"):
                widget = Gtk.Scale(adjustment=adj, digits=digits, draw_value=kind == "scale",
                                   value_pos=Gtk.PositionType.LEFT, hexpand=True)
                widget.set_size_request(240, -1)
            else:
                widget = Gtk.SpinButton(adjustment=adj, digits=digits, valign=Gtk.Align.CENTER)
            adj.connect("value-changed", lambda a: self.set_value(key, round(a.get_value(), max(digits, 3))))
            self.add_setter(key, adj.set_value)
        row.add_suffix(widget)
        return row

    def make_driver_page(self):
        page = Adw.PreferencesPage()

        status = Adw.PreferencesGroup(title="Status")
        self.mouse_row = Adw.ActionRow(title="Mouse")
        self.service_row = Adw.ActionRow(title="Driver")
        self.running = Gtk.Switch(valign=Gtk.Align.CENTER)
        self.running_handler = self.running.connect("notify::active", self.on_running)
        self.service_row.add_suffix(self.running)
        self.service_row.set_activatable_widget(self.running)
        self.login_row = Adw.ActionRow(title="Jalankan saat login")
        self.at_login = Gtk.Switch(valign=Gtk.Align.CENTER)
        self.at_login_handler = self.at_login.connect("notify::active", self.on_at_login)
        self.login_row.add_suffix(self.at_login)
        self.login_row.set_activatable_widget(self.at_login)
        restart = Gtk.Button(label="Mulai ulang", valign=Gtk.Align.CENTER)
        restart.connect("clicked", lambda _b: self.service("restart"))
        restart_row = Adw.ActionRow(title="Mulai ulang driver",
                                    subtitle="Perlu setelah mouse di-pair ulang atau izin berubah")
        restart_row.add_suffix(restart)
        for row in (self.mouse_row, self.service_row, self.login_row, restart_row):
            status.add(row)
        page.add(status)

        device = Adw.PreferencesGroup(title="Device",
                                      description="Kosongkan agar Magic Mouse dicari otomatis")
        entry = Adw.EntryRow(title="Paksa node event, mis. /dev/input/event18", show_apply_button=True)
        entry.set_text(self.cfg.device)
        entry.connect("apply", lambda r: self.set_value("device", r.get_text().strip()))
        self.add_setter("device", entry.set_text)
        device.add(entry)
        page.add(device)

        logs = Adw.PreferencesGroup(title="Log terakhir")
        self.log_buffer = Gtk.TextBuffer()
        view = self.log_view = Gtk.TextView(buffer=self.log_buffer, editable=False, monospace=True, cursor_visible=False,
                            wrap_mode=Gtk.WrapMode.WORD_CHAR, top_margin=8, bottom_margin=8,
                            left_margin=8, right_margin=8)
        scroller = Gtk.ScrolledWindow(child=view, min_content_height=180)
        scroller.add_css_class("card")
        logs.add(scroller)
        page.add(logs)
        return page

    # --- config -------------------------------------------------------------
    def set_value(self, key, value):
        if self.loading or getattr(self.cfg, key) == value:
            return
        setattr(self.cfg, key, value)
        if self.save_source:
            GLib.source_remove(self.save_source)
        self.save_source = GLib.timeout_add(400, self.save)

    def save(self):
        self.save_source = 0
        template = None
        try:
            with open(EXAMPLE, encoding="utf-8") as f:
                template = f.read()
        except OSError:
            pass
        try:
            mm.save_config(self.path, self.cfg, template)
        except OSError as e:
            self.toast(f"Gagal menyimpan: {e.strerror}")
            return GLib.SOURCE_REMOVE
        if systemctl("is-active")[1] == "active":
            code, out = systemctl("reload")
            if code:
                self.toast(f"Gagal reload driver: {out}")
        return GLib.SOURCE_REMOVE

    def on_reset(self, *_):
        self.cfg = mm.Config()
        self.loading = True
        for key in self.setters:
            self.show_value(key)
        self.loading = False
        self.save()
        self.toast("Pengaturan dikembalikan ke default")

    def on_open_config(self, *_):
        if not os.path.exists(self.path):
            self.save()
        try:
            Gio.AppInfo.launch_default_for_uri(Gio.File.new_for_path(self.path).get_uri(), None)
        except GLib.Error as e:
            self.toast(f"Tidak bisa membuka {self.path}: {e.message}")

    # --- service ------------------------------------------------------------
    def service(self, verb):
        code, out = systemctl(verb)
        if code:
            self.toast(out.splitlines()[-1] if out else f"systemctl {verb} gagal")
        self.refresh_soon()

    def on_running(self, switch, _pspec):
        self.service("start" if switch.get_active() else "stop")

    def on_at_login(self, switch, _pspec):
        self.service("enable" if switch.get_active() else "disable")

    def refresh_soon(self):
        self.checking = False
        self.refresh_status()

    def refresh_status(self):
        """Look things up in a thread, so the window never stutters."""
        if self.checking:
            return GLib.SOURCE_CONTINUE
        self.checking = True

        def run():
            data = (find_mouse(), systemctl("is-active")[1] or "unknown", systemctl("is-enabled")[1] or "unknown",
                    read_log() if self.advanced.get_visible() else None, RemotePage.collect(systemctl))
            GLib.idle_add(self.show_status, *data)

        threading.Thread(target=run, daemon=True).start()
        return GLib.SOURCE_CONTINUE

    def show_status(self, mouse, state, enabled, log, remote):
        self.checking = False
        missing = "not-found" in enabled
        running = state in ("active", "activating")
        self.mouse_row.set_subtitle(f"{mouse} tersambung" if mouse else
                                    "Tidak terdeteksi. Pastikan sudah di-pair dan menyala.")
        labels = {"active": "Berjalan", "inactive": "Berhenti", "failed": "Gagal, lihat log di bawah",
                  "activating": "Sedang memulai…", "deactivating": "Sedang berhenti…"}
        self.service_row.set_subtitle("Service belum terpasang (install.sh atau paket .deb)" if missing
                                      else labels.get(state, state))
        with self.running.handler_block(self.running_handler):
            self.running.set_active(running)
        with self.at_login.handler_block(self.at_login_handler):
            self.at_login.set_active(enabled in ("enabled", "enabled-runtime"))
        if missing:
            problem, button = "Driver belum terpasang, jadi pengaturan belum berpengaruh.", None
        elif not running:
            problem, button = "Driver mouse tidak berjalan.", "Nyalakan"
        elif state == "active" and "edges" not in (remote[0] or {}):   # an older version still runs
            problem, button = "Driver perlu dimulai ulang setelah pembaruan.", "Mulai ulang"
        elif not mouse:
            problem, button = "Magic Mouse tidak terhubung. Nyalakan mouse atau sambungkan lewat Bluetooth.", None
        else:
            problem = None
        if problem:
            self.problem.set_label(problem)
            self.problem_button.set_visible(bool(button))
            self.problem_button.set_label(button or "")
        self.problem_bar.set_reveal_child(bool(problem))
        if log is not None and log != self.log_buffer.get_property("text"):
            self.log_buffer.set_text(log)
            GLib.idle_add(self.log_view.scroll_to_mark, self.log_buffer.get_insert(), 0, False, 0, 0)
        self.remote_page.refresh(remote)
        return GLib.SOURCE_REMOVE

    def toast(self, message):
        self.toasts.add_toast(Adw.Toast(title=GLib.markup_escape_text(message), timeout=4))


class SettingsApp(Adw.Application):
    def __init__(self, path):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        self.path = path
        about = Gio.SimpleAction.new("about", None)
        about.connect("activate", self.on_about)
        self.add_action(about)

    def do_activate(self):
        win = self.get_active_window() or SettingsWindow(self, self.path)
        win.present()

    def on_about(self, *_):
        Adw.AboutWindow(
            transient_for=self.get_active_window(), application_name="Magic Mouse",
            application_icon=APP_ID, developer_name="Frendi Triarista",
            website="https://xfrends.github.io/magic-mouse-driver/",
            issue_url="https://github.com/xfrends/magic-mouse-driver/issues",
            license_type=Gtk.License.APACHE_2_0,
            comments="Scroll halus dan swipe dua jari untuk Apple Magic Mouse di Linux.",
        ).present()


def main():
    path = os.environ.get("MAGIC_MOUSE_CONFIG", mm.DEFAULT_CONFIG)
    return SettingsApp(path).run([sys.argv[0]])


if __name__ == "__main__":
    sys.exit(main())
