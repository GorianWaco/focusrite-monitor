#!/usr/bin/env python3
"""
Focusrite Monitor — odsłuch na Scarlett (ALSA scarlett2).

- Osobne suwaki Mic 1 / Mic 2 (oba uszy)
- Suwaki kanału 3 (lewy) i 4 (prawy) — stereo Helix itd.
- Gitara IN3/IN4 zawsze na USB 1/2 (Mix C/D) — Discord to słyszy
- Transmisja na żywo: gitara CH3/4 + podkład (Brave itd.)
  jako wirtualny mikrofon dla Discord / Second Life
- Ikona w trayu (StatusNotifierItem)
- Direct monitoring w hardware — bez latencji PipeWire
- Korektor głosu na wyjściu (Discord / Second Life) i korektor dźwięku programów
- Efekty głosu jak bloki Helixa: auto-tune, wysokość, Twin Harmony, Crisp, bramka, kompresor, de-esser, saturacja, echo, pogłos, limiter
- Chwilowy odsłuch tego, co słyszą inni
- Przód 8i6: 48V (przycisk na obudowie), INST, AIR, PAD (diody)
- Wyłączenie 48V wycisza odsłuch Mic 1 i Mic 2; włączenie wraca do poprzedniego poziomu
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import signal
import subprocess
import sys
import threading
from dataclasses import dataclass
from typing import Any, Callable, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, GLibUnix, Gtk  # noqa: E402

from control_pages import (  # noqa: E402
    PATCH_CSS,
    CardSnapshot,
    MixerView,
    RoutingView,
    parse_amixer_contents,
)
from eq_chain import (  # noqa: E402
    BANDS,
    EQ_PRESETS,
    RADIO_FX_PRESET,
    VOICE_FX,
    format_fx_value,
    Equalizers,
    builtin_eq_gains,
    delete_eq_user_preset,
    gains_for_bands,
    load_eq_user_presets,
    sanitize_voice_fx,
    store_eq_user_preset,
    voice_fx_enabled,
)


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

# Przód Scarlett 8i6 (3rd gen). 48V to fizyczny przycisk (oba XLR).
# INST / AIR / PAD nie mają przycisków — diody sterowane stąd, jak w Focusrite Control.
PHANTOM_CTRL = "Line In 1-2 Phantom Power"
PERSIST_CTRL = "Phantom Power Persistence"
HP2_L = "Line 03 (Headphones 2 L)"
HP2_R = "Line 04 (Headphones 2 R)"
HP2_MUTE_L = "Line 03 Mute"
HP2_MUTE_R = "Line 04 Mute"

BUS_NAME = "dev.gorian.FocusriteControl"
BUS_PATH = "/dev/gorian/FocusriteControl"
BUS_IFACE = "dev.gorian.FocusriteControl"
BUS_XML = """
<node>
  <interface name="dev.gorian.FocusriteControl">
    <method name="GetState">
      <arg type="s" name="state" direction="out"/>
    </method>
    <method name="SetControl">
      <arg type="s" name="id" direction="in"/>
      <arg type="s" name="value" direction="in"/>
      <arg type="b" name="ok" direction="out"/>
    </method>
    <method name="Open"/>
    <signal name="StateChanged">
      <arg type="s" name="state"/>
    </signal>
  </interface>
