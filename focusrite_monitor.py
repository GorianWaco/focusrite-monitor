#!/usr/bin/env python3
"""
Focusrite Monitor — odsłuch na Scarlett (ALSA scarlett2).

- Osobne suwaki Mic 1 / Mic 2 (oba uszy)
- Suwaki kanału 3 (lewy) i 4 (prawy) — stereo Helix itd.
- Ikona w trayu (StatusNotifierItem)
- Direct monitoring w hardware — bez latencji PipeWire
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from dataclasses import dataclass
from typing import Callable, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402


# --- ALSA -------------------------------------------------------------------

CARD_CANDIDATES = ("USB", "Scarlett", "Focusrite", "0")

# Mic N → para Mix A/B Input NN (poziom Mixer Input NN w monitorze stereo)
MIC1_PAIR = ("Mix A Input 01", "Mix B Input 01")
MIC2_PAIR = ("Mix A Input 02", "Mix B Input 02")
MIC1_SOURCE_CTRL = "Mixer Input 01"
MIC2_SOURCE_CTRL = "Mixer Input 02"

# Kanał 3/4 (np. Helix L/R) — osobne sloty, bez kolizji z Mic (01/02) i PC (04/05)
# IN3 → tylko lewe (Mix A), IN4 → tylko prawe (Mix B)
CH3_PAIR = ("Mix A Input 03", "Mix B Input 03")  # level L, mute R
CH4_PAIR = ("Mix A Input 06", "Mix B Input 06")  # mute L, level R
CH3_SOURCE_CTRL = "Mixer Input 03"
CH4_SOURCE_CTRL = "Mixer Input 06"
CH3_SOURCE = "Analogue 3"
CH4_SOURCE = "Analogue 4"

HP_L = "Line 01 (Headphones 1 L)"
HP_R = "Line 02 (Headphones 1 R)"
HP_MUTE_L = "Line 01 Mute"
HP_MUTE_R = "Line 02 Mute"

PC_MIX_CTRLS = (
    "Mix A Input 04",
    "Mix B Input 04",
    "Mix A Input 05",
    "Mix B Input 05",
)


def run_cmd(args: list[str], timeout: float = 2.0) -> tuple[int, str, str]:
    try:
        p = subprocess.run(
            args, capture_output=True, text=True, timeout=timeout, check=False
        )
        return p.returncode, p.stdout, p.stderr
    except (FileNotFoundError, subprocess.TimeoutExpired) as e:
        return 1, "", str(e)


def find_scarlett_card() -> Optional[str]:
    code, out, _ = run_cmd(["cat", "/proc/asound/cards"])
    if code != 0:
        return None
    for line in out.splitlines():
        if re.search(r"Focusrite|Scarlett", line, re.I):
            m = re.match(r"\s*(\d+)\s+\[([^\]]+)\]", line)
            if m:
                return m.group(2).strip()
    for name in CARD_CANDIDATES:
        code, out, _ = run_cmd(["amixer", "-c", name, "scontrols"])
        if code == 0 and "Mix A Input" in out:
            return name
    return None


@dataclass
class VolumeInfo:
    value: int
    min_v: int
    max_v: int
    percent: float
    db: Optional[float] = None


class AlsaMixer:
    def __init__(self, card: str):
        self.card = card

    def sget(self, control: str) -> Optional[str]:
        code, out, _ = run_cmd(["amixer", "-c", self.card, "sget", control])
        return out if code == 0 else None

    def sset(self, control: str, value: str) -> bool:
        code, _, _ = run_cmd(
            ["amixer", "-c", self.card, "-q", "sset", control, value]
        )
        return code == 0

    def get_volume(self, control: str) -> Optional[VolumeInfo]:
        out = self.sget(control)
        if not out:
            return None
        lim = re.search(r"Limits:\s*Playback\s+(\d+)\s*-\s*(\d+)", out)
        val = re.search(
            r"Mono:\s*Playback\s+(\d+)\s*\[(\d+)%\](?:\s*\[([-\d.]+)dB\])?",
            out,
        )
        if not lim or not val:
            val = re.search(
                r"Playback\s+(\d+)\s*\[(\d+)%\](?:\s*\[([-\d.]+)dB\])?",
                out,
            )
        if not lim or not val:
            return None
        db = float(val.group(3)) if val.group(3) else None
        return VolumeInfo(
            value=int(val.group(1)),
            min_v=int(lim.group(1)),
            max_v=int(lim.group(2)),
            percent=float(val.group(2)),
            db=db,
        )

    def set_volume_percent(self, control: str, percent: float) -> bool:
        percent = max(0.0, min(100.0, percent))
        return self.sset(control, f"{percent:.1f}%")

    def set_volume_raw(self, control: str, value: int) -> bool:
        return self.sset(control, str(int(value)))

    def set_pair_percent(self, pair: tuple[str, str], percent: float) -> None:
        self.set_volume_percent(pair[0], percent)
        self.set_volume_percent(pair[1], percent)

    def set_pair_raw(self, pair: tuple[str, str], value: int) -> None:
        self.set_volume_raw(pair[0], value)
        self.set_volume_raw(pair[1], value)

    def get_enum_item(self, control: str) -> Optional[str]:
        out = self.sget(control)
        if not out:
            return None
        m = re.search(r"Item0:\s*'([^']+)'", out)
        return m.group(1) if m else None

    def set_enum_item(self, control: str, item: str) -> bool:
        return self.sset(control, item)

    def control_exists(self, control: str) -> bool:
        return self.sget(control) is not None

    def ensure_mic_sources(self) -> None:
        """Mic 1 → Analogue 1, Mic 2 → Analogue 2."""
        self.set_enum_item(MIC1_SOURCE_CTRL, "Analogue 1")
        self.set_enum_item(MIC2_SOURCE_CTRL, "Analogue 2")

    def ensure_ch34_sources(self) -> None:
        """IN3 → slot 03 (L), IN4 → slot 06 (R). PC zostaje na 04/05."""
        self.set_enum_item(CH3_SOURCE_CTRL, CH3_SOURCE)
        self.set_enum_item(CH4_SOURCE_CTRL, CH4_SOURCE)
        # brak crosstalku: przeciwne ucho zawsze 0 na tych slotach
        self.set_volume_percent(CH3_PAIR[1], 0)  # Mix B Input 03
        self.set_volume_percent(CH4_PAIR[0], 0)  # Mix A Input 06


def db_label(info: Optional[VolumeInfo]) -> str:
    if info is None:
        return "—"
    if info.value <= 0 or info.percent <= 0:
        return "−∞ dB"
    if info.db is not None:
        return f"{info.db:+.1f} dB"
    return f"{info.percent:.0f}%"


def unity_raw(max_v: int) -> int:
    """0 dB na skali Mix: −80…+12 dB → raw ≈ 160/184."""
    return int(round((80.0 / 92.0) * max_v))


# --- StatusNotifierItem (tray) ----------------------------------------------

SNI_XML = """
<node>
  <interface name="org.kde.StatusNotifierItem">
    <property name="Category" type="s" access="read"/>
    <property name="Id" type="s" access="read"/>
    <property name="Title" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <property name="WindowId" type="i" access="read"/>
    <property name="IconName" type="s" access="read"/>
    <property name="OverlayIconName" type="s" access="read"/>
    <property name="AttentionIconName" type="s" access="read"/>
    <property name="AttentionMovieName" type="s" access="read"/>
    <property name="ToolTip" type="(sa(iiay)ss)" access="read"/>
    <property name="ItemIsMenu" type="b" access="read"/>
    <property name="Menu" type="o" access="read"/>
    <property name="IconThemePath" type="s" access="read"/>
    <method name="ContextMenu">
      <arg direction="in" type="i" name="x"/>
      <arg direction="in" type="i" name="y"/>
    </method>
    <method name="Activate">
      <arg direction="in" type="i" name="x"/>
      <arg direction="in" type="i" name="y"/>
    </method>
    <method name="SecondaryActivate">
      <arg direction="in" type="i" name="x"/>
      <arg direction="in" type="i" name="y"/>
    </method>
    <method name="Scroll">
      <arg direction="in" type="i" name="delta"/>
      <arg direction="in" type="s" name="orientation"/>
    </method>
    <signal name="NewTitle"/>
    <signal name="NewIcon"/>
    <signal name="NewAttentionIcon"/>
    <signal name="NewOverlayIcon"/>
    <signal name="NewToolTip"/>
    <signal name="NewStatus">
      <arg type="s" name="status"/>
    </signal>
  </interface>
