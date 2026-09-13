#!/usr/bin/env python3
"""
GTK3 tray helper (XEmbed StatusIcon) — Tray Icons Reloaded na GNOME.

Wszystkie wywołania GTK idą przez GLib.idle_add (główny wątek).
Aktualizacja tooltip/ikony z wątku stdin bez tego = abort Cairo.

Protokół stdin/stdout (linia = komenda):
  OUT → parent: CLICK, MUTE1, MUTE2, LIVE, SCROLL up|down, QUIT, READY ...
  parent → IN: TOOLTIP <text>, ICON <path-or-name>, EXIT
"""

from __future__ import annotations

import os
import sys
import threading
import warnings

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk  # noqa: E402

warnings.filterwarnings("ignore", category=DeprecationWarning)


def _default_icon_path() -> str:
    env = os.environ.get("FOCUSRITE_TRAY_ICON", "").strip()
    if env and os.path.isfile(env):
        return env
    here = os.path.dirname(os.path.abspath(__file__))
    for name in (
        "icons/focusrite-monitor.png",
        "icons/focusrite-monitor-128.png",
        "focusrite-monitor.png",
    ):
        p = os.path.join(here, name)
        if os.path.isfile(p):
            return p
    return ""


def main() -> int:
    os.environ.setdefault("GDK_BACKEND", "x11")

    icon_path = _default_icon_path()
    if icon_path:
        icon = Gtk.StatusIcon.new_from_file(icon_path)
    else:
        icon = Gtk.StatusIcon.new_from_icon_name("audio-input-microphone")
    icon.set_title("Focusrite Monitor")
    icon.set_tooltip_text("Focusrite Monitor")
    icon.set_visible(True)

    state = {"icon": icon_path or "audio-input-microphone", "alive": True}

    def emit(msg: str) -> None:
        try:
            sys.stdout.write(msg + "\n")
            sys.stdout.flush()
        except BrokenPipeError:
            GLib.idle_add(Gtk.main_quit)

    def apply_tooltip(text: str) -> bool:
        try:
            icon.set_tooltip_text(text)
        except Exception as e:
            sys.stderr.write(f"TOOLTIP failed: {e}\n")
            sys.stderr.flush()
        return False

    def apply_icon(name: str) -> bool:
        name = (name or "").strip()
        if not name or name == state["icon"]:
            return False
        try:
            if os.path.isfile(name):
                icon.set_from_file(name)
            elif icon_path and os.path.isfile(icon_path):
                # unikaj niestabilnych nazw motywu
                icon.set_from_file(icon_path)
                name = icon_path
            else:
                icon.set_from_icon_name(name)
            state["icon"] = name
        except Exception as e:
            sys.stderr.write(f"ICON failed: {e}\n")
            sys.stderr.flush()
        return False

    def do_quit() -> bool:
        state["alive"] = False
        Gtk.main_quit()
        return False

    def on_activate(_icon) -> None:
        emit("CLICK")

    def on_popup(_icon, button, activate_time) -> None:
        menu = Gtk.Menu()
        items = [
            ("Pokaż / ukryj okno", lambda *_: emit("CLICK")),
            None,
            ("Wycisz / włącz Mic 1", lambda *_: emit("MUTE1")),
            ("Wycisz / włącz Mic 2", lambda *_: emit("MUTE2")),
            None,
            ("Transmisja na żywo", lambda *_: emit("LIVE")),
            None,
            ("Zakończ", lambda *_: emit("QUIT")),
        ]
        for entry in items:
            if entry is None:
                menu.append(Gtk.SeparatorMenuItem())
                continue
            label, cb = entry
            mi = Gtk.MenuItem(label=label)
            mi.connect("activate", cb)
            menu.append(mi)
        menu.show_all()
        menu.popup(
            None, None, Gtk.StatusIcon.position_menu, icon, button, activate_time
        )

    def on_scroll(_icon, event) -> None:
        d = int(event.direction) if hasattr(event, "direction") else 0
        if d == 0:
            emit("SCROLL up")
        elif d == 1:
            emit("SCROLL down")
        elif getattr(event, "delta_y", 0) < 0:
            emit("SCROLL up")
        elif getattr(event, "delta_y", 0) > 0:
            emit("SCROLL down")

    icon.connect("activate", on_activate)
    icon.connect("popup-menu", on_popup)
    try:
        icon.connect("scroll-event", on_scroll)
    except TypeError:
        pass

    def handle_line(line: str) -> None:
        line = line.rstrip("\n")
        if not line:
            return
        if line == "EXIT":
            GLib.idle_add(do_quit)
            return
        if line.startswith("TOOLTIP "):
            GLib.idle_add(apply_tooltip, line[8:])
        elif line.startswith("ICON "):
            GLib.idle_add(apply_icon, line[5:])

    def reader() -> None:
        try:
            for line in sys.stdin:
                if not state["alive"]:
                    break
                handle_line(line)
        except Exception as e:
            sys.stderr.write(f"reader: {e}\n")
            sys.stderr.flush()
        GLib.idle_add(do_quit)

    def announce_ready() -> bool:
        emb = False
        try:
            emb = bool(icon.is_embedded())
        except Exception:
            pass
        emit(f"READY embedded={1 if emb else 0}")
        return False

    threading.Thread(target=reader, daemon=True).start()
    GLib.timeout_add(400, announce_ready)
    GLib.timeout_add(2000, announce_ready)
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