</node>
"""


@dataclass(frozen=True)
class FrontInput:
    title: str
    level: str
    air: str
    pad: str


FRONT_INPUTS = (
    FrontInput("Wejście 1", "Line In 1 Level", "Line In 1 Air", "Line In 1 Pad"),
    FrontInput("Wejście 2", "Line In 2 Level", "Line In 2 Air", "Line In 2 Pad"),
)

PC_MIX_CTRLS = (
    "Mix A Input 04",
    "Mix B Input 04",
    "Mix A Input 05",
    "Mix B Input 05",
)

# Stan karty z 9 listopada 2026, 22:44 (/var/lib/alsa/asound.state).
# Surowe wartości miksu: 160 = 0 dB, 166 = +3 dB, 173 = +6,5 dB, 175 = +7,5 dB.
YESTERDAY_ENUMS = (
    ("Analogue Output 01", "Mix A"),
    ("Analogue Output 02", "Mix B"),
    ("Analogue Output 03", "Off"),
    ("Analogue Output 04", "Off"),
    ("S/PDIF Output 1", "Off"),
    ("S/PDIF Output 2", "Off"),
    ("Mixer Input 01", "Analogue 1"),
    ("Mixer Input 02", "Analogue 2"),
    ("Mixer Input 03", "Analogue 3"),
    ("Mixer Input 04", "PCM 1"),
    ("Mixer Input 05", "PCM 2"),
    ("Mixer Input 06", "Analogue 4"),
    ("Mixer Input 07", "Off"),
    ("Mixer Input 08", "Off"),
    ("PCM 01", "Mix C"),
    ("PCM 02", "Mix D"),
    ("PCM 03", "Analogue 3"),
    ("PCM 04", "Analogue 4"),
    ("PCM 05", "Analogue 1"),
    ("PCM 06", "Off"),
    ("PCM 07", "Off"),
    ("PCM 08", "Off"),
    ("PCM 09", "Off"),
    ("PCM 10", "Off"),
    ("Line In 1 Level", "Line"),
    ("Line In 2 Level", "Line"),
    ("Clock Source Clock Source", "Internal"),
)

# Bez 48V. Air 1 było wtedy wyłączone.
YESTERDAY_SWITCHES = (
    ("Line In 1 Air", False),
    ("Line In 2 Air", False),
    ("Line In 1 Pad", False),
    ("Line In 2 Pad", False),
    ("Line 01 Mute", False),
    ("Line 02 Mute", False),
    ("Line 03 Mute", False),
    ("Line 04 Mute", False),
    ("Standalone", False),
)

_YESTERDAY_MIX = {
    "A": (173, 0, 166, 160, 160, 0, 0, 0),
    "B": (173, 0, 0, 160, 160, 166, 0, 0),
    "C": (175, 0, 160, 0, 0, 0, 0, 0),
    "D": (175, 0, 0, 0, 0, 160, 0, 0),
}


def yesterday_levels() -> list[tuple[str, int]]:
    levels: list[tuple[str, int]] = []
    for letter in "ABCDEFGH":
        vals = _YESTERDAY_MIX.get(letter, (0,) * 8)
        for index, raw in enumerate(vals, start=1):
            levels.append((f"Mix {letter} Input {index:02d}", raw))
    levels.extend(
        (
            (HP_L, 127),
            (HP_R, 127),
            (HP2_L, 0),
            (HP2_R, 0),
        )
    )
    return levels


# Preset użytkownika trzyma ten sam zestaw co dźwięk z 9 listopada.
# 48V i pamięć 48V są poza presetem.
_PRESET_ENUMS = tuple(name for name, _item in YESTERDAY_ENUMS)
_PRESET_SWITCHES = tuple(name for name, _on in YESTERDAY_SWITCHES)
_PRESET_LEVELS = tuple(name for name, _raw in yesterday_levels())
_PRESET_BLOCKED = frozenset({PHANTOM_CTRL, PERSIST_CTRL})
_PRESET_NAME_MAX = 48


def clean_preset_name(name: object) -> str:
    text = str(name).replace("\n", " ").replace("\r", " ").replace("\t", " ")
    text = "".join(ch for ch in text if ch.isprintable())
    return " ".join(text.split())[:_PRESET_NAME_MAX]


def preset_names_equal(left: object, right: object) -> bool:
    return clean_preset_name(left).casefold() == clean_preset_name(right).casefold()


def capture_preset(snap: CardSnapshot) -> dict[str, Any]:
    """Odczyt z jednego zrzutu karty. Bez 48V."""
    enums: dict[str, str] = {}
    for name in _PRESET_ENUMS:
        if name in _PRESET_BLOCKED:
            continue
        value = snap.enum(name)
        if isinstance(value, str) and value:
            enums[name] = value
    switches: dict[str, bool] = {}
    for name in _PRESET_SWITCHES:
        if name in _PRESET_BLOCKED:
            continue
        value = snap.switch(name)
        if isinstance(value, bool):
            switches[name] = value
    levels: dict[str, int] = {}
    for name in _PRESET_LEVELS:
        value = snap.get(name)
        if value is not None and value.kind == "volume":
            levels[name] = int(value.raw)
    return {"enums": enums, "switches": switches, "levels": levels}


def sanitize_preset_body(raw: Any) -> dict[str, Any]:
    """Zostawia tylko znane regulatory. Wyrzuca 48V, nawet gdy plik je ma."""
    if not isinstance(raw, dict):
        return {"enums": {}, "switches": {}, "levels": {}}
    enums_in = raw.get("enums") if isinstance(raw.get("enums"), dict) else {}
    switches_in = raw.get("switches") if isinstance(raw.get("switches"), dict) else {}
    levels_in = raw.get("levels") if isinstance(raw.get("levels"), dict) else {}
    enums: dict[str, str] = {}
    for name in _PRESET_ENUMS:
        if name in _PRESET_BLOCKED:
            continue
        item = enums_in.get(name)
        if isinstance(item, str) and item:
            enums[name] = item
    switches: dict[str, bool] = {}
    for name in _PRESET_SWITCHES:
        if name in _PRESET_BLOCKED:
            continue
        item = switches_in.get(name)
        if isinstance(item, bool):
            switches[name] = item
    levels: dict[str, int] = {}
    for name in _PRESET_LEVELS:
        item = levels_in.get(name)
        if isinstance(item, bool):
            continue
        if isinstance(item, int):
            levels[name] = int(item)
        elif isinstance(item, float) and item.is_integer():
            levels[name] = int(item)
    return {"enums": enums, "switches": switches, "levels": levels}


def preset_writes(preset: Any) -> list[tuple[str, str, object]]:
    body = sanitize_preset_body(preset)
    writes: list[tuple[str, str, object]] = []
    for control, item in body["enums"].items():
        writes.append(("enum", control, item))
    for control, on in body["switches"].items():
        writes.append(("switch", control, on))
    for control, raw in body["levels"].items():
        writes.append(("level", control, raw))
    return writes


def sanitize_live_block(raw: Any) -> Optional[dict[str, Any]]:
    """Transmisja w presecie: podkład i mikrofon. Brak bloku = sam dźwięk karty."""
    if not isinstance(raw, dict):
        return None
    enabled = raw.get("enabled")
    if not isinstance(enabled, bool):
        return None
    app = raw.get("app", "")
    if not isinstance(app, str):
        app = ""
    app = "".join(ch for ch in app.strip().lower() if ch.isprintable())[:64]

    def pct(key: str, default: float) -> float:
        value = raw.get(key, default)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return default
        return float(max(0.0, min(100.0, float(value))))

    muted = raw.get("mic1_muted")
    if not isinstance(muted, bool):
        muted = False
    return {
        "enabled": enabled,
        "app": app,
        "guitar_pct": pct("guitar_pct", 100.0),
        "podklad_pct": pct("podklad_pct", 100.0),
        "mic1_muted": muted,
    }


_LIVE_APP_LABELS = {
    "brave": "Brave",
    "firefox": "Firefox",
    "vlc": "VLC",
    "mpv": "mpv",
    "spotify": "Spotify",
}


def preset_live_note(live: Optional[dict[str, Any]]) -> str:
    if not live or not live.get("enabled"):
        return ""
    app = str(live.get("app") or "")
    mic = "z mikrofonem" if not live.get("mic1_muted") else "bez mikrofonu"
    if app:
        label = _LIVE_APP_LABELS.get(app, app)
        return f"Gitara i podkład z {label} na Discord, {mic}."
    return f"Gitara na Discord, {mic}."


def _preset_record(item: dict[str, Any]) -> dict[str, Any]:
    record = {
        "name": item["name"],
        "enums": item["enums"],
        "switches": item["switches"],
        "levels": item["levels"],
    }
    live = item.get("live")
    if isinstance(live, dict):
        record["live"] = live
    return record


def presets_from_settings(data: dict[str, Any]) -> list[dict[str, Any]]:
    raw = data.get("presets")
    if not isinstance(raw, list):
        return []
    found: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        name = clean_preset_name(item.get("name", ""))
        key = name.casefold()
        if not name or key in seen:
            continue
        seen.add(key)
        body = sanitize_preset_body(item)
        live = sanitize_live_block(item.get("live"))
        if live is not None:
            body["live"] = live
        found.append({"name": name, **body})
    return found


def _settings_with_presets(
    settings: dict[str, Any], presets: list[dict[str, Any]]
) -> dict[str, Any]:
    data = dict(settings)
    data["presets"] = [_preset_record(item) for item in presets]
    return data


def find_preset(settings: dict[str, Any], name: object) -> Optional[dict[str, Any]]:
    for item in presets_from_settings(settings):
        if preset_names_equal(item["name"], name):
            return item
    return None


def upsert_preset(
    settings: dict[str, Any], name: object, body: Any
) -> tuple[dict[str, Any], str]:
    clean = clean_preset_name(name)
    if not clean:
        return settings, "empty"
    stored = sanitize_preset_body(body)
    live = sanitize_live_block(body.get("live") if isinstance(body, dict) else None)
    if live is not None:
        stored["live"] = live
    presets = presets_from_settings(settings)
    replaced = False
    updated: list[dict[str, Any]] = []
    for item in presets:
        if preset_names_equal(item["name"], clean):
            updated.append({"name": clean, **stored})
            replaced = True
        else:
            updated.append(item)
    if not replaced:
        updated.append({"name": clean, **stored})
    return _settings_with_presets(settings, updated), ("replaced" if replaced else "saved")


def rename_preset(
    settings: dict[str, Any], old: object, new: object
) -> tuple[dict[str, Any], str]:
    new_name = clean_preset_name(new)
    if not new_name:
        return settings, "empty"
    presets = presets_from_settings(settings)
    if any(
        preset_names_equal(item["name"], new_name) and not preset_names_equal(item["name"], old)
        for item in presets
    ):
        return settings, "duplicate"
    found = False
    updated: list[dict[str, Any]] = []
    for item in presets:
        if preset_names_equal(item["name"], old):
            found = True
            if item["name"] == new_name:
                return settings, "same"
            renamed = dict(item)
            renamed["name"] = new_name
            updated.append(renamed)
        else:
            updated.append(item)
    if not found:
        return settings, "missing"
    return _settings_with_presets(settings, updated), "renamed"


def delete_preset(settings: dict[str, Any], name: object) -> dict[str, Any]:
    kept = [
        item
        for item in presets_from_settings(settings)
        if not preset_names_equal(item["name"], name)
    ]
    return _settings_with_presets(settings, kept)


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

    def get_switch(self, control: str) -> Optional[bool]:
        out = self.sget(control)
        if not out:
            return None
        m = re.search(r"\[(on|off)\]", out)
        if not m:
            return None
        return m.group(1) == "on"

    def set_switch(self, control: str, on: bool) -> bool:
        """Playback switches take on/off. Capture switches (48V, AIR, PAD) take cap/nocap."""
        out = self.sget(control) or ""
        if "cswitch" in out:
            value = "cap" if on else "nocap"
        else:
            value = "on" if on else "off"
        return self.sset(control, value)

    def snapshot(self) -> CardSnapshot:
        code, out, _ = run_cmd(["amixer", "-c", self.card, "contents"], timeout=3.0)
        if code != 0:
            return parse_amixer_contents("")
        return parse_amixer_contents(out)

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
        # suche tory CH3/CH4 dla DAW (AUX2/AUX3)
        self.set_enum_item("PCM 03", "Analogue 3")
        self.set_enum_item("PCM 04", "Analogue 4")
        self.ensure_discord_usb_send()

    def ensure_discord_usb_send(
        self, *, mic1: bool = True, guitar_pct: float = 87.0
    ) -> None:
        """Discord nagrywa tylko AUX0/AUX1 (= PCM 01/02).

        Oficjalny Focusrite Control na Win/Mac też tak robi: własny
        miks USB, nie surowe wejście 3/4. Mix C/D = gitara IN3+IN4
        (+ opcjonalnie mic IN1), bez powrotu PC — żeby nie było pętli.
        """
        g = max(0.0, min(100.0, guitar_pct))
        mic = 95.0 if mic1 else 0.0
        # Mix C = lewy (IN3) + mic; Mix D = prawy (IN4) + mic
        # (suma L+R na obu kanałach przebija 0 dBFS)
        self.set_volume_percent("Mix C Input 03", g)  # Analogue 3
        self.set_volume_percent("Mix C Input 06", 0)
        self.set_volume_percent("Mix D Input 03", 0)
        self.set_volume_percent("Mix D Input 06", g)  # Analogue 4
        for mix in ("Mix C", "Mix D"):
            self.set_volume_percent(f"{mix} Input 01", mic)  # Analogue 1
            self.set_volume_percent(f"{mix} Input 02", 0)
            self.set_volume_percent(f"{mix} Input 04", 0)  # PCM 1 — nie
            self.set_volume_percent(f"{mix} Input 05", 0)  # PCM 2 — nie
        if self.get_enum_item("PCM 01") != "Mix C":
            self.set_enum_item("PCM 01", "Mix C")
        if self.get_enum_item("PCM 02") != "Mix D":
            self.set_enum_item("PCM 02", "Mix D")

    def apply_yesterday_sound(self) -> bool:
        """Routing i poziomy z /var/lib/alsa/asound.state, 9 listopada 2026, 22:44.

        48V i pamięć 48V zostają. Air wejścia 1 wraca do wyłączonego.
        """
        ok = True
        for control, item in YESTERDAY_ENUMS:
            ok = self.set_enum_item(control, item) and ok
        for control, on in YESTERDAY_SWITCHES:
            ok = self.set_switch(control, on) and ok
        for control, raw in yesterday_levels():
            ok = self.set_volume_raw(control, raw) and ok
        return ok

    def apply_preset(self, preset: Any) -> bool:
        """Wgrywa nazwany preset. 48V i pamięć 48V zostają."""
        ok = True
        for kind, control, value in preset_writes(preset):
            if kind == "enum":
                wrote = self.set_enum_item(control, str(value))
            elif kind == "switch":
                wrote = self.set_switch(control, bool(value))
            else:
                wrote = self.set_volume_raw(control, int(value))  # type: ignore[arg-type]
            ok = wrote and ok
        return ok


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


# --- PipeWire: transmisja gitara + podkład ---------------------------------

LIVE_PODKLAD = "focusrite.podklad"
LIVE_MIX = "focusrite.live"
LIVE_GUITAR = "focusrite.guitar"
LIVE_MIC1 = "focusrite.mic1"
LIVE_MIC = "focusrite.live.mic"  # to wybierasz w Discord / Firestorm

LIVE_MARKERS = (
    "focusrite.podklad",
    "focusrite.live",
    "focusrite.guitar",
    "focusrite.mic1",
    "focusrite.live.mic",
)


def _is_our_virtual(name: str) -> bool:
    """Węzły programu, których nie wolno zapisać jako prawdziwe wejście lub wyjście."""
    if not name:
        return False
    if any(marker in name for marker in LIVE_MARKERS):
        return True
    return name.startswith("focusrite.pc-eq") or name.startswith("focusrite.voice")

APP_PRESETS = (
    ("brave", "Brave"),
    ("firefox", "Firefox"),
    ("vlc", "VLC"),
    ("mpv", "mpv"),
    ("spotify", "Spotify"),
)

AUTO_CAPTURE_EXCLUDE = (
    "discord",
    "webrtc",
    "voiceengine",
    "firestorm",
    "secondlife",
    "second life",
    "slvoice",
    "obs",
    "pipewire",
    "pulseaudio",
    "gnome-shell",
    "speech-dispatcher",
    "focusrite",
    "sstuner",
    "loopback",
    "zoom",
    "teams",
    "chromium",  # Discord (Electron) często zgłasza się jako Chromium
    "chrome",
)


def settings_path() -> str:
    base = os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config"))
    d = os.path.join(base, "focusrite-monitor")
    try:
        os.makedirs(d, exist_ok=True)
    except OSError:
        d = "/tmp"
    return os.path.join(d, "settings.json")


def load_settings() -> dict[str, Any]:
    defaults: dict[str, Any] = {
        "live_enabled": False,
        "live_default_mic": True,
        "live_app": "brave",
        "live_guitar_pct": 100.0,
        "live_podklad_pct": 80.0,
        "live_mic1_muted": False,
        "autostart": True,
        "presets": [],
    }
    path = settings_path()
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            defaults.update(data)
    except (OSError, json.JSONDecodeError):
        pass
    return defaults


def save_settings(data: dict[str, Any]) -> bool:
    path = settings_path()
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
        os.replace(tmp, path)
        return True
    except OSError:
        return False


def autostart_path() -> str:
    base = os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config"))
    return os.path.join(base, "autostart", "focusrite-monitor.desktop")


def autostart_command() -> str:
    for candidate in (
        os.path.expanduser("~/.local/bin/focusrite-monitor"),
        "/usr/local/bin/focusrite-monitor",
        "/usr/bin/focusrite-monitor",
    ):
        if os.access(candidate, os.X_OK):
            return f"{candidate} --background"
    return f"{sys.executable} {os.path.abspath(__file__)} --background"


def autostart_icon() -> str:
    for candidate in (
        os.path.expanduser(
            "~/.local/share/focusrite-monitor/icons/focusrite-monitor.svg"
        ),
        os.path.expanduser(
            "~/.local/share/icons/hicolor/scalable/apps/focusrite-monitor.svg"
        ),
        "/usr/local/share/icons/hicolor/scalable/apps/focusrite-monitor.svg",
        "/usr/share/icons/hicolor/scalable/apps/focusrite-monitor.svg",
    ):
        if os.path.isfile(candidate):
            return candidate
    return "focusrite-monitor"


def write_autostart(
    enabled: bool, path: str | None = None, command: str | None = None
) -> None:
    """Wpis sesji GNOME. Wyłączony zostaje w pliku, żeby dało się go znowu włączyć."""
    target = path or autostart_path()
    try:
        os.makedirs(os.path.dirname(target), exist_ok=True)
    except OSError:
        return
    flag = "true" if enabled else "false"
    lines = [
        "[Desktop Entry]",
        "Type=Application",
        "Name=Focusrite Monitor",
        "GenericName=Odsłuch mikrofonu",
        "Comment=Odsłuch Scarlett w trayu po zalogowaniu",
        f"Exec={command or autostart_command()}",
        f"Icon={autostart_icon()}",
        "Terminal=false",
        f"X-GNOME-Autostart-enabled={flag}",
        "X-GNOME-Autostart-Delay=4",
    ]
    if not enabled:
        lines.append("Hidden=true")
    lines.append("")
    try:
        with open(target, "w", encoding="utf-8") as f:
            f.write("\n".join(lines))
    except OSError:
        pass


def pactl_json(args: list[str]) -> Any:
    code, out, _ = run_cmd(["pactl", "--format=json", *args], timeout=4.0)
    if code != 0 or not out.strip():
        return None
    try:
        return json.loads(out)
    except json.JSONDecodeError:
        return None


def _stream_blob(si: dict[str, Any]) -> str:
    props = si.get("properties") or {}
    return " ".join(
        str(props.get(k) or "")
        for k in (
            "application.name",
            "application.process.binary",
            "media.name",
            "node.name",
            "device.description",
        )
    ).lower()


def _is_our_loopback(si: dict[str, Any]) -> bool:
    props = si.get("properties") or {}
    blob = " ".join(
        [
            str(props.get("node.name") or ""),
            str(props.get("target.object") or ""),
            str(props.get("media.name") or ""),
            str(props.get("node.group") or ""),
        ]
    ).lower()
    return any(m in blob for m in LIVE_MARKERS) or "loopback" in (
        props.get("node.name") or ""
    )


def _is_capturable_media(si: dict[str, Any]) -> bool:
    if _is_our_loopback(si):
        return False
    props = si.get("properties") or {}
    if props.get("media.role") == "DSP":
        return False
    blob = _stream_blob(si)
    if any(x in blob for x in AUTO_CAPTURE_EXCLUDE):
        return False
    return True


def _stream_label(si: dict[str, Any]) -> str:
    props = si.get("properties") or {}
    app = (props.get("application.name") or "").strip()
    media = (props.get("media.name") or "").strip()
    binary = (props.get("application.process.binary") or "").strip()
    if app and media and media.lower() != app.lower():
        return f"{app} · {media}"
    return app or media or binary or f"strumień #{si.get('index')}"


def _app_key(si: dict[str, Any]) -> str:
    props = si.get("properties") or {}
    binary = (props.get("application.process.binary") or "").strip().lower()
    name = (props.get("application.name") or "").strip().lower()
    if binary and binary not in ("wine64-preloader", "wine", "dotnet"):
        return binary.split("/")[-1]
    return name.split()[0] if name else ""


def list_playback_apps() -> list[tuple[str, str]]:
    """Aplikacje aktualnie coś odtwarzające, plus stałe pozycje (Brave itd.)."""
    found: dict[str, str] = {k: lab for k, lab in APP_PRESETS}
    for si in pactl_json(["list", "sink-inputs"]) or []:
        if not isinstance(si, dict) or not _is_capturable_media(si):
            continue
        key = _app_key(si)
        if not key:
            continue
        lab = (si.get("properties") or {}).get("application.name") or key
        found[key] = str(lab)
    order = [k for k, _ in APP_PRESETS]
    rest = sorted(k for k in found if k not in order)
    return [(k, found[k]) for k in order + rest if k in found]


class LiveMix:
    """Wirtualny mikrofon: Helix + podkład → Discord / Second Life."""

    def __init__(self) -> None:
        self.active = False
        self.last_error = ""
        self._saved_default_source: Optional[str] = None
        self._hp_sink: Optional[str] = None
        self._mod_lb_guitar: Optional[int] = None
        self._mod_lb_podklad_live: Optional[int] = None
        self._mod_lb_podklad_hp: Optional[int] = None
        self._mod_lb_mic1: Optional[int] = None
        self._moved: dict[int, str] = {}
        self._procs: list[subprocess.Popen] = []
        self.selected_app = "brave"
        self.guitar_pct = 100.0
        self.podklad_pct = 80.0
        self.mic1_muted = True
        self.discord_attached = False
        self._scarlett_src: Optional[str] = None
        # Pary (port źródła, port miksu). None = suchy AUX0, jak dotychczas.
        self.mic_override: Optional[list[tuple[str, str]]] = None
        self._mic_links: list[tuple[str, str]] = []

    def status_line(self) -> str:
        if self.last_error:
            return self.last_error
        if not self.active:
            return (
                "Wyłączone. Mikrofon «Gitara+podklad»: kanały 1+3+4 Scarlett "
                "oraz wybrana aplikacja (np. Brave)."
            )
        bits = ["Mikrofon: «Gitara+podklad» · gitara IN3/IN4"]
        bits.append("mic IN1 wyciszony" if self.mic1_muted else "mic IN1 włączony")
        if self.discord_attached:
            bits.append("Discord/SL podpięty")
        else:
            bits.append("czekam na Discord/Firestorm…")
        captured = self._captured_labels()
        if captured:
            apps = ", ".join(captured[:4])
            extra = f" (+{len(captured) - 4})" if len(captured) > 4 else ""
            bits.append(f"podkład: {apps}{extra}")
        elif self.selected_app:
            bits.append(f"podkład: czekam na «{self.selected_app}»")
        else:
            bits.append("bez podkładu")
        return " · ".join(bits)

    def is_graph_up(self) -> bool:
        code, out, _ = run_cmd(["pactl", "list", "short", "sources"])
        if code != 0:
            return True  # chwilowy błąd — nie rozbieraj grafu
        return LIVE_MIC in out and f"{LIVE_MIX}.monitor" in out

    def enable(
        self,
        *,
        mixer: Optional[AlsaMixer],
        default_mic: bool,
        selected_app: str,
        guitar_pct: float,
        podklad_pct: float,
        mic1_muted: bool,
    ) -> bool:
        self.last_error = ""
        self.selected_app = (selected_app or "").strip().lower()
        self.guitar_pct = guitar_pct
        self.podklad_pct = podklad_pct
        self.mic1_muted = mic1_muted
        self.unload_ours()

        scarlett_sink, scarlett_src = self._find_scarlett_nodes()
        self._scarlett_src = scarlett_src
        if not scarlett_src:
            self.last_error = (
                "Brak wejścia Scarlett w PipeWire. Podłącz interfejs i odśwież."
            )
            self.active = False
            return False

        if mixer:
            mixer.ensure_ch34_sources()
            mixer.ensure_discord_usb_send(mic1=not self.mic1_muted)

        info = pactl_json(["info"]) or {}
        default_src = info.get("default_source_name") or ""
        default_sink = info.get("default_sink_name") or ""
        if default_src and not _is_our_virtual(str(default_src)):
            self._saved_default_source = str(default_src)
        elif not self._saved_default_source:
            self._saved_default_source = scarlett_src

        if default_sink and not _is_our_virtual(str(default_sink)):
            hp = str(default_sink)
        else:
            hp = scarlett_sink
        self._hp_sink = hp
        if not hp:
            self.last_error = "Brak wyjścia na słuchawki (Scarlett / domyślny sink)."
            self.active = False
            return False

        # pactl tnie opis na spacji i gubi UTF-8 — tylko ASCII, bez spacji
        steps: list[tuple[str, list[str]]] = [
            (
                "podklad",
                [
                    "module-null-sink",
                    f"sink_name={LIVE_PODKLAD}",
                    "sink_properties=device.description=Podklad",
                ],
            ),
            (
                "mix",
                [
                    "module-null-sink",
                    f"sink_name={LIVE_MIX}",
                    "sink_properties=device.description=LiveMix",
                ],
            ),
            (
                "live-mic",
                [
                    "module-remap-source",
                    f"source_name={LIVE_MIC}",
                    f"master={LIVE_MIX}.monitor",
                    "channels=2",
                    "channel_map=front-left,front-right",
                    "source_properties=device.description=Gitara+podklad",
                ],
            ),
        ]
        for label, args in steps:
            if self._load_module(*args) is None:
                self.last_error = f"PipeWire: nie udało się utworzyć «{label}»."
                self.unload_ours()
                self.active = False
                return False

        # Gitara IN3/IN4 — pętla tylko do suwaka głośności; pw-link poniżej jest źródłem prawdy
        self._start_pw_loopback(
            "focusrite.ch34",
            "node.name=focusrite.ch34.cap "
            f"target.object={scarlett_src} "
            "audio.position=[AUX2 AUX3] "
            "media.class=Stream/Input/Audio node.passive=true",
            "node.name=focusrite.ch34.out "
            f"target.object={LIVE_MIX} "
            "audio.position=[FL FR] media.class=Stream/Output/Audio",
        )
        # Mic IN1 — osobna pętla, wyciszana guzikiem
        self._start_pw_loopback(
            "focusrite.ch1",
            "node.name=focusrite.ch1.cap "
            f"target.object={scarlett_src} "
            "audio.position=[AUX0 AUX0] "
            "media.class=Stream/Input/Audio node.passive=true",
            "node.name=focusrite.ch1.out "
            f"target.object={LIVE_MIX} "
            "audio.position=[FL FR] media.class=Stream/Output/Audio",
        )

        self._mod_lb_podklad_live = self._load_module(
            "module-loopback",
            f"source={LIVE_PODKLAD}.monitor",
            f"sink={LIVE_MIX}",
            "source_dont_move=true",
            "sink_dont_move=true",
            "latency_msec=20",
        )
        self._mod_lb_podklad_hp = self._load_module(
            "module-loopback",
            f"source={LIVE_PODKLAD}.monitor",
            f"sink={hp}",
            "source_dont_move=true",
            # Ten odsłuch wolno przenieść na korektor komputera.
            "sink_dont_move=false",
            "latency_msec=20",
        )
        if None in (
            self._mod_lb_podklad_live,
            self._mod_lb_podklad_hp,
        ):
            self.last_error = "PipeWire: nie udało się spiąć pętli odsłuchu."
            self.unload_ours()
            self.active = False
            return False

        self.active = True
        self.ensure_input_links()
        self.apply_volumes()
        run_cmd(["pactl", "set-default-source", LIVE_MIC])
        self.capture_selected_app(self.selected_app)
        self.attach_voice_apps()
        return True

    def set_mic1(self, on: bool) -> None:
        if not self.active:
            return
        if on:
            _, scarlett_src = self._find_scarlett_nodes()
            if scarlett_src:
                self._enable_mic1(scarlett_src)
                self.apply_volumes()
        else:
            self._disable_mic1()

    def disable(self) -> None:
        self._restore_podklad_streams()
        saved = self._saved_default_source
        self.unload_ours()
        self.active = False
        self.last_error = ""
        self._mod_lb_guitar = None
        self._mod_lb_podklad_live = None
        self._mod_lb_podklad_hp = None
        self._mod_lb_mic1 = None
        self.discord_attached = False
        if saved and not _is_our_virtual(saved):
            run_cmd(["pactl", "set-default-source", saved])

    def apply_volumes(self) -> None:
        if not self.active:
            return
        # gitara IN3/IN4 — zawsze w miksie
        self._set_named_sink_input_volume("focusrite.ch34.out", self.guitar_pct)
        # mic IN1. Pętla ch1 bierze suchy Mix C (AUX0). Przy korektorze milczy,
        # bo głos idzie z focusrite.voice-eq, inaczej suchy mikrofon go omija.
        if self.mic1_muted or self.mic_override is not None:
            self._set_named_sink_input_mute("focusrite.ch1.out", True)
            self._set_named_sink_input_volume("focusrite.ch1.out", 0)
        else:
            self._set_named_sink_input_mute("focusrite.ch1.out", False)
            self._set_named_sink_input_volume("focusrite.ch1.out", 100)
        self._set_loopback_volume(self._mod_lb_podklad_live, self.podklad_pct)

    def set_mic1_muted(self, muted: bool) -> None:
        self.mic1_muted = muted
        if self.active:
            self.ensure_input_links()
            self.apply_volumes()

    def ensure_input_links(self) -> None:
        """Twarde pw-link: gitara IN3/IN4 zawsze, mic IN1 tylko gdy nie wyciszony."""
        src = self._scarlett_src
        if not src:
            _, src = self._find_scarlett_nodes()
            self._scarlett_src = src
        if not src:
            return
        # gitara → miks (bezpośrednio, niezależnie od pętli)
        self._link(f"{src}:capture_AUX2", f"{LIVE_MIX}:playback_FL")
        self._link(f"{src}:capture_AUX3", f"{LIVE_MIX}:playback_FR")
        # pętla głośności gitary
        self._link(f"{src}:capture_AUX2", "focusrite.ch34.cap:input_AUX2")
        self._link(f"{src}:capture_AUX3", "focusrite.ch34.cap:input_AUX3")
        self._link("focusrite.ch34.out:output_FL", f"{LIVE_MIX}:playback_FL")
        self._link("focusrite.ch34.out:output_FR", f"{LIVE_MIX}:playback_FR")
        dry = [
            (f"{src}:capture_AUX0", f"{LIVE_MIX}:playback_FL"),
            (f"{src}:capture_AUX0", f"{LIVE_MIX}:playback_FR"),
        ]
        if self.mic_override is None:
            want = [] if self.mic1_muted else dry
        else:
            for pair in dry:
                self._unlink(*pair)
            want = [] if self.mic1_muted else list(self.mic_override)
        for pair in self._mic_links:
            if pair not in want:
                self._unlink(*pair)
        for pair in want:
            self._link(*pair)
        self._mic_links = want

    def attach_voice_apps(self) -> bool:
        """Przepnij capture Discord / Firestorm na mikrofon «Gitara+podklad»."""
        if not self.active:
            self.discord_attached = False
            return False
        sources = {
            s.get("index"): s.get("name")
            for s in (pactl_json(["list", "sources"]) or [])
        }
        attached = False
        for so in pactl_json(["list", "source-outputs"]) or []:
            if not isinstance(so, dict):
                continue
            props = so.get("properties") or {}
            blob = " ".join(
                str(props.get(k) or "")
                for k in (
                    "application.name",
                    "application.process.binary",
                    "media.name",
                    "node.name",
                )
            ).lower()
            if any(
                x in blob
                for x in (
                    "focusrite.",
                    "loopback",
                    "helix.cap",
                    "helix.out",
                )
            ):
                continue
            if not any(
                x in blob
                for x in (
                    "discord",
                    "webrtc",
                    "firestorm",
                    "slvoice",
                    "secondlife",
                    "second life",
                )
            ):
                continue
            src_name = sources.get(so.get("source"))
            if src_name == LIVE_MIC:
                attached = True
                continue
            idx = so.get("index")
            if idx is None:
                continue
            run_cmd(["pactl", "move-source-output", str(idx), LIVE_MIC])
            attached = True
        self.discord_attached = attached
        return attached

    def capture_selected_app(self, key: str) -> None:
        self.selected_app = (key or "").strip().lower()
        if not self.active:
            return
        if not self.selected_app:
            self._restore_podklad_streams()
            return
        sinks = {
            s.get("index"): s.get("name") for s in (pactl_json(["list", "sinks"]) or [])
        }
        keep: set[int] = set()
        for si in pactl_json(["list", "sink-inputs"]) or []:
            if not isinstance(si, dict) or not _is_capturable_media(si):
                continue
            blob = _stream_blob(si)
            if self.selected_app not in blob and _app_key(si) != self.selected_app:
                continue
            idx = si.get("index")
            if idx is None:
                continue
            idx = int(idx)
            keep.add(idx)
            sink_name = sinks.get(si.get("sink"))
            if sink_name == LIVE_PODKLAD:
                continue
            if sink_name and not any(m in str(sink_name) for m in LIVE_MARKERS):
                self._moved[idx] = str(sink_name)
            run_cmd(["pactl", "move-sink-input", str(idx), LIVE_PODKLAD])
        for idx, orig in list(self._moved.items()):
            if idx in keep:
                continue
            if orig and not any(m in orig for m in LIVE_MARKERS):
                run_cmd(["pactl", "move-sink-input", str(idx), orig])
            del self._moved[idx]

    def unload_ours(self) -> None:
        for proc in self._procs:
            try:
                proc.terminate()
            except Exception:
                pass
        for proc in self._procs:
            try:
                proc.wait(timeout=1.5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        self._procs = []
        run_cmd(["pkill", "-f", "pw-loopback -n focusrite."])
        code, out, _ = run_cmd(["pactl", "list", "short", "modules"])
        if code != 0:
            return
        ids: list[str] = []
        for line in out.splitlines():
            parts = line.split("\t")
            if len(parts) < 2:
                continue
            blob = "\t".join(parts[1:])
            if any(m in blob for m in LIVE_MARKERS):
                ids.append(parts[0])
        for mid in reversed(ids):
            run_cmd(["pactl", "unload-module", mid])

    def _enable_mic1(self, scarlett_src: str) -> bool:
        if self._source_exists(LIVE_MIC1) and self._mod_lb_mic1 is not None:
            return True
        self._disable_mic1()
        if (
            self._load_module(
                "module-remap-source",
                f"source_name={LIVE_MIC1}",
                f"master={scarlett_src}",
                "channels=2",
                "master_channel_map=aux0,aux0",
                "channel_map=front-left,front-right",
                "source_properties=device.description=Mic1-live",
            )
            is None
        ):
            return False
        self._mod_lb_mic1 = self._load_module(
            "module-loopback",
            f"source={LIVE_MIC1}",
            f"sink={LIVE_MIX}",
            "source_dont_move=true",
            "sink_dont_move=true",
            "latency_msec=20",
        )
        return self._mod_lb_mic1 is not None

    def _disable_mic1(self) -> None:
        code, out, _ = run_cmd(["pactl", "list", "short", "modules"])
        if code != 0:
            self._mod_lb_mic1 = None
            return
        for line in out.splitlines():
            parts = line.split("\t")
            if len(parts) < 2:
                continue
            blob = "\t".join(parts[1:])
            if LIVE_MIC1 in blob:
                run_cmd(["pactl", "unload-module", parts[0]])
        self._mod_lb_mic1 = None

    def _restore_podklad_streams(self) -> None:
        fallback = self._hp_sink
        if not fallback or any(m in str(fallback) for m in LIVE_MARKERS):
            info = pactl_json(["info"]) or {}
            fallback = info.get("default_sink_name")
        if not fallback or any(m in str(fallback) for m in LIVE_MARKERS):
            fallback, _ = self._find_scarlett_nodes()
        for idx, orig in list(self._moved.items()):
            dest = orig if orig and not any(m in orig for m in LIVE_MARKERS) else fallback
            if dest:
                run_cmd(["pactl", "move-sink-input", str(idx), dest])
        self._moved.clear()
        if not fallback:
            return
        sinks = {s.get("index"): s.get("name") for s in (pactl_json(["list", "sinks"]) or [])}
        for si in pactl_json(["list", "sink-inputs"]) or []:
            if not isinstance(si, dict):
                continue
            if sinks.get(si.get("sink")) != LIVE_PODKLAD:
                continue
            if _is_our_loopback(si):
                continue
            idx = si.get("index")
            if idx is None:
                continue
            run_cmd(["pactl", "move-sink-input", str(idx), fallback])

    def _captured_labels(self) -> list[str]:
        sinks = {s.get("index"): s.get("name") for s in (pactl_json(["list", "sinks"]) or [])}
        labels: list[str] = []
        for si in pactl_json(["list", "sink-inputs"]) or []:
            if not isinstance(si, dict):
                continue
            if sinks.get(si.get("sink")) != LIVE_PODKLAD:
                continue
            if _is_our_loopback(si):
                continue
            labels.append(_stream_label(si))
        return labels

    def _find_scarlett_nodes(self) -> tuple[Optional[str], Optional[str]]:
        sink_name: Optional[str] = None
        src_name: Optional[str] = None
        for s in pactl_json(["list", "sinks"]) or []:
            name = str(s.get("name") or "")
            desc = str(s.get("description") or "")
            if "Focusrite" in name or "Scarlett" in name or "Focusrite" in desc or "Scarlett" in desc:
                sink_name = name
                break
        for s in pactl_json(["list", "sources"]) or []:
            name = str(s.get("name") or "")
            if "monitor" in name:
                continue
            if "Focusrite" in name or "Scarlett" in name:
                src_name = name
                break
        return sink_name, src_name

    def _source_exists(self, name: str) -> bool:
        for s in pactl_json(["list", "sources"]) or []:
            if s.get("name") == name:
                return True
        return False

    def _start_pw_loopback(self, name: str, cap_props: str, play_props: str) -> bool:
        try:
            proc = subprocess.Popen(
                [
                    "pw-loopback",
                    "-n",
                    name,
                    f"--capture-props={cap_props}",
                    f"--playback-props={play_props}",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except FileNotFoundError:
            return False
        self._procs.append(proc)
        return proc.poll() is None

    def _load_module(self, *args: str) -> Optional[int]:
        code, out, err = run_cmd(["pactl", "load-module", *args], timeout=5.0)
        if code != 0:
            print(f"pactl load-module {' '.join(args)}: {err}", file=sys.stderr)
            return None
        try:
            return int(out.strip().splitlines()[-1])
        except (ValueError, IndexError):
            return None

    def _set_loopback_volume(self, module_id: Optional[int], pct: float) -> None:
        if module_id is None:
            return
        pct = max(0.0, min(100.0, pct))
        want = str(module_id)
        for si in pactl_json(["list", "sink-inputs"]) or []:
            if not isinstance(si, dict):
                continue
            props = si.get("properties") or {}
            owner = si.get("owner_module")
            if str(props.get("pulse.module.id") or "") != want and str(owner) != want:
                continue
            idx = si.get("index")
            if idx is None:
                continue
            run_cmd(["pactl", "set-sink-input-volume", str(idx), f"{pct:.0f}%"])
            return

    def _set_named_sink_input_volume(self, node_name: str, pct: float) -> None:
        pct = max(0.0, min(150.0, pct))
        for si in pactl_json(["list", "sink-inputs"]) or []:
            if not isinstance(si, dict):
                continue
            props = si.get("properties") or {}
            if node_name not in str(props.get("node.name") or ""):
                continue
            idx = si.get("index")
            if idx is None:
                continue
            run_cmd(["pactl", "set-sink-input-volume", str(idx), f"{pct:.0f}%"])
            return

    def _set_named_sink_input_mute(self, node_name: str, muted: bool) -> None:
        for si in pactl_json(["list", "sink-inputs"]) or []:
            if not isinstance(si, dict):
                continue
            props = si.get("properties") or {}
            if node_name not in str(props.get("node.name") or ""):
                continue
            idx = si.get("index")
            if idx is None:
                continue
            run_cmd(
                ["pactl", "set-sink-input-mute", str(idx), "1" if muted else "0"]
            )
            return

    def _link(self, src_port: str, dst_port: str) -> None:
        run_cmd(["pw-link", src_port, dst_port])

    def _unlink(self, src_port: str, dst_port: str) -> None:
        run_cmd(["pw-link", "-d", src_port, dst_port])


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
        on_live: Callable[[], None],
        on_scroll: Callable[[int], None],
    ):
        import threading

        self._on_activate = on_activate
        self._on_quit = on_quit
        self._on_mute_mic1 = on_mute_mic1
        self._on_mute_mic2 = on_mute_mic2
        self._on_live = on_live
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
                elif msg == "LIVE":
                    GLib.idle_add(self._on_live)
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
        on_live: Callable[[], None],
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
        self._on_live = on_live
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
            (6, p("Transmisja na żywo")),
            (7, p("", sep=True)),
            (8, p("Zakończ")),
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
            GLib.idle_add(self._on_live)
        elif iid == 8:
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
.live-on { color: #ff7b72; font-weight: 600; }
.big-scale trough { min-height: 10px; border-radius: 5px; }
.eq-fader { min-height: 168px; }
.eq-fader trough { min-width: 8px; border-radius: 4px; }
.fx-value {
  font-family: monospace;
  font-size: 0.85em;
  color: #c9d1d9;
  min-width: 7.6em;
}
.eq-db {
  font-family: monospace;
  font-size: 0.72em;
  font-weight: 600;
  color: #7ee787;
}
.eq-hz { font-size: 0.75em; font-weight: 600; color: #d5d8de; }
button.fp-btn {
  min-width: 4.4em;
  padding: 8px 12px;
  font-weight: 700;
  letter-spacing: 0.03em;
}
button.fp-48v:checked,
button.fp-inst:checked {
  background-color: #d1242f;
  background-image: none;
  color: #ffffff;
}
button.fp-air:checked {
  background-color: #e6b800;
  background-image: none;
  color: #1a1b1e;
}
button.fp-pad:checked {
  background-color: #2ea043;
  background-image: none;
  color: #ffffff;
}
"""


