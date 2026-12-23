#!/usr/bin/env python3
"""Asks whether another device may control this one: magicmouse_ask.py CODE NAME.
Exit status 0 means yes. Started by the receiver when a request comes in."""

import sys

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, Gtk  # noqa: E402


def main(code, name):
    answer = []
    # The settings app's id, for its name and icon, but always its own process.
    app = Adw.Application(application_id="io.github.xfrends.MagicMouseDriver", flags=Gio.ApplicationFlags.NON_UNIQUE)

    def activate(_app):
        # The title is what GNOME shows in its notification when the window opens unfocused.
        window = Adw.ApplicationWindow(application=app, title=f"{name} ingin mengontrol komputer ini",
                                       default_width=420, resizable=False)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=32, margin_bottom=24,
                      margin_start=28, margin_end=28)

        def label(text, *classes):
            widget = Gtk.Label(label=text, wrap=True, justify=Gtk.Justification.CENTER)
            for c in classes:
                widget.add_css_class(c)
            box.append(widget)

        label(f"{name} ingin mengontrol komputer ini", "title-2")
        label("Pastikan kode ini sama dengan yang tampil di sana.", "dim-label")
        label(f"{code[:3]} {code[3:]}", "title-1", "numeric")
        label("Kalau kamu izinkan, komputer itu bisa menggerakkan kursor dan mengetik di sini.", "dim-label")
        buttons = Gtk.Box(spacing=12, homogeneous=True, margin_top=12)
        for text, value, style in (("Tolak", False, None), ("Kode sama, izinkan", True, "suggested-action")):
            button = Gtk.Button(label=text)
            button.add_css_class("pill")
            if style:
                button.add_css_class(style)
            button.connect("clicked", lambda _b, v=value: (answer.append(v), window.close()))
            buttons.append(button)
        box.append(buttons)
        window.set_content(Gtk.WindowHandle(child=box))
        window.present()

    app.connect("activate", activate)
    app.run([])
    return 0 if answer == [True] else 1


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("usage: magicmouse_ask.py CODE NAME")
    sys.exit(main(*sys.argv[1:]))
