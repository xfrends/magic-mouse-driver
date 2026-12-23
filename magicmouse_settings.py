#!/usr/bin/env python3
"""Settings window for magic-mouse-driver (GTK 4 + libadwaita).

Edits ~/.config/magic-mouse-driver/config.toml in place (comments are kept),
reloads the user service after every change, and starts/stops it. Only
widgets available in libadwaita 1.2 (Debian 12) are used.
"""

import os
import subprocess
import sys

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
# widget: "scale" | "spin" | "switch" | "entry"
PAGES = [
    ("scroll", "Scroll", "input-mouse-symbolic", [
        ("Kecepatan", None, [
            ("speed", "Kecepatan", "Jarak scroll per gerakan jari", "scale", 0.05, 3.0, 0.05, 2),
            ("horizontal_speed", "Pengali horizontal", "Kecepatan tambahan untuk scroll ke samping",
             "scale", 0.1, 3.0, 0.05, 2),
            ("invert_y", "Balik arah vertikal",
             "Arah utama diatur lewat Natural Scrolling di pengaturan mouse", "switch"),
            ("invert_x", "Balik arah horizontal", None, "switch"),
        ]),
        ("Akselerasi", "Gerakan jari yang cepat di-scroll lebih jauh", [
            ("acceleration", "Akselerasi", "0 = tanpa akselerasi", "scale", 0.0, 3.0, 0.05, 2),
            ("max_acceleration", "Batas pengali", None, "scale", 1.0, 8.0, 0.1, 1),
            ("accel_threshold", "Mulai dipercepat dari", "Kecepatan jari, unit/detik",
             "spin", 0, 3000, 10, 0),
            ("accel_scale", "Skala akselerasi", "Tambahan kecepatan per +1× gain", "spin", 100, 10000, 50, 0),
        ]),
        ("Momentum", "Konten tetap meluncur setelah jari diangkat", [
            ("inertia", "Momentum", None, "switch"),
            ("inertia_time", "Lama luncuran", "Detik; makin besar makin lama", "scale", 0.05, 1.5, 0.01, 2),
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
    ("gesture", "Gesture", "input-touchpad-symbolic", [
        ("Swipe dua jari", "Geser dua jari ke samping untuk mengirim kombinasi tombol", [
            ("swipe", "Swipe dua jari", None, "switch"),
            ("swipe_distance", "Jarak swipe", "Lebih kecil = lebih peka", "scale", 50, 800, 10, 0),
            ("swipe_left", "Jari ke kiri", None, "entry"),
            ("swipe_right", "Jari ke kanan", None, "entry"),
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


def combo_ok(combo):
    if combo.strip() in ("remote:next", "remote:local"):
        return True
    keys = [k.strip().lower() for k in combo.split("+")]
    return all(k in mm.KEY_CODES for k in keys) if combo.strip() else True


class SettingsWindow(Adw.ApplicationWindow):
    def __init__(self, app, path):
        super().__init__(application=app, title="Magic Mouse")
        self.set_default_size(780, 760)
        self.path = path
        self.cfg = mm.load_config(path)
        self.setters = {}
        self.loading = False
        self.save_source = 0
        self.toasts = Adw.ToastOverlay()

        stack = Adw.ViewStack()
        for name, title, icon, groups in PAGES:
            page = Adw.PreferencesPage()
            for group_title, description, rows in groups:
                group = Adw.PreferencesGroup(title=group_title)
                if description:
                    group.set_description(description)
                for spec in rows:
                    group.add(self.make_row(*spec))
                page.add(group)
            stack.add_titled_with_icon(page, name, title, icon)
        self.remote_page = RemotePage(self, systemctl)
        stack.add_titled_with_icon(self.remote_page, "remote", "Perangkat lain", "network-workgroup-symbolic")
        stack.add_titled_with_icon(self.make_driver_page(), "driver", "Driver", "emblem-system-symbolic")

        header = Adw.HeaderBar()
        switcher = Adw.ViewSwitcher(stack=stack, policy=Adw.ViewSwitcherPolicy.WIDE)
        header.set_title_widget(switcher)
        menu = Gio.Menu()
        menu.append("Kembalikan default", "win.reset")
        menu.append("Buka file config", "win.open-config")
        menu.append("Tentang", "app.about")
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu))

        for name, cb in (("reset", self.on_reset), ("open-config", self.on_open_config)):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", cb)
            self.add_action(action)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.append(header)
        stack.set_vexpand(True)
        box.append(stack)
        self.toasts.set_child(box)
        self.set_content(self.toasts)

        self.refresh_status()
        GLib.timeout_add_seconds(2, self.refresh_status)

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
                else:
                    self.toast("Nama tombol tidak dikenal, mis. super+pagedown atau ctrl+alt+right")

            row.connect("changed", check)
            row.connect("apply", apply)
            self.setters[key] = row.set_text
            return row

        row = Adw.ActionRow(title=title)
        if subtitle:
            row.set_subtitle(subtitle)
        if kind == "switch":
            widget = Gtk.Switch(valign=Gtk.Align.CENTER, active=getattr(self.cfg, key))
            widget.connect("notify::active", lambda w, _p: self.set_value(key, w.get_active()))
            row.set_activatable_widget(widget)
            self.setters[key] = widget.set_active
        else:
            adj = Gtk.Adjustment(lower=lower, upper=upper, step_increment=step, page_increment=step * 10)
            adj.set_value(getattr(self.cfg, key))
            if kind == "scale":
                widget = Gtk.Scale(adjustment=adj, digits=digits, draw_value=True,
                                   value_pos=Gtk.PositionType.LEFT, hexpand=True)
                widget.set_size_request(240, -1)
            else:
                widget = Gtk.SpinButton(adjustment=adj, digits=digits, valign=Gtk.Align.CENTER)
            adj.connect("value-changed", lambda a: self.set_value(key, round(a.get_value(), max(digits, 3))))
            self.setters[key] = adj.set_value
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
        self.setters["device"] = entry.set_text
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
        for key, setter in self.setters.items():
            setter(getattr(self.cfg, key))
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
        self.refresh_status()

    def on_running(self, switch, _pspec):
        self.service("start" if switch.get_active() else "stop")

    def on_at_login(self, switch, _pspec):
        self.service("enable" if switch.get_active() else "disable")

    def refresh_status(self):
        mouse = find_mouse()
        self.mouse_row.set_subtitle(f"{mouse} tersambung" if mouse else
                                    "Tidak terdeteksi — pastikan sudah di-pair dan menyala")
        state = systemctl("is-active")[1] or "unknown"
        enabled = systemctl("is-enabled")[1] or "unknown"
        labels = {"active": "Berjalan", "inactive": "Berhenti", "failed": "Gagal — lihat log di bawah",
                  "activating": "Sedang memulai…", "deactivating": "Sedang berhenti…"}
        self.service_row.set_subtitle(labels.get(state, state))
        with self.running.handler_block(self.running_handler):
            self.running.set_active(state in ("active", "activating"))
        with self.at_login.handler_block(self.at_login_handler):
            self.at_login.set_active(enabled in ("enabled", "enabled-runtime"))
        if enabled == "not-found":
            self.service_row.set_subtitle("Service belum terpasang (install.sh atau paket .deb)")
        self.refresh_log()
        self.remote_page.refresh()
        return GLib.SOURCE_CONTINUE

    def refresh_log(self):
        try:
            r = subprocess.run(["journalctl", "--user", "-u", SERVICE, "-n", "15", "--no-pager",
                                "-o", "short-iso", "-q"], capture_output=True, text=True, timeout=5)
            text = "\n".join(map(short_log_line, r.stdout.strip().splitlines())) or "(belum ada log)"
        except (OSError, subprocess.TimeoutExpired) as e:
            text = str(e)
        if text != self.log_buffer.get_property("text"):
            self.log_buffer.set_text(text)
            GLib.idle_add(self.log_view.scroll_to_mark, self.log_buffer.get_insert(), 0, False, 0, 0)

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