def plan_phantom_monitors(
    phantom_on: bool,
    levels: dict[str, float],
    held: dict[str, float],
    live_mic1_muted: bool,
    live_mic1_hold: Optional[float],
) -> tuple[dict[str, float], dict[str, float], Optional[float]]:
    """Odsłuch Mic 1/2 po zmianie 48V albo przy pierwszym odczycie.

    Wyłączone 48V zapamiętuje poziom powyżej 1% i schodzi na 0.
    Włączone 48V wraca do zapamiętanego poziomu, gdy suwak nadal jest cicho.
    Wyciszenie transmisji kanału 1 zostaje: ten poziom wraca dopiero po jego zdjęciu.
    """
    writes: dict[str, float] = {}
    new_held = dict(held)
    new_live = live_mic1_hold
    if not phantom_on:
        for key, level in levels.items():
            if level > 1.0:
                new_held[key] = level
                writes[key] = 0.0
        return writes, new_held, new_live
    for key, level in levels.items():
        remembered = new_held.pop(key, None)
        if remembered is None or remembered <= 1.0:
            continue
        if key == "mic1" and live_mic1_muted:
            if new_live is None:
                new_live = remembered
            continue
        if level <= 1.0:
            writes[key] = remembered
    return writes, new_held, new_live


class FrontPanel:
    """48V, INST, AIR i PAD — diody z przodu Scarlett 8i6.

    48V jest też fizycznym przyciskiem. Program czyta jego stan (amixer events)
    i może go przełączyć. INST/AIR/PAD sterują diodami, tak jak Focusrite Control.
    """

    def __init__(
        self,
        guard: Callable[[], bool],
        on_change: Optional[Callable[[], None]] = None,
        on_phantom: Optional[Callable[[bool], None]] = None,
    ):
        self.guard = guard
        self.on_change = on_change or (lambda: None)
        self.on_phantom = on_phantom or (lambda _on: None)
        self._phantom_seen = False
        self.mixer: Optional[AlsaMixer] = None
        self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)

        lab = Gtk.Label(label="Przód urządzenia", xalign=0)
        lab.add_css_class("section-label")
        self.box.append(lab)

        hint = Gtk.Label(
            label="48V to przycisk na obudowie (phantom na XLR 1 i 2). "
            "INST, AIR i PAD zapalają diody z przodu. "
            "Włączaj 48V tylko przy mikrofonie pojemnościowym.",
            xalign=0,
            wrap=True,
        )
        hint.add_css_class("hint")
        self.box.append(hint)

        ph_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.phantom = self._make_btn(
            "48V",
            "fp-48v",
            "Phantom 48 V na gniazdach XLR 1 i 2. Ten sam przycisk co z przodu Scarlett.",
        )
        self.phantom._fp_role = "phantom"  # type: ignore[attr-defined]
        ph_row.append(self.phantom)
        self.phantom_note = Gtk.Label(label="Phantom na XLR 1 i 2", xalign=0, hexpand=True)
        self.phantom_note.add_css_class("hint")
        ph_row.append(self.phantom_note)
        self.box.append(ph_row)

        self.rows: list[
            tuple[FrontInput, Gtk.ToggleButton, Gtk.ToggleButton, Gtk.ToggleButton]
        ] = []
        for spec in FRONT_INPUTS:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            title = Gtk.Label(label=spec.title, xalign=0, hexpand=True)
            title.add_css_class("mic-title")
            row.append(title)
            inst = self._make_btn(
                "INST",
                "fp-inst",
                "Jack jako instrument (czerwona dioda). Wyłączone = linia.",
            )
            air = self._make_btn(
                "AIR",
                "fp-air",
                "AIR — barwa przedwzmacniacza ISA (żółta dioda).",
            )
            pad = self._make_btn(
                "PAD",
                "fp-pad",
                "Tłumik −10 dB (zielona dioda).",
            )
            inst._fp_role = "inst"  # type: ignore[attr-defined]
            air._fp_role = "air"  # type: ignore[attr-defined]
            pad._fp_role = "pad"  # type: ignore[attr-defined]
            for btn in (inst, air, pad):
                btn._fp_spec = spec  # type: ignore[attr-defined]
                row.append(btn)
            self.box.append(row)
            self.rows.append((spec, inst, air, pad))

        persist = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        persist_lab = Gtk.Label(label="Pamiętaj 48V", xalign=0, hexpand=True)
        persist_lab.add_css_class("mic-title")
        persist_lab.set_tooltip_text("Stan phantom zostaje po odłączeniu USB.")
        persist.append(persist_lab)
        self.persist = Gtk.Switch()
        self.persist.set_valign(Gtk.Align.CENTER)
        self.persist.connect("notify::active", self._on_persist)
        persist.append(self.persist)
        self.box.append(persist)
        self._block_persist = False

    def _make_btn(self, label: str, css: str, tip: str) -> Gtk.ToggleButton:
        btn = Gtk.ToggleButton(label=label)
        btn.add_css_class("fp-btn")
        btn.add_css_class(css)
        btn.set_tooltip_text(tip)
        btn.connect("toggled", self._on_toggled)
        return btn

    def set_mixer(self, mixer: Optional[AlsaMixer]) -> None:
        self.mixer = mixer
        self._phantom_seen = False
        if mixer is None:
            return
        self.phantom.set_visible(mixer.control_exists(PHANTOM_CTRL))
        for spec, inst, air, pad in self.rows:
            inst.set_visible(mixer.control_exists(spec.level))
            air.set_visible(mixer.control_exists(spec.air))
            pad.set_visible(mixer.control_exists(spec.pad))

    def set_sensitive(self, ok: bool) -> None:
        self.phantom.set_sensitive(ok)
        self.persist.set_sensitive(ok)
        for _spec, inst, air, pad in self.rows:
            inst.set_sensitive(ok)
            air.set_sensitive(ok)
            pad.set_sensitive(ok)

    def phantom_on(self) -> bool:
        return bool(self.phantom.get_visible() and self.phantom.get_active())

    def refresh(self, snap: Optional[CardSnapshot] = None) -> None:
        if not self.mixer and snap is None:
            return

        def sw(name: str) -> Optional[bool]:
            if snap is not None:
                return snap.switch(name)
            return self.mixer.get_switch(name) if self.mixer else None

        def en(name: str) -> Optional[str]:
            if snap is not None:
                return snap.enum(name)
            return self.mixer.get_enum_item(name) if self.mixer else None

        ph = sw(PHANTOM_CTRL)
        if ph is not None:
            was = self.phantom.get_active()
            self._set_btn(self.phantom, ph)
            self._apply_phantom_note(ph)
            fresh = not self._phantom_seen
            self._phantom_seen = True
            if fresh or was != ph:
                self.on_phantom(ph)
        remember = sw(PERSIST_CTRL)
        if remember is not None and self.persist.get_active() != remember:
            self._block_persist = True
            try:
                self.persist.set_active(remember)
            finally:
                self._block_persist = False
        for spec, inst, air, pad in self.rows:
            level = en(spec.level)
            if level is not None:
                self._set_btn(inst, level == "Inst")
            air_on = sw(spec.air)
            if air_on is not None:
                self._set_btn(air, air_on)
            pad_on = sw(spec.pad)
            if pad_on is not None:
                self._set_btn(pad, pad_on)

    def _apply_phantom_note(self, on: bool) -> None:
        self.phantom_note.set_text(
            "Phantom na XLR 1 i 2 — włączone"
            if on
            else "Phantom na XLR 1 i 2 — wyłączone"
        )
        if on:
            self.phantom_note.add_css_class("status-err")
        else:
            self.phantom_note.remove_css_class("status-err")

    def _set_btn(self, btn: Gtk.ToggleButton, active: bool) -> None:
        if btn.get_active() != active:
            btn.set_active(active)

    def _on_toggled(self, btn: Gtk.ToggleButton) -> None:
        if self.guard() or not self.mixer:
            return
        role = getattr(btn, "_fp_role", "")
        on = btn.get_active()
        if role == "phantom":
            self._phantom_seen = True
            self._apply_phantom_note(on)
            if on:
                self.mixer.set_switch(PHANTOM_CTRL, True)
                self.on_phantom(True)
            else:
                self.on_phantom(False)
                self.mixer.set_switch(PHANTOM_CTRL, False)
            self.on_change()
            return
        spec: Optional[FrontInput] = getattr(btn, "_fp_spec", None)
        if spec is None:
            return
        if role == "inst":
            self.mixer.set_enum_item(spec.level, "Inst" if on else "Line")
        elif role == "air":
            self.mixer.set_switch(spec.air, on)
        elif role == "pad":
            self.mixer.set_switch(spec.pad, on)
        self.on_change()

    def _on_persist(self, switch: Gtk.Switch, *_args) -> None:
        if self._block_persist or self.guard() or not self.mixer:
            return
        self.mixer.set_switch(PERSIST_CTRL, switch.get_active())
        self.on_change()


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
        super().__init__(application=app, title="Focusrite Control")
        self.app_ref = app
        # Wystarczająco wysokie na całą treść (bez paska przewijania);
        # po mapowaniu dopasujemy dokładnie do naturalnej wysokości.
        self.set_default_size(1000, 1120)
        self.set_resizable(True)

        self.card: Optional[str] = None
        self.mixer: Optional[AlsaMixer] = None
        self.device_name = "Scarlett"
        self._snap: Optional[CardSnapshot] = None
        self._publish_pending = False
        self._updating = False
        self._active_preset = ""
        self._quit_requested = False
        self._size_fitted = False
        self._hw_watch: Optional[subprocess.Popen[str]] = None
        self._hw_watch_thread: Optional[threading.Thread] = None
        self.live = LiveMix()
        self.eq = Equalizers()
        self._eq_gain_src = 0
        self._fx_src = 0
        self._hear_held: Optional[float] = None
        self._eq_pending: set[str] = set()
        self._eq_preset_entries: dict[str, Gtk.Entry] = {}
        self._eq_preset_combos: dict[str, Gtk.ComboBoxText] = {}
        self._settings = load_settings()
        self._mic1_monitor_held: Optional[float] = None
        self._phantom_monitor_held: dict[str, float] = {}

        self._build()
        self._apply_css()
        self._connect_device()
        GLib.timeout_add(1500, self._poll_refresh)
        GLib.idle_add(self._restore_live_settings)

        # Zamknięcie okna → tray (nie wychodź)
        self.connect("close-request", self._on_close_request)
        self.connect("map", self._on_map_fit_size)

    def _apply_css(self) -> None:
        provider = Gtk.CssProvider()
        provider.load_from_data((CSS + PATCH_CSS).encode())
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
        self.stack = Adw.ViewStack()
        switcher = Adw.ViewSwitcher()
        switcher.set_policy(Adw.ViewSwitcherPolicy.WIDE)
        switcher.set_stack(self.stack)
        header.set_title_widget(switcher)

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

        front_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        front_card.add_css_class("card")
        self.front = FrontPanel(
            guard=lambda: self._updating,
            on_change=self._publish_state,
            on_phantom=self._on_phantom,
        )
        front_card.append(self.front.box)
        main.append(front_card)

        # --- Mic 1 + Mic 2 ---
        mic_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        mic_card.add_css_class("card")
        main.append(mic_card)

        lab = Gtk.Label(label="Odsłuch mikrofonów", xalign=0)
        lab.add_css_class("section-label")
        mic_card.append(lab)

        hint = Gtk.Label(
            label="Poziom w direct monitor (Mix A/B) — bez latencji. "
            "Źródło = aktualne routowanie Mixer Input. "
            "Wyłączenie 48V wycisza Mic 1 i Mic 2. "
            "Włączenie 48V wraca do poprzedniego poziomu.",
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
            "To tylne gniazda jack Line. Helix po XLR z przodu odsłuchujesz "
            "suwakami Mic 1 / Mic 2.",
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

        # --- Transmisja na żywo (Discord / Second Life) ---
        live_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        live_card.add_css_class("card")
        main.append(live_card)

        live_head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        lab_live = Gtk.Label(label="Transmisja na Discord / Second Life", xalign=0)
        lab_live.add_css_class("section-label")
        lab_live.set_hexpand(True)
        live_head.append(lab_live)
        self.live_switch = Gtk.Switch()
        self.live_switch.set_valign(Gtk.Align.CENTER)
        self.live_switch.set_tooltip_text(
            "Wirtualny mikrofon: IN1+IN3+IN4 plus wybrana aplikacja"
        )
        self.live_switch.connect("notify::active", self._on_live_switch)
        live_head.append(self.live_switch)
        live_card.append(live_head)

        hint_live = Gtk.Label(
            label="Gitara z wejść 3 i 4 idzie do Discorda zawsze (Mix C/D → USB 1/2) "
            "— nie trzeba włączać tego przełącznika. Przełącznik dokłada podkład "
            "z Brave/VLC. W Discordzie: urządzenie = Scarlett, wyłącz Krisp i "
            "tłumienie szumów (inaczej gitara znika jako „szum”).",
            xalign=0,
            wrap=True,
        )
        hint_live.add_css_class("hint")
        live_card.append(hint_live)

        self.live_status = Gtk.Label(xalign=0, wrap=True)
        self.live_status.add_css_class("hint")
        live_card.append(self.live_status)

        self.live_mic_mute = Gtk.ToggleButton(label="Wycisz mikrofon (kanał 1)")
        self.live_mic_mute.set_active(False)  # active = wyciszony
        self.live_mic_mute.set_tooltip_text(
            "Kanał 1 na Discordzie. Odsłuch Mic 1 cichnie razem z nim "
            "i wraca po włączeniu. Gitara (3/4) gra niezależnie."
        )
        self.live_mic_mute.connect("toggled", self._on_live_mic_mute)
        live_card.append(self.live_mic_mute)

        app_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        app_lab = Gtk.Label(label="Podkład z aplikacji:", xalign=0)
        app_lab.add_css_class("mic-title")
        app_row.append(app_lab)
        self.live_app = Gtk.ComboBoxText()
        self.live_app.set_hexpand(True)
        self.live_app.append("", "— brak (tylko gitara) —")
        self.live_app.append("brave", "Brave")
        self.live_app.set_active_id("brave")
        self.live_app.connect("changed", self._on_live_app)
        app_row.append(self.live_app)
        live_card.append(app_row)

        g_box, self.live_guitar_scale, self.live_guitar_db = self._make_live_slider(
            "Gitara (kanały 3 i 4)", self._on_live_guitar_vol
        )
        live_card.append(g_box)

        p_box, self.live_podklad_scale, self.live_podklad_db = self._make_live_slider(
            "Podkład (wybrana aplikacja)", self._on_live_podklad_vol
        )
        live_card.append(p_box)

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

        self.hp_mute = Gtk.ToggleButton(label="Wycisz słuchawki 1")
        self.hp_mute.connect("toggled", self._on_hp_mute)
        hp_card.append(self.hp_mute)

        hp_card.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))
        lab_hp2 = Gtk.Label(label="Słuchawki 2", xalign=0)
        lab_hp2.add_css_class("section-label")
        hp_card.append(lab_hp2)
        vol_row_hp2 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        self.hp2_scale = Gtk.Scale.new_with_range(
            Gtk.Orientation.HORIZONTAL, 0, 100, 0.5
        )
        self.hp2_scale.set_draw_value(False)
        self.hp2_scale.set_hexpand(True)
        self.hp2_scale.add_css_class("big-scale")
        self.hp2_scale.connect("value-changed", self._on_hp2_volume)
        vol_row_hp2.append(self.hp2_scale)
        self.hp2_db = Gtk.Label(label="—")
        self.hp2_db.add_css_class("db-value")
        vol_row_hp2.append(self.hp2_db)
        hp_card.append(vol_row_hp2)
        self.hp2_mute = Gtk.ToggleButton(label="Wycisz słuchawki 2")
        self.hp2_mute.connect("toggled", self._on_hp2_mute)
        hp_card.append(self.hp2_mute)

        settings_scroll = Gtk.ScrolledWindow()
        settings_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        settings_scroll.set_propagate_natural_height(True)
        settings_scroll.set_vexpand(True)
        settings_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        settings_box.set_margin_top(16)
        settings_box.set_margin_bottom(28)
        settings_box.set_margin_start(20)
        settings_box.set_margin_end(20)
        settings_scroll.set_child(settings_box)

        preset_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        preset_card.add_css_class("card")
        settings_box.append(preset_card)
        preset_lab = Gtk.Label(label="Presety", xalign=0)
        preset_lab.add_css_class("section-label")
        preset_card.append(preset_lab)
        preset_hint = Gtk.Label(
            label="Wpisz nazwę i zapisz obecny dźwięk. Nadpisz przy zapisie zastępuje "
            "ten preset obecnym dźwiękiem. Preset trzyma odsłuch, routing, "
            "mikser, Air, INST, PAD, zegar i słuchawki. Jeśli przy zapisie grała "
            "transmisja, wraca też podkład i stan mikrofonu. 48V zostaje jak jest. "
            "Nazwę zmienisz kliknięciem na liście. Te same profile przełączysz "
            "z menu na górnym pasku. Po uruchomieniu programu wczytaj "
            "preset jeszcze raz — start sam układa miks Discorda i kilka tras.",
            xalign=0,
            wrap=True,
        )
        preset_hint.add_css_class("hint")
        preset_card.append(preset_hint)
        preset_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.preset_entry = Gtk.Entry()
        self.preset_entry.set_placeholder_text("Nazwa presetu")
        self.preset_entry.set_hexpand(True)
        self.preset_entry.set_max_length(_PRESET_NAME_MAX)
        self.preset_entry.connect("activate", self._on_preset_save_clicked)
        preset_row.append(self.preset_entry)
        self.preset_save_btn = Gtk.Button(label="Zapisz obecne")
        self.preset_save_btn.set_tooltip_text("Zapisuje obecny dźwięk pod wpisaną nazwą.")
        self.preset_save_btn.connect("clicked", self._on_preset_save_clicked)
        preset_row.append(self.preset_save_btn)
        preset_card.append(preset_row)
        self.preset_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        preset_card.append(self.preset_list)
        self.preset_status = Gtk.Label(label="", xalign=0, wrap=True)
        self.preset_status.add_css_class("hint")
        preset_card.append(self.preset_status)
        self._preset_rebuilding = False
        self._preset_load_buttons: list[Gtk.Button] = []
        self._rebuild_preset_list()

        restore_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        restore_card.add_css_class("card")
        settings_box.append(restore_card)
        restore_lab = Gtk.Label(label="Ustawienia domyślne", xalign=0)
        restore_lab.add_css_class("section-label")
        restore_card.append(restore_lab)
        restore_hint = Gtk.Label(
            label="Wraca dźwięk z 9 listopada: Mic 1 w obu uszach, gitara 3 w lewym "
            "i 4 w prawym, komputer w obu na 0 dB. Mic 2 w odsłuchu jest cicho. "
            "Discord słyszy mikrofon i gitarę. Słuchawki 1 na pełno, słuchawki 2 cicho. "
            "Air na wejściu 1 będzie wyłączone. 48V zostaje jak jest.",
            xalign=0,
            wrap=True,
        )
        restore_hint.add_css_class("hint")
        restore_card.append(restore_hint)
        self.restore_btn = Gtk.Button(label="Przywróć ustawienia domyślne")
        self.restore_btn.set_halign(Gtk.Align.START)
        self.restore_btn.connect("clicked", self._on_restore_clicked)
        restore_card.append(self.restore_btn)
        self.restore_status = Gtk.Label(label="", xalign=0, wrap=True)
        self.restore_status.add_css_class("hint")
        restore_card.append(self.restore_status)

        auto_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        auto_card.add_css_class("card")
        settings_box.append(auto_card)
        auto_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        auto_lab = Gtk.Label(label="Uruchamiaj po zalogowaniu", xalign=0, hexpand=True)
        auto_lab.add_css_class("section-label")
        auto_row.append(auto_lab)
        self.autostart_switch = Gtk.Switch()
        self.autostart_switch.set_valign(Gtk.Align.CENTER)
        self.autostart_switch.set_tooltip_text(
            "Po zalogowaniu zostaje ikona w trayu. Okno jest schowane."
        )
        self.autostart_switch.connect("notify::active", self._on_autostart)
        auto_row.append(self.autostart_switch)
        auto_card.append(auto_row)
        auto_hint = Gtk.Label(
            label="Po zalogowaniu zostaje ikona w trayu. Okno otwierasz kliknięciem ikony.",
            xalign=0,
            wrap=True,
        )
        auto_hint.add_css_class("hint")
        auto_card.append(auto_hint)

        foot = Gtk.Label(
            label="Górny pasek GNOME: 48V, INST, AIR, PAD i słuchawki. "
            "Gain wejścia = pokrętło na Scarlett. "
            "W zakładce Routing spinasz gniazda nitkami. "
            "Presety, ustawienia domyślne i start po zalogowaniu są w zakładce Ustawienia.",
            xalign=0,
            wrap=True,
        )
        foot.add_css_class("hint")
        foot.set_margin_top(8)
        main.append(foot)

        self.routing = RoutingView(
            guard=lambda: self._updating,
            on_change=self._publish_state,
        )
        self.mixer_page = MixerView(
            guard=lambda: self._updating,
            on_change=self._publish_state,
        )
        route_scroll = Gtk.ScrolledWindow()
        route_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        route_scroll.set_vexpand(True)
        route_scroll.set_child(self.routing.box)
        mix_scroll = Gtk.ScrolledWindow()
        mix_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        mix_scroll.set_vexpand(True)
        mix_scroll.set_child(self.mixer_page.box)

        eq_scroll = self._build_eq_page()
        fx_scroll = self._build_fx_page()

        page_mix = self.stack.add_titled(scroll, "odsluch", "Odsłuch")
        page_route = self.stack.add_titled(route_scroll, "routing", "Routing")
        page_matrix = self.stack.add_titled(mix_scroll, "mikser", "Mikser")
        page_eq = self.stack.add_titled(eq_scroll, "korektor", "Korektor")
        page_fx = self.stack.add_titled(fx_scroll, "efekty", "Efekty")
        page_settings = self.stack.add_titled(settings_scroll, "ustawienia", "Ustawienia")
        page_mix.set_icon_name("audio-headphones-symbolic")
        page_route.set_icon_name("audio-card-symbolic")
        page_matrix.set_icon_name("view-grid-symbolic")
        page_eq.set_icon_name("audio-volume-high-symbolic")
        page_fx.set_icon_name("audio-x-generic-symbolic")
        page_settings.set_icon_name("preferences-system-symbolic")
        self.stack.set_vexpand(True)
        outer.append(self.stack)

    def _build_eq_page(self) -> Gtk.ScrolledWindow:
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_vexpand(True)
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        page.set_margin_top(16)
        page.set_margin_bottom(28)
        page.set_margin_start(20)
        page.set_margin_end(20)
        scroll.set_child(page)

        voice = self._eq_card(
            "Głos na wyjściu",
            "Korektor sucha mikrofonu, zanim usłyszą go Discord i Second Life. "
            "Gitara z wejść 3 i 4 idzie obok, bez korektora. "
            "Odsłuch w słuchawkach zostaje suchy, bez opóźnienia.",
            "voice",
        )
        page.append(voice)
        pc = self._eq_card(
            "Dźwięk z komputera",
            "Korektor programów, które słyszysz w słuchawkach: przeglądarka, "
            "gra, Second Life. Mikrofon i gitara w odsłuchu zostają bez zmian.",
            "pc",
        )
        page.append(pc)
        self.eq_status = Gtk.Label(label="", xalign=0, wrap=True)
        self.eq_status.add_css_class("hint")
        page.append(self.eq_status)
        self._refresh_eq_preset_combos()
        return scroll

    def _build_fx_page(self) -> Gtk.ScrolledWindow:
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_vexpand(True)
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        page.set_margin_top(16)
        page.set_margin_bottom(28)
        page.set_margin_start(20)
        page.set_margin_end(20)
        scroll.set_child(page)
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        card.add_css_class("card")
        title = Gtk.Label(label="Efekty głosu", xalign=0)
        title.add_css_class("section-label")
        card.append(title)
        card.append(self._effects_box())
        page.append(card)
        self.fx_status = Gtk.Label(label="", xalign=0, wrap=True)
        self.fx_status.add_css_class("hint")
        page.append(self.fx_status)
        return scroll

    def _eq_card(self, title: str, hint: str, kind: str) -> Gtk.Box:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        card.add_css_class("card")
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        lab = Gtk.Label(label=title, xalign=0, hexpand=True)
        lab.add_css_class("section-label")
        row.append(lab)
        switch = Gtk.Switch()
        switch.set_valign(Gtk.Align.CENTER)
        switch.connect(
            "notify::active",
            lambda sw, _pspec, k=kind: self._on_eq_switch(sw, k),
        )
        row.append(switch)
        card.append(row)
        hint_lab = Gtk.Label(label=hint, xalign=0, wrap=True)
        hint_lab.add_css_class("hint")
        card.append(hint_lab)
        scales: list[Gtk.Scale] = []
        db_labels: list[Gtk.Label] = []
        faders = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        faders.set_homogeneous(True)
        for _key, name, freq, _kind, _q in BANDS:
            box, scale, db = self._make_eq_slider(name, freq)
            scale.connect("value-changed", self._on_eq_gain, kind)
            faders.append(box)
            scales.append(scale)
            db_labels.append(db)
        card.append(faders)
        styles = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        styles.set_halign(Gtk.Align.START)
        reset = Gtk.Button(label="Wyzeruj")
        reset.connect("clicked", self._on_eq_reset, kind)
        styles.append(reset)
        for title, note, _curve in EQ_PRESETS:
            btn = Gtk.Button(label=title)
            if kind == "voice" and title == "Radio":
                note = "Krzywa prezentera oraz bramka, Crisp, kompresor, de-esser, limiter i saturacja."
            btn.set_tooltip_text(note)
            btn.connect("clicked", self._on_eq_builtin, kind, title)
            styles.append(btn)
        card.append(styles)
        own = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        entry = Gtk.Entry()
        entry.set_placeholder_text("Nazwa własnego presetu")
        entry.set_max_length(_PRESET_NAME_MAX)
        entry.set_hexpand(True)
        entry.connect("activate", self._on_eq_preset_save, kind)
        own.append(entry)
        save_btn = Gtk.Button(label="Zapisz")
        save_btn.set_tooltip_text(
            "Zapisuje suwaki tej karty. Ta sama krzywa jest dostępna na obu korektorach."
        )
        save_btn.connect("clicked", self._on_eq_preset_save, kind)
        own.append(save_btn)
        combo = Gtk.ComboBoxText()
        combo.set_size_request(180, -1)
        own.append(combo)
        load_btn = Gtk.Button(label="Wczytaj")
        load_btn.set_tooltip_text("Ustawia suwaki tej karty i włącza jej korektor.")
        load_btn.connect("clicked", self._on_eq_preset_load, kind)
        own.append(load_btn)
        delete_btn = Gtk.Button(label="Usuń")
        delete_btn.add_css_class("destructive-action")
        delete_btn.connect("clicked", self._on_eq_preset_delete, kind)
        own.append(delete_btn)
        card.append(own)
        self._eq_preset_entries[kind] = entry
        self._eq_preset_combos[kind] = combo
        if kind == "voice":
            self.voice_eq_switch = switch
            self._voice_scales = scales
            self._voice_db = db_labels
        else:
            self.pc_eq_switch = switch
            self._pc_scales = scales
            self._pc_db = db_labels
        return card

    def _effects_box(self) -> Gtk.Box:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        hear = Gtk.ToggleButton(label="Słyszę się jak inni")
        hear.set_tooltip_text(
            "Na chwilę puszcza w słuchawki ten sam głos, który idzie do innych. "
            "Suchy odsłuch mikrofonu na ten czas cichnie."
        )
        hear.connect("toggled", self._on_hear_check)
        box.append(hear)
        note = Gtk.Label(
            label=(
                "Każdy efekt to osobny blok, jak w Helixie. "
                "Kolejność: Auto-Tune, wysokość, Twin Harmony, Crisp, bramka, kompresor, "
                "de-esser, saturacja, echo, pogłos, limiter. "
                "Korektor jest na osobnej zakładce. Zwykły odsłuch w słuchawkach zostaje suchy."
            ),
            xalign=0,
            wrap=True,
        )
        note.add_css_class("hint")
        box.append(note)
        self._fx_switches: dict[str, Gtk.Switch] = {}
        self._fx_scales: dict[str, dict[str, Gtk.Scale]] = {}
        self._fx_value_labels: dict[str, dict[str, Gtk.Label]] = {}
        for block in VOICE_FX:
            head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            head.set_margin_top(6)
            switch = Gtk.Switch()
            switch.set_valign(Gtk.Align.CENTER)
            switch.set_tooltip_text(block.tip)
            switch.connect("notify::active", self._on_fx_changed)
            head.append(switch)
            title = Gtk.Label(label=block.title, xalign=0)
            title.add_css_class("section-label")
            title.set_tooltip_text(block.tip)
            head.append(title)
            box.append(head)
            self._fx_switches[block.key] = switch
            self._fx_scales[block.key] = {}
            self._fx_value_labels[block.key] = {}
            grid = Gtk.Grid()
            grid.set_column_spacing(16)
            grid.set_row_spacing(2)
            grid.set_column_homogeneous(True)
            for index, param in enumerate(block.params):
                grid.attach(self._fx_param_row(block.key, param), index % 2, index // 2, 1, 1)
            box.append(grid)
        self.hear_btn = hear
        self._paint_fx()
        return box

    def _fx_param_row(self, block_key: str, param: Any) -> Gtk.Box:
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        row.set_tooltip_text(param.tip)
        lab = Gtk.Label(label=param.label, xalign=0)
        lab.set_size_request(104, -1)
        row.append(lab)
        scale = Gtk.Scale.new_with_range(
            Gtk.Orientation.HORIZONTAL, param.lo, param.hi, param.step
        )
        scale.set_draw_value(False)
        scale.set_hexpand(True)
        scale.set_value(param.default)
        scale.connect("value-changed", self._on_fx_changed)
        row.append(scale)
        value = Gtk.Label(label="", xalign=1)
        value.add_css_class("fx-value")
        row.append(value)
        self._fx_scales[block_key][param.key] = scale
        self._fx_value_labels[block_key][param.key] = value
        return row

    def _paint_fx(self) -> None:
        for block in VOICE_FX:
            for param in block.params:
                scale = self._fx_scales[block.key][param.key]
                self._fx_value_labels[block.key][param.key].set_text(
                    format_fx_value(param, scale.get_value())
                )

    def _voice_fx_state(self) -> dict[str, dict[str, Any]]:
        state: dict[str, dict[str, Any]] = {}
        for block in VOICE_FX:
            item: dict[str, Any] = {"on": bool(self._fx_switches[block.key].get_active())}
            for param in block.params:
                item[param.key] = self._fx_scales[block.key][param.key].get_value()
            state[block.key] = item
        return state

    def _on_fx_changed(self, *_args: Any) -> None:
        self._paint_fx()
        if self._updating:
            return
        if self._fx_src:
            GLib.source_remove(self._fx_src)
        self._fx_src = GLib.timeout_add(80, self._flush_fx)

    def _fx_any_on(self) -> bool:
        return any(switch.get_active() for switch in self._fx_switches.values())

    def _flush_fx(self) -> bool:
        self._fx_src = 0
        if self._fx_any_on() and not self.voice_eq_switch.get_active():
            self.voice_eq_switch.set_active(True)
        else:
            self.eq.update_voice_fx(self._voice_fx_state())
        self._save_eq_settings()
        if self.eq.radio_build_failed:
            self._set_fx_switches(False)
        self._show_eq_status()
        return False

    def _set_fx_switches(self, on: bool) -> None:
        self._updating = True
        try:
            for switch in self._fx_switches.values():
                switch.set_active(on)
        finally:
            self._updating = False

    def _on_hear_check(self, btn: Gtk.ToggleButton) -> None:
        if self._updating:
            return
        if btn.get_active():
            ok, message = self.eq.start_hear(self.live)
            if not ok:
                self._updating = True
                btn.set_active(False)
                self._updating = False
                self._set_eq_status_text(message or "Nie udało się puścić odsłuchu.")
                return
            if (
                self.mic1.get_percent() > 1.0
                and self._mic1_monitor_held is None
            ):
                self._hear_held = self.mic1.get_percent()
                self.mic1.apply_percent(0.0)
            btn.set_label("Wyłącz odsłuch")
            self._show_eq_status()
            return
        self.stop_hear_check()
        self._show_eq_status()

    def stop_hear_check(self) -> None:
        held = self._hear_held
        self._hear_held = None
        self.eq.stop_hear()
        if (
            held is not None
            and self.mic1.get_percent() <= 1.0
            and not self.live_mic_mute.get_active()
        ):
            self.mic1.apply_percent(held)
        if self.hear_btn.get_active():
            self._updating = True
            self.hear_btn.set_active(False)
            self._updating = False
        self.hear_btn.set_label("Słyszę się jak inni")

    def _make_eq_slider(
        self, title: str, freq: float
    ) -> tuple[Gtk.Box, Gtk.Scale, Gtk.Label]:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.set_hexpand(True)
        db = Gtk.Label(label="0.0")
        db.add_css_class("eq-db")
        db.set_halign(Gtk.Align.CENTER)
        box.append(db)
        scale = Gtk.Scale.new_with_range(Gtk.Orientation.VERTICAL, -12, 12, 0.5)
        scale.set_draw_value(False)
        scale.set_inverted(True)
        scale.set_has_origin(False)
        scale.set_vexpand(True)
        scale.add_css_class("eq-fader")
        scale.add_mark(0.0, Gtk.PositionType.RIGHT, None)
        scale.set_value(0)
        if freq >= 1000:
            freq_text = f"{freq / 1000:.1f}k".replace(".0k", "k")
        else:
            freq_text = f"{freq:.0f}"
        scale.set_tooltip_text(f"{title}, {freq_text}")
        box.append(scale)
        lab = Gtk.Label(label=freq_text)
        lab.add_css_class("eq-hz")
        lab.set_halign(Gtk.Align.CENTER)
        box.append(lab)
        return box, scale, db

    def _eq_gains(self, kind: str) -> list[float]:
        scales = self._voice_scales if kind == "voice" else self._pc_scales
        return [scale.get_value() for scale in scales]

    def _paint_eq_db(self, kind: str) -> None:
        scales = self._voice_scales if kind == "voice" else self._pc_scales
        labels = self._voice_db if kind == "voice" else self._pc_db
        for scale, label in zip(scales, labels):
            gain = scale.get_value()
            label.set_text(f"{gain:+.1f}")

    def _on_eq_gain(self, _scale: Gtk.Scale, kind: str) -> None:
        self._paint_eq_db(kind)
        if self._updating:
            return
        self._eq_pending.add(kind)
        if self._eq_gain_src:
            GLib.source_remove(self._eq_gain_src)
        self._eq_gain_src = GLib.timeout_add(80, self._flush_eq_gains)

    def _flush_eq_gains(self) -> bool:
        self._eq_gain_src = 0
        pending = set(self._eq_pending)
        self._eq_pending.clear()
        for kind in pending:
            gains = self._eq_gains(kind)
            if kind == "voice":
                self.eq.update_voice_gains(gains)
            else:
                self.eq.update_pc_gains(gains)
        if pending:
            self._save_eq_settings()
        return False

    def _cancel_eq_flush(self, kind: str) -> None:
        self._eq_pending.discard(kind)
        if not self._eq_pending and self._eq_gain_src:
            GLib.source_remove(self._eq_gain_src)
            self._eq_gain_src = 0

    def _set_eq_sliders(self, kind: str, gains: list[float]) -> None:
        self._cancel_eq_flush(kind)
        scales = self._voice_scales if kind == "voice" else self._pc_scales
        self._updating = True
        try:
            for scale, gain in zip(scales, gains):
                scale.set_value(gain)
        finally:
            self._updating = False
        self._paint_eq_db(kind)

    def _load_eq_curve(self, kind: str, gains: list[float], title: str) -> None:
        self._set_eq_sliders(kind, gains)
        switch = self.voice_eq_switch if kind == "voice" else self.pc_eq_switch
        if switch.get_active():
            current = self._eq_gains(kind)
            if kind == "voice":
                self.eq.update_voice_gains(current)
            else:
                self.eq.update_pc_gains(current)
            self._save_eq_settings()
        else:
            switch.set_active(True)
        if self.eq.last_error and not switch.get_active():
            return
        where = "głosie" if kind == "voice" else "dźwięku z komputera"
        self.eq_status.set_text(f"Krzywa „{title}” jest na {where}.")

    def _on_eq_builtin(self, _btn: Gtk.Button, kind: str, title: str) -> None:
        gains = builtin_eq_gains(title)
        if gains is None:
            return
        if kind == "voice" and title == "Radio":
            self._set_eq_sliders("voice", gains)
            self._updating = True
            try:
                for key, values in RADIO_FX_PRESET.items():
                    self._fx_switches[key].set_active(True)
                    for name, value in values.items():
                        self._fx_scales[key][name].set_value(value)
                self._paint_fx()
            finally:
                self._updating = False
            if not self.voice_eq_switch.get_active():
                self.voice_eq_switch.set_active(True)
            else:
                self.eq.update_voice_gains(self._eq_gains("voice"))
                self.eq.update_voice_fx(self._voice_fx_state())
            self._save_eq_settings()
            if self.eq.radio_build_failed:
                self._set_fx_switches(False)
            elif self.eq.voice_on and voice_fx_enabled(self.eq.voice_fx):
                self._set_eq_status_text("Krzywa „Radio” i efekty prezentera są na głosie.")
            return
        self._load_eq_curve(kind, gains, title)

    def _eq_user_presets(self) -> list[dict[str, Any]]:
        return load_eq_user_presets(self._settings.get("eq_presets"))

    def _refresh_eq_preset_combos(self, select: str = "", kind: str = "") -> None:
        presets = self._eq_user_presets()
        for card, combo in self._eq_preset_combos.items():
            current = select if card == kind and select else (combo.get_active_id() or "")
            combo.remove_all()
            combo.append("", "— własny —")
            chosen = ""
            for item in presets:
                name = str(item["name"])
                combo.append(name, name)
                if preset_names_equal(name, current):
                    chosen = name
            combo.set_active_id(chosen)

    def _on_eq_preset_save(self, _widget: Gtk.Widget, kind: str) -> None:
        entry = self._eq_preset_entries[kind]
        name = clean_preset_name(entry.get_text())
        if not name:
            self.eq_status.set_text("Wpisz nazwę presetu.")
            return
        if builtin_eq_gains(name) is not None:
            self.eq_status.set_text(
                f"„{name}” jest już w gotowych. Wybierz inną nazwę."
            )
            return
        if any(preset_names_equal(item["name"], name) for item in self._eq_user_presets()):
            self._confirm_action(
                f"Zastąpić preset „{name}”?",
                "Nowa krzywa zastąpi zapis o tej nazwie. Gotowe Rock i Pop zostają.",
                "replace",
                "Zastąp",
                lambda kind=kind, name=name: self._write_eq_preset(kind, name),
            )
            return
        self._write_eq_preset(kind, name)

    def _write_eq_preset(self, kind: str, name: str) -> None:
        updated, _how = store_eq_user_preset(
            self._eq_user_presets(), name, self._eq_gains(kind)
        )
        if not self._store_eq_presets(updated):
            return
        self._refresh_eq_preset_combos(select=name, kind=kind)
        self._eq_preset_entries[kind].set_text("")
        self.eq_status.set_text(f"Zapisano „{name}”.")

    def _on_eq_preset_load(self, _btn: Gtk.Button, kind: str) -> None:
        name = self._eq_preset_combos[kind].get_active_id() or ""
        if not name:
            self.eq_status.set_text("Wybierz własny preset.")
            return
        for item in self._eq_user_presets():
            if preset_names_equal(item["name"], name):
                self._load_eq_curve(kind, list(item["gains"]), str(item["name"]))
                return
        self.eq_status.set_text("Nie ma już takiego presetu.")
        self._refresh_eq_preset_combos()

    def _on_eq_preset_delete(self, _btn: Gtk.Button, kind: str) -> None:
        name = self._eq_preset_combos[kind].get_active_id() or ""
        if not name:
            self.eq_status.set_text("Wybierz własny preset.")
            return
        self._confirm_action(
            f"Usunąć preset „{name}”?",
            "Krzywa zniknie z obu korektorów. Gotowe Rock i Pop zostają.",
            "delete",
            "Usuń",
            lambda name=name: self._delete_eq_preset(name),
            destructive=True,
        )

    def _delete_eq_preset(self, name: str) -> None:
        updated = delete_eq_user_preset(self._eq_user_presets(), name)
        if not self._store_eq_presets(updated):
            return
        self._refresh_eq_preset_combos()
        self.eq_status.set_text(f"Usunięto „{name}”.")

    def _store_eq_presets(self, updated: list[dict[str, Any]]) -> bool:
        previous = self._settings
        draft = dict(previous)
        draft["eq_presets"] = updated
        self._settings = draft
        if self._save_eq_settings():
            return True
        self._settings = previous
        self.eq_status.set_text("Nie udało się zapisać pliku z presetami.")
        return False

    def _on_eq_reset(self, _btn: Gtk.Button, kind: str) -> None:
        if self._eq_gain_src:
            GLib.source_remove(self._eq_gain_src)
            self._eq_gain_src = 0
        self._eq_pending.clear()
        scales = self._voice_scales if kind == "voice" else self._pc_scales
        self._updating = True
        try:
            for scale in scales:
                scale.set_value(0)
        finally:
            self._updating = False
        self._paint_eq_db(kind)
        switch = self.voice_eq_switch if kind == "voice" else self.pc_eq_switch
        self._on_eq_switch(switch, kind)
        self._save_eq_settings()

    def _on_eq_switch(self, switch: Gtk.Switch, kind: str) -> None:
        if self._updating:
            return
        self._apply_one_eq(kind, bool(switch.get_active()))
        self._save_eq_settings()

    def _apply_one_eq(self, kind: str, enabled: bool) -> None:
        gains = self._eq_gains(kind)
        muted = bool(self.live_mic_mute.get_active())
        if kind == "voice":
            ok = self.eq.set_voice(
                enabled,
                gains,
                self.live,
                muted,
                fx=self._voice_fx_state(),
            )
            if self.eq.radio_build_failed:
                self._set_fx_switches(False)
        else:
            ok = self.eq.set_pc(enabled, gains)
        self._show_eq_status()
        if enabled and not ok:
            self._updating = True
            switch = self.voice_eq_switch if kind == "voice" else self.pc_eq_switch
            switch.set_active(False)
            self._updating = False

    def _apply_saved_eq(self) -> None:
        muted = bool(self.live_mic_mute.get_active())
        if self.voice_eq_switch.get_active():
            ok = self.eq.set_voice(
                True,
                self._eq_gains("voice"),
                self.live,
                muted,
                fx=self._voice_fx_state(),
            )
            if self.eq.radio_build_failed:
                self._set_fx_switches(False)
            if not ok:
                self._updating = True
                self.voice_eq_switch.set_active(False)
                self._updating = False
        if self.pc_eq_switch.get_active():
            ok = self.eq.set_pc(True, self._eq_gains("pc"))
            if not ok:
                self._updating = True
                self.pc_eq_switch.set_active(False)
                self._updating = False
        self._show_eq_status()

    def _set_eq_status_text(self, text: str) -> None:
        self.eq_status.set_text(text)
        if getattr(self, "fx_status", None) is not None:
            self.fx_status.set_text(text)

    def _show_eq_status(self) -> None:
        if self.eq.last_error:
            self._set_eq_status_text(self.eq.last_error)
            return
        parts: list[str] = []
        if self.eq.voice_on and voice_fx_enabled(self.eq.voice_fx):
            parts.append("Głos na wyjściu jest po korektorze i wybranych efektach.")
        elif self.eq.voice_on:
            parts.append("Głos na wyjściu jest po korektorze.")
        if self.eq.hear_on:
            parts.append("W słuchawkach słychać na chwilę to, co idzie do innych.")
        if self.eq.pc_on:
            parts.append("Dźwięk programów jest po korektorze.")
        self._set_eq_status_text(" ".join(parts))

    def _save_eq_settings(self) -> bool:
        data = dict(self._settings)
        data["voice_eq"] = bool(self.voice_eq_switch.get_active())
        data["voice_eq_gains"] = self._eq_gains("voice")
        data["voice_fx"] = self._voice_fx_state()
        data.pop("voice_radio", None)
        data.pop("voice_radio_amount", None)
        data["pc_eq"] = bool(self.pc_eq_switch.get_active())
        data["pc_eq_gains"] = self._eq_gains("pc")
        if not save_settings(data):
            return False
        self._settings = data
        return True

    def _make_live_slider(
        self, title: str, on_change: Callable[[Gtk.Scale], None]
    ) -> tuple[Gtk.Box, Gtk.Scale, Gtk.Label]:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        lab = Gtk.Label(label=title, xalign=0)
        lab.add_css_class("mic-title")
        box.append(lab)
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
        scale.set_draw_value(False)
        scale.set_hexpand(True)
        scale.add_css_class("big-scale")
        scale.set_value(100)
        scale.connect("value-changed", on_change)
        row.append(scale)
        db = Gtk.Label(label="100%")
        db.add_css_class("db-value")
        row.append(db)
        box.append(row)
        return box, scale, db

    def _restore_live_settings(self) -> bool:
        s = self._settings
        self._updating = True
        try:
            self._refresh_app_combo(preferred=str(s.get("live_app") or "brave"))
            self.live_guitar_scale.set_value(float(s.get("live_guitar_pct", 100)))
            self.live_podklad_scale.set_value(float(s.get("live_podklad_pct", 80)))
            muted = bool(s.get("live_mic1_muted", False))
            self.live_mic_mute.set_active(muted)
            self.live_mic_mute.set_label(
                "Włącz mikrofon (kanał 1)" if muted else "Wycisz mikrofon (kanał 1)"
            )
            self.autostart_switch.set_active(bool(s.get("autostart", True)))
            self._restore_eq_controls()
        finally:
            self._updating = False
        write_autostart(bool(self.autostart_switch.get_active()))
        self._update_live_status()
        self._apply_discord_usb_send()
        self._follow_mic1_monitor(bool(self.live_mic_mute.get_active()))
        if s.get("live_enabled"):
            self.live_switch.set_active(True)
        self._apply_saved_eq()
        return False

    def _restore_eq_controls(self) -> None:
        settings = self._settings
        for scale, gain in zip(
            self._voice_scales, gains_for_bands(settings.get("voice_eq_gains"))
        ):
            scale.set_value(gain)
        for scale, gain in zip(
            self._pc_scales, gains_for_bands(settings.get("pc_eq_gains"))
        ):
            scale.set_value(gain)
        self._paint_eq_db("voice")
        self._paint_eq_db("pc")
        fx = sanitize_voice_fx(
            settings.get("voice_fx"),
            legacy_on=bool(settings.get("voice_radio")),
            legacy_amount=settings.get("voice_radio_amount", 70),
        )
        for block in VOICE_FX:
            self._fx_switches[block.key].set_active(bool(fx[block.key]["on"]))
            for param in block.params:
                self._fx_scales[block.key][param.key].set_value(float(fx[block.key][param.key]))
        self._paint_fx()
        self.voice_eq_switch.set_active(bool(settings.get("voice_eq")))
        self.pc_eq_switch.set_active(bool(settings.get("pc_eq")))

    def _apply_discord_usb_send(self) -> None:
        if not self.mixer:
            return
        muted = bool(self.live_mic_mute.get_active())
        self.mixer.ensure_discord_usb_send(mic1=not muted)

    def _follow_mic1_monitor(self, muted: bool) -> None:
        """Wyciszenie kanału 1 chowa odsłuch Mic 1. Włączenie wraca do poziomu sprzed wyciszenia."""
        if self.mixer is None:
            return
        strip = self.mic1
        if muted:
            current = strip.get_percent()
            if current > 1.0:
                self._mic1_monitor_held = current
                strip._before_mute = current
                strip.apply_percent(0.0)
            return
        held = self._mic1_monitor_held
        self._mic1_monitor_held = None
        if held is not None and held > 1.0 and strip.get_percent() <= 1.0:
            strip.apply_percent(held)

    def _on_phantom(self, on: bool) -> None:
        """48V off chowa odsłuch Mic 1 i Mic 2. Włączenie wraca, gdy suwak nadal jest cicho."""
        if self.mixer is None:
            return
        writes, held, live_hold = plan_phantom_monitors(
            on,
            {"mic1": self.mic1.get_percent(), "mic2": self.mic2.get_percent()},
            self._phantom_monitor_held,
            bool(self.live_mic_mute.get_active()),
            self._mic1_monitor_held,
        )
        self._phantom_monitor_held = held
        if live_hold is not None and self._mic1_monitor_held is None:
            self._mic1_monitor_held = live_hold
            self.mic1._before_mute = live_hold
        strips = {"mic1": self.mic1, "mic2": self.mic2}
        for key, pct in writes.items():
            strip = strips[key]
            remembered = held.get(key)
            if pct <= 0.01 and remembered is not None and remembered > 1.0:
                strip._before_mute = remembered
            strip.apply_percent(pct)

    def _live_settings_snapshot(self) -> dict[str, Any]:
        return {
            "live_enabled": bool(self.live_switch.get_active()),
            "live_app": self.live_app.get_active_id() or "",
            "live_guitar_pct": float(self.live_guitar_scale.get_value()),
            "live_podklad_pct": float(self.live_podklad_scale.get_value()),
            "live_mic1_muted": bool(self.live_mic_mute.get_active()),
        }

    def _save_live_settings(self) -> None:
        data = dict(self._settings)
        data.update(self._live_settings_snapshot())
        data["autostart"] = bool(self.autostart_switch.get_active())
        self._settings = data
        save_settings(data)

    def _on_autostart(self, switch: Gtk.Switch, *_args) -> None:
        if self._updating:
            return
        write_autostart(bool(switch.get_active()))
        self._save_live_settings()

    def _selected_app(self) -> str:
        return self.live_app.get_active_id() or ""

    def _live_enable_kwargs(self) -> dict[str, Any]:
        return dict(
            mixer=self.mixer,
            default_mic=True,
            selected_app=self._selected_app(),
            guitar_pct=self.live_guitar_scale.get_value(),
            podklad_pct=self.live_podklad_scale.get_value(),
            mic1_muted=bool(self.live_mic_mute.get_active()),
        )

    def _refresh_app_combo(self, preferred: Optional[str] = None) -> None:
        apps = list_playback_apps()
        keys = [k for k, _ in apps]
        current = preferred if preferred is not None else (self.live_app.get_active_id() or "")
        if keys == getattr(self, "_app_combo_keys", None) and (
            not current or current == "" or current in keys or current == self.live_app.get_active_id()
        ):
            return
        self._app_combo_keys = keys
        was_updating = self._updating
        self._updating = True
        self.live_app.remove_all()
        self.live_app.append("", "— brak (tylko gitara) —")
        for key, label in apps:
            self.live_app.append(key, label)
        if current and current not in keys and current != "":
            self.live_app.append(current, current)
        self.live_app.set_active_id(current if current else "")
        self._updating = was_updating

    def _update_live_status(self) -> None:
        self.live.selected_app = self._selected_app()
        text = self.live.status_line()
        self.live_status.set_text(text)
        self.live_status.remove_css_class("live-on")
        self.live_status.remove_css_class("status-ok")
        self.live_status.remove_css_class("status-err")
        if self.live.last_error:
            self.live_status.add_css_class("status-err")
        elif self.live.active:
            self.live_status.add_css_class("live-on")

    def toggle_live(self) -> None:
        self.live_switch.set_active(not self.live_switch.get_active())

    def _on_live_switch(self, switch: Gtk.Switch, *_args) -> None:
        if self._updating:
            return
        muted = bool(self.live_mic_mute.get_active())
        if switch.get_active():
            self.eq.prepare_for_live(self.live)
            ok = self.live.enable(**self._live_enable_kwargs())
            if not ok:
                self._updating = True
                switch.set_active(False)
                self._updating = False
            else:
                self.live.capture_selected_app(self._selected_app())
                self.live.attach_voice_apps()
        else:
            self.live.disable()
        self.eq.maintain(self.live, muted)
        self._update_live_status()
        self._update_tray_tooltip()
        self._save_live_settings()

    def _on_live_option(self, *_args) -> None:
        if self._updating:
            return
        if self.live.active:
            run_cmd(["pactl", "set-default-source", LIVE_MIC])
        self._save_live_settings()
        self._update_live_status()

    def _on_live_mic_mute(self, btn: Gtk.ToggleButton) -> None:
        if self._updating:
            return
        muted = bool(btn.get_active())
        btn.set_label(
            "Włącz mikrofon (kanał 1)" if muted else "Wycisz mikrofon (kanał 1)"
        )
        self.live.set_mic1_muted(muted)
        self.eq.maintain(self.live, muted)
        self._apply_discord_usb_send()
        self._follow_mic1_monitor(muted)
        self._save_live_settings()
        self._update_live_status()

    def _on_live_app(self, *_args) -> None:
        if self._updating:
            return
        if self.live.active:
            self.live.capture_selected_app(self._selected_app())
        self._save_live_settings()
        self._update_live_status()

    def _on_live_guitar_vol(self, scale: Gtk.Scale) -> None:
        pct = scale.get_value()
        self.live_guitar_db.set_text(f"{pct:.0f}%")
        if self._updating:
            return
        self.live.guitar_pct = pct
        self.live.apply_volumes()
        self._save_live_settings()

    def _on_live_podklad_vol(self, scale: Gtk.Scale) -> None:
        pct = scale.get_value()
        self.live_podklad_db.set_text(f"{pct:.0f}%")
        if self._updating:
            return
        self.live.podklad_pct = pct
        self.live.apply_volumes()
        self._save_live_settings()

    def _tick_live(self) -> None:
        muted = bool(self.live_mic_mute.get_active())
        if not self.live_switch.get_active():
            if self.live.active:
                self.live.disable()
                self._update_live_status()
            return
        if not self.live.active or not self.live.is_graph_up():
            # PipeWire mógł zginąć — odtwórz graf
            self.eq.prepare_for_live(self.live)
            ok = self.live.enable(**self._live_enable_kwargs())
            if not ok:
                self._updating = True
                self.live_switch.set_active(False)
                self._updating = False
                self._update_live_status()
                self.eq.maintain(self.live, muted)
                return
        self.eq.maintain(self.live, muted)
        self._refresh_app_combo()
        self.live.capture_selected_app(self._selected_app())
        self.live.ensure_input_links()
        self.live.attach_voice_apps()
        run_cmd(["pactl", "set-default-source", LIVE_MIC])
        dragging = bool(
            self.live_guitar_scale.get_state_flags() & Gtk.StateFlags.ACTIVE
            or self.live_podklad_scale.get_state_flags() & Gtk.StateFlags.ACTIVE
        )
        if not dragging:
            self.live.apply_volumes()
        self._update_live_status()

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
        width = max(1040, nat_w + 12)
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
        self._stop_hw_watch()
        self._quit_requested = True
        self.close()

    # --- device ---

    def _connect_device(self) -> None:
        self._stop_hw_watch()
        card = find_scarlett_card()
        if not card:
            self.card = None
            self.mixer = None
            self.front.set_mixer(None)
            self.routing.set_mixer(None)
            self.mixer_page.set_mixer(None)
            self.device_name = "Scarlett"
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
            self._publish_state()
            return

        self.card = card
        self.mixer = AlsaMixer(card)
        self.front.set_mixer(self.mixer)
        self.routing.set_mixer(self.mixer)
        self.mixer_page.set_mixer(self.mixer)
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

        self.device_name = name
        self.status_label.set_text(f"Połączono: {name}  ·  ALSA: {card}")
        self.status_label.remove_css_class("status-err")
        self.status_label.add_css_class("status-ok")
        self._set_sensitive(True)
        # Mic1=IN1, Mic2=IN2; osobno IN3/IN4 na wolnych slotach
        self.mixer.ensure_mic_sources()
        self.mixer.ensure_ch34_sources()
        self._refresh_from_hw()
        self._start_hw_watch()
        if self.live_mic_mute.get_active():
            self._follow_mic1_monitor(True)

    def _set_sensitive(self, ok: bool) -> None:
        self.front.set_sensitive(ok)
        self.mic1.set_sensitive(ok)
        self.mic2.set_sensitive(ok)
        self.ch3.set_sensitive(ok)
        self.ch4.set_sensitive(ok)
        self.pc_scale.set_sensitive(ok)
        self.hp_scale.set_sensitive(ok)
        self.hp_mute.set_sensitive(ok)
        self.hp2_scale.set_sensitive(ok)
        self.hp2_mute.set_sensitive(ok)
        self.restore_btn.set_sensitive(ok)
        self.preset_save_btn.set_sensitive(ok)
        for button in self._preset_load_buttons:
            button.set_sensitive(ok)
        self.routing.set_sensitive(ok)
        self.mixer_page.set_sensitive(ok)

    def _start_hw_watch(self) -> None:
        """Śledzi naciśnięcie 48V i zmiany INST/AIR/PAD bez czekania na poll."""
        self._stop_hw_watch()
        if not self.card:
            return
        try:
            proc = subprocess.Popen(
                ["amixer", "-c", self.card, "events"],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                bufsize=1,
            )
        except OSError:
            return
        self._hw_watch = proc

        def reader() -> None:
            stream = proc.stdout
            if stream is None:
                return
            for line in stream:
                if self._hw_watch is not proc:
                    break
                if "event value:" not in line:
                    continue
                if "Line In" not in line and "Phantom Power" not in line:
                    continue
                GLib.idle_add(self._refresh_front_from_event)

        self._hw_watch_thread = threading.Thread(
            target=reader, name="scarlett-hw-watch", daemon=True
        )
        self._hw_watch_thread.start()

    def _stop_hw_watch(self) -> None:
        proc = self._hw_watch
        self._hw_watch = None
        if proc is None:
            return
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=0.6)
            except subprocess.TimeoutExpired:
                proc.kill()

    def _refresh_front_from_event(self) -> bool:
        if self._updating or not self.mixer:
            return False
        if (
            self.mic1.is_dragging()
            or self.mic2.is_dragging()
            or self.ch3.is_dragging()
            or self.ch4.is_dragging()
        ):
            return False
        self._updating = True
        try:
            self.mic1.refresh()
            self.mic2.refresh()
            self.front.refresh()
        finally:
            self._updating = False
        self._update_tray_tooltip()
        self._publish_state()
        return False

    def _refresh_from_hw(self) -> None:
        if not self.mixer:
            return
        snap = self.mixer.snapshot()
        self._snap = snap
        self._updating = True
        try:
            # Suwaki najpierw, żeby wyciszenie od 48V widziało prawdziwy poziom.
            self.mic1.refresh()
            self.mic2.refresh()
            self.ch3.refresh()
            self.ch4.refresh()
            self.front.refresh(snap)

            pc = self.mixer.get_volume(PC_MIX_CTRLS[0])
            if pc and not (self.pc_scale.get_state_flags() & Gtk.StateFlags.ACTIVE):
                self.pc_scale.set_value(pc.percent)
                self.pc_db.set_text(db_label(pc))

            self._apply_hp_pair(snap, HP_L, HP_MUTE_L, self.hp_scale, self.hp_db, self.hp_mute, "1")
            self._apply_hp_pair(snap, HP2_L, HP2_MUTE_L, self.hp2_scale, self.hp2_db, self.hp2_mute, "2")
            self.routing.refresh(snap)
            if not self.mixer_page.busy():
                self.mixer_page.refresh(snap)
        finally:
            self._updating = False
        self._update_tray_tooltip()
        self._publish_state(snap)

    def _on_restore_clicked(self, *_args) -> None:
        if self.mixer is None:
            self.restore_status.set_text("Podłącz Scarlett, potem przywróć.")
            return
        dialog = Adw.AlertDialog.new(
            "Przywrócić ustawienia domyślne?",
            "Odsłuch, Discord, wyjścia i słuchawki wrócą do 9 listopada. "
            "Air na wejściu 1 będzie wyłączone. 48V zostaje jak jest.",
        )
        dialog.add_response("cancel", "Anuluj")
        dialog.add_response("restore", "Przywróć")
        dialog.set_response_appearance("restore", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("restore")
        dialog.set_close_response("cancel")
        dialog.connect("response", self._on_restore_response)
        dialog.present(self)

    def _on_restore_response(self, _dialog, response: str) -> None:
        if response != "restore":
            return
        self.restore_status.set_text("Przywracam dźwięk z 9 listopada…")
        GLib.idle_add(self._restore_yesterday)

    def _restore_yesterday(self) -> bool:
        mixer = self.mixer
        if mixer is None:
            self.restore_status.set_text("Podłącz Scarlett, potem przywróć.")
            return False
        self._updating = True
        self.restore_btn.set_sensitive(False)
        try:
            ok = mixer.apply_yesterday_sound()
        finally:
            self._updating = False
            self.restore_btn.set_sensitive(True)
        self._refresh_from_hw()
        self.restore_status.set_text(
            "Przywrócone. Odsłuch i Discord są jak 9 listopada."
            if ok
            else "Część ustawień nie weszła. Spróbuj jeszcze raz."
        )
        return False

    def _clear_box(self, box: Gtk.Box) -> None:
        child = box.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            box.remove(child)
            child = nxt

    def _rebuild_preset_list(self) -> None:
        self._preset_rebuilding = True
        self._preset_load_buttons = []
        try:
            self._clear_box(self.preset_list)
            presets = presets_from_settings(self._settings)
            if not presets:
                empty = Gtk.Label(label="Nie ma jeszcze żadnego presetu.", xalign=0)
                empty.add_css_class("hint")
                self.preset_list.append(empty)
                return
            connected = self.mixer is not None
            for preset in presets:
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
                text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
                text_box.set_hexpand(True)
                name = Gtk.EditableLabel(text=preset["name"])
                name.set_halign(Gtk.Align.START)
                name.set_tooltip_text("Kliknij nazwę, żeby ją zmienić.")
                name._preset_old_name = preset["name"]  # type: ignore[attr-defined]
                name.connect("notify::editing", self._on_preset_rename)
                name.add_css_class("mic-title")
                text_box.append(name)
                note = preset_live_note(preset.get("live"))
                if note:
                    note_lab = Gtk.Label(label=note, xalign=0, wrap=True)
                    note_lab.add_css_class("hint")
                    text_box.append(note_lab)
                row.append(text_box)
                load_btn = Gtk.Button(label="Wczytaj")
                load_btn.set_sensitive(connected)
                load_btn.connect("clicked", self._on_preset_load_clicked, preset["name"])
                row.append(load_btn)
                self._preset_load_buttons.append(load_btn)
                overwrite_btn = Gtk.Button(label="Nadpisz")
                overwrite_btn.set_sensitive(connected)
                overwrite_btn.set_tooltip_text(
                    "Zapisuje obecny dźwięk w tym presecie. Nazwa zostaje."
                )
                overwrite_btn.connect(
                    "clicked", self._on_preset_overwrite_clicked, preset["name"]
                )
                row.append(overwrite_btn)
                delete_btn = Gtk.Button(label="Usuń")
                delete_btn.add_css_class("destructive-action")
                delete_btn.connect("clicked", self._on_preset_delete_clicked, preset["name"])
                row.append(delete_btn)
                self.preset_list.append(row)
        finally:
            self._preset_rebuilding = False
        self._publish_state()

    def _confirm_action(
        self,
        heading: str,
        body: str,
        response_id: str,
        label: str,
        on_yes: Callable[[], None],
        *,
        destructive: bool = False,
    ) -> None:
        dialog = Adw.AlertDialog.new(heading, body)
        dialog.add_response("cancel", "Anuluj")
        dialog.add_response(response_id, label)
        appearance = (
            Adw.ResponseAppearance.DESTRUCTIVE
            if destructive
            else Adw.ResponseAppearance.SUGGESTED
        )
        dialog.set_response_appearance(response_id, appearance)
        dialog.set_default_response("cancel" if destructive else response_id)
        dialog.set_close_response("cancel")
        dialog.connect(
            "response",
            lambda _dialog, response: on_yes() if response == response_id else None,
        )
        dialog.present(self)

    def _on_preset_save_clicked(self, *_args: object) -> None:
        if self._updating:
            self.preset_status.set_text("Poczekaj, aż skończy się poprzednia zmiana.")
            return
        name = clean_preset_name(self.preset_entry.get_text())
        if not name:
            self.preset_status.set_text("Wpisz nazwę presetu.")
            return
        if self.mixer is None:
            self.preset_status.set_text("Podłącz Scarlett, potem zapisz.")
            return
        if find_preset(self._settings, name) is not None:
            self._confirm_action(
                f"Zastąpić preset „{name}”?",
                "Obecny dźwięk zastąpi zapis o tej nazwie. 48V zostaje poza presetem.",
                "replace",
                "Zastąp",
                lambda name=name: self._write_preset(name),
            )
            return
        self._write_preset(name)

    def _on_preset_overwrite_clicked(self, _button: Gtk.Button, name: str) -> None:
        if self._updating:
            self.preset_status.set_text("Poczekaj, aż skończy się poprzednia zmiana.")
            return
        if self.mixer is None:
            self.preset_status.set_text("Podłącz Scarlett, potem nadpisz.")
            return
        if find_preset(self._settings, name) is None:
            self.preset_status.set_text("Tego presetu już nie ma.")
            self._rebuild_preset_list()
            return
        self._confirm_action(
            f"Nadpisać preset „{name}”?",
            "Obecny dźwięk zastąpi ten zapis. Nazwa zostaje. 48V zostaje poza presetem.",
            "overwrite",
            "Nadpisz",
            lambda name=name: self._write_preset(name),
        )

    def _write_preset(self, name: str) -> None:
        mixer = self.mixer
        if mixer is None:
            self.preset_status.set_text("Podłącz Scarlett, potem zapisz.")
            return
        body = capture_preset(mixer.snapshot())
        if not body["enums"] and not body["levels"]:
            self.preset_status.set_text("Karta nie oddała ustawień. Spróbuj jeszcze raz.")
            return
        body["live"] = self._current_live_block()
        previous = self._settings
        updated, _kind = upsert_preset(self._settings, name, body)
        self._settings = updated
        if not save_settings(self._settings):
            self._settings = previous
            self.preset_status.set_text("Nie udało się zapisać pliku z presetami.")
            return
        self.preset_entry.set_text("")
        self._rebuild_preset_list()
        complete = (
            len(body["enums"]) == len(_PRESET_ENUMS)
            and len(body["switches"]) == len(_PRESET_SWITCHES)
            and len(body["levels"]) == len(_PRESET_LEVELS)
        )
        if complete:
            self.preset_status.set_text(f"Zapisano „{name}”.")
        else:
            self.preset_status.set_text(
                f"Zapisano „{name}”. Część regulatorów nie była dostępna."
            )

    def _on_preset_rename(self, label: Gtk.EditableLabel, *_args: object) -> None:
        if self._preset_rebuilding or label.get_editing():
            return
        old_name = str(getattr(label, "_preset_old_name", ""))
        new_name = clean_preset_name(label.get_text())
        updated, status = rename_preset(self._settings, old_name, new_name)
        if status == "same":
            if label.get_text() != old_name:
                self._rebuild_preset_list()
            return
        if status == "renamed":
            previous = self._settings
            self._settings = updated
            if not save_settings(self._settings):
                self._settings = previous
                self.preset_status.set_text("Nie udało się zapisać pliku z presetami.")
                self._rebuild_preset_list()
                return
            self.preset_status.set_text(f"Nazwa to teraz „{new_name}”.")
            if self._active_preset == old_name:
                self._active_preset = new_name
            self._rebuild_preset_list()
            return
        if status == "duplicate":
            self.preset_status.set_text("Taka nazwa już jest.")
        elif status == "empty":
            self.preset_status.set_text("Wpisz nazwę presetu.")
        elif status == "missing":
            self.preset_status.set_text("Tego presetu już nie ma.")
        self._rebuild_preset_list()

    def _on_preset_load_clicked(self, _button: Gtk.Button, name: str) -> None:
        if self._updating:
            self.preset_status.set_text("Poczekaj, aż skończy się poprzednia zmiana.")
            return
        if self.mixer is None:
            self.preset_status.set_text("Podłącz Scarlett, potem wczytaj.")
            return
        preset = find_preset(self._settings, name)
        if preset is None:
            self.preset_status.set_text("Tego presetu już nie ma.")
            self._rebuild_preset_list()
            return
        air = preset["switches"].get("Line In 1 Air")
        air_note = ""
        if air is True:
            air_note = " Air na wejściu 1 będzie włączone."
        elif air is False:
            air_note = " Air na wejściu 1 będzie wyłączone."
        body = sanitize_preset_body(preset)
        live = preset.get("live")
        live_note = ""
        note = preset_live_note(live if isinstance(live, dict) else None)
        if note:
            live_note = " " + note
        self._confirm_action(
            f"Wczytać preset „{preset['name']}”?",
            "Odsłuch, routing, mikser, słuchawki, Air, INST i PAD wrócą do tego zapisu."
            + air_note
            + " 48V zostaje jak jest."
            + live_note,
            "load",
            "Wczytaj",
            lambda name=preset["name"], body=body, live=live: GLib.idle_add(
                self._apply_named_preset, name, body, live
            ),
        )

    def _current_live_block(self) -> dict[str, Any]:
        block = sanitize_live_block(
            {
                "enabled": bool(self.live_switch.get_active()),
                "app": self._selected_app(),
                "guitar_pct": float(self.live_guitar_scale.get_value()),
                "podklad_pct": float(self.live_podklad_scale.get_value()),
                "mic1_muted": bool(self.live_mic_mute.get_active()),
            }
        )
        if block is None:
            return {
                "enabled": False,
                "app": "",
                "guitar_pct": 100.0,
                "podklad_pct": 100.0,
                "mic1_muted": False,
            }
        return block

    def _apply_live_block(self, live: dict[str, Any]) -> bool:
        """Włącza transmisję z presetu. Suwaki nie odpala handlerów: _updating jest ustawione."""
        app = str(live.get("app") or "")
        self._refresh_app_combo(preferred=app)
        self.live_app.set_active_id(app)
        guitar = float(live["guitar_pct"])
        podklad = float(live["podklad_pct"])
        self.live_guitar_scale.set_value(guitar)
        self.live_podklad_scale.set_value(podklad)
        self.live_guitar_db.set_text(f"{guitar:.0f}%")
        self.live_podklad_db.set_text(f"{podklad:.0f}%")
        muted = bool(live["mic1_muted"])
        self.live_mic_mute.set_active(muted)
        self.live_mic_mute.set_label(
            "Włącz mikrofon (kanał 1)" if muted else "Wycisz mikrofon (kanał 1)"
        )
        enabled = bool(live["enabled"])
        self.live_switch.set_active(enabled)
        if enabled:
            ok = self.live.enable(**self._live_enable_kwargs())
            if ok:
                self.live.capture_selected_app(self._selected_app())
                self.live.attach_voice_apps()
            else:
                self.live_switch.set_active(False)
        else:
            self.live.disable()
            ok = True
        self._save_live_settings()
        self._update_live_status()
        self._update_tray_tooltip()
        return ok

    def _apply_named_preset(
        self,
        name: str,
        body: dict[str, Any],
        live: Optional[dict[str, Any]] = None,
    ) -> bool:
        mixer = self.mixer
        if mixer is None:
            self.preset_status.set_text("Podłącz Scarlett, potem wczytaj.")
            return False
        self._updating = True
        self.preset_save_btn.set_sensitive(False)
        for button in self._preset_load_buttons:
            button.set_sensitive(False)
        live_ok = True
        try:
            ok = mixer.apply_preset(body)
            # enable() sam ustawia miks USB. Potem preset wraca ze swoimi poziomami.
            if isinstance(live, dict):
                live_ok = self._apply_live_block(live)
                ok = mixer.apply_preset(body) and ok
        finally:
            self._updating = False
            self.preset_save_btn.set_sensitive(self.mixer is not None)
            for button in self._preset_load_buttons:
                button.set_sensitive(self.mixer is not None)
        if ok and live_ok:
            self._active_preset = name
        else:
            self._active_preset = ""
        self._refresh_from_hw()
        note = preset_live_note(live if isinstance(live, dict) else None)
        if ok and live_ok:
            text = f"Wczytano „{name}”."
            if note:
                text = f"{text} {note}"
        elif not live_ok:
            err = self.live.last_error or "Transmisja nie wstała."
            text = f"Wczytano „{name}”, ale transmisja nie wstała. {err}"
        else:
            text = f"Część presetu „{name}” nie weszła. Spróbuj jeszcze raz."
        self.preset_status.set_text(text)
        return False

    def _on_preset_delete_clicked(self, _button: Gtk.Button, name: str) -> None:
        preset = find_preset(self._settings, name)
        if preset is None:
            self._rebuild_preset_list()
            return
        shown = preset["name"]
        self._confirm_action(
            f"Usunąć preset „{shown}”?",
            "Zapis zniknie z listy. Dźwięk na Scarlett zostaje.",
            "delete",
            "Usuń",
            lambda shown=shown: self._delete_preset(shown),
            destructive=True,
        )

    def _delete_preset(self, name: str) -> None:
        previous = self._settings
        self._settings = delete_preset(self._settings, name)
        if not save_settings(self._settings):
            self._settings = previous
            self.preset_status.set_text("Nie udało się zapisać pliku z presetami.")
            return
        if self._active_preset == name:
            self._active_preset = ""
        self._rebuild_preset_list()
        self.preset_status.set_text(f"Usunięto „{name}”.")

    def _apply_hp_pair(
        self,
        snap: CardSnapshot,
        level_ctrl: str,
        mute_ctrl: str,
        scale: Gtk.Scale,
        db: Gtk.Label,
        mute_btn: Gtk.ToggleButton,
        which: str,
    ) -> None:
        if not (scale.get_state_flags() & Gtk.StateFlags.ACTIVE):
            pct = snap.percent(level_ctrl)
            if pct is not None:
                scale.set_value(pct)
                db.set_text(f"{pct:.0f}%")
        muted = snap.switch(mute_ctrl)
        if muted is not None and mute_btn.get_active() != muted:
            mute_btn.set_active(muted)
            mute_btn.set_label(
                f"Włącz słuchawki {which}" if muted else f"Wycisz słuchawki {which}"
            )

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
                    or self.hp2_scale.get_state_flags() & Gtk.StateFlags.ACTIVE
                    or self.mixer_page.busy()
                ):
                    self._refresh_from_hw()
        elif not self.mixer:
            self._connect_device()
        if self.mixer and self.mixer.get_enum_item("PCM 01") != "Mix C":
            self._apply_discord_usb_send()
        self._tick_live()
        if not self.live_switch.get_active():
            self.eq.maintain(
                self.live, bool(self.live_mic_mute.get_active())
            )
        if self.eq.last_error and self.eq_status.get_text() != self.eq.last_error:
            self._show_eq_status()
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
        live = "  ·  LIVE" if self.live.active else ""
        phantom = "  ·  48V" if self.front.phantom_on() else ""
        tip = (
            f"Mic1: {m1:.0f}%  ·  Mic2: {m2:.0f}%  ·  "
            f"CH3: {c3:.0f}%  ·  CH4: {c4:.0f}%{phantom}{live}"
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
        self._publish_state()

    def _on_hp_mute(self, btn: Gtk.ToggleButton) -> None:
        if self._updating or not self.mixer:
            return
        muted = btn.get_active()
        self.mixer.sset(HP_MUTE_L, "on" if muted else "off")
        self.mixer.sset(HP_MUTE_R, "on" if muted else "off")
        btn.set_label("Włącz słuchawki 1" if muted else "Wycisz słuchawki 1")
        self._publish_state()

    def _on_hp2_volume(self, scale: Gtk.Scale) -> None:
        if self._updating or not self.mixer:
            return
        pct = scale.get_value()
        self.mixer.set_volume_percent(HP2_L, pct)
        self.mixer.set_volume_percent(HP2_R, pct)
        self.hp2_db.set_text(db_label(self.mixer.get_volume(HP2_L)))

    def _on_hp2_mute(self, btn: Gtk.ToggleButton) -> None:
        if self._updating or not self.mixer:
            return
        muted = btn.get_active()
        self.mixer.sset(HP2_MUTE_L, "on" if muted else "off")
        self.mixer.sset(HP2_MUTE_R, "on" if muted else "off")
        btn.set_label("Włącz słuchawki 2" if muted else "Wycisz słuchawki 2")

    def _state_dict(self, snap: CardSnapshot) -> dict[str, Any]:
        inputs = []
        for n, spec in enumerate(FRONT_INPUTS, start=1):
            inputs.append(
                {
                    "n": n,
                    "inst": snap.enum(spec.level) == "Inst",
                    "air": bool(snap.switch(spec.air)),
                    "pad": bool(snap.switch(spec.pad)),
                }
            )
        hp = snap.percent(HP_L)
        return {
            "connected": True,
            "name": self.device_name,
            "sync": snap.enum("Sync Status") or "",
            "phantom": bool(snap.switch(PHANTOM_CTRL)),
            "persist": bool(snap.switch(PERSIST_CTRL)),
            "inputs": inputs,
            "hp": None if hp is None else round(hp, 1),
            "hp_mute": bool(snap.switch(HP_MUTE_L)),
            "monitor_l": snap.enum("Analogue Output 01") or "",
            "monitor_r": snap.enum("Analogue Output 02") or "",
            "clock": snap.enum("Clock Source Clock Source") or "",
            "presets": [item["name"] for item in presets_from_settings(self._settings)],
            "preset": self._active_preset,
        }

    def _publish_state(self, snap: Optional[CardSnapshot] = None) -> None:
        if snap is not None:
            self._snap = snap
            self.app_ref.emit_state(self._state_dict(snap))
            return
        if self._publish_pending:
            return
        self._publish_pending = True
        GLib.timeout_add(180, self._publish_state_idle)

    def _publish_state_idle(self) -> bool:
        self._publish_pending = False
        if not self.mixer:
            self.app_ref.emit_state({"connected": False, "name": self.device_name})
            return False
        snap = self.mixer.snapshot()
        self._snap = snap
        self.app_ref.emit_state(self._state_dict(snap))
        return False

    def apply_control(self, ident: str, value: str) -> bool:
        mixer = self.mixer
        if mixer is None:
            return False
        on = value.strip().lower() in ("on", "1", "true", "inst")
        if ident == "phantom":
            return mixer.set_switch(PHANTOM_CTRL, on)
        if ident == "persist":
            return mixer.set_switch(PERSIST_CTRL, on)
        if ident == "air1":
            return mixer.set_switch("Line In 1 Air", on)
        if ident == "air2":
            return mixer.set_switch("Line In 2 Air", on)
        if ident == "pad1":
            return mixer.set_switch("Line In 1 Pad", on)
        if ident == "pad2":
            return mixer.set_switch("Line In 2 Pad", on)
        if ident == "inst1":
            return mixer.set_enum_item("Line In 1 Level", "Inst" if on else "Line")
        if ident == "inst2":
            return mixer.set_enum_item("Line In 2 Level", "Inst" if on else "Line")
        if ident == "hp-mute":
            flag = "on" if on else "off"
            return mixer.sset(HP_MUTE_L, flag) and mixer.sset(HP_MUTE_R, flag)
        if ident == "hp":
            try:
                pct = float(value)
            except ValueError:
                return False
            return mixer.set_volume_percent(HP_L, pct) and mixer.set_volume_percent(HP_R, pct)
        if ident == "preset":
            return self._load_preset_named(value)
        return False

    def _load_preset_named(self, name: str) -> bool:
        """Wczytuje preset po nazwie, bez pytania. Ta sama droga co przycisk Wczytaj."""
        if self._updating or self.mixer is None:
            return False
        preset = find_preset(self._settings, name)
        if preset is None:
            return False
        body = sanitize_preset_body(preset)
        live = preset.get("live")
        self._apply_named_preset(
            preset["name"],
            body,
            live if isinstance(live, dict) else None,
        )
        return self._active_preset == preset["name"]


class MonitorApp(Adw.Application):
    def __init__(self, *, background: bool = False):
        super().__init__(
            application_id="dev.gorian.focusrite-monitor",
            flags=Gio.ApplicationFlags.DEFAULT_FLAGS,
        )
        self.tray: Optional[TrayIcon] = None
        self._window: Optional[MonitorWindow] = None
        self._start_hidden = background
        self._bus_id = 0
        self._dbus_conn: Optional[Gio.DBusConnection] = None
        self._dbus_reg = 0
        self._last_state = ""

    def do_startup(self) -> None:  # noqa: N802
        Adw.Application.do_startup(self)
        self.hold()  # trzymaj proces przy ukrytym oknie
        self._export_bus()
        # Sam proces ma posprzątać łańcuchy. Inaczej pipewire -c zostaje sierotą.
        GLibUnix.signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, self._on_unix_signal)
        GLibUnix.signal_add(GLib.PRIORITY_DEFAULT, signal.SIGINT, self._on_unix_signal)

    def _on_unix_signal(self) -> bool:
        self.quit_app()
        return False

    def _export_bus(self) -> None:
        self._bus_node = Gio.DBusNodeInfo.new_for_xml(BUS_XML)
        self._bus_id = Gio.bus_own_name(
            Gio.BusType.SESSION,
            BUS_NAME,
            Gio.BusNameOwnerFlags.REPLACE,
            self._on_bus_acquired,
            None,
            self._on_bus_lost,
        )

    def _on_bus_acquired(self, connection: Gio.DBusConnection, _name: str) -> None:
        self._dbus_conn = connection
        self._dbus_reg = connection.register_object(
            BUS_PATH,
            self._bus_node.interfaces[0],
            self._on_bus_method,
            None,
            None,
        )

    def _on_bus_lost(self, *_args) -> None:
        self._dbus_conn = None
        self._dbus_reg = 0

    def _on_bus_method(self, _conn, _sender, _path, _iface, method, params, invocation) -> None:
        try:
            if method == "GetState":
                payload = self._current_state()
                invocation.return_value(
                    GLib.Variant("(s)", (json.dumps(payload, ensure_ascii=False),))
                )
                return
            if method == "SetControl":
                ident, value = params.unpack()
                ok = False
                if self._window is not None:
                    ok = self._window.apply_control(str(ident), str(value))
                    self._window._refresh_from_hw()
                    if self._window._snap is not None:
                        self.emit_state(self._window._state_dict(self._window._snap), force=True)
                invocation.return_value(GLib.Variant("(b)", (bool(ok),)))
                return
            if method == "Open":
                if self._window is not None:
                    self._window.show_from_tray()
                invocation.return_value(None)
                return
            invocation.return_error_literal(
                Gio.DBusError.quark(), Gio.DBusError.UNKNOWN_METHOD, method
            )
        except Exception as exc:
            try:
                invocation.return_error_literal(
                    Gio.DBusError.quark(), Gio.DBusError.FAILED, str(exc)
                )
            except Exception:
                pass

    def _current_state(self) -> dict[str, Any]:
        window = self._window
        if window is None or window.mixer is None:
            return {"connected": False, "name": "Scarlett"}
        snap = window._snap or window.mixer.snapshot()
        window._snap = snap
        return window._state_dict(snap)

    def emit_state(self, payload: dict[str, Any], *, force: bool = False) -> None:
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        if not force and raw == self._last_state:
            return
        self._last_state = raw
        if self._dbus_conn is None:
            return
        try:
            self._dbus_conn.emit_signal(
                None,
                BUS_PATH,
                BUS_IFACE,
                "StateChanged",
                GLib.Variant("(s)", (raw,)),
            )
        except Exception as exc:
            print(f"D-Bus state: {exc}", file=sys.stderr)

    def do_activate(self) -> None:  # noqa: N802
        first = self._window is None
        if first:
            self._window = MonitorWindow(self)
            self._setup_tray()
        if self._start_hidden and first:
            self._window.set_visible(False)
            return
        self._window.present()

    def _setup_tray(self) -> None:
        """Najpierw XEmbed (Tray Icons Reloaded), potem SNI jeśli jest watcher."""
        cb = dict(
            on_activate=self._tray_activate,
            on_quit=self.quit_app,
            on_mute_mic1=self._tray_mute1,
            on_mute_mic2=self._tray_mute2,
            on_live=self._tray_live,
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

    def _tray_live(self) -> None:
        if self._window:
            self._window.toggle_live()

    def _tray_scroll(self, delta: int) -> None:
        if self._window:
            self._window.scroll_mic1(delta)

    def _release_audio(self) -> None:
        window = self._window
        if window is None:
            return
        try:
            if window.live.active:
                window.live.disable()
        except Exception:
            pass
        try:
            window.stop_hear_check()
        except Exception:
            pass
        try:
            window.eq.shutdown()
        except Exception:
            pass

    def do_shutdown(self) -> None:  # noqa: N802
        self._release_audio()
        super().do_shutdown()

    def quit_app(self) -> None:
        if self._bus_id:
            Gio.bus_unown_name(self._bus_id)
            self._bus_id = 0
        self._release_audio()
        if self.tray:
            self.tray.destroy()
            self.tray = None
        if self._window:
            self._window.force_quit_close()
        self.release()
        self.quit()


def _acquire_instance_lock() -> Optional[int]:
    path = os.path.join(
        os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "focusrite-monitor.lock"
    )
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return None
    try:
        os.ftruncate(fd, 0)
        os.write(fd, str(os.getpid()).encode())
    except OSError:
        pass
    return fd


def main() -> int:
    background = "--background" in sys.argv
    argv = [arg for arg in sys.argv if arg != "--background"]
    lock_fd = _acquire_instance_lock()
    if lock_fd is None:
        run_cmd(
            ["gapplication", "launch", "dev.gorian.focusrite-monitor"],
            timeout=3.0,
        )
        print("Focusrite Monitor już działa.", file=sys.stderr)
        return 0
    # lock_fd musi żyć do końca procesu
    os.environ["FOCUSRITE_MONITOR_LOCK_FD"] = str(lock_fd)
    try:
        Adw.init()
        Adw.StyleManager.get_default().set_color_scheme(
            Adw.ColorScheme.PREFER_DARK
        )
    except Exception:
        pass
    return MonitorApp(background=background).run(argv)


if __name__ == "__main__":
    raise SystemExit(main())