</node>
"""

DBUSMENU_XML = """
<node>
  <interface name="com.canonical.dbusmenu">
    <property name="Version" type="u" access="read"/>
    <property name="TextDirection" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <property name="IconThemePath" type="as" access="read"/>
    <method name="GetLayout">
      <arg direction="in" type="i" name="parentId"/>
      <arg direction="in" type="i" name="recursionDepth"/>
      <arg direction="in" type="as" name="propertyNames"/>
      <arg direction="out" type="u" name="revision"/>
      <arg direction="out" type="(ia{sv}av)" name="layout"/>
    </method>
    <method name="GetGroupProperties">
      <arg direction="in" type="ai" name="ids"/>
      <arg direction="in" type="as" name="propertyNames"/>
      <arg direction="out" type="a(ia{sv})" name="properties"/>
    </method>
    <method name="GetProperty">
      <arg direction="in" type="i" name="id"/>
      <arg direction="in" type="s" name="name"/>
      <arg direction="out" type="v" name="value"/>
    </method>
    <method name="Event">
      <arg direction="in" type="i" name="id"/>
      <arg direction="in" type="s" name="eventId"/>
      <arg direction="in" type="v" name="data"/>
      <arg direction="in" type="u" name="timestamp"/>
    </method>
    <method name="EventGroup">
      <arg direction="in" type="a(isvu)" name="events"/>
      <arg direction="out" type="ai" name="idErrors"/>
    </method>
    <method name="AboutToShow">
      <arg direction="in" type="i" name="id"/>
      <arg direction="out" type="b" name="needUpdate"/>
    </method>
    <method name="AboutToShowGroup">
      <arg direction="in" type="ai" name="ids"/>
      <arg direction="out" type="ai" name="updatesNeeded"/>
      <arg direction="out" type="ai" name="idErrors"/>
    </method>
    <signal name="ItemsPropertiesUpdated">
      <arg type="a(ia{sv})" name="updatedProps"/>
      <arg type="a(ias)" name="removedProps"/>
    </signal>
    <signal name="LayoutUpdated">
      <arg type="u" name="revision"/>
      <arg type="i" name="parent"/>
    </signal>
  </interface>
