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
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from typing import Any, Callable, Optional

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


def save_settings(data: dict[str, Any]) -> None:
    try:
        with open(settings_path(), "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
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
        if default_src and not any(m in default_src for m in LIVE_MARKERS):
            self._saved_default_source = default_src
        elif not self._saved_default_source:
            self._saved_default_source = scarlett_src

        hp = default_sink if default_sink and not any(
            m in default_sink for m in LIVE_MARKERS
        ) else scarlett_sink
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
            "sink_dont_move=true",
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
        if saved and not any(m in saved for m in LIVE_MARKERS):
            run_cmd(["pactl", "set-default-source", saved])

    def apply_volumes(self) -> None:
        if not self.active:
            return
        # gitara IN3/IN4 — zawsze w miksie
        self._set_named_sink_input_volume("focusrite.ch34.out", self.guitar_pct)
        # mic IN1
        if self.mic1_muted:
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
        mic_fl = (f"{src}:capture_AUX0", f"{LIVE_MIX}:playback_FL")
        mic_fr = (f"{src}:capture_AUX0", f"{LIVE_MIX}:playback_FR")
        if self.mic1_muted:
            self._unlink(*mic_fl)
            self._unlink(*mic_fr)
        else:
            self._link(*mic_fl)
            self._link(*mic_fr)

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
        self.live = LiveMix()
        self._settings = load_settings()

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
            "Kanał 1 na Discordzie. Gitara (3/4) gra niezależnie."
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

        self.hp_mute = Gtk.ToggleButton(label="Wycisz słuchawki")
        self.hp_mute.connect("toggled", self._on_hp_mute)
        hp_card.append(self.hp_mute)

        foot = Gtk.Label(
            label="Tray: LPM = pokaż/ukryj · scroll = Mic 1 · menu = mute / transmisja / wyjście. "
            "Gain wejścia = pokrętło na Scarlett.",
            xalign=0,
            wrap=True,
        )
        foot.add_css_class("hint")
        foot.set_margin_top(8)
        main.append(foot)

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
        finally:
            self._updating = False
        self._update_live_status()
        self._apply_discord_usb_send()
        if s.get("live_enabled"):
            self.live_switch.set_active(True)
        return False

    def _apply_discord_usb_send(self) -> None:
        if not self.mixer:
            return
        muted = bool(self.live_mic_mute.get_active())
        self.mixer.ensure_discord_usb_send(mic1=not muted)

    def _live_settings_snapshot(self) -> dict[str, Any]:
        return {
            "live_enabled": bool(self.live_switch.get_active()),
            "live_app": self.live_app.get_active_id() or "",
            "live_guitar_pct": float(self.live_guitar_scale.get_value()),
            "live_podklad_pct": float(self.live_podklad_scale.get_value()),
            "live_mic1_muted": bool(self.live_mic_mute.get_active()),
        }

    def _save_live_settings(self) -> None:
        save_settings(self._live_settings_snapshot())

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
        if switch.get_active():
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
        self._apply_discord_usb_send()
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
        if not self.live_switch.get_active():
            if self.live.active:
                self.live.disable()
                self._update_live_status()
            return
        if not self.live.active or not self.live.is_graph_up():
            # PipeWire mógł zginąć — odtwórz graf
            ok = self.live.enable(**self._live_enable_kwargs())
            if not ok:
                self._updating = True
                self.live_switch.set_active(False)
                self._updating = False
                self._update_live_status()
                return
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
        if self.mixer and self.mixer.get_enum_item("PCM 01") != "Mix C":
            self._apply_discord_usb_send()
        self._tick_live()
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
        tip = (
            f"Mic1: {m1:.0f}%  ·  Mic2: {m2:.0f}%  ·  "
            f"CH3: {c3:.0f}%  ·  CH4: {c4:.0f}%{live}"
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
            flags=Gio.ApplicationFlags.DEFAULT_FLAGS,
        )
        self.tray: Optional[TrayIcon] = None
        self._window: Optional[MonitorWindow] = None

    def do_startup(self) -> None:  # noqa: N802
        Adw.Application.do_startup(self)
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

    def quit_app(self) -> None:
        if self._window:
            try:
                self._window.live.disable()
            except Exception:
                pass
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
    return MonitorApp().run(sys.argv)


if __name__ == "__main__":
    raise SystemExit(main())
