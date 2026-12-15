"""Widoki Routing i Mikser — odpowiednik Focusrite Control dla Scarlett 8i6.

Czyta jeden zrzut `amixer contents`, żeby odświeżenie nie odpalało
dziesiątek procesów.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Callable, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Graphene", "1.0")
from gi.repository import GLib, Graphene, Gtk, Pango  # noqa: E402


_SUFFIXES = (
    " Playback Volume",
    " Capture Volume",
    " Playback Switch",
    " Capture Switch",
    " Playback Enum",
    " Capture Enum",
    " Switch",
)


def simple_name(full: str) -> str:
    for suffix in _SUFFIXES:
        if full.endswith(suffix):
            return full[: -len(suffix)]
    return full


@dataclass
class CtrlVal:
    kind: str
    items: list[str]
    value: str
    raw: int
    min_v: int
    max_v: int
    percent: float


@dataclass
class CardSnapshot:
    by_name: dict[str, CtrlVal] = field(default_factory=dict)

    def add(self, name: str, val: CtrlVal) -> None:
        self.by_name[name] = val

    def get(self, name: str) -> Optional[CtrlVal]:
        return self.by_name.get(name)

    def switch(self, name: str) -> Optional[bool]:
        val = self.by_name.get(name)
        if val is None or val.kind != "switch":
            return None
        return val.value == "on"

    def enum(self, name: str) -> Optional[str]:
        val = self.by_name.get(name)
        if val is None or val.kind != "enum":
            return None
        return val.value

    def items(self, name: str) -> list[str]:
        val = self.by_name.get(name)
        return list(val.items) if val is not None else []

    def percent(self, name: str) -> Optional[float]:
        val = self.by_name.get(name)
        if val is None or val.kind != "volume":
            return None
        return val.percent


def parse_amixer_contents(text: str) -> CardSnapshot:
    snap = CardSnapshot()
    if not text:
        return snap
    for block in re.split(r"\n(?=numid=)", text.strip()):
        name_m = re.search(r"name='([^']+)'", block)
        value_m = re.search(r": values=(\S+)", block)
        if not name_m or not value_m:
            continue
        name = simple_name(name_m.group(1))
        token = value_m.group(1).split(",")[0]
        items = re.findall(r"Item #\d+ '([^']*)'", block)
        if items:
            try:
                idx = int(token)
            except ValueError:
                idx = 0
            if idx < 0 or idx >= len(items):
                idx = 0
            snap.add(name, CtrlVal("enum", items, items[idx], idx, 0, len(items) - 1, 0.0))
            continue
        if token in ("on", "off"):
            snap.add(
                name,
                CtrlVal("switch", [], token, 1 if token == "on" else 0, 0, 1, 100.0 if token == "on" else 0.0),
            )
            continue
        try:
            raw = int(token)
        except ValueError:
            continue
        lim = re.search(r"min=(-?\d+),max=(-?\d+)", block)
        min_v = int(lim.group(1)) if lim else 0
        max_v = int(lim.group(2)) if lim else max(raw, 1)
        span = max(1, max_v - min_v)
        percent = max(0.0, min(100.0, (raw - min_v) / span * 100.0))
        snap.add(name, CtrlVal("volume", [], str(raw), raw, min_v, max_v, percent))
    return snap


MIXES = (
    ("A", "Odsłuch lewy"),
    ("B", "Odsłuch prawy"),
    ("C", "Discord lewy"),
    ("D", "Discord prawy"),
    ("E", "Miks E"),
    ("F", "Miks F"),
    ("G", "Miks G"),
    ("H", "Miks H"),
)

# Lewa i prawa to jedno wejście każda. Para wybiera, który miks jest pod spodem.
MIX_PAIRS = (
    ("Odsłuch", "A", "B"),
    ("Discord", "C", "D"),
    ("Miks E i F", "E", "F"),
    ("Miks G i H", "G", "H"),
)


class _EnumRow:
    def __init__(
        self,
        title: str,
        control: str,
        guard: Callable[[], bool],
        on_change: Callable[[], None],
        *,
        locked_note: str = "",
        labeler: Optional[Callable[[str], str]] = None,
    ):
        self.control = control
        self.guard = guard
        self.on_change = on_change
        self.labeler = labeler or (lambda item: item)
        self.locked = bool(locked_note)
        self._items: list[str] = []
        self._block = False
        self._mixer = None
        self.box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        lab = Gtk.Label(label=title, xalign=0)
        lab.add_css_class("mic-title")
        lab.set_size_request(168, -1)
        self.box.append(lab)
        if self.locked:
            self.value_label = Gtk.Label(label=locked_note, xalign=0, hexpand=True)
            self.value_label.add_css_class("source-tag")
            self.box.append(self.value_label)
            self.dropdown = None
            return
        self._model = Gtk.StringList()
        self.dropdown = Gtk.DropDown(model=self._model)
        self.dropdown.set_hexpand(True)
        self.dropdown.set_enable_search(True)
        self.dropdown.connect("notify::selected", self._on_selected)
        self.box.append(self.dropdown)

    def set_sensitive(self, ok: bool) -> None:
        if self.dropdown is not None:
            self.dropdown.set_sensitive(ok)

    def refresh(self, mixer, snap: CardSnapshot) -> None:
        current = snap.enum(self.control)
        if self.locked:
            self.value_label.set_text(current or "—")
            return
        if self.dropdown is None or self.dropdown.has_focus():
            return
        items = snap.items(self.control)
        if not items:
            return
        self._block = True
        try:
            if items != self._items:
                self._items = list(items)
                labels = [self.labeler(item) for item in self._items]
                self._model.splice(0, self._model.get_n_items(), labels)
            if current in self._items:
                idx = self._items.index(current)
                if self.dropdown.get_selected() != idx:
                    self.dropdown.set_selected(idx)
        finally:
            self._block = False

    def _on_selected(self, dropdown: Gtk.DropDown, *_args) -> None:
        if self._block or self.guard() or mixer_missing(self):
            return
        idx = dropdown.get_selected()
        if idx < 0 or idx >= len(self._items):
            return
        item = self._items[idx]
        if self._mixer.set_enum_item(self.control, item):
            self.on_change()

    def bind(self, mixer) -> None:
        self._mixer = mixer


def mixer_missing(row: _EnumRow) -> bool:
    return getattr(row, "_mixer", None) is None


class _LevelRow:
    def __init__(
        self,
        title: str,
        guard: Callable[[], bool],
        on_change: Callable[[], None],
        *,
        compact: bool = False,
    ):
        self.guard = guard
        self.on_change = on_change
        self.control = ""
        self._block = False
        self._mixer = None
        self.box = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL if compact else Gtk.Orientation.VERTICAL,
            spacing=4,
        )
        self.title = Gtk.Label(label=title, xalign=0)
        self.title.add_css_class("mic-title")
        self.title.set_visible(not compact)
        self.box.append(self.title)
        row = self.box if compact else Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
        self.scale.set_draw_value(False)
        self.scale.set_hexpand(True)
        if compact:
            self.scale.set_size_request(112, -1)
            self.scale.set_tooltip_text("Głośność w miksie wybranym u góry")
        self.scale.connect("value-changed", self._on_scale)
        row.append(self.scale)
        self.db = Gtk.Label(label="—")
        self.db.add_css_class("db-value")
        self.db.set_size_request(44 if compact else 52, -1)
        row.append(self.db)
        if not compact:
            self.box.append(row)

    def set_title(self, text: str) -> None:
        self.title.set_text(text)

    def set_sensitive(self, ok: bool) -> None:
        self.scale.set_sensitive(ok)

    def dragging(self) -> bool:
        return bool(self.scale.get_state_flags() & Gtk.StateFlags.ACTIVE)

    def refresh(self, percent: Optional[float]) -> None:
        if percent is None or self.dragging():
            return
        self._block = True
        try:
            if abs(self.scale.get_value() - percent) > 0.6:
                self.scale.set_value(percent)
            self.db.set_text(f"{percent:.0f}%")
        finally:
            self._block = False

    def _on_scale(self, scale: Gtk.Scale) -> None:
        if self._block or self.guard() or self._mixer is None or not self.control:
            return
        pct = scale.get_value()
        self.db.set_text(f"{pct:.0f}%")
        if self._mixer.set_volume_percent(self.control, pct):
            self.on_change()

    def bind(self, mixer) -> None:
        self._mixer = mixer


PATCH_CSS = """
button.jack {
  background: none;
  background-color: transparent;
  background-image: none;
  border: none;
  box-shadow: none;
  min-height: 0;
  min-width: 0;
  padding: 2px 6px;
  border-radius: 10px;
}
button.jack:hover {
  background-color: rgba(255, 255, 255, 0.07);
}
button.jack.armed {
  background-color: #243044;
}
button.jack.hot {
  background-color: #1b3328;
}
button.jack .jack-title {
  font-weight: 600;
  color: #e8eaed;
}
button.jack .jack-sub {
  color: #8b9199;
  font-size: 0.75em;
}
.bay-head {
  font-size: 0.72em;
  font-weight: 700;
  letter-spacing: 0.08em;
  color: #8ab4f8;
  margin-top: 8px;
}
"""

# Nazwy pozycji w ALSA (Analogue 1, Mix A, PCM 1) zostają w sprzęcie.
# Na ekranie są polskie etykiety. Klucz źródła = nazwa pozycji enum.
SOURCE_LABEL = {
    "Off": "Nic",
    "Analogue 1": "Wejście 1",
    "Analogue 2": "Wejście 2",
    "Analogue 3": "Wejście 3",
    "Analogue 4": "Wejście 4",
    "Analogue 5": "Wejście 5",
    "Analogue 6": "Wejście 6",
    "S/PDIF 1": "S/PDIF lewy",
    "S/PDIF 2": "S/PDIF prawy",
    "PCM 1": "Komputer lewy",
    "PCM 2": "Komputer prawy",
    "PCM 3": "Komputer 3",
    "PCM 4": "Komputer 4",
    "PCM 5": "Komputer 5",
    "PCM 6": "Komputer 6",
    "Mix A": "Odsłuch lewy",
    "Mix B": "Odsłuch prawy",
    "Mix C": "Discord lewy",
    "Mix D": "Discord prawy",
    "Mix E": "Miks E",
    "Mix F": "Miks F",
    "Mix G": "Miks G",
    "Mix H": "Miks H",
}

SOURCE_COLOR = {
    "Analogue 1": "#3dd68c",
    "Analogue 2": "#1f9d6a",
    "Analogue 3": "#e6b422",
    "Analogue 4": "#f0d060",
    "Analogue 5": "#4ea1ff",
    "Analogue 6": "#7ec2ff",
    "S/PDIF 1": "#c084fc",
    "S/PDIF 2": "#a855f7",
    "PCM 1": "#ff8a3d",
    "PCM 2": "#ffb068",
    "PCM 3": "#e07030",
    "PCM 4": "#c45c28",
    "PCM 5": "#a84b22",
    "PCM 6": "#8c3d1c",
    "Mix A": "#ff6b6b",
    "Mix B": "#ff8f8f",
    "Mix C": "#5aa7ff",
    "Mix D": "#8cc4ff",
    "Mix E": "#b0b6c0",
    "Mix F": "#9aa1ab",
    "Mix G": "#848b96",
    "Mix H": "#6e7580",
}


def friendly(key: str) -> str:
    return SOURCE_LABEL.get(key, key or "—")


def _rgb(key: str) -> tuple[float, float, float]:
    hex_color = SOURCE_COLOR.get(key, "#6b7078")
    h = hex_color.lstrip("#")
    return tuple(int(h[i : i + 2], 16) / 255.0 for i in (0, 2, 4))


def _clock_label(item: str) -> str:
    if item == "Internal":
        return "Wewnętrzny"
    return item


def _pt(x: float, y: float) -> Graphene.Point:
    return Graphene.Point().init(x, y)


@dataclass(frozen=True)
class PortSpec:
    key: str
    control: str
    title: str
    blurb: str
    group: str
    extra: bool = False
    locked: bool = False
    tooltip: str = ""
    feeds: str = ""


class _BayPort:
    def __init__(self, spec: PortSpec, side: str, button: Gtk.Button, title: Gtk.Label, sub: Gtk.Label, expander):
        self.spec = spec
        self.side = side
        self.button = button
        self.title = title
        self.sub = sub
        self.expander = expander
        self.current = "Off"
        self.threads: list[str] = []


def source_specs(*, mixes: str) -> list[PortSpec]:
    """mixes='main': odsłuch i Discord widać od razu. 'extra': sumy są zwinięte."""
    mix_extra = mixes != "main"
    rows: list[tuple] = [
        ("Analogue 1", "Wejście 1", "Przód · Mic 1", "Wejścia", False),
        ("Analogue 2", "Wejście 2", "Przód · Mic 2", "Wejścia", False),
        ("Analogue 3", "Wejście 3", "Tył · lewy", "Wejścia", False),
        ("Analogue 4", "Wejście 4", "Tył · prawy", "Wejścia", False),
        ("Analogue 5", "Wejście 5", "Tył", "Wejścia", False),
        ("Analogue 6", "Wejście 6", "Tył", "Wejścia", False),
        ("S/PDIF 1", "S/PDIF lewy", "Cyfrowe", "Wejścia", False),
        ("S/PDIF 2", "S/PDIF prawy", "Cyfrowe", "Wejścia", False),
        ("PCM 1", "Komputer lewy", "To, co gra system", "Z komputera", False),
        ("PCM 2", "Komputer prawy", "To, co gra system", "Z komputera", False),
        ("PCM 3", "Komputer 3", "Odtwarzanie 3", "Z komputera", True),
        ("PCM 4", "Komputer 4", "Odtwarzanie 4", "Z komputera", True),
        ("PCM 5", "Komputer 5", "Odtwarzanie 5", "Z komputera", True),
        ("PCM 6", "Komputer 6", "Odtwarzanie 6", "Z komputera", True),
        ("Mix A", "Odsłuch lewy", "Suma z zakładki Mikser", "Sumy", mix_extra),
        ("Mix B", "Odsłuch prawy", "Suma z zakładki Mikser", "Sumy", mix_extra),
        ("Mix C", "Discord lewy", "Suma do rozmowy", "Sumy", mix_extra),
        ("Mix D", "Discord prawy", "Suma do rozmowy", "Sumy", mix_extra),
        ("Mix E", "Miks E", "Dodatkowa suma", "Sumy", True),
        ("Mix F", "Miks F", "Dodatkowa suma", "Sumy", True),
        ("Mix G", "Miks G", "Dodatkowa suma", "Sumy", True),
        ("Mix H", "Miks H", "Dodatkowa suma", "Sumy", True),
    ]
    return [
        PortSpec(key, "", title, blurb, group, extra, False, blurb)
        for key, title, blurb, group, extra in rows
    ]


def routing_dests() -> list[PortSpec]:
    rows = [
        (
            "mon-l",
            "Analogue Output 01",
            "Monitor lewy",
            "Tył i słuchawki",
            False,
            False,
            "Tylne wyjście 1. Słuchawki 1 słyszą ten sam sygnał. Głośność jest na pokrętle MONITOR.",
        ),
        (
            "mon-r",
            "Analogue Output 02",
            "Monitor prawy",
            "Tył i słuchawki",
            False,
            False,
            "Tylne wyjście 2. Słuchawki 1 słyszą ten sam sygnał.",
        ),
        (
            "out-3",
            "Analogue Output 03",
            "Wyjście 3",
            "Tył i słuchawki",
            False,
            False,
            "Tylne wyjście 3. Słuchawki 2 idą z wyjść 3 i 4.",
        ),
        (
            "out-4",
            "Analogue Output 04",
            "Wyjście 4",
            "Tył i słuchawki",
            False,
            False,
            "Tylne wyjście 4. Słuchawki 2 idą z wyjść 3 i 4.",
        ),
        (
            "sp-l",
            "S/PDIF Output 1",
            "S/PDIF lewy",
            "Tył i słuchawki",
            False,
            False,
            "Cyfrowe wyjście, lewy kanał.",
        ),
        (
            "sp-r",
            "S/PDIF Output 2",
            "S/PDIF prawy",
            "Tył i słuchawki",
            False,
            False,
            "Cyfrowe wyjście, prawy kanał.",
        ),
        (
            "usb-1",
            "PCM 01",
            "Discord lewy",
            "Do komputera",
            False,
            True,
            "Kilka nitek naraz. Wejście 3 dochodzi tutaj, wejście 4 do Discorda prawego. "
            "USB zostaje na tej sumie, razem z mikrofonem.",
            "C",
        ),
        (
            "usb-2",
            "PCM 02",
            "Discord prawy",
            "Do komputera",
            False,
            True,
            "Kilka nitek naraz. Wejście 4 dochodzi tutaj, wejście 3 do Discorda lewego.",
            "D",
        ),
        (
            "usb-3",
            "PCM 03",
            "USB 3",
            "Do komputera",
            False,
            False,
            "Tor nagrania. Domyślnie suche wejście 3.",
        ),
        (
            "usb-4",
            "PCM 04",
            "USB 4",
            "Do komputera",
            False,
            False,
            "Tor nagrania. Domyślnie suche wejście 4.",
        ),
    ]
    specs = []
    for row in rows:
        key, control, title, group, extra, locked, tip = row[:7]
        feeds = row[7] if len(row) > 7 else ""
        specs.append(PortSpec(key, control, title, "", group, extra, locked, tip, feeds))
    for i in range(5, 11):
        specs.append(
            PortSpec(
                f"usb-{i}",
                f"PCM {i:02d}",
                f"USB {i}",
                "",
                "",
                True,
                False,
                f"Dodatkowy tor nagrania USB {i}.",
            )
        )
    return specs


def mixer_dests() -> list[PortSpec]:
    tip = (
        "Jedno wejście przyjmuje kilka nitek. "
        "Ta sama wtyczka może iść w lewo, w prawo albo w obie strony."
    )
    return [
        PortSpec("mix-l", "", "Lewa", "", "", False, False, tip, "A"),
        PortSpec("mix-r", "", "Prawa", "", "", False, False, tip, "B"),
    ]


# 0 dB na skali miksu Scarlett (−80…+12 dB, raw 0…184).
DISCORD_UNITY = 160
HELIX_LEFT = "Analogue 3"
HELIX_RIGHT = "Analogue 4"


def mix_feeds(snap: CardSnapshot, letter: str) -> list[str]:
    """Źródła, które naprawdę grają w miksie. Kolejność to miejsca 1…8."""
    found: list[str] = []
    for index in range(1, 9):
        source = snap.enum(f"Mixer Input {index:02d}") or "Off"
        level = snap.get(f"Mix {letter} Input {index:02d}")
        raw = level.raw if level is not None and level.kind == "volume" else 0
        if source in ("", "Off") or raw <= 0 or source in found:
            continue
        found.append(source)
    return found


def mixer_slots(snap: CardSnapshot) -> dict[int, str]:
    return {
        index: snap.enum(f"Mixer Input {index:02d}") or "Off"
        for index in range(1, 9)
    }


def mix_levels(snap: CardSnapshot, letter: str) -> dict[int, int]:
    levels: dict[int, int] = {}
    for index in range(1, 9):
        level = snap.get(f"Mix {letter} Input {index:02d}")
        levels[index] = int(level.raw) if level is not None and level.kind == "volume" else 0
    return levels


def plan_feed(
    slots: dict[int, str], levels: dict[int, int], source: str, letter: str
) -> tuple[str, list[tuple[str, str, object]]]:
    """Dokłada jedno źródło do jednego miksu. Nie rusza innych miksów ani 48V."""
    slot = next((index for index, name in slots.items() if name == source), None)
    if slot is not None:
        if levels.get(slot, 0) > 0:
            return "already", []
        return "add", [("level", f"Mix {letter} Input {slot:02d}", DISCORD_UNITY)]
    free = next((index for index, name in slots.items() if name in ("", "Off")), None)
    if free is None:
        return "full", []
    return "add", [
        ("enum", f"Mixer Input {free:02d}", source),
        ("level", f"Mix {letter} Input {free:02d}", DISCORD_UNITY),
    ]


def plan_discord_threads(
    slots: dict[int, str],
    levels_by_letter: dict[str, dict[int, int]],
    source: str,
    letter: str,
) -> tuple[str, list[tuple[str, str, object]]]:
    """Wejście 3 i 4 idą razem: 3 do Discorda lewego, 4 do prawego."""
    if source in (HELIX_LEFT, HELIX_RIGHT):
        jobs = ((HELIX_LEFT, "C"), (HELIX_RIGHT, "D"))
    else:
        jobs = ((source, letter),)
    slots_now = dict(slots)
    writes: list[tuple[str, str, object]] = []
    added = False
    for src, side in jobs:
        status, part = plan_feed(slots_now, levels_by_letter.get(side, {}), src, side)
        if status == "full":
            return "full", []
        if status != "add":
            continue
        added = True
        for kind, control, value in part:
            if kind == "enum":
                index = int(control.rsplit(" ", 1)[-1])
                slots_now[index] = str(value)
        writes.extend(part)
    return ("add" if added else "already"), writes


class Patchbay:
    """Zwykłe gniazdo ma jedną nitkę. Discord przyjmuje kilka, bo to suma."""

    def __init__(
        self,
        sources: list[PortSpec],
        dests: list[PortSpec],
        guard: Callable[[], bool],
        on_change: Callable[[], None],
        *,
        levels: Optional[dict[str, _LevelRow]] = None,
        retitle: bool = False,
        left_title: str = "Skąd",
        right_title: str = "Dokąd",
        show_unplug: bool = True,
    ):
        self.guard = guard
        self.on_change = on_change
        self.retitle = retitle
        self._mixer = None
        self._enabled = True
        self._items: dict[str, list[str]] = {}
        self._armed: Optional[_BayPort] = None
        self._slots: dict[int, str] = {index: "Off" for index in range(1, 9)}
        self._mix_levels: dict[str, dict[int, int]] = {letter: {} for letter in "ABCDEFGH"}
        self._feed_override: dict[str, str] = {}
        self._snap: Optional[CardSnapshot] = None
        self._drag: Optional[tuple] = None
        self._moved = False
        self._suppress_click = False
        self._rubber: Optional[tuple] = None
        self.sources: list[_BayPort] = []
        self.dests: list[_BayPort] = []
        self._by_key: dict[str, _BayPort] = {}
        self.canvas = Gtk.DrawingArea()
        self.canvas.set_draw_func(self._draw)
        self.canvas.set_size_request(112, 40)
        self.canvas.set_hexpand(True)
        self.canvas.set_valign(Gtk.Align.FILL)

        self.widget = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.status = Gtk.Label(
            label="Kliknij gniazdo po prawej, żeby przepiąć nitkę.",
            xalign=0,
            wrap=True,
        )
        self.status.add_css_class("hint")
        self.widget.append(self.status)

        bay = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        bay.connect("notify::height", self._queue_draw)
        left, self.src_expander = self._column(sources, "left", None)
        right, self.dst_expander = self._column(dests, "right", levels or {})
        bay.append(self._titled(left_title, left, 1.0))
        bay.append(self.canvas)
        bay.append(self._titled(right_title, right, 0.0))
        self.widget.append(bay)
        for port in self.sources:
            self._by_key[port.spec.key] = port

        self.unplug = Gtk.Button(label="Odłącz nitkę")
        self.unplug.set_halign(Gtk.Align.START)
        self.unplug.set_tooltip_text("Gniazdo zostaje bez dźwięku.")
        self.unplug.connect("clicked", self._on_unplug)
        self.unplug.set_visible(show_unplug)
        self.widget.append(self.unplug)
        self._update_unplug()

    def bind(self, mixer) -> None:
        self._mixer = mixer

    def set_sensitive(self, ok: bool) -> None:
        self._enabled = ok
        for port in (*self.sources, *self.dests):
            port.button.set_sensitive(ok)
        self._update_unplug()

    def dragging(self) -> bool:
        return self._rubber is not None

    def _letter_of(self, dest: _BayPort) -> str:
        return self._feed_override.get(dest.spec.key) or dest.spec.feeds

    def set_feed_letters(self, mapping: dict[str, str]) -> None:
        """Podmienia miks pod wejściem Lewa/Prawa bez ruszania sprzętu."""
        self._feed_override.update(mapping)
        snap = self._snap
        if snap is None:
            return
        for dest in self.dests:
            letter = self._letter_of(dest)
            dest.threads = mix_feeds(snap, letter) if letter else []
            self._paint_dest(dest)
        self.canvas.queue_draw()

    def refresh(self, snap: CardSnapshot) -> None:
        self._snap = snap
        for dest in self.dests:
            found = snap.get(dest.spec.control) if dest.spec.control else None
            if found is None or found.kind != "enum":
                dest.current = "Off"
            else:
                dest.current = found.value
                self._items[dest.spec.control] = list(found.items)
            letter = self._letter_of(dest)
            dest.threads = mix_feeds(snap, letter) if letter else []
            self._paint_dest(dest)
        self._slots = mixer_slots(snap)
        self._mix_levels = {letter: mix_levels(snap, letter) for letter in "ABCDEFGH"}
        self._open_needed()
        self.canvas.queue_draw()
        GLib.idle_add(self._redraw_idle)

    def connect_to(self, dest: _BayPort, source_key: str) -> bool:
        if not self._enabled or self.guard() or self._mixer is None:
            return False
        if dest.spec.feeds:
            return self._connect_feed(dest, source_key)
        if dest.spec.locked:
            self._status(f"{dest.spec.title} zostaje przy Discordzie.")
            return False
        items = self._items.get(dest.spec.control) or []
        if items and source_key not in items:
            self._status("Tego źródła nie da się wpiąć w to gniazdo.")
            return False
        if dest.current != source_key:
            if not self._mixer.set_enum_item(dest.spec.control, source_key):
                self._status("Scarlett nie przyjęła tego połączenia.")
                return False
            dest.current = source_key
            self._paint_dest(dest)
            self.on_change()
        self._armed = None
        self._sync_armed()
        self._status(self._sentence(dest, source_key))
        self._update_unplug()
        self._open_needed()
        self.canvas.queue_draw()
        return True

    def _connect_feed(self, dest: _BayPort, source_key: str) -> bool:
        """Dokłada nitkę. Discord spina Helixa stereo, mikser dokłada tylko wybraną stronę."""
        discord = dest.spec.key.startswith("usb-")
        if source_key in ("", "Off"):
            if discord:
                self._status("Nitkę Discorda ściszasz suwakiem w zakładce Mikser.")
            else:
                self._status("Nitkę zdejmujesz przyciskiem Zdejmij przy suwaku.")
            return False
        if discord and source_key.startswith("Mix "):
            self._status("Do Discorda wpina się wejście. Suma zostaje w środku.")
            return False
        if discord and source_key in ("PCM 1", "PCM 2"):
            self._status("Komputer zostaje poza Discordem, żeby rozmowa nie łapała pętli.")
            return False
        if self._mixer is None:
            return False
        letter = self._letter_of(dest)
        if discord:
            status, writes = plan_discord_threads(
                self._slots, self._mix_levels, source_key, letter
            )
        else:
            status, writes = plan_feed(
                self._slots, self._mix_levels.get(letter, {}), source_key, letter
            )
        if status == "full":
            self._status("Brak wolnego miejsca w mikserze.")
            return False
        for kind, control, value in writes:
            if kind == "enum":
                ok = self._mixer.set_enum_item(control, str(value))
            else:
                ok = self._mixer.set_volume_raw(control, int(value))  # type: ignore[attr-defined]
            if not ok:
                self._status("Scarlett nie przyjęła tej nitki.")
                return False
        self._remember_writes(writes)
        self._keep_usb_on_sum()
        if writes:
            self.on_change()
        self._status(self._feed_sentence(source_key, dest, already=status == "already"))
        self._armed = None
        self._sync_armed()
        self._update_unplug()
        self._open_needed()
        self.canvas.queue_draw()
        return True

    def _remember_writes(self, writes: list[tuple[str, str, object]]) -> None:
        for kind, control, value in writes:
            if kind == "enum" and control.startswith("Mixer Input "):
                index = int(control.rsplit(" ", 1)[-1])
                self._slots[index] = str(value)
            elif kind == "level" and control.startswith("Mix "):
                parts = control.split()
                letter = parts[1]
                index = int(parts[3])
                self._mix_levels.setdefault(letter, {})[index] = int(value)  # type: ignore[arg-type]
        for port in self.dests:
            letter = self._letter_of(port)
            if not letter:
                continue
            levels = self._mix_levels.get(letter, {})
            port.threads = []
            for index in range(1, 9):
                source = self._slots.get(index) or "Off"
                if source in ("", "Off") or levels.get(index, 0) <= 0:
                    continue
                if source not in port.threads:
                    port.threads.append(source)
            self._paint_dest(port)

    def _keep_usb_on_sum(self) -> None:
        if self._mixer is None:
            return
        for port in self.dests:
            if port.spec.feeds not in ("C", "D"):
                continue
            expected = f"Mix {port.spec.feeds}"
            if port.current == expected:
                continue
            if self._mixer.set_enum_item(port.spec.control, expected):
                port.current = expected
                self._paint_dest(port)

    def _feed_sentence(self, source_key: str, dest: _BayPort, *, already: bool) -> str:
        if dest.spec.key.startswith("usb-") and source_key in (HELIX_LEFT, HELIX_RIGHT):
            if already:
                return "Wejście 3 jest w Discordzie lewym, a wejście 4 w prawym."
            return "Wejście 3 doszło do Discorda lewego, wejście 4 do prawego. Dwie nitki."
        name = friendly(source_key)
        if dest.spec.key == "mix-l":
            target = "lewej"
        elif dest.spec.key == "mix-r":
            target = "prawej"
        else:
            letter = self._letter_of(dest)
            target = "Discorda lewego" if letter == "C" else "Discorda prawego"
        if already:
            return f"{name} już jest po {target}." if dest.spec.key.startswith("mix-") else f"{name} już jest w {target}."
        if dest.spec.key.startswith("mix-"):
            return f"{name} doszło do {target}. Nitka jest obok pozostałych."
        return f"{name} doszło do {target}."

    def _titled(self, title: str, column: Gtk.Box, xalign: float) -> Gtk.Box:
        wrap = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        wrap.set_hexpand(True)
        wrap.set_valign(Gtk.Align.START)
        lab = Gtk.Label(label=title, xalign=xalign)
        lab.add_css_class("section-label")
        wrap.append(lab)
        wrap.append(column)
        return wrap

    def _column(self, specs: list[PortSpec], side: str, levels: dict):
        col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        col.set_hexpand(True)
        extra_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        expander = None
        if any(spec.extra for spec in specs):
            word = "Więcej źródeł" if side == "left" else "Pozostałe gniazda"
            expander = Gtk.Expander.new(word)
            expander.set_margin_top(6)
            expander.set_child(extra_box)
            expander.connect("notify::expanded", self._queue_draw)
        seen: set[str] = set()
        extra_seen: set[str] = set()
        for spec in specs:
            bucket = extra_box if spec.extra else col
            seen_set = extra_seen if spec.extra else seen
            if spec.group and spec.group not in seen_set:
                seen_set.add(spec.group)
                bucket.append(self._head(spec.group))
            port = self._make_port(spec, side, expander if spec.extra else None)
            row: Gtk.Widget = port.button
            level = levels.get(spec.key) if side == "right" else None
            if level is not None:
                wrap = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
                port.button.set_hexpand(True)
                wrap.append(port.button)
                level.box.set_valign(Gtk.Align.CENTER)
                wrap.append(level.box)
                row = wrap
            bucket.append(row)
            if side == "left":
                self.sources.append(port)
            else:
                self.dests.append(port)
        if expander is not None:
            col.append(expander)
        return col, expander

    def _head(self, text: str) -> Gtk.Label:
        lab = Gtk.Label(label=text.upper(), xalign=0)
        lab.add_css_class("bay-head")
        lab.set_halign(Gtk.Align.START)
        return lab

    def _make_port(self, spec: PortSpec, side: str, expander) -> _BayPort:
        button = Gtk.Button()
        button.add_css_class("jack")
        button.set_hexpand(True)
        button.set_can_focus(True)
        if spec.tooltip:
            button.set_tooltip_text(spec.tooltip)
        title = Gtk.Label(label=spec.title, xalign=1.0 if side == "left" else 0.0)
        title.add_css_class("jack-title")
        title.set_ellipsize(Pango.EllipsizeMode.END)
        title.set_hexpand(True)
        title.set_halign(Gtk.Align.FILL)
        sub = Gtk.Label(label=spec.blurb if side == "left" else "", xalign=1.0 if side == "left" else 0.0)
        sub.add_css_class("jack-sub")
        sub.set_ellipsize(Pango.EllipsizeMode.END)
        sub.set_hexpand(True)
        sub.set_halign(Gtk.Align.FILL)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        text.set_hexpand(True)
        text.append(title)
        text.append(sub)
        button.set_child(text)
        port = _BayPort(spec, side, button, title, sub, expander)
        button.connect("clicked", self._on_clicked, port)
        button.connect("notify::height", self._queue_draw)
        drag = Gtk.GestureDrag()
        drag.set_button(1)
        drag.connect("drag-begin", self._on_drag_begin, port)
        drag.connect("drag-update", self._on_drag_update, port)
        drag.connect("drag-end", self._on_drag_end, port)
        button.add_controller(drag)
        return port

    def _paint_dest(self, dest: _BayPort) -> None:
        cur = dest.current or "Off"
        name = friendly(cur)
        if dest.spec.feeds:
            names = [friendly(key) for key in dest.threads]
            dest.title.set_text(dest.spec.title)
            dest.sub.set_text(" · ".join(names) if names else "brak nitek")
            return
        if self.retitle:
            dest.title.set_text("Puste miejsce" if cur == "Off" else name)
            dest.sub.set_text("ciche" if cur == "Off" else "wspólne dla wszystkich miksów")
        else:
            dest.title.set_text(dest.spec.title)
            if dest.spec.locked:
                dest.sub.set_text(f"{name} · na stałe")
            elif cur == "Off":
                dest.sub.set_text("niepodpięte")
            else:
                dest.sub.set_text(name)

    def _open_needed(self) -> None:
        need_src = False
        need_dst = False
        for dest in self.dests:
            keys = dest.threads if dest.spec.feeds else [dest.current]
            for cur in keys:
                if not cur or cur == "Off":
                    continue
                src = self._by_key.get(cur)
                if src is not None and src.spec.extra:
                    need_src = True
            if dest.spec.extra:
                need_dst = True
        if need_src and self.src_expander is not None:
            self.src_expander.set_expanded(True)
        if need_dst and self.dst_expander is not None:
            self.dst_expander.set_expanded(True)

    def _sentence(self, dest: _BayPort, key: str) -> str:
        src = friendly(key)
        if self.retitle:
            if key == "Off":
                return "Miejsce odpięte. W tym miksie jest cicho."
            return f"W mikserze jest {src}. Suwak ustawia głośność w miksie wybranym u góry."
        if key == "Off":
            return f"{dest.spec.title} jest odpięte."
        msg = f"{dest.spec.title} bierze dźwięk z: {src}."
        if not key.startswith("Mix "):
            msg += " Gniazdo bierze sam ten sygnał, z pominięciem sumy miksera."
        return msg

    def _status(self, text: str) -> None:
        self.status.set_text(text)

    def _sync_armed(self) -> None:
        for dest in self.dests:
            if dest is self._armed:
                dest.button.add_css_class("armed")
            else:
                dest.button.remove_css_class("armed")

    def _update_unplug(self) -> None:
        ok = (
            self._enabled
            and self._armed is not None
            and not self._armed.spec.locked
            and self._armed.current not in (None, "Off")
        )
        self.unplug.set_sensitive(ok)

    def _on_unplug(self, *_args) -> None:
        if self._armed is None:
            return
        self.connect_to(self._armed, "Off")

    def _on_clicked(self, _button: Gtk.Button, port: _BayPort) -> None:
        if self._suppress_click:
            return
        self._on_click(port)

    def _on_click(self, port: _BayPort) -> None:
        if port.side == "left":
            if self._armed is None:
                self._status("Najpierw kliknij gniazdo po prawej.")
                return
            if self._armed.spec.locked and not self._armed.spec.feeds:
                self._status(f"{self._armed.spec.title} zostaje przy Discordzie.")
                return
            self.connect_to(self._armed, port.spec.key)
            return
        if port.spec.feeds:
            if self._armed is port:
                self._armed = None
                self._status("Kliknij Discord, potem wejście po lewej. Dojdzie osobna nitka.")
            else:
                self._armed = port
                names = [friendly(key) for key in port.threads]
                have = ", ".join(names) if names else "pusto"
                self._status(
                    f"Wybrane: {port.spec.title} ({have}). "
                    "Kliknij wejście po lewej albo przeciągnij nitkę."
                )
            self._sync_armed()
            self._update_unplug()
            self.canvas.queue_draw()
            return
        if port.spec.locked:
            self._armed = None
            self._sync_armed()
            self._status(f"{port.spec.title} zostaje na {friendly(port.current)}. Discord słyszy ten tor.")
            self._update_unplug()
            self.canvas.queue_draw()
            return
        if self._armed is port:
            self._armed = None
            self._status("Kliknij gniazdo po prawej, potem źródło po lewej.")
        else:
            self._armed = port
            self._status(f"Wybrane: {port.title.get_text()}. Kliknij źródło po lewej albo przeciągnij nitkę.")
        self._sync_armed()
        self._update_unplug()
        self.canvas.queue_draw()

    def _on_drag_begin(self, _gesture, start_x: float, start_y: float, port: _BayPort) -> None:
        self._drag = (port, start_x, start_y)
        self._moved = False

    def _on_drag_update(self, _gesture, ox: float, oy: float, port: _BayPort) -> None:
        if self._drag is None or (
            port.spec.locked and not port.spec.feeds and port.side == "right"
        ):
            return
        if abs(ox) < 8 and abs(oy) < 8:
            return
        self._moved = True
        self._suppress_click = True
        _port, sx, sy = self._drag
        point = self._to_canvas(port.button, sx + ox, sy + oy)
        self._rubber = (port, point)
        self._mark_hot(port, sx + ox, sy + oy)
        self.canvas.queue_draw()

    def _on_drag_end(self, _gesture, ox: float, oy: float, port: _BayPort) -> None:
        info = self._drag
        moved = self._moved
        self._drag = None
        self._moved = False
        self._rubber = None
        self._clear_hot()
        if not moved or info is None:
            self.canvas.queue_draw()
            return
        _port, sx, sy = info
        x = sx + ox
        y = sy + oy
        if port.side == "right":
            hit = self._hit(self.sources, port.button, x, y)
            if hit is None:
                self._status("Upuść nitkę na źródle po lewej.")
            else:
                self.connect_to(port, hit.spec.key)
        else:
            hit = self._hit(self.dests, port.button, x, y)
            if hit is None:
                self._status("Upuść nitkę na gnieździe po prawej.")
            elif hit.spec.locked and not hit.spec.feeds:
                self._status(f"{hit.spec.title} zostaje przy Discordzie.")
            else:
                self.connect_to(hit, port.spec.key)
        self.canvas.queue_draw()
        GLib.idle_add(self._clear_suppress)

    def _clear_suppress(self) -> bool:
        self._suppress_click = False
        return False

    def _mark_hot(self, origin: _BayPort, x: float, y: float) -> None:
        self._clear_hot()
        pool = self.sources if origin.side == "right" else self.dests
        hit = self._hit(pool, origin.button, x, y)
        if hit is not None and (not hit.spec.locked or hit.spec.feeds):
            hit.button.add_css_class("hot")

    def _clear_hot(self) -> None:
        for port in (*self.sources, *self.dests):
            port.button.remove_css_class("hot")

    def _hit(self, ports: list[_BayPort], widget: Gtk.Widget, x: float, y: float) -> Optional[_BayPort]:
        point = self._to_canvas(widget, x, y)
        if point is None:
            return None
        q = _pt(point[0], point[1])
        for port in ports:
            if not port.button.get_mapped():
                continue
            ok, rect = port.button.compute_bounds(self.canvas)
            if not ok:
                continue
            wide = self._widen(rect, port.side)
            if wide.contains_point(q):
                return port
        return None

    def _widen(self, rect: Graphene.Rect, side: str) -> Graphene.Rect:
        x = rect.origin.x
        y = rect.origin.y
        w = rect.size.width
        h = rect.size.height
        if side == "left":
            w += 28
        else:
            x -= 28
            w += 28
        return Graphene.Rect().init(x, y, w, h)

    def _to_canvas(self, widget: Gtk.Widget, x: float, y: float) -> Optional[tuple[float, float]]:
        ok, point = widget.compute_point(self.canvas, _pt(x, y))
        if not ok:
            return None
        return (point.x, point.y)

    def _anchor_y(self, port: _BayPort) -> Optional[float]:
        widget = port.button if port.button.get_mapped() and port.button.get_height() > 1 else None
        if widget is None and port.expander is not None and port.expander.get_mapped():
            widget = port.expander
        if widget is None:
            return None
        x = float(widget.get_width() if port.side == "left" else 0)
        y = widget.get_height() / 2.0
        found = self._to_canvas(widget, x, y)
        if found is None:
            return None
        return found[1]

    def _queue_draw(self, *_args) -> None:
        self.canvas.queue_draw()

    def _redraw_idle(self) -> bool:
        self.canvas.queue_draw()
        return False

    def _draw(self, _area, cr, width: float, height: float) -> None:
        if width < 8 or height < 8:
            return
        cr.set_source_rgba(1, 1, 1, 0.035)
        cr.rectangle(0, 0, 14, height)
        cr.rectangle(width - 14, 0, 14, height)
        cr.fill()

        cables: list[tuple[float, float, str, bool]] = []
        for dest in self.dests:
            keys = dest.threads if dest.spec.feeds else [dest.current]
            for cur in keys:
                if not cur or cur == "Off":
                    continue
                src = self._by_key.get(cur)
                if src is None:
                    continue
                y0 = self._anchor_y(src)
                y1 = self._anchor_y(dest)
                if y0 is None or y1 is None:
                    continue
                cables.append((y0, y1, cur, self._armed is dest))

        for y0, y1, key, emphasis in cables:
            alpha = 0.95 if emphasis or self._armed is None else 0.28
            core = 3.1 if emphasis else 2.15
            color = _rgb(key)
            self._curve(cr, 14, y0, width - 14, y1, color, core + 2.6, alpha * 0.22)
            self._curve(cr, 14, y0, width - 14, y1, color, core, alpha)

        rubber = self._rubber
        if rubber is not None and rubber[1] is not None:
            port, point = rubber
            y = self._anchor_y(port)
            if y is not None:
                px, py = point
                if port.side == "left":
                    x0, y0, x1, y1 = 14, y, px, py
                    color = _rgb(port.spec.key)
                else:
                    x0, y0, x1, y1 = px, py, width - 14, y
                    cur = port.current if port.current and port.current != "Off" else ""
                    color = _rgb(cur) if cur else (0.86, 0.88, 0.92)
                self._curve(cr, x0, y0, x1, y1, color, 2.0, 0.9)

        for src in self.sources:
            y = self._anchor_y(src)
            if y is not None:
                self._hole(cr, 7, y, src.spec.key)
        for dest in self.dests:
            y = self._anchor_y(dest)
            if y is None:
                continue
            if dest.spec.feeds and dest.threads:
                key = f"Mix {dest.spec.feeds}"
            elif dest.current and dest.current != "Off":
                key = dest.current
            else:
                key = ""
            self._hole(cr, width - 7, y, key)

    def _curve(self, cr, x0, y0, x1, y1, rgb, width: float, alpha: float) -> None:
        cr.set_source_rgba(rgb[0], rgb[1], rgb[2], alpha)
        cr.set_line_width(width)
        cr.set_line_cap(1)
        cr.new_path()
        cr.move_to(x0, y0)
        bend = (x1 - x0) * 0.5
        cr.curve_to(x0 + bend, y0, x1 - bend, y1, x1, y1)
        cr.stroke()

    def _hole(self, cr, x: float, y: float, key: str) -> None:
        if key:
            r, g, b = _rgb(key)
            cr.set_source_rgba(r, g, b, 0.95)
        else:
            cr.set_source_rgba(0.40, 0.43, 0.47, 0.8)
        cr.new_path()
        cr.arc(x, y, 4.4, 0, math.tau)
        cr.fill()
        cr.set_source_rgba(0.07, 0.07, 0.08, 0.95)
        cr.new_path()
        cr.arc(x, y, 1.7, 0, math.tau)
        cr.fill()


def _page_box() -> Gtk.Box:
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
    box.set_margin_top(16)
    box.set_margin_bottom(28)
    box.set_margin_start(20)
    box.set_margin_end(20)
    return box


def _card() -> Gtk.Box:
    card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    card.add_css_class("card")
    return card


def _section(text: str) -> Gtk.Label:
    lab = Gtk.Label(label=text, xalign=0)
    lab.add_css_class("section-label")
    return lab


def _hint(text: str) -> Gtk.Label:
    lab = Gtk.Label(label=text, xalign=0, wrap=True)
    lab.add_css_class("hint")
    return lab


class RoutingView:
    """Fizyczne gniazda i tory do komputera, spięte nitkami."""

    def __init__(self, guard: Callable[[], bool], on_change: Callable[[], None]):
        self.guard = guard
        self.on_change = on_change
        self._mixer = None
        self.box = _page_box()

        card = _card()
        self.box.append(card)
        card.append(_section("Gniazda i nitki"))
        card.append(
            _hint(
                "Po lewej jest skąd, po prawej dokąd. Kliknij gniazdo, potem źródło — "
                "spina je nitka. Możesz też złapać nazwę i przeciągnąć. "
                "Monitor lewy i prawy to tylne wyjścia 1 i 2; pokrętło MONITOR "
                "ścisza je razem ze słuchawkami 1. Słuchawki 2 idą z wyjść 3 i 4. "
                "Discord lewy i prawy biorą kilka nitek: wejście 3 do lewego, "
                "wejście 4 do prawego. USB zostaje na tej sumie."
            )
        )
        self.patch = Patchbay(
            source_specs(mixes="main"),
            routing_dests(),
            guard,
            on_change,
        )
        card.append(self.patch.widget)

        dev = _card()
        self.box.append(dev)
        dev.append(_section("Zegar i tryb samodzielny"))
        self.sync_label = Gtk.Label(label="Sync: —", xalign=0)
        self.sync_label.add_css_class("hint")
        dev.append(self.sync_label)
        self.clock = _EnumRow(
            "Zegar",
            "Clock Source Clock Source",
            guard,
            on_change,
            labeler=_clock_label,
        )
        dev.append(self.clock.box)

        stand = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        stand_lab = Gtk.Label(label="Tryb samodzielny", xalign=0, hexpand=True)
        stand_lab.add_css_class("mic-title")
        stand_lab.set_tooltip_text("Scarlett trzyma routing, gdy odłączysz USB.")
        stand.append(stand_lab)
        self.standalone = Gtk.Switch()
        self.standalone.set_valign(Gtk.Align.CENTER)
        self.standalone.connect("notify::active", self._on_standalone)
        stand.append(self.standalone)
        dev.append(stand)
        self._block_stand = False

    def set_mixer(self, mixer) -> None:
        self._mixer = mixer
        self.patch.bind(mixer)
        self.clock.bind(mixer)

    def set_sensitive(self, ok: bool) -> None:
        self.patch.set_sensitive(ok)
        self.clock.set_sensitive(ok)
        self.standalone.set_sensitive(ok)

    def refresh(self, snap: CardSnapshot) -> None:
        self.patch.refresh(snap)
        self.clock.refresh(self._mixer, snap)
        sync = snap.enum("Sync Status") or "—"
        clock = snap.enum("Clock Source Clock Source") or "—"
        sync_pl = {"Locked": "zsynchronizowany", "Unlocked": "brak synchronizacji"}.get(sync, sync)
        clock_pl = _clock_label(clock) if clock != "—" else clock
        self.sync_label.set_text(f"Sync: {sync_pl} · zegar: {clock_pl}")
        stand = snap.switch("Standalone")
        if stand is not None and self.standalone.get_active() != stand:
            self._block_stand = True
            try:
                self.standalone.set_active(stand)
            finally:
                self._block_stand = False

    def _on_standalone(self, switch: Gtk.Switch, *_args) -> None:
        if self._block_stand or self.guard() or self._mixer is None:
            return
        if self._mixer.set_switch("Standalone", switch.get_active()):
            self.on_change()


class MixerView:
    """Lewa i prawa: każde wejście bierze kilka nitek."""

    def __init__(self, guard: Callable[[], bool], on_change: Callable[[], None]):
        self.guard = guard
        self.on_change = on_change
        self._mixer = None
        self._left = "A"
        self._right = "B"
        self._fader_sig: tuple = ()
        self._faders: dict[tuple[str, str], tuple[Gtk.Box, _LevelRow]] = {}
        self.box = _page_box()

        card = _card()
        self.box.append(card)
        card.append(_section("Co wchodzi do miksera"))
        card.append(
            _hint(
                "Lewa i prawa to jedno wejście każda. Wpinasz w nie dwie nitki albo więcej. "
                "Ta sama wtyczka może iść tylko w lewo, tylko w prawo albo w obie strony. "
                "Suwak ścisza jedną stronę."
            )
        )

        pick = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        pick_lab = Gtk.Label(label="Która para", xalign=0)
        pick_lab.add_css_class("mic-title")
        pick.append(pick_lab)
        self._mix_model = Gtk.StringList()
        self._mix_model.splice(0, 0, [title for title, _left, _right in MIX_PAIRS])
        self.mix_drop = Gtk.DropDown(model=self._mix_model)
        self.mix_drop.set_hexpand(True)
        self.mix_drop.set_selected(0)
        self.mix_drop.connect("notify::selected", self._on_pair)
        pick.append(self.mix_drop)
        card.append(pick)

        self.patch = Patchbay(
            source_specs(mixes="extra"),
            mixer_dests(),
            guard,
            self._on_patch_change,
            right_title="Wejście",
            show_unplug=False,
        )
        card.append(self.patch.widget)
        self.fader_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        card.append(self.fader_box)

    def set_mixer(self, mixer) -> None:
        self._mixer = mixer
        self.patch.bind(mixer)
        for _wrap, level in self._faders.values():
            level.bind(mixer)

    def set_sensitive(self, ok: bool) -> None:
        self.mix_drop.set_sensitive(ok)
        self.patch.set_sensitive(ok)
        for wrap, level in self._faders.values():
            level.set_sensitive(ok)
            child = wrap.get_first_child()
            while child is not None:
                if isinstance(child, Gtk.Button):
                    child.set_sensitive(ok)
                child = child.get_next_sibling()

    def busy(self) -> bool:
        if self.mix_drop.has_focus():
            return True
        if self.patch.dragging():
            return True
        return any(level.dragging() for _wrap, level in self._faders.values())

    def refresh(self, snap: CardSnapshot) -> None:
        self.patch.refresh(snap)
        self._fill_faders(snap)

    def _on_patch_change(self) -> None:
        self.on_change()
        mixer = self._mixer
        if mixer is not None and hasattr(mixer, "snapshot"):
            self.refresh(mixer.snapshot())

    def _on_pair(self, dropdown: Gtk.DropDown, *_args) -> None:
        idx = dropdown.get_selected()
        if idx < 0 or idx >= len(MIX_PAIRS):
            return
        _title, left, right = MIX_PAIRS[idx]
        self._left = left
        self._right = right
        self.patch.set_feed_letters({"mix-l": left, "mix-r": right})
        mixer = self._mixer
        if mixer is not None and hasattr(mixer, "snapshot"):
            self.refresh(mixer.snapshot())
        elif self.patch._snap is not None:
            self._fill_faders(self.patch._snap)
        self.on_change()

    def _fill_faders(self, snap: CardSnapshot) -> None:
        slots = mixer_slots(snap)
        groups = []
        for title, letter in (("Lewa", self._left), ("Prawa", self._right)):
            groups.append((title, letter, self._present(slots, mix_feeds(snap, letter))))
        signature = tuple(
            (letter, tuple(present)) for _title, letter, present in groups
        )
        if signature == self._fader_sig:
            for letter, present in ((item[1], item[2]) for item in groups):
                for source, slot in present:
                    cached = self._faders.get((letter, source))
                    if cached is None or cached[1].dragging():
                        continue
                    level = cached[1]
                    level.control = f"Mix {letter} Input {slot:02d}"
                    level.refresh(snap.percent(level.control))
            return
        self._fader_sig = signature
        self._clear_box(self.fader_box)
        for title, letter, present in groups:
            head = Gtk.Label(label=title, xalign=0)
            head.add_css_class("bay-head")
            self.fader_box.append(head)
            if not present:
                empty = Gtk.Label(label="Brak nitek.", xalign=0)
                empty.add_css_class("hint")
                self.fader_box.append(empty)
                continue
            for source, slot in present:
                self.fader_box.append(self._fader_row(letter, source, slot, snap))
        self._drop_idle_faders(snap)

    def _present(self, slots: dict[int, str], feeds: list[str]) -> list[tuple[str, int]]:
        found: list[tuple[str, int]] = []
        for source in feeds:
            slot = next((index for index, name in slots.items() if name == source), None)
            if slot is not None:
                found.append((source, slot))
        return found

    def _fader_row(self, letter: str, source: str, slot: int, snap: CardSnapshot) -> Gtk.Box:
        key = (letter, source)
        cached = self._faders.get(key)
        control = f"Mix {letter} Input {slot:02d}"
        if cached is None or cached[1].dragging():
            if cached is not None and cached[1].dragging():
                wrap, level = cached
                level.control = control
                return wrap
            level = _LevelRow(friendly(source), self.guard, self.on_change, compact=True)
            level.title.set_visible(True)
            level.title.set_size_request(118, -1)
            level.scale.set_size_request(150, -1)
            level.scale.set_tooltip_text("Głośność tylko na tej stronie.")
            level.bind(self._mixer)
            remove = Gtk.Button(label="Zdejmij")
            remove.set_valign(Gtk.Align.CENTER)
            remove.set_tooltip_text("Ścisza tę nitkę na tej stronie. Druga strona zostaje.")
            remove.connect("clicked", self._on_remove, letter, source)
            wrap = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            wrap.append(level.box)
            wrap.append(remove)
            self._faders[key] = (wrap, level)
        else:
            wrap, level = cached
        level.control = control
        level.set_title(friendly(source))
        level.refresh(snap.percent(control))
        return wrap

    def _drop_idle_faders(self, snap: CardSnapshot) -> None:
        live: set[tuple[str, str]] = set()
        slots = mixer_slots(snap)
        for letter in (self._left, self._right):
            for source, _slot in self._present(slots, mix_feeds(snap, letter)):
                live.add((letter, source))
        for key, (wrap, level) in list(self._faders.items()):
            if key in live or level.dragging():
                continue
            parent = wrap.get_parent()
            if parent is not None:
                parent.remove(wrap)
            del self._faders[key]

    def _on_remove(self, _button: Gtk.Button, letter: str, source: str) -> None:
        mixer = self._mixer
        if mixer is None or self.guard():
            return
        slot = next((index for index, name in self.patch._slots.items() if name == source), None)
        if slot is None:
            return
        if mixer.set_volume_raw(f"Mix {letter} Input {slot:02d}", 0):
            self._on_patch_change()

    def _clear_box(self, box: Gtk.Box) -> None:
        child = box.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            box.remove(child)
            child = nxt