</node>
"""


def _v_str(s: str) -> GLib.Variant:
    return GLib.Variant("s", s)


def _v_bool(b: bool) -> GLib.Variant:
    return GLib.Variant("b", b)


class TrayHelperProcess:
    """Tray przez GTK3 StatusIcon (XEmbed) — Tray Icons Reloaded na GNOME."""

    def __init__(
        self,
        *,
        on_activate: Callable[[], None],
        on_quit: Callable[[], None],
        on_mute_mic1: Callable[[], None],
        on_mute_mic2: Callable[[], None],
        on_scroll: Callable[[int], None],
    ):
        import threading

        self._on_activate = on_activate
        self._on_quit = on_quit
        self._on_mute_mic1 = on_mute_mic1
        self._on_mute_mic2 = on_mute_mic2
        self._on_scroll = on_scroll
        self._proc: Optional[subprocess.Popen] = None
        self._alive = True
        self._last_tooltip = ""
        self._last_icon = ""
        self._watch_id = 0
        self._restarting = False

        self._app_dir = os.path.dirname(os.path.abspath(__file__))
        self._helper = os.path.join(self._app_dir, "tray_helper.py")
        if not os.path.isfile(self._helper):
            raise FileNotFoundError(self._helper)

        self._icon_file = ""
        for name in (
            "icons/focusrite-monitor.png",
            "icons/focusrite-monitor-128.png",
            "focusrite-monitor.png",
        ):
            p = os.path.join(self._app_dir, name)
            if os.path.isfile(p):
                self._icon_file = p
                break

        self._log_path = os.path.join(
            os.environ.get("XDG_STATE_HOME", os.path.expanduser("~/.local/state")),
            "focusrite-monitor",
            "tray_helper.log",
        )
        try:
            os.makedirs(os.path.dirname(self._log_path), exist_ok=True)
        except OSError:
            self._log_path = "/tmp/focusrite-tray-helper.log"

        self._start_helper()
        if self._proc is None or self._proc.poll() is not None:
            raise RuntimeError("tray_helper nie wystartował")

        # auto-restart gdy helper padnie (cairo abort itd.)
        self._watch_id = GLib.timeout_add_seconds(3, self._watchdog)

    def _start_helper(self) -> None:
        import threading
        import time as _time

        env = os.environ.copy()
        env["GDK_BACKEND"] = "x11"
        if self._icon_file:
            env["FOCUSRITE_TRAY_ICON"] = self._icon_file

        try:
            log_f = open(self._log_path, "ab", buffering=0)
        except OSError:
            log_f = subprocess.DEVNULL

        self._proc = subprocess.Popen(
            [sys.executable, "-u", self._helper],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=log_f,
            text=True,
            bufsize=1,
            env=env,
            start_new_session=True,
        )
        threading.Thread(target=self._reader, daemon=True).start()
        _time.sleep(0.4)
        if self._proc.poll() is not None:
            err = ""
            try:
                err = open(self._log_path, "r", errors="replace").read()[-800:]
            except OSError:
                pass
            print(
                f"tray_helper exit={self._proc.returncode}: {err}",
                file=sys.stderr,
            )
            self._proc = None
            return
        # przywróć tooltip po restarcie
        if self._last_tooltip:
            self._send(f"TOOLTIP {self._last_tooltip}")
        if self._icon_file:
            self._send(f"ICON {self._icon_file}")
            self._last_icon = self._icon_file

    def _watchdog(self) -> bool:
        if not self._alive:
            return False
        if self._restarting:
            return True
        if self._proc is not None and self._proc.poll() is None:
            return True
        # padł — spróbuj ponownie
        self._restarting = True
        print("tray_helper padł — restart…", file=sys.stderr)
        try:
            self._start_helper()
        finally:
            self._restarting = False
        return True

    def _reader(self) -> None:
        proc = self._proc
        if not proc or not proc.stdout:
            return
        try:
            for line in proc.stdout:
                if not self._alive:
                    break
                msg = line.strip()
                if msg == "CLICK":
                    GLib.idle_add(self._on_activate)
                elif msg == "QUIT":
                    GLib.idle_add(self._on_quit)
                elif msg == "MUTE1":
                    GLib.idle_add(self._on_mute_mic1)
                elif msg == "MUTE2":
                    GLib.idle_add(self._on_mute_mic2)
                elif msg == "SCROLL up":
                    GLib.idle_add(self._on_scroll, 3)
                elif msg == "SCROLL down":
                    GLib.idle_add(self._on_scroll, -3)
                elif msg.startswith("READY"):
                    print(f"tray: {msg}", file=sys.stderr)
        except Exception:
            pass

    def _send(self, line: str) -> None:
        if not self._proc or not self._proc.stdin:
            return
        try:
            self._proc.stdin.write(line + "\n")
            self._proc.stdin.flush()
        except BrokenPipeError:
            pass

    def set_tooltip(self, text: str) -> None:
        if text == self._last_tooltip:
            return
        self._last_tooltip = text
        self._send(f"TOOLTIP {text}")

    def set_icon(self, icon_name: str) -> None:
        # Unikaj częstych set_from_icon_name (cairo abort na StatusIcon).
        # Trzymamy stałą ikonę aplikacji z pliku.
        target = self._icon_file or icon_name
        if not target or target == self._last_icon:
            return
        self._last_icon = target
        self._send(f"ICON {target}")

    def destroy(self) -> None:
        self._alive = False
        if self._watch_id:
            try:
                GLib.source_remove(self._watch_id)
            except Exception:
                pass
            self._watch_id = 0
        self._send("EXIT")
        if self._proc:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=1.5)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
            self._proc = None


class TrayIcon:
    """StatusNotifierItem + proste menu DBusMenu (gdy jest watcher SNI)."""

    def __init__(
        self,
        app_id: str,
        title: str,
        *,
        on_activate: Callable[[], None],
        on_quit: Callable[[], None],
        on_mute_mic1: Callable[[], None],
        on_mute_mic2: Callable[[], None],
        on_scroll: Callable[[int], None],
        icon_name: str = "audio-input-microphone",
    ):
        self.app_id = app_id
        self.title = title
        self.icon_name = icon_name
        self._tooltip = title
        self._on_activate = on_activate
        self._on_quit = on_quit
        self._on_mute_mic1 = on_mute_mic1
        self._on_mute_mic2 = on_mute_mic2
        self._on_scroll = on_scroll
        self._menu_rev = 1
        self._bus_name = f"org.kde.StatusNotifierItem-{os.getpid()}-1"
        self._item_path = "/StatusNotifierItem"
        self._menu_path = "/MenuBar"
        self._name_id = 0
        self._conn: Optional[Gio.DBusConnection] = None
        self._reg_ids: list[int] = []

        self._conn = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self._name_id = Gio.bus_own_name_on_connection(
            self._conn,
            self._bus_name,
            Gio.BusNameOwnerFlags.NONE,
            self._on_name_acquired,
            self._on_name_lost,
        )

    def _on_name_acquired(self, conn: Gio.DBusConnection, name: str) -> None:
        node = Gio.DBusNodeInfo.new_for_xml(SNI_XML)
        mid = conn.register_object(
            self._item_path,
            node.interfaces[0],
            self._sni_method,
            self._sni_get_prop,
            None,
        )
        self._reg_ids.append(mid)

        mnode = Gio.DBusNodeInfo.new_for_xml(DBUSMENU_XML)
        mid2 = conn.register_object(
            self._menu_path,
            mnode.interfaces[0],
            self._menu_method,
            self._menu_get_prop,
            None,
        )
        self._reg_ids.append(mid2)

        # Rejestracja w watcherze (KDE / GNOME tray)
        try:
            conn.call_sync(
                "org.kde.StatusNotifierWatcher",
                "/StatusNotifierWatcher",
                "org.kde.StatusNotifierWatcher",
                "RegisterStatusNotifierItem",
                GLib.Variant("(s)", (self._bus_name,)),
                None,
                Gio.DBusCallFlags.NONE,
                3000,
                None,
            )
        except GLib.Error as e:
            # watcher może pojawić się później — spróbuj jeszcze raz
            print(f"Tray: rejestracja SNI: {e.message}", file=sys.stderr)
            GLib.timeout_add_seconds(2, self._retry_register)

    def _retry_register(self) -> bool:
        if not self._conn:
            return False
        try:
            self._conn.call_sync(
                "org.kde.StatusNotifierWatcher",
                "/StatusNotifierWatcher",
                "org.kde.StatusNotifierWatcher",
                "RegisterStatusNotifierItem",
                GLib.Variant("(s)", (self._bus_name,)),
                None,
                Gio.DBusCallFlags.NONE,
                3000,
                None,
            )
            return False
        except GLib.Error:
            return True  # keep trying

    def _on_name_lost(self, *_args) -> None:
        pass

    def set_tooltip(self, text: str) -> None:
        self._tooltip = text
        if self._conn:
            try:
                self._conn.emit_signal(
                    None,
                    self._item_path,
                    "org.kde.StatusNotifierItem",
                    "NewToolTip",
                    None,
                )
            except GLib.Error:
                pass

    def set_icon(self, icon_name: str) -> None:
        self.icon_name = icon_name
        if self._conn:
            try:
                self._conn.emit_signal(
                    None,
                    self._item_path,
                    "org.kde.StatusNotifierItem",
                    "NewIcon",
                    None,
                )
            except GLib.Error:
                pass

    def destroy(self) -> None:
        if self._conn:
            for rid in self._reg_ids:
                try:
                    self._conn.unregister_object(rid)
                except Exception:
                    pass
        if self._name_id:
            Gio.bus_unown_name(self._name_id)
            self._name_id = 0

    # --- SNI handlers ---

    def _sni_get_prop(
        self,
        conn: Gio.DBusConnection,
        sender: str,
        path: str,
        iface: str,
        prop: str,
    ):
        mapping = {
            "Category": _v_str("ApplicationStatus"),
            "Id": _v_str(self.app_id),
            "Title": _v_str(self.title),
            "Status": _v_str("Active"),
            "WindowId": GLib.Variant("i", 0),
            "IconName": _v_str(self.icon_name),
            "OverlayIconName": _v_str(""),
            "AttentionIconName": _v_str(""),
            "AttentionMovieName": _v_str(""),
            "ItemIsMenu": _v_bool(False),
            "Menu": GLib.Variant("o", self._menu_path),
            "IconThemePath": _v_str(""),
            "ToolTip": GLib.Variant(
                "(sa(iiay)ss)", ("", [], self.title, self._tooltip)
            ),
        }
        return mapping.get(prop)

    def _sni_method(
        self,
        conn: Gio.DBusConnection,
        sender: str,
        path: str,
        iface: str,
        method: str,
        params: GLib.Variant,
        invocation: Gio.DBusMethodInvocation,
    ) -> None:
        if method == "Activate":
            GLib.idle_add(self._on_activate)
            invocation.return_value(None)
        elif method in ("SecondaryActivate", "ContextMenu"):
            # prawy / środkowy — pokaż okno (menu i tak z tray)
            GLib.idle_add(self._on_activate)
            invocation.return_value(None)
        elif method == "Scroll":
            delta, orientation = params.unpack()
            # delta: dodatnie = w górę u niektórych hostów — normalizujemy
            step = 2 if delta > 0 else -2
            if str(orientation).lower().startswith("h"):
                step = 2 if delta > 0 else -2
            GLib.idle_add(self._on_scroll, step)
            invocation.return_value(None)
        else:
            invocation.return_error_literal(
                Gio.dbus_error_quark(),
                Gio.DBusError.UNKNOWN_METHOD,
                f"Unknown method {method}",
            )

    # --- DBusMenu ---

    def _menu_items(self) -> list[tuple[int, dict[str, GLib.Variant]]]:
        def p(label: str, *, sep: bool = False) -> dict[str, GLib.Variant]:
            if sep:
                return {"type": GLib.Variant("s", "separator")}
            return {
                "type": GLib.Variant("s", "standard"),
                "label": GLib.Variant("s", label),
            }

        return [
            (1, p("Pokaż / ukryj okno")),
            (2, p("", sep=True)),
            (3, p("Wycisz / włącz Mic 1")),
            (4, p("Wycisz / włącz Mic 2")),
            (5, p("", sep=True)),
            (6, p("Zakończ")),
        ]

    def _layout_variant(self) -> GLib.Variant:
        """Buduje layout DBusMenu: (ia{sv}av) root z dziećmi."""
        children: list[GLib.Variant] = []
        for iid, props in self._menu_items():
            children.append(GLib.Variant("(ia{sv}av)", (iid, props, [])))
        root_props = {"children-display": GLib.Variant("s", "submenu")}
        return GLib.Variant("(ia{sv}av)", (0, root_props, children))

    def _menu_get_prop(self, conn, sender, path, iface, prop):
        props = {
            "Version": GLib.Variant("u", 3),
            "TextDirection": GLib.Variant("s", "ltr"),
            "Status": GLib.Variant("s", "normal"),
            "IconThemePath": GLib.Variant("as", []),
        }
        return props.get(prop)

    def _menu_method(
        self, conn, sender, path, iface, method, params, invocation
    ) -> None:
        if method == "GetLayout":
            parent_id, _depth, _names = params.unpack()
            layout = self._layout_variant()
            invocation.return_value(
                GLib.Variant.new_tuple(
                    GLib.Variant("u", self._menu_rev),
                    layout,
                )
            )
        elif method == "GetGroupProperties":
            ids, _names = params.unpack()
            lookup = {i: p for i, p in self._menu_items()}
            lookup[0] = {"children-display": GLib.Variant("s", "submenu")}
            result = [(i, lookup[i]) for i in ids if i in lookup]
            invocation.return_value(GLib.Variant("(a(ia{sv}))", (result,)))
        elif method == "GetProperty":
            iid, name = params.unpack()
            lookup = {i: p for i, p in self._menu_items()}
            lookup[0] = {"children-display": GLib.Variant("s", "submenu")}
            val = lookup.get(iid, {}).get(name, GLib.Variant("s", ""))
            invocation.return_value(GLib.Variant("(v)", (val,)))
        elif method == "Event":
            iid, event_id, _data, _ts = params.unpack()
            if event_id == "clicked":
                self._menu_click(int(iid))
            invocation.return_value(None)
        elif method == "EventGroup":
            events = params.unpack()[0]
            for iid, event_id, _data, _ts in events:
                if event_id == "clicked":
                    self._menu_click(int(iid))
            invocation.return_value(GLib.Variant("(ai)", ([],)))
        elif method == "AboutToShow":
            invocation.return_value(GLib.Variant("(b)", (False,)))
        elif method == "AboutToShowGroup":
            invocation.return_value(GLib.Variant("(aiiai)", ([], [])))
        else:
            invocation.return_error_literal(
                Gio.dbus_error_quark(),
                Gio.DBusError.UNKNOWN_METHOD,
                f"Unknown method {method}",
            )

    def _menu_click(self, iid: int) -> None:
        if iid == 1:
            GLib.idle_add(self._on_activate)
        elif iid == 3:
            GLib.idle_add(self._on_mute_mic1)
        elif iid == 4:
            GLib.idle_add(self._on_mute_mic2)
        elif iid == 6:
            GLib.idle_add(self._on_quit)


# --- UI ---------------------------------------------------------------------

CSS = """
window { background-color: #1a1b1e; }
.header-title { font-size: 1.25em; font-weight: 700; color: #f2f2f2; }
.subtitle { color: #9aa0a6; font-size: 0.9em; }
.card {
  background-color: #25262b;
  border-radius: 14px;
  padding: 16px 18px;
  margin: 6px 0;
}
.section-label { font-weight: 600; font-size: 1.05em; color: #e8eaed; }
.mic-title { font-weight: 600; color: #e8eaed; }
.source-tag { color: #8ab4f8; font-size: 0.85em; font-family: monospace; }
.db-value {
  font-family: monospace;
  font-size: 1.1em;
  font-weight: 600;
  color: #7ee787;
  min-width: 5.5em;
}
.hint { color: #8b9199; font-size: 0.82em; }
.status-ok { color: #7ee787; }
.status-err { color: #f85149; }
.big-scale trough { min-height: 10px; border-radius: 5px; }
"""


class MicStrip:
    """Jeden rząd: etykieta + suwak + dB + mute/0dB.

    pan:
      both  — ten sam poziom na L i R (mikrofony)
      left  — tylko lewe ucho (pair[0]), pair[1] = 0
      right — tylko prawe ucho (pair[1]), pair[0] = 0
    """

    def __init__(
        self,
        title: str,
        pair: tuple[str, str],
        source_ctrl: str,
        on_change: Callable[[], None],
        pan: str = "both",
    ):
        self.pair = pair
        self.source_ctrl = source_ctrl
        self.pan = pan  # both | left | right
        self._on_change = on_change
        self._before_mute = 70.0
        self._updating = False

        self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)

        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.title_lab = Gtk.Label(label=title, xalign=0, hexpand=True)
        self.title_lab.add_css_class("mic-title")
        head.append(self.title_lab)
        self.source_lab = Gtk.Label(label="", xalign=1)
        self.source_lab.add_css_class("source-tag")
        head.append(self.source_lab)
        self.box.append(head)

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.scale = Gtk.Scale.new_with_range(
            Gtk.Orientation.HORIZONTAL, 0, 100, 0.5
        )
        self.scale.set_draw_value(False)
        self.scale.set_hexpand(True)
        self.scale.add_css_class("big-scale")
        self.scale.connect("value-changed", self._on_scale)
        row.append(self.scale)

        self.db_lab = Gtk.Label(label="—")
        self.db_lab.add_css_class("db-value")
        row.append(self.db_lab)
        self.box.append(row)

        btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.mute_btn = Gtk.ToggleButton(label="Wycisz")
        self.mute_btn.connect("toggled", self._on_mute)
        btns.append(self.mute_btn)
        z = Gtk.Button(label="0 dB")
        z.set_tooltip_text("Unity gain w miksie")
        z.connect("clicked", lambda *_: self.set_unity())
        btns.append(z)
        self.box.append(btns)

        self._mixer: Optional[AlsaMixer] = None

    def _level_ctrl(self) -> str:
        return self.pair[1] if self.pan == "right" else self.pair[0]

    def _write_level(self, pct: float) -> None:
        assert self._mixer is not None
        if self.pan == "both":
            self._mixer.set_pair_percent(self.pair, pct)
        elif self.pan == "left":
            self._mixer.set_volume_percent(self.pair[0], pct)
            self._mixer.set_volume_percent(self.pair[1], 0.0)
        else:  # right
            self._mixer.set_volume_percent(self.pair[0], 0.0)
            self._mixer.set_volume_percent(self.pair[1], pct)

    def _write_raw(self, value: int) -> None:
        assert self._mixer is not None
        if self.pan == "both":
            self._mixer.set_pair_raw(self.pair, value)
        elif self.pan == "left":
            self._mixer.set_volume_raw(self.pair[0], value)
            self._mixer.set_volume_percent(self.pair[1], 0.0)
        else:
            self._mixer.set_volume_percent(self.pair[0], 0.0)
            self._mixer.set_volume_raw(self.pair[1], value)

    def set_mixer(self, mixer: Optional[AlsaMixer]) -> None:
        self._mixer = mixer

    def set_sensitive(self, ok: bool) -> None:
        self.scale.set_sensitive(ok)
        self.mute_btn.set_sensitive(ok)

    def is_dragging(self) -> bool:
        return bool(self.scale.get_state_flags() & Gtk.StateFlags.ACTIVE)

    def refresh(self) -> None:
        if not self._mixer:
            return
        self._updating = True
        try:
            src = self._mixer.get_enum_item(self.source_ctrl)
            if src:
                self.source_lab.set_text(f"← {src}")
            info = self._mixer.get_volume(self._level_ctrl())
            if info:
                self.scale.set_value(info.percent)
                self.db_lab.set_text(db_label(info))
                muted = info.percent <= 0.01
                if self.mute_btn.get_active() != muted:
                    self.mute_btn.set_active(muted)
                    self.mute_btn.set_label(
                        "Włącz" if muted else "Wycisz"
                    )
        finally:
            self._updating = False

    def get_percent(self) -> float:
        return self.scale.get_value()

    def apply_percent(self, pct: float) -> None:
        pct = max(0.0, min(100.0, pct))
        self._updating = True
        self.scale.set_value(pct)
        self._updating = False
        if self._mixer:
            self._write_level(pct)
            info = self._mixer.get_volume(self._level_ctrl())
            self.db_lab.set_text(db_label(info))
            muted = pct <= 0.01
            if self.mute_btn.get_active() != muted:
                self._updating = True
                self.mute_btn.set_active(muted)
                self.mute_btn.set_label("Włącz" if muted else "Wycisz")
                self._updating = False
        self._on_change()

    def toggle_mute(self) -> None:
        self.mute_btn.set_active(not self.mute_btn.get_active())

    def set_unity(self) -> None:
        if not self._mixer:
            return
        info = self._mixer.get_volume(self._level_ctrl())
        if not info:
            return
        self._write_raw(unity_raw(info.max_v))
        self.refresh()
        self._on_change()

    def _on_scale(self, scale: Gtk.Scale) -> None:
        if self._updating or not self._mixer:
            return
        pct = scale.get_value()
        self._write_level(pct)
        info = self._mixer.get_volume(self._level_ctrl())
        self.db_lab.set_text(db_label(info))
        muted = pct <= 0.01
        if self.mute_btn.get_active() != muted:
            self._updating = True
            self.mute_btn.set_active(muted)
            self.mute_btn.set_label("Włącz" if muted else "Wycisz")
            self._updating = False
        self._on_change()

    def _on_mute(self, btn: Gtk.ToggleButton) -> None:
        if self._updating or not self._mixer:
            return
        if btn.get_active():
            self._before_mute = self.scale.get_value() or 50
            self.apply_percent(0)
            btn.set_label("Włącz")
        else:
            prev = self._before_mute if self._before_mute > 1 else 70
            self.apply_percent(prev)
            btn.set_label("Wycisz")


class MonitorWindow(Adw.ApplicationWindow):
    def __init__(self, app: "MonitorApp"):
        super().__init__(application=app, title="Focusrite Monitor")
        self.app_ref = app
        # Wystarczająco wysokie na całą treść (bez paska przewijania);
        # po mapowaniu dopasujemy dokładnie do naturalnej wysokości.
        self.set_default_size(520, 1120)
        self.set_resizable(True)

        self.card: Optional[str] = None
        self.mixer: Optional[AlsaMixer] = None
        self._updating = False
        self._quit_requested = False
        self._size_fitted = False

        self._build()
        self._apply_css()
        self._connect_device()
        GLib.timeout_add(1500, self._poll_refresh)

        # Zamknięcie okna → tray (nie wychodź)
        self.connect("close-request", self._on_close_request)
        self.connect("map", self._on_map_fit_size)

    def _apply_css(self) -> None:
        provider = Gtk.CssProvider()
        provider.load_from_data(CSS.encode())
        Gtk.StyleContext.add_provider_for_display(
            self.get_display(),
            provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )

    def _build(self) -> None:
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.set_content(outer)

        header = Gtk.HeaderBar()
        header.set_show_title_buttons(True)
        title = Gtk.Label(label="Focusrite Monitor")
        title.add_css_class("header-title")
        header.set_title_widget(title)

        refresh_btn = Gtk.Button(icon_name="view-refresh-symbolic")
        refresh_btn.set_tooltip_text("Odśwież / wykryj interfejs")
        refresh_btn.connect("clicked", lambda *_: self._connect_device())
        header.pack_end(refresh_btn)

        tray_btn = Gtk.Button(icon_name="window-minimize-symbolic")
        tray_btn.set_tooltip_text("Schowaj do traya")
        tray_btn.connect("clicked", lambda *_: self.hide_to_tray())
        header.pack_end(tray_btn)

        quit_btn = Gtk.Button(icon_name="application-exit-symbolic")
        quit_btn.set_tooltip_text("Zakończ program")
        quit_btn.connect("clicked", lambda *_: self.app_ref.quit_app())
        header.pack_start(quit_btn)

        outer.append(header)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_propagate_natural_height(True)
        scroll.set_propagate_natural_width(True)
        scroll.set_vexpand(True)
        self._scroll = scroll
        outer.append(scroll)

        main = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        main.set_margin_top(16)
        main.set_margin_bottom(28)
        main.set_margin_start(20)
        main.set_margin_end(20)
        self._main = main
        scroll.set_child(main)

        self.status_label = Gtk.Label(xalign=0)
        self.status_label.add_css_class("subtitle")
        main.append(self.status_label)

        # --- Mic 1 + Mic 2 ---
        mic_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        mic_card.add_css_class("card")
        main.append(mic_card)

        lab = Gtk.Label(label="Odsłuch mikrofonów", xalign=0)
        lab.add_css_class("section-label")
        mic_card.append(lab)

        hint = Gtk.Label(
            label="Poziom w direct monitor (Mix A/B) — bez latencji. "
            "Źródło = aktualne routowanie Mixer Input.",
            xalign=0,
            wrap=True,
        )
        hint.add_css_class("hint")
        mic_card.append(hint)

        self.mic1 = MicStrip(
            "Mic 1",
            MIC1_PAIR,
            MIC1_SOURCE_CTRL,
            on_change=self._update_tray_tooltip,
        )
        mic_card.append(self.mic1.box)

        sep = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
        mic_card.append(sep)

        self.mic2 = MicStrip(
            "Mic 2",
            MIC2_PAIR,
            MIC2_SOURCE_CTRL,
            on_change=self._update_tray_tooltip,
        )
        mic_card.append(self.mic2.box)

        # --- Kanał 3 / 4 (stereo, np. Helix) ---
        ch_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        ch_card.add_css_class("card")
        main.append(ch_card)

        lab_ch = Gtk.Label(label="Odsłuch kanału 3 i 4 (L / R)", xalign=0)
        lab_ch.add_css_class("section-label")
        ch_card.append(lab_ch)

        hint_ch = Gtk.Label(
            label="Kanał 3 → tylko lewe ucho · kanał 4 → tylko prawe. "
            "Bez mieszania z Mic 1/2. Typowo Line 6 Helix na IN3/IN4.",
            xalign=0,
            wrap=True,
        )
        hint_ch.add_css_class("hint")
        ch_card.append(hint_ch)

        self.ch3 = MicStrip(
            "Kanał 3 · lewy",
            CH3_PAIR,
            CH3_SOURCE_CTRL,
            on_change=self._update_tray_tooltip,
            pan="left",
        )
        ch_card.append(self.ch3.box)

        sep_ch = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
        ch_card.append(sep_ch)

        self.ch4 = MicStrip(
            "Kanał 4 · prawy",
            CH4_PAIR,
            CH4_SOURCE_CTRL,
            on_change=self._update_tray_tooltip,
            pan="right",
        )
        ch_card.append(self.ch4.box)

        # --- PC ---
        pc_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        pc_card.add_css_class("card")
        main.append(pc_card)

        lab2 = Gtk.Label(label="Odsłuch z komputera (DAW / system)", xalign=0)
        lab2.add_css_class("section-label")
        pc_card.append(lab2)

        vol_row2 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        self.pc_scale = Gtk.Scale.new_with_range(
            Gtk.Orientation.HORIZONTAL, 0, 100, 0.5
        )
        self.pc_scale.set_draw_value(False)
        self.pc_scale.set_hexpand(True)
        self.pc_scale.add_css_class("big-scale")
        self.pc_scale.connect("value-changed", self._on_pc_volume)
        vol_row2.append(self.pc_scale)
        self.pc_db = Gtk.Label(label="—")
        self.pc_db.add_css_class("db-value")
        vol_row2.append(self.pc_db)
        pc_card.append(vol_row2)

        # --- Headphones ---
        hp_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        hp_card.add_css_class("card")
        main.append(hp_card)

        lab3 = Gtk.Label(label="Słuchawki 1 (master)", xalign=0)
        lab3.add_css_class("section-label")
        hp_card.append(lab3)

        vol_row3 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        self.hp_scale = Gtk.Scale.new_with_range(
            Gtk.Orientation.HORIZONTAL, 0, 100, 0.5
        )
        self.hp_scale.set_draw_value(False)
        self.hp_scale.set_hexpand(True)
        self.hp_scale.add_css_class("big-scale")
        self.hp_scale.connect("value-changed", self._on_hp_volume)
        vol_row3.append(self.hp_scale)
        self.hp_db = Gtk.Label(label="—")
        self.hp_db.add_css_class("db-value")
        vol_row3.append(self.hp_db)
        hp_card.append(vol_row3)

        self.hp_mute = Gtk.ToggleButton(label="Wycisz słuchawki")
        self.hp_mute.connect("toggled", self._on_hp_mute)
        hp_card.append(self.hp_mute)

        foot = Gtk.Label(
            label="Tray: LPM = pokaż/ukryj · scroll = Mic 1 · menu = mute / wyjście. "
            "Gain wejścia = pokrętło na Scarlett.",
            xalign=0,
            wrap=True,
        )
        foot.add_css_class("hint")
        foot.set_margin_top(8)
        main.append(foot)

    def _on_map_fit_size(self, *_args) -> None:
        """Dopasuj wysokość okna do treści — bez paska przewijania."""
        if self._size_fitted:
            return
        # Po layoutzie (idle) zmierz naturalną wysokość
        GLib.idle_add(self._fit_window_to_content)

    def _fit_window_to_content(self) -> bool:
        if self._size_fitted or not hasattr(self, "_main"):
            return False
        try:
            _min_h, nat_h = self._main.measure(Gtk.Orientation.VERTICAL, -1)
            _min_w, nat_w = self._main.measure(Gtk.Orientation.HORIZONTAL, -1)
        except Exception:
            return False
        if nat_h <= 0:
            # layout jeszcze niegotowy — spróbuj za chwilę
            GLib.timeout_add(50, self._fit_window_to_content)
            return False

        # HeaderBar + cień/ramka + zapas na stopkę (mute słuchawek / hint)
        chrome = 100
        width = max(520, nat_w + 12)
        height = nat_h + chrome
        # minimum żeby nie ucinać dolnej karty przy niedokładnym measure
        height = max(height, 1080)

        # Limit do obszaru roboczego — na małym ekranie zostanie scroll
        try:
            display = self.get_display()
            mon = None
            if self.get_surface() is not None:
                mon = display.get_monitor_at_surface(self.get_surface())
            if mon is None and display.get_monitors().get_n_items() > 0:
                mon = display.get_monitors().get_item(0)
            if mon is not None:
                geo = mon.get_geometry()
                height = min(height, int(geo.height * 0.95))
                width = min(width, geo.width - 40)
        except Exception:
            pass

        self.set_default_size(width, height)
        self._size_fitted = True
        # drugie dopasowanie po pełnym layoutcie (czasem measure jest za niski)
        GLib.timeout_add(200, self._refit_window_once)
        return False

    def _refit_window_once(self) -> bool:
        if not hasattr(self, "_main"):
            return False
        try:
            _min_h, nat_h = self._main.measure(Gtk.Orientation.VERTICAL, -1)
        except Exception:
            return False
        if nat_h <= 0:
            return False
        height = max(nat_h + 100, 1080)
        try:
            display = self.get_display()
            mon = None
            if self.get_surface() is not None:
                mon = display.get_monitor_at_surface(self.get_surface())
            if mon is None and display.get_monitors().get_n_items() > 0:
                mon = display.get_monitors().get_item(0)
            if mon is not None:
                height = min(height, int(mon.get_geometry().height * 0.95))
        except Exception:
            pass
        self.set_default_size(self.get_width() or 520, height)
        return False

    def _on_close_request(self, *_args) -> bool:
        if self._quit_requested:
            return False  # pozwól zamknąć
        self.hide_to_tray()
        return True  # zatrzymaj domyślne zamknięcie

    def hide_to_tray(self) -> None:
        self.set_visible(False)
        self._update_tray_tooltip()

    def show_from_tray(self) -> None:
        self.set_visible(True)
        self.present()
        self._refresh_from_hw()

    def toggle_visibility(self) -> None:
        if self.is_visible():
            self.hide_to_tray()
        else:
            self.show_from_tray()

    def force_quit_close(self) -> None:
        self._quit_requested = True
        self.close()

    # --- device ---

    def _connect_device(self) -> None:
        card = find_scarlett_card()
        if not card:
            self.card = None
            self.mixer = None
            self.mic1.set_mixer(None)
            self.mic2.set_mixer(None)
            self.ch3.set_mixer(None)
            self.ch4.set_mixer(None)
            self.status_label.set_text(
                "Nie wykryto Focusrite/Scarlett. Podłącz USB i odśwież."
            )
            self.status_label.remove_css_class("status-ok")
            self.status_label.add_css_class("status-err")
            self._set_sensitive(False)
            self._update_tray_tooltip()
            return

        self.card = card
        self.mixer = AlsaMixer(card)
        self.mic1.set_mixer(self.mixer)
        self.mic2.set_mixer(self.mixer)
        self.ch3.set_mixer(self.mixer)
        self.ch4.set_mixer(self.mixer)

        _, cards, _ = run_cmd(["cat", "/proc/asound/cards"])
        name = "Scarlett"
        for line in cards.splitlines():
            if "Scarlett" in line or "Focusrite" in line:
                if " - " in line:
                    name = line.split(" - ", 1)[-1].strip()
                break

        self.status_label.set_text(f"Połączono: {name}  ·  ALSA: {card}")
        self.status_label.remove_css_class("status-err")
        self.status_label.add_css_class("status-ok")
        self._set_sensitive(True)
        # Mic1=IN1, Mic2=IN2; osobno IN3/IN4 na wolnych slotach
        self.mixer.ensure_mic_sources()
        self.mixer.ensure_ch34_sources()
        self._refresh_from_hw()

    def _set_sensitive(self, ok: bool) -> None:
        self.mic1.set_sensitive(ok)
        self.mic2.set_sensitive(ok)
        self.ch3.set_sensitive(ok)
        self.ch4.set_sensitive(ok)
        self.pc_scale.set_sensitive(ok)
        self.hp_scale.set_sensitive(ok)
        self.hp_mute.set_sensitive(ok)

    def _refresh_from_hw(self) -> None:
        if not self.mixer:
            return
        self._updating = True
        try:
            self.mic1.refresh()
            self.mic2.refresh()
            self.ch3.refresh()
            self.ch4.refresh()

            pc = self.mixer.get_volume(PC_MIX_CTRLS[0])
            if pc:
                self.pc_scale.set_value(pc.percent)
                self.pc_db.set_text(db_label(pc))

            hp = self.mixer.get_volume(HP_L)
            if hp:
                self.hp_scale.set_value(hp.percent)
                self.hp_db.set_text(db_label(hp))

            mute_out = self.mixer.sget(HP_MUTE_L)
            if mute_out:
                muted = "[on]" in mute_out
                if self.hp_mute.get_active() != muted:
                    self.hp_mute.set_active(muted)
                    self.hp_mute.set_label(
                        "Włącz słuchawki" if muted else "Wycisz słuchawki"
                    )
        finally:
            self._updating = False
        self._update_tray_tooltip()

    def _poll_refresh(self) -> bool:
        if self.mixer and not self._updating:
            dragging = (
                self.mic1.is_dragging()
                or self.mic2.is_dragging()
                or self.ch3.is_dragging()
                or self.ch4.is_dragging()
            )
            if not dragging:
                if not (
                    self.pc_scale.get_state_flags() & Gtk.StateFlags.ACTIVE
                    or self.hp_scale.get_state_flags() & Gtk.StateFlags.ACTIVE
                ):
                    self._refresh_from_hw()
        elif not self.mixer:
            self._connect_device()
        return True

    def _update_tray_tooltip(self) -> None:
        if not self.app_ref.tray:
            return
        if not self.mixer:
            self.app_ref.tray.set_tooltip("Brak interfejsu")
            self.app_ref.tray.set_icon("microphone-sensitivity-muted")
            return
        m1 = self.mic1.get_percent()
        m2 = self.mic2.get_percent()
        c3 = self.ch3.get_percent()
        c4 = self.ch4.get_percent()
        tip = (
            f"Mic1: {m1:.0f}%  ·  Mic2: {m2:.0f}%  ·  "
            f"CH3: {c3:.0f}%  ·  CH4: {c4:.0f}%"
        )
        self.app_ref.tray.set_tooltip(tip)
        if m1 <= 0.5 and m2 <= 0.5:
            self.app_ref.tray.set_icon("microphone-sensitivity-muted")
        elif m1 < 40:
            self.app_ref.tray.set_icon("microphone-sensitivity-low")
        elif m1 < 75:
            self.app_ref.tray.set_icon("microphone-sensitivity-medium")
        else:
            self.app_ref.tray.set_icon("microphone-sensitivity-high")

    def scroll_mic1(self, delta_pct: int) -> None:
        if not self.mixer:
            return
        self.mic1.apply_percent(self.mic1.get_percent() + delta_pct)

    def toggle_mic1_mute(self) -> None:
        self.mic1.toggle_mute()

    def toggle_mic2_mute(self) -> None:
        self.mic2.toggle_mute()

    def _on_pc_volume(self, scale: Gtk.Scale) -> None:
        if self._updating or not self.mixer:
            return
        pct = scale.get_value()
        for ctrl in PC_MIX_CTRLS:
            if self.mixer.control_exists(ctrl):
                self.mixer.set_volume_percent(ctrl, pct)
        self.pc_db.set_text(db_label(self.mixer.get_volume(PC_MIX_CTRLS[0])))

    def _on_hp_volume(self, scale: Gtk.Scale) -> None:
        if self._updating or not self.mixer:
            return
        pct = scale.get_value()
        self.mixer.set_volume_percent(HP_L, pct)
        self.mixer.set_volume_percent(HP_R, pct)
        self.hp_db.set_text(db_label(self.mixer.get_volume(HP_L)))

    def _on_hp_mute(self, btn: Gtk.ToggleButton) -> None:
        if self._updating or not self.mixer:
            return
        muted = btn.get_active()
        self.mixer.sset(HP_MUTE_L, "on" if muted else "off")
        self.mixer.sset(HP_MUTE_R, "on" if muted else "off")
        btn.set_label("Włącz słuchawki" if muted else "Wycisz słuchawki")


class MonitorApp(Adw.Application):
    def __init__(self):
        super().__init__(
            application_id="dev.gorian.focusrite-monitor",
            flags=Gio.ApplicationFlags.FLAGS_NONE,
        )
        self.tray: Optional[TrayIcon] = None
        self._window: Optional[MonitorWindow] = None
        self.hold()  # trzymaj proces przy ukrytym oknie

    def do_activate(self) -> None:  # noqa: N802
        if not self._window:
            self._window = MonitorWindow(self)
            self._setup_tray()
        self._window.present()

    def _setup_tray(self) -> None:
        """Najpierw XEmbed (Tray Icons Reloaded), potem SNI jeśli jest watcher."""
        cb = dict(
            on_activate=self._tray_activate,
            on_quit=self.quit_app,
            on_mute_mic1=self._tray_mute1,
            on_mute_mic2=self._tray_mute2,
            on_scroll=self._tray_scroll,
        )
        # 1) GTK3 StatusIcon — Tray Icons Reloaded (GNOME Wayland)
        try:
            self.tray = TrayHelperProcess(**cb)
            print("Tray: XEmbed helper OK", file=sys.stderr)
            return
        except Exception as e:
            print(f"Tray XEmbed: {e}", file=sys.stderr)

        # 2) StatusNotifierItem (AppIndicator / KDE) — wymaga watchera
        try:
            self.tray = TrayIcon(
                "focusrite-monitor",
                "Focusrite Monitor",
                icon_name="audio-input-microphone",
                **cb,
            )
            print("Tray: StatusNotifierItem OK", file=sys.stderr)
        except Exception as e:
            print(f"Nie udało się utworzyć traya: {e}", file=sys.stderr)
            self.tray = None

    def _tray_activate(self) -> None:
        if self._window:
            self._window.toggle_visibility()

    def _tray_mute1(self) -> None:
        if self._window:
            self._window.toggle_mic1_mute()

    def _tray_mute2(self) -> None:
        if self._window:
            self._window.toggle_mic2_mute()

    def _tray_scroll(self, delta: int) -> None:
        if self._window:
            self._window.scroll_mic1(delta)

    def quit_app(self) -> None:
        if self.tray:
            self.tray.destroy()
            self.tray = None
        if self._window:
            self._window.force_quit_close()
        self.release()
        self.quit()


def main() -> int:
    try:
        Adw.init()
        Adw.StyleManager.get_default().set_color_scheme(
            Adw.ColorScheme.PREFER_DARK
        )
    except Exception:
        pass
    return MonitorApp().run(sys.argv)


if __name__ == "__main__":
    raise SystemExit(main())
