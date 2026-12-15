"""Korektory PipeWire dla Focusrite Monitor.

Głos: suchy mikrofon (PCM 05, AUX4) przechodzi przez korektor i idzie na
wyjście do Discorda / Second Life. Efekty dokładają się osobno, każdy
ze swoimi opcjami jak blok w Helixie.
Gitara z wejść 3 i 4 zostaje bez korektora.
Odsłuch w słuchawkach zostaje na mikserze Scarlett, dopóki ktoś nie włączy
chwilowego sprawdzenia „jak mnie słyszą”.

Komputer: programy grające na Scarlett przechodzą przez drugi korektor,
zanim dźwięk dojdzie do słuchawek.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from dataclasses import dataclass
from typing import Any, Optional

BANDS: tuple[tuple[str, str, float, str, float], ...] = (
    ("eq_b1", "Sub", 40.0, "bq_lowshelf", 0.707),
    ("eq_b2", "Bas", 100.0, "bq_lowshelf", 0.707),
    ("eq_b3", "Dołek", 180.0, "bq_peaking", 1.2),
    ("eq_b4", "Niskie", 250.0, "bq_peaking", 1.2),
    ("eq_b5", "Niskie", 500.0, "bq_peaking", 1.2),
    ("eq_b6", "Środek", 800.0, "bq_peaking", 1.2),
    ("eq_b7", "Środek", 1500.0, "bq_peaking", 1.2),
    ("eq_b8", "Obecność", 2500.0, "bq_peaking", 1.2),
    ("eq_b9", "Jasność", 4000.0, "bq_peaking", 1.2),
    ("eq_b10", "Jasność", 5000.0, "bq_peaking", 1.2),
    ("eq_b11", "Góra", 8000.0, "bq_peaking", 1.2),
    ("eq_b12", "Góra", 10000.0, "bq_highshelf", 0.707),
)

# Sześć pierwszych pasm, zanim doszły pionowe suwaki.
_LEGACY_FREQS: dict[int, tuple[float, ...]] = {
    6: (100.0, 250.0, 800.0, 2500.0, 5000.0, 10000.0),
}

# 40, 100, 180, 250, 500, 800, 1500, 2500, 4000, 5000, 8000, 10000 Hz.
EQ_PRESETS: tuple[tuple[str, str, tuple[float, ...]], ...] = (
    (
        "Rock",
        "Więcej dołu i góry, środek ciszej.",
        (4.0, 3.5, 2.0, 1.0, -1.0, -2.0, -1.5, 1.0, 2.0, 3.0, 3.5, 4.0),
    ),
    (
        "Pop",
        "Bas, obecność i góra.",
        (2.0, 3.0, 1.5, 0.0, -1.0, -0.5, 1.0, 2.0, 2.5, 2.0, 2.5, 3.0),
    ),
    (
        "Jazz",
        "Cieplej, bez ostrego środka.",
        (1.5, 2.0, 1.0, 1.0, 0.0, 0.5, 1.0, 0.0, -1.0, -0.5, 1.0, 1.5),
    ),
    (
        "Głos",
        "Mniej dudnienia, więcej obecności.",
        (-2.0, -1.0, -2.0, -3.0, -1.0, 0.0, 1.5, 3.0, 2.5, 2.0, 1.0, 0.0),
    ),
    (
        "Radio",
        "Mniej dudnienia, obecność mowy. Do modulacji prezentera.",
        (-4.0, -2.0, -3.5, -2.5, -1.0, 0.0, 1.5, 3.5, 4.0, 2.5, 1.0, 1.5),
    ),
    (
        "Klasyczna",
        "Lekko ciepło i powietrznie.",
        (1.0, 1.5, 1.0, 0.5, 0.0, 0.0, 0.0, 0.5, -1.0, 0.0, 1.5, 2.0),
    ),
    (
        "Mocny bas",
        "Wyraźny dół.",
        (6.0, 5.0, 3.0, 2.0, 0.0, -1.0, 0.0, 0.0, 0.5, 1.0, 1.0, 1.0),
    ),
)

def _voice_eq_ports() -> list[tuple[str, str]]:
    port = "focusrite.voice-eq:capture_MONO"
    return [
        (port, "focusrite.live:playback_FL"),
        (port, "focusrite.live:playback_FR"),
    ]


VOICE_APPS = (
    "discord",
    "webrtc",
    "firestorm",
    "slvoice",
    "secondlife",
    "second life",
)

GAIN_MIN = -12.0
GAIN_MAX = 12.0


def clamp_gain(value: object) -> float:
    try:
        gain = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0
    if gain != gain:  # NaN
        return 0.0
    return max(GAIN_MIN, min(GAIN_MAX, gain))


def sanitize_gains(raw: object) -> list[float]:
    values = list(raw) if isinstance(raw, (list, tuple)) else []
    gains = [clamp_gain(item) for item in values[: len(BANDS)]]
    while len(gains) < len(BANDS):
        gains.append(0.0)
    return gains


def builtin_eq_gains(name: object) -> Optional[list[float]]:
    wanted = " ".join(str(name).split()).casefold()
    if not wanted:
        return None
    for title, _note, gains in EQ_PRESETS:
        if title.casefold() == wanted:
            return sanitize_gains(gains)
    return None


def load_eq_user_presets(raw: object) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    found: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        name = " ".join(str(item.get("name") or "").split())[:48]
        if not name or builtin_eq_gains(name) is not None:
            continue
        key = name.casefold()
        if key in seen:
            continue
        seen.add(key)
        found.append({"name": name, "gains": sanitize_gains(item.get("gains"))})
    return found


def store_eq_user_preset(
    presets: list[dict[str, Any]], name: str, gains: object
) -> tuple[list[dict[str, Any]], str]:
    clean = " ".join(str(name).split())[:48]
    stored = {"name": clean, "gains": sanitize_gains(gains)}
    updated: list[dict[str, Any]] = []
    replaced = False
    for item in presets:
        if str(item.get("name") or "").casefold() == clean.casefold():
            updated.append(stored)
            replaced = True
        else:
            updated.append(item)
    if not replaced:
        updated.append(stored)
    return updated, ("replaced" if replaced else "saved")


def delete_eq_user_preset(
    presets: list[dict[str, Any]], name: str
) -> list[dict[str, Any]]:
    key = " ".join(str(name).split()).casefold()
    return [
        item
        for item in presets
        if str(item.get("name") or "").casefold() != key
    ]


def gains_for_bands(raw: object) -> list[float]:
    """Zostaw stare wzmocnienia na tych samych częstotliwościach."""
    values = list(raw) if isinstance(raw, (list, tuple)) else []
    legacy = _LEGACY_FREQS.get(len(values))
    if legacy is None or len(legacy) == len(BANDS):
        return sanitize_gains(raw)
    by_freq = {freq: clamp_gain(item) for freq, item in zip(legacy, values)}
    return [by_freq.get(band[2], 0.0) for band in BANDS]


def clamp_radio_amount(value: object) -> float:
    try:
        amount = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.7
    if amount != amount:
        return 0.7
    if amount > 1.5:
        amount = amount / 100.0
    return max(0.0, min(1.0, amount))


@dataclass(frozen=True)
class FxParam:
    """Suwak bloku. Zakres musi być ten sam w dsp/radio_voice.c."""

    key: str
    port: str
    label: str
    tip: str
    lo: float
    hi: float
    default: float
    step: float
    kind: str


@dataclass(frozen=True)
class FxBlock:
    key: str
    title: str
    tip: str
    on_port: str
    params: tuple[FxParam, ...]


def _fx(
    key: str,
    port: str,
    label: str,
    tip: str,
    lo: float,
    hi: float,
    default: float,
    step: float,
    kind: str,
) -> FxParam:
    return FxParam(key, port, label, tip, lo, hi, default, step, kind)


_NOTE_NAMES = ("C", "C♯", "D", "D♯", "E", "F", "F♯", "G", "G♯", "A", "A♯", "B")
_SCALE_NAMES = ("Chromatyczna", "Durowa", "Molowa")
_HARM_NAMES = {
    -7: "−oktawa",
    -5: "−seksta",
    -4: "−kwinta",
    -3: "−kwarta",
    -2: "−tercja",
    0: "unison",
    2: "+tercja",
    3: "+kwarta",
    4: "+kwinta",
    5: "+seksta",
    7: "+oktawa",
}

# Bloki jak w Helixie, plus Crisp jak Krisp w Discordzie.
VOICE_FX: tuple[FxBlock, ...] = (
    FxBlock(
        "tune",
        "Auto-Tune",
        "Korekcja wysokości do najbliższej nuty. Szybkość 100 to twarde cięcie, niżej naturalniej.",
        "TuneOn",
        (
            _fx("speed", "TuneSpeed", "Szybkość", "Retune Speed. Wyżej szybciej doskakuje do nuty.", 0, 100, 70, 1, "pct"),
            _fx("amount", "TuneAmt", "Siła", "Ile korekcji. 100 to pełne dociągnięcie do nuty.", 0, 100, 85, 1, "pct"),
            _fx("key", "TuneKey", "Tonacja", "Key. Tonika skali, gdy nie jest chromatyczna.", 0, 11, 0, 1, "note"),
            _fx("scale", "TuneScale", "Skala", "Chromatyczna, durowa albo molowa.", 0, 2, 0, 1, "scale"),
        ),
    ),
    FxBlock(
        "pitch",
        "Wysokość",
        "Jak Simple Pitch w Helixie. Minus obniża głos, plus go podnosi.",
        "PitchOn",
        (
            _fx("interval", "PitchInt", "Interwał", "Interval. −12 to oktawa w dół, +12 w górę.", -12, 12, -3, 1, "st"),
            _fx("mix", "PitchMix", "Mieszanka", "Mix. 100% to sam przesunięty głos.", 0, 100, 100, 1, "pct"),
            _fx("level", "PitchLevel", "Poziom", "Level po zmianie wysokości.", -12, 12, 0, 0.5, "db"),
        ),
    ),
    FxBlock(
        "harm",
        "Twin Harmony",
        "Jak Twin Harmony w Helixie: dwa głosy w tonacji. Tercja i kwinta nad melodią.",
        "HarmOn",
        (
            _fx("key", "HarmKey", "Tonacja", "Key. Tonika, od której liczą się interwały.", 0, 11, 0, 1, "note"),
            _fx("scale", "HarmScale", "Skala", "Durowa i molowa liczą stopnie. Chromatyczna bierze stałe interwały.", 0, 2, 1, 1, "scale"),
            _fx("voice1", "HarmV1", "Głos 1", "Harmony 1. Stopień skali albo interwał.", -7, 7, 2, 1, "harm"),
            _fx("voice2", "HarmV2", "Głos 2", "Harmony 2. Drugi głos, zwykle kwinta.", -7, 7, 4, 1, "harm"),
            _fx("mix", "HarmMix", "Mieszanka", "Mix. Ile dokłada obu głosów do suchego.", 0, 100, 35, 1, "pct"),
            _fx("level", "HarmLevel", "Poziom", "Level głosów harmonii.", -12, 12, 0, 0.5, "db"),
        ),
    ),
    FxBlock(
        "crisp",
        "Crisp",
        "Jak Krisp w Discordzie. Wycina szum w tle (wentylator, klawiatura), zostawia głos.",
        "CrispOn",
        (
            _fx("strength", "CrispAmt", "Siła", "Im wyżej, tym ciszej tło. 100 to pełne tłumienie.", 0, 100, 80, 1, "pct"),
        ),
    ),
    FxBlock(
        "gate",
        "Bramka szumów",
        "Jak Noise Gate w Helixie. Wyższy próg ucina głośniejszy szum. "
        "Trzymanie nie ucina końcówek słów.",
        "GateOn",
        (
            _fx("threshold", "GateThr", "Próg", "Threshold. Wyżej zamyka głośniejszy szum.", -90, 0, -40, 1, "db"),
            _fx("decay", "GateDecay", "Opadanie", "Decay. Jak szybko bramka cichnie po głosie.", 10, 1000, 180, 1, "ms"),
            _fx("hold", "GateHold", "Trzymanie", "Hold. Jak długo zostaje otwarta po głosie, żeby nie ciąć słów.", 10, 400, 90, 1, "ms"),
        ),
    ),
    FxBlock(
        "comp",
        "Kompresor",
        "Jak Deluxe Comp w Helixie: próg, stosunek, atak, powrót, mieszanka i poziom.",
        "CompOn",
        (
            _fx("threshold", "CompThr", "Próg", "Threshold. Od tej głośności zaczyna ściskać.", -60, 0, -24, 1, "db"),
            _fx("ratio", "CompRatio", "Stosunek", "Ratio. Ile ściska powyżej progu.", 1, 20, 4, 0.5, "ratio"),
            _fx("attack", "CompAtk", "Atak", "Attack. Jak szybko łapie szczyt.", 1, 100, 8, 1, "ms"),
            _fx("release", "CompRel", "Powrót", "Release. Jak szybko puszcza.", 10, 1000, 120, 1, "ms"),
            _fx("mix", "CompMix", "Mieszanka", "Mix. 100% to sam ściśnięty głos.", 0, 100, 100, 1, "pct"),
            _fx("level", "CompLevel", "Poziom", "Level. Głośność po kompresji.", -12, 12, 0, 0.5, "db"),
        ),
    ),
    FxBlock(
        "deess",
        "De-esser",
        "Jak FabFilter Pro-DS / Waves DeEsser. Ścina ostre s, sz, cz, c po podbiciu góry albo mocnej kompresji.",
        "DeessOn",
        (
            _fx("threshold", "DeessThr", "Próg", "Threshold. Od tej głośności syku zaczyna ścinać.", -60, 0, -18, 1, "db"),
            _fx("range", "DeessRange", "Zakres", "Range. Maksymalne ścięcie syku.", 0, 24, 10, 1, "db"),
            _fx("frequency", "DeessFreq", "Częstotliwość", "Frequency. Pasmo syku, zwykle 6–8 kHz.", 2000, 12000, 6500, 50, "hz"),
        ),
    ),
    FxBlock(
        "sat",
        "Saturacja",
        "Jak blok drive w Helixie: Drive, Bass, Mid, Treble i Level. 5 na barwie to środek.",
        "SatOn",
        (
            _fx("drive", "SatDrive", "Przester", "Drive. Wyżej gęstszy głos.", 0, 10, 3, 0.1, "ten"),
            _fx("bass", "SatBass", "Bas", "Bass. 5 nie zmienia dołu.", 0, 10, 5, 0.1, "ten"),
            _fx("mid", "SatMid", "Środek", "Mid. 5 nie zmienia środka.", 0, 10, 5, 0.1, "ten"),
            _fx("treble", "SatTreble", "Góra", "Treble. 5 nie zmienia góry.", 0, 10, 5, 0.1, "ten"),
            _fx("level", "SatLevel", "Poziom", "Level. 5 zostawia tę samą głośność.", 0, 10, 5, 0.1, "ten"),
        ),
    ),
    FxBlock(
        "echo",
        "Echo",
        "Jak Digital Delay w Helixie: czas, powtórzenia, barwa i mieszanka.",
        "EchoOn",
        (
            _fx("time", "EchoTime", "Czas", "Time. Odstęp między powtórzeniami.", 20, 800, 280, 1, "ms"),
            _fx("feedback", "EchoFb", "Powtórzenia", "Feedback. Ile razy wraca echo.", 0, 100, 28, 1, "pct"),
            _fx("mix", "EchoMix", "Mieszanka", "Mix. 100% zostawia same powtórzenia.", 0, 100, 22, 1, "pct"),
            _fx("tone", "EchoTone", "Barwa", "High Cut powtórzeń. Niżej cieplejsze echo.", 1000, 12000, 6500, 50, "hz"),
            _fx("level", "EchoLevel", "Poziom", "Level echa.", -12, 6, 0, 0.5, "db"),
        ),
    ),
    FxBlock(
        "reverb",
        "Pogłos",
        "Jak Plate w Helixie: długość, opóźnienie, cięcie dołu i góry, mieszanka i poziom.",
        "RevOn",
        (
            _fx("decay", "RevDecay", "Długość", "Decay. Jak długo wybrzmiewa.", 0.2, 6, 1.4, 0.1, "sec"),
            _fx("predelay", "RevPre", "Opóźnienie", "Predelay. Pauza przed pogłosem.", 0, 100, 15, 1, "ms"),
            _fx("lowcut", "RevLo", "Dół", "Low Cut. Ucina dół pogłosu.", 20, 800, 80, 1, "hz"),
            _fx("highcut", "RevHi", "Góra", "High Cut. Ucina górę pogłosu.", 1000, 12000, 8000, 10, "hz"),
            _fx("mix", "RevMix", "Mieszanka", "Mix. 100% zostawia sam pogłos.", 0, 100, 20, 1, "pct"),
            _fx("level", "RevLevel", "Poziom", "Level całego bloku pogłosu.", -12, 6, 0, 0.5, "db"),
        ),
    ),
    FxBlock(
        "limit",
        "Limiter",
        "Sufit głośności. Próg trzyma szczyt, powrót to Release, poziom jest za sufitem.",
        "LimOn",
        (
            _fx("threshold", "LimThr", "Próg", "Sufit. Wyżej puszcza głośniejszy szczyt.", -20, -1, -8, 0.5, "db"),
            _fx("release", "LimRel", "Powrót", "Release. Jak szybko limiter puszcza.", 5, 300, 80, 1, "ms"),
            _fx("level", "LimLevel", "Poziom", "Level po limiterze.", -12, 12, 0, 0.5, "db"),
        ),
    ),
)

# Przycisk Radio włącza zestaw prezentera. Pogłosu i wysokości nie rusza.
RADIO_FX_PRESET: dict[str, dict[str, float]] = {
    "gate": {"threshold": -42.0, "decay": 180.0, "hold": 90.0},
    "crisp": {"strength": 80.0},
    "comp": {
        "threshold": -22.0,
        "ratio": 4.0,
        "attack": 10.0,
        "release": 140.0,
        "mix": 100.0,
        "level": 2.0,
    },
    "deess": {"threshold": -20.0, "range": 10.0, "frequency": 6500.0},
    "limit": {"threshold": -8.0, "release": 70.0, "level": 0.0},
    "sat": {"drive": 3.0, "bass": 4.5, "mid": 5.5, "treble": 5.5, "level": 5.0},
}


def _clamp_param(param: FxParam, value: object) -> float:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return param.default
    if number != number:
        return param.default
    return max(param.lo, min(param.hi, number))


def _legacy_fx_amount(key: str, value: float) -> dict[str, float]:
    """Stary jeden suwak na efekt. Wysokość była w półtonach w dół, reszta 0–100."""
    if key == "pitch":
        return {"interval": -value, "mix": 100.0, "level": 0.0}
    amount = max(0.0, min(100.0, value)) / 100.0
    if key == "gate":
        return {"threshold": -48.0 + amount * 20.0, "decay": 180.0, "hold": 90.0}
    if key == "crisp":
        return {"strength": 50.0 + amount * 50.0}
    if key == "comp":
        return {
            "threshold": -18.0 - amount * 10.0,
            "ratio": 3.0 + amount * 5.0,
            "attack": 5.0,
            "release": 110.0,
            "mix": 100.0,
            "level": 2.0 + amount * 8.0,
        }
    if key == "limit":
        return {"threshold": -2.0 - amount * 8.0, "release": 80.0, "level": 0.0}
    if key == "sat":
        return {"drive": amount * 10.0, "bass": 5.0, "mid": 5.0, "treble": 5.0, "level": 5.0}
    if key == "reverb":
        return {
            "decay": 1.4,
            "predelay": 0.0,
            "lowcut": 80.0,
            "highcut": 8000.0,
            "mix": amount * 55.0,
            "level": 0.0,
        }
    if key == "deess":
        return {"threshold": -12.0 - amount * 16.0, "range": 6.0 + amount * 10.0, "frequency": 6500.0}
    if key == "echo":
        return {
            "time": 220.0,
            "feedback": 20.0 + amount * 30.0,
            "mix": amount * 40.0,
            "tone": 6500.0,
            "level": 0.0,
        }
    if key == "tune":
        return {"speed": 50.0 + amount * 50.0, "amount": 50.0 + amount * 50.0, "key": 0.0, "scale": 0.0}
    if key == "harm":
        return {
            "key": 0.0,
            "scale": 1.0,
            "voice1": 2.0,
            "voice2": 4.0,
            "mix": amount * 40.0,
            "level": 0.0,
        }
    return {}


def blank_voice_fx() -> dict[str, dict[str, Any]]:
    return {
        block.key: {"on": False, **{param.key: param.default for param in block.params}}
        for block in VOICE_FX
    }


def sanitize_voice_fx(
    raw: object,
    legacy_on: bool = False,
    legacy_amount: object = 70,
) -> dict[str, dict[str, Any]]:
    """Opcje bloków. Stary przełącznik modulacji włącza bramkę, kompresor, limiter i saturację."""
    base = blank_voice_fx()
    incoming = raw if isinstance(raw, dict) else {}
    if not incoming and legacy_on:
        amount = clamp_radio_amount(legacy_amount) * 100.0
        for key in ("gate", "crisp", "comp", "deess", "limit", "sat"):
            base[key]["on"] = True
            base[key].update(_legacy_fx_amount(key, amount))
        return base
    for block in VOICE_FX:
        item = incoming.get(block.key)
        if not isinstance(item, dict):
            continue
        state = base[block.key]
        state["on"] = bool(item.get("on"))
        if "value" in item and not any(param.key in item for param in block.params):
            try:
                old = float(item["value"])
            except (TypeError, ValueError):
                old = float("nan")
            if old == old:
                state.update(_legacy_fx_amount(block.key, old))
        for param in block.params:
            if param.key in item:
                state[param.key] = _clamp_param(param, item.get(param.key))
            else:
                state[param.key] = _clamp_param(param, state[param.key])
    return base


def voice_fx_enabled(fx: dict[str, dict[str, Any]]) -> bool:
    return any(bool(item.get("on")) for item in fx.values())


def _fx_norm(param: FxParam, value: float) -> float:
    span = param.hi - param.lo
    if span <= 0:
        return 0.0
    return max(0.0, min(1.0, (value - param.lo) / span))


def voice_fx_controls(fx: dict[str, dict[str, Any]]) -> dict[str, float]:
    controls: dict[str, float] = {}
    for block in VOICE_FX:
        item = fx[block.key]
        controls[block.on_port] = 1.0 if item.get("on") else 0.0
        for param in block.params:
            controls[param.port] = _fx_norm(param, float(item[param.key]))
    return controls


def format_fx_value(param: FxParam, value: float) -> str:
    if param.kind == "db":
        return _signed(value, 0 if param.step >= 1 else 1) + " dB"
    if param.kind == "ms":
        return f"{value:.0f} ms"
    if param.kind == "sec":
        return f"{value:.1f} s"
    if param.kind == "ratio":
        return f"{value:.1f}:1"
    if param.kind == "pct":
        return f"{value:.0f}%"
    if param.kind == "st":
        return _signed(value, 0) + " st"
    if param.kind == "hz":
        if value >= 1000:
            text = f"{value / 1000:.1f}"
            if text.endswith(".0"):
                text = text[:-2]
            return text + " kHz"
        return f"{value:.0f} Hz"
    if param.kind == "ten":
        return f"{value:.1f}"
    if param.kind == "note":
        index = int(round(value)) % 12
        return _NOTE_NAMES[index]
    if param.kind == "scale":
        index = int(round(max(0.0, min(2.0, value))))
        return _SCALE_NAMES[index]
    if param.kind == "harm":
        step = int(round(value))
        return _HARM_NAMES.get(step, _signed(float(step), 0))
    return f"{value:.1f}"


def _signed(value: float, digits: int) -> str:
    text = f"{value:.{digits}f}"
    if float(text) > 0:
        text = "+" + text
    return text.replace("-", "−")


def render_chain_conf(
    *,
    description: str,
    channels: int,
    position: list[str],
    capture: dict[str, object],
    playback: dict[str, object],
    gains: list[float],
    effects: Optional[dict[str, float]] = None,
) -> str:
    """Konfiguracja jednego łańcucha. Składnia jak w filtrach PipeWire."""
    nodes: list[str] = []
    links: list[str] = []
    names: list[str] = []
    for index, band in enumerate(BANDS):
        key, _label, freq, kind, q = band
        names.append(key)
        nodes.append(
            "\n".join(
                [
                    "                    {",
                    "                        type = builtin",
                    f"                        name = {key}",
                    f"                        label = {kind}",
                    "                        control = { "
                    f'"Freq" = {freq:.1f} "Q" = {q:.3f} "Gain" = {gains[index]:.2f} '
                    "}",
                    "                    }",
                ]
            )
        )
    for left, right in zip(names, names[1:]):
        links.append(
            f'                    {{ output = "{left}:Out" input = "{right}:In" }}'
        )
    if effects and names:
        bits = " ".join(f'"{port}" = {value:.3f}' for port, value in effects.items())
        nodes.append(
            "\n".join(
                [
                    "                    {",
                    "                        type = ladspa",
                    "                        name = radio",
                    '                        plugin = "focusrite_radio_voice"',
                    "                        label = radio_voice",
                    "                        control = { " + bits + " }",
                    "                    }",
                ]
            )
        )
        links.append(
            f'                    {{ output = "{names[-1]}:Out" input = "radio:Input" }}'
        )
    return (
        "context.properties = {\n"
        "    log.level = 2\n"
        "}\n"
        "context.spa-libs = {\n"
        "    audio.convert.* = audioconvert/libspa-audioconvert\n"
        "    support.*       = support/libspa-support\n"
        "    filter.graph.plugin.builtin = filter-graph/libspa-filter-graph-plugin-builtin\n"
        "    filter.graph.plugin.ladspa = filter-graph/libspa-filter-graph-plugin-ladspa\n"
        "    filter.graph = filter-graph/libspa-filter-graph\n"
        "}\n"
        "context.modules = [\n"
        "    { name = libpipewire-module-rt\n"
        "        args = { }\n"
        "        flags = [ ifexists nofail ]\n"
        "    }\n"
        "    { name = libpipewire-module-protocol-native }\n"
        "    { name = libpipewire-module-client-node }\n"
        "    { name = libpipewire-module-adapter }\n"
        "    { name = libpipewire-module-filter-chain\n"
        "        args = {\n"
        f'            node.description = "{description}"\n'
        f'            media.name = "{description}"\n'
        "            filter.graph = {\n"
        "                nodes = [\n"
        + "\n".join(nodes)
        + "\n                ]\n"
        "                links = [\n"
        + "\n".join(links)
        + "\n                ]\n"
        "            }\n"
        f"            audio.channels = {channels}\n"
        f"            audio.position = [ {' '.join(position)} ]\n"
        "            capture.props = {\n"
        + _props(capture)
        + "            }\n"
        "            playback.props = {\n"
        + _props(playback)
        + "            }\n"
        "        }\n"
        "    }\n"
        "]\n"
    )


def _props(values: dict[str, object]) -> str:
    lines: list[str] = []
    for key, value in values.items():
        if isinstance(value, bool):
            rendered = "true" if value else "false"
        elif isinstance(value, list):
            rendered = "[ " + " ".join(str(item) for item in value) + " ]"
        else:
            rendered = f'"{value}"'
        lines.append(f"                {key} = {rendered}\n")
    return "".join(lines)


def _run(args: list[str], timeout: float = 3.0) -> tuple[int, str, str]:
    try:
        result = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, "", str(exc)
    return result.returncode, result.stdout, result.stderr


def _pactl_json(args: list[str]) -> Any:
    code, out, _err = _run(["pactl", "-f", "json", *args], timeout=4.0)
    if code != 0 or not out.strip():
        return None
    try:
        return json.loads(out)
    except json.JSONDecodeError:
        return None


def _pw_nodes() -> list[dict[str, Any]]:
    code, out, _err = _run(["pw-dump"], timeout=4.0)
    if code != 0 or not out.strip():
        return []
    try:
        data = json.loads(out)
    except json.JSONDecodeError:
        return []
    return data if isinstance(data, list) else []


def _node_id_with_gain(name: str) -> Optional[int]:
    for node in _pw_nodes():
        if node.get("type") != "PipeWire:Interface:Node":
            continue
        info = node.get("info") or {}
        if (info.get("props") or {}).get("node.name") != name:
            continue
        for props in (info.get("params") or {}).get("Props") or []:
            params = props.get("params") if isinstance(props, dict) else None
            if isinstance(params, list) and any(
                isinstance(item, str) and item.endswith(":Gain") for item in params
            ):
                return int(node["id"])
    return None


def _scarlett_names() -> tuple[Optional[str], Optional[str]]:
    sink_name: Optional[str] = None
    source_name: Optional[str] = None
    for sink in _pactl_json(["list", "sinks"]) or []:
        if not isinstance(sink, dict):
            continue
        name = str(sink.get("name") or "")
        desc = str(sink.get("description") or "")
        if any(token in name or token in desc for token in ("Focusrite", "Scarlett")):
            sink_name = name
            break
    for source in _pactl_json(["list", "sources"]) or []:
        if not isinstance(source, dict):
            continue
        name = str(source.get("name") or "")
        if "monitor" in name or name.startswith("focusrite."):
            continue
        if "Focusrite" in name or "Scarlett" in name:
            source_name = name
            break
    return sink_name, source_name


@dataclass
class _Chain:
    kind: str
    capture_name: str
    conf_name: str
    proc: Optional[subprocess.Popen[str]] = None
    node_id: Optional[int] = None
    log: Any = None

    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def stop(self) -> None:
        proc = self.proc
        self.proc = None
        self.node_id = None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=1.5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        log = self.log
        self.log = None
        if log is not None:
            try:
                log.close()
            except Exception:
                pass

    def start(self, conf_text: str) -> bool:
        self.stop()
        directory = _conf_dir()
        path = os.path.join(directory, self.conf_name)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(conf_text)
        log_path = os.path.join(directory, f"{self.kind}.log")
        self.log = open(log_path, "w", encoding="utf-8")
        env = os.environ.copy()
        plugin_dir = _radio_plugin_dir()
        previous = env.get("LADSPA_PATH", "/usr/lib/ladspa:/usr/lib64/ladspa")
        env["LADSPA_PATH"] = plugin_dir + ":" + previous
        try:
            self.proc = subprocess.Popen(
                ["pipewire", "-c", path],
                stdout=self.log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                env=env,
            )
        except OSError:
            self.stop()
            return False
        deadline = time.time() + 2.5
        while time.time() < deadline:
            if self.proc.poll() is not None:
                break
            self.node_id = _node_id_with_gain(self.capture_name)
            if self.node_id is not None:
                return True
            time.sleep(0.1)
        self.stop()
        return False

    def set_gains(
        self, gains: list[float], effects: Optional[dict[str, float]] = None
    ) -> bool:
        if self.node_id is None or not self.alive():
            return False
        parts = [
            f'"{BANDS[index][0]}:Gain" {gains[index]:.2f}'
            for index in range(len(BANDS))
        ]
        if effects:
            for port, value in effects.items():
                parts.append(f'"radio:{port}" {value:.3f}')
        code, _out, _err = _run(
            [
                "pw-cli",
                "set-param",
                str(self.node_id),
                "Props",
                "{ params = [ " + " ".join(parts) + " ] }",
            ]
        )
        if code != 0:
            self.node_id = _node_id_with_gain(self.capture_name)
            return False
        return True


def _conf_dir() -> str:
    base = os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config"))
    path = os.path.join(base, "focusrite-monitor", "chains")
    os.makedirs(path, exist_ok=True)
    return path


def _radio_plugin_dir() -> str:
    path = os.path.join(_conf_dir(), "ladspa")
    os.makedirs(path, exist_ok=True)
    return path


def _radio_source() -> str:
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "dsp", "radio_voice.c")


def ensure_radio_plugin() -> bool:
    """Zbuduj wtyczkę LADSPA, gdy brakuje pliku albo źródło jest nowsze."""
    source = _radio_source()
    target = os.path.join(_radio_plugin_dir(), "focusrite_radio_voice.so")
    if not os.path.isfile(source):
        return False
    if os.path.isfile(target) and os.path.getmtime(target) >= os.path.getmtime(source):
        return True
    cmd = ["gcc", "-shared", "-fPIC", "-O2", "-DHAVE_RNNOISE", "-o", target, source, "-lm", "-lrnnoise"]
    code, _out, _err = _run(cmd, timeout=20.0)
    if code != 0 or not os.path.isfile(target):
        cmd = ["gcc", "-shared", "-fPIC", "-O2", "-o", target, source, "-lm"]
        code, _out, _err = _run(cmd, timeout=20.0)
    return code == 0 and os.path.isfile(target)


class Equalizers:
    """Dwa korektory: głos na wyjściu i dźwięk programów w słuchawkach."""

    def __init__(self) -> None:
        self.voice_gains = sanitize_gains([])
        self.pc_gains = sanitize_gains([])
        self.voice_on = False
        self.voice_fx = blank_voice_fx()
        self._voice_fx_active = False
        self.radio_build_failed = False
        self.hear_on = False
        self._hear_module: Optional[str] = None
        self._hear_source = ""
        self._live: Any = None
        self._mic_muted = False
        self.pc_on = False
        self.last_error = ""
        self._voice = _Chain("voice", "focusrite.voice-eq.in", "voice-eq.conf")
        self._pc = _Chain("pc", "focusrite.pc-eq", "pc-eq.conf")
        self._voice_modules: list[str] = []
        self._saved_source: Optional[str] = None
        self._saved_sink: Optional[str] = None
        self._moved_sources: dict[int, str] = {}
        self._moved_sinks: dict[int, str] = {}
        self._source_name: Optional[str] = None
        self._sink_name: Optional[str] = None
        self._retry_at = 0.0

    def shutdown(self) -> None:
        self.stop_hear()
        self._set_voice(False, self.voice_gains, live=None, mic_muted=False)
        self._set_pc(False, self.pc_gains)

    def set_voice(
        self,
        on: bool,
        gains: list[float],
        live: Any,
        mic_muted: bool,
        fx: Optional[dict[str, Any]] = None,
    ) -> bool:
        self.voice_gains = sanitize_gains(gains)
        if fx is not None:
            self.voice_fx = sanitize_voice_fx(fx)
        self._live = live
        self._mic_muted = mic_muted
        ok = self._set_voice(on, self.voice_gains, live=live, mic_muted=mic_muted)
        if not ok:
            self.voice_on = False
        return ok

    def set_pc(self, on: bool, gains: list[float]) -> bool:
        self.pc_gains = sanitize_gains(gains)
        ok = self._set_pc(on, self.pc_gains)
        if not ok:
            self.pc_on = False
        return ok

    def update_voice_gains(self, gains: list[float]) -> None:
        self.voice_gains = sanitize_gains(gains)
        if self.voice_on:
            effects = voice_fx_controls(self.voice_fx) if self._voice_fx_active else None
            self._voice.set_gains(self.voice_gains, effects)

    def update_voice_fx(self, fx: dict[str, Any]) -> None:
        self.voice_fx = sanitize_voice_fx(fx)
        if not self.voice_on:
            return
        want = voice_fx_enabled(self.voice_fx)
        if self._voice_fx_active == want:
            if want:
                self._voice.set_gains(self.voice_gains, voice_fx_controls(self.voice_fx))
            return
        self._set_voice(
            True, self.voice_gains, live=self._live, mic_muted=self._mic_muted
        )

    def update_pc_gains(self, gains: list[float]) -> None:
        self.pc_gains = sanitize_gains(gains)
        if self.pc_on:
            self._pc.set_gains(self.pc_gains)

    def prepare_for_live(self, live: Any) -> None:
        """Oddaj domyślne wejście i wskaż mikrofon korektora, zanim graf live powstanie."""
        if not self.voice_on or not self._voice.alive():
            return
        self._restore_sources()
        self._unload_voice_mix()
        live.mic_override = _voice_eq_ports()

    def maintain(self, live: Any, mic_muted: bool) -> None:
        now = time.monotonic()
        if self.voice_on and not self._voice.alive():
            if now >= self._retry_at and not self._set_voice(
                True, self.voice_gains, live=live, mic_muted=mic_muted
            ):
                self._retry_at = now + 5.0
        elif self.voice_on:
            self._route_voice(live, mic_muted)
        if self.pc_on and not self._pc.alive():
            if now >= self._retry_at and not self._set_pc(True, self.pc_gains):
                self._retry_at = now + 5.0
        elif self.pc_on:
            self._move_program_playback()
        self._maintain_hear()

    def _set_voice(self, on: bool, gains: list[float], live: Any, mic_muted: bool) -> bool:
        self.last_error = ""
        if not on:
            self.voice_on = False
            self._voice_fx_active = False
            if live is not None:
                live.mic_override = None
                if getattr(live, "active", False):
                    live.ensure_input_links()
                    live.apply_volumes()
            self._restore_sources()
            self._unload_voice_mix()
            self._voice.stop()
            return True
        sink, source = _scarlett_names()
        self._sink_name = sink
        self._source_name = source
        if not source:
            self.last_error = "Nie widzę wejścia Scarlett."
            return False
        effects_on = voice_fx_enabled(self.voice_fx)
        self.radio_build_failed = False
        if effects_on and not ensure_radio_plugin():
            self.last_error = "Nie zbudowałem efektów głosu. Potrzebny jest gcc."
            self.radio_build_failed = True
            effects_on = False

        def voice_conf(use_effects: bool) -> str:
            return render_chain_conf(
                description="Glos efekty" if use_effects else "Glos EQ",
                channels=1,
                position=["MONO"],
                capture={
                    "node.name": "focusrite.voice-eq.in",
                    "node.passive": True,
                    "target.object": source,
                    "audio.position": ["AUX4"],
                    "stream.dont-remix": True,
                },
                playback={
                    "node.name": "focusrite.voice-eq",
                    "node.description": "Glos efekty" if use_effects else "Glos EQ",
                    "media.class": "Audio/Source",
                    "audio.position": ["MONO"],
                },
                gains=gains,
                effects=voice_fx_controls(self.voice_fx) if use_effects else None,
            )

        if self._voice.alive() and self._voice_fx_active != effects_on:
            self._voice.stop()
        started = self._voice.alive() or self._voice.start(voice_conf(effects_on))
        if not started and effects_on:
            self.last_error = "PipeWire nie uruchomił efektów. Zostaje sam korektor."
            self.radio_build_failed = True
            effects_on = False
            started = self._voice.start(voice_conf(False))
        if not started:
            self.last_error = "PipeWire nie uruchomił korektora głosu."
            self._voice_fx_active = False
            return False
        self._voice_fx_active = effects_on
        self._voice.set_gains(
            gains, voice_fx_controls(self.voice_fx) if effects_on else None
        )
        self.voice_on = True
        self._route_voice(live, mic_muted)
        return True

    def hear_source_name(self, live: Any) -> str:
        """Źródło, którego naprawdę słuchają Discord i Second Life."""
        if live is not None and getattr(live, "active", False):
            return "focusrite.live.mic"
        if self.voice_on:
            return "focusrite.voice-out"
        for source in _pactl_json(["list", "sources"]) or []:
            if not isinstance(source, dict):
                continue
            if str(source.get("name") or "") == "scarlett-discord-mic":
                return "scarlett-discord-mic"
        _sink, source_name = _scarlett_names()
        return source_name or ""

    def start_hear(self, live: Any) -> tuple[bool, str]:
        """Puszcza w słuchawki ten sam głos, który idzie do innych."""
        self._live = live
        source_name = self.hear_source_name(live)
        sink, _source = _scarlett_names()
        if not source_name or not sink or sink.startswith("focusrite."):
            self.stop_hear()
            return False, "Nie widzę mikrofonu albo słuchawek Scarlett."
        self.stop_hear()
        code, out, _err = _run(
            [
                "pactl",
                "load-module",
                "module-loopback",
                f"source={source_name}",
                f"sink={sink}",
                "latency_msec=40",
                "source_dont_move=true",
                "sink_dont_move=true",
                "sink_input_properties=media.name=focusrite.hear",
            ],
            timeout=5.0,
        )
        module = out.strip().splitlines()[-1].strip() if out.strip() else ""
        if code != 0 or not module.isdigit():
            return False, "Nie udało się puścić odsłuchu w słuchawkach."
        self._hear_module = module
        self._hear_source = source_name
        self.hear_on = True
        return True, ""

    def stop_hear(self) -> None:
        module = self._hear_module
        self._hear_module = None
        self._hear_source = ""
        self.hear_on = False
        if module:
            _run(["pactl", "unload-module", module])

    def _hear_module_alive(self) -> bool:
        if not self._hear_module:
            return False
        code, out, _err = _run(["pactl", "list", "short", "modules"])
        if code != 0:
            return False
        prefix = self._hear_module + "\t"
        return any(line.startswith(prefix) for line in out.splitlines())

    def _maintain_hear(self) -> None:
        if not self.hear_on:
            return
        want = self.hear_source_name(self._live)
        if self._hear_module_alive() and want == self._hear_source:
            return
        ok, _message = self.start_hear(self._live)
        if not ok:
            self.hear_on = False

    def _route_voice(self, live: Any, mic_muted: bool) -> None:
        live_on = bool(live is not None and getattr(live, "active", False))
        if live_on:
            self._restore_sources()
            self._unload_voice_mix()
            live.mic_override = _voice_eq_ports()
            live.ensure_input_links()
            live.apply_volumes()
            return
        if live is not None:
            live.mic_override = None
            if getattr(live, "active", False):
                live.ensure_input_links()
        self._ensure_voice_mix()
        self._link_voice_mix(mic_muted)
        self._move_voice_apps()

    def _ensure_voice_mix(self) -> None:
        have_mix = False
        have_out = False
        for source in _pactl_json(["list", "sources"]) or []:
            if not isinstance(source, dict):
                continue
            name = str(source.get("name") or "")
            if name == "focusrite.voice-mix.monitor":
                have_mix = True
            if name == "focusrite.voice-out":
                have_out = True
        if not have_mix:
            code, out, _err = _run(
                [
                    "pactl",
                    "load-module",
                    "module-null-sink",
                    "sink_name=focusrite.voice-mix",
                    "sink_properties=device.description=VoiceMix",
                ],
                timeout=5.0,
            )
            if code == 0 and out.strip():
                self._voice_modules.append(out.strip().splitlines()[-1])
        if not have_out:
            code, out, _err = _run(
                [
                    "pactl",
                    "load-module",
                    "module-remap-source",
                    "source_name=focusrite.voice-out",
                    "master=focusrite.voice-mix.monitor",
                    "channels=2",
                    "channel_map=front-left,front-right",
                    "source_properties=device.description=Glos-po-korektorze",
                ],
                timeout=5.0,
            )
            if code == 0 and out.strip():
                self._voice_modules.append(out.strip().splitlines()[-1])

    def _link_voice_mix(self, mic_muted: bool) -> None:
        source = self._source_name
        if not source:
            _sink, source = _scarlett_names()
            self._source_name = source
        if not source:
            return
        links = [
            (f"{source}:capture_AUX2", "focusrite.voice-mix:playback_FL"),
            (f"{source}:capture_AUX3", "focusrite.voice-mix:playback_FR"),
        ]
        mic = [
            ("focusrite.voice-eq:capture_MONO", "focusrite.voice-mix:playback_FL"),
            ("focusrite.voice-eq:capture_MONO", "focusrite.voice-mix:playback_FR"),
        ]
        if mic_muted:
            for pair in mic:
                _run(["pw-link", "-d", *pair])
        else:
            links.extend(mic)
        for src, dst in links:
            _run(["pw-link", src, dst])

    def _takes_default_source(self, current: str) -> bool:
        if not current or current == "focusrite.voice-out":
            return True
        if current in {"scarlett-discord-mic", self._source_name}:
            return True
        return False

    def _move_voice_apps(self) -> None:
        info = _pactl_json(["info"]) or {}
        current = str(info.get("default_source_name") or "")
        if self._takes_default_source(current):
            if self._saved_source is None and current and current != "focusrite.voice-out":
                self._saved_source = current
            if current != "focusrite.voice-out":
                _run(["pactl", "set-default-source", "focusrite.voice-out"])
        sources = {
            item.get("index"): item.get("name")
            for item in (_pactl_json(["list", "sources"]) or [])
            if isinstance(item, dict)
        }
        for output in _pactl_json(["list", "source-outputs"]) or []:
            if not isinstance(output, dict):
                continue
            props = output.get("properties") or {}
            blob = " ".join(
                str(props.get(key) or "")
                for key in (
                    "application.name",
                    "application.process.binary",
                    "media.name",
                    "node.name",
                )
            ).lower()
            if "focusrite." in blob:
                continue
            if not any(token in blob for token in VOICE_APPS):
                continue
            index = output.get("index")
            if index is None:
                continue
            index = int(index)
            source_name = str(sources.get(output.get("source")) or "")
            if source_name == "focusrite.voice-out":
                continue
            if index not in self._moved_sources and source_name:
                self._moved_sources[index] = source_name
            _run(["pactl", "move-source-output", str(index), "focusrite.voice-out"])

    def _restore_sources(self) -> None:
        for index, source in list(self._moved_sources.items()):
            if source and source != "focusrite.voice-out":
                _run(["pactl", "move-source-output", str(index), source])
        self._moved_sources.clear()
        saved = self._saved_source
        self._saved_source = None
        if saved and saved != "focusrite.voice-out":
            _run(["pactl", "set-default-source", saved])

    def _unload_voice_mix(self) -> None:
        for module_id in reversed(self._voice_modules):
            _run(["pactl", "unload-module", module_id])
        self._voice_modules.clear()
        code, out, _err = _run(["pactl", "list", "short", "modules"])
        if code != 0:
            return
        for line in out.splitlines():
            parts = line.split("\t")
            if len(parts) < 2:
                continue
            blob = "\t".join(parts[1:])
            if "focusrite.voice-mix" in blob or "focusrite.voice-out" in blob:
                _run(["pactl", "unload-module", parts[0]])

    def _set_pc(self, on: bool, gains: list[float]) -> bool:
        self.last_error = ""
        if not on:
            self.pc_on = False
            self._restore_playback()
            self._pc.stop()
            return True
        sink, _source = _scarlett_names()
        self._sink_name = sink
        if not sink:
            self.last_error = "Nie widzę wyjścia Scarlett."
            return False
        if not self._pc.alive() and not self._pc.start(
            render_chain_conf(
                description="Komputer EQ",
                channels=2,
                position=["FL", "FR"],
                capture={
                    "node.name": "focusrite.pc-eq",
                    "node.description": "Komputer po korektorze",
                    "media.class": "Audio/Sink",
                    "audio.position": ["FL", "FR"],
                },
                playback={
                    "node.name": "focusrite.pc-eq.out",
                    "node.passive": True,
                    "target.object": sink,
                    "audio.position": ["FL", "FR"],
                    "stream.dont-remix": True,
                },
                gains=gains,
            )
        ):
            self.last_error = "PipeWire nie uruchomił korektora komputera."
            return False
        self._pc.set_gains(gains)
        self.pc_on = True
        info = _pactl_json(["info"]) or {}
        current = str(info.get("default_sink_name") or "")
        if self._saved_sink is None and current and current != "focusrite.pc-eq":
            self._saved_sink = current
        if current != "focusrite.pc-eq":
            _run(["pactl", "set-default-sink", "focusrite.pc-eq"])
        self._move_program_playback()
        return True

    def _move_program_playback(self) -> None:
        sink = self._sink_name
        if not sink:
            sink, _source = _scarlett_names()
            self._sink_name = sink
        if not sink:
            return
        sinks = {
            item.get("index"): item.get("name")
            for item in (_pactl_json(["list", "sinks"]) or [])
            if isinstance(item, dict)
        }
        for stream in _pactl_json(["list", "sink-inputs"]) or []:
            if not isinstance(stream, dict):
                continue
            if sinks.get(stream.get("sink")) != sink:
                continue
            props = stream.get("properties") or {}
            blob = " ".join(
                str(props.get(key) or "")
                for key in (
                    "node.name",
                    "application.name",
                    "media.name",
                    "application.process.binary",
                )
            )
            if (
                "focusrite.pc-eq" in blob
                or "focusrite.voice" in blob
                or "focusrite.hear" in blob
            ):
                continue
            index = stream.get("index")
            if index is None:
                continue
            index = int(index)
            if index not in self._moved_sinks:
                self._moved_sinks[index] = sink
            _run(["pactl", "move-sink-input", str(index), "focusrite.pc-eq"])

    def _restore_playback(self) -> None:
        for index, sink in list(self._moved_sinks.items()):
            if sink and sink != "focusrite.pc-eq":
                _run(["pactl", "move-sink-input", str(index), sink])
        self._moved_sinks.clear()
        saved = self._saved_sink
        self._saved_sink = None
        if saved and saved != "focusrite.pc-eq":
            _run(["pactl", "set-default-sink", saved])


def _selftest() -> None:
    gains = sanitize_gains([1, "2.5", 40, None, float("nan"), -20, 9])
    if gains[:7] != [1.0, 2.5, 12.0, 0.0, 0.0, -12.0, 9.0] or len(gains) != len(BANDS):
        raise SystemExit(f"gains {gains}")
    legacy = gains_for_bands([3.0, 2.0, 1.0, 0.0, 4.0, 5.0])
    by_freq = {band[2]: legacy[index] for index, band in enumerate(BANDS)}
    if by_freq.get(100.0) != 3.0 or by_freq.get(10000.0) != 5.0 or by_freq.get(40.0) != 0.0:
        raise SystemExit(f"legacy {legacy}")
    for title, _note, curve in EQ_PRESETS:
        if len(curve) != len(BANDS) or builtin_eq_gains(title.swapcase()) != list(curve):
            raise SystemExit(f"preset {title}")
    stored, kind = store_eq_user_preset([], "Wieczór", [1, 2])
    stored, kind = store_eq_user_preset(stored, "wieczór", [3])
    if kind != "replaced" or load_eq_user_presets(stored)[0]["gains"][0] != 3.0:
        raise SystemExit(f"user preset {stored}")
    if load_eq_user_presets([{"name": "Rock", "gains": [9] * 12}]):
        raise SystemExit("builtin shadowed")
    if delete_eq_user_preset(stored, "Wieczór"):
        raise SystemExit("delete")
    text = render_chain_conf(
        description="Glos EQ",
        channels=1,
        position=["MONO"],
        capture={
            "node.name": "focusrite.voice-eq.in",
            "node.passive": True,
            "audio.position": ["AUX4"],
        },
        playback={"node.name": "focusrite.voice-eq", "media.class": "Audio/Source"},
        gains=gains,
    )
    if "bq_lowshelf" not in text or "AUX4" not in text or '"Gain" = 2.50' not in text:
        raise SystemExit("conf missing bands")
    if "radio_voice" in text or text.count("output =") != len(BANDS) - 1:
        raise SystemExit("conf links")
    fx = sanitize_voice_fx(
        {"pitch": {"on": True, "value": 3}, "gate": {"on": True, "value": 60}}
    )
    if fx["pitch"]["interval"] != -3.0 or fx["gate"]["threshold"] != -36.0:
        raise SystemExit(f"migrated fx {fx['pitch']} {fx['gate']}")
    fresh = sanitize_voice_fx({"reverb": {"on": True, "mix": 40, "decay": 99}})
    if not fresh["reverb"]["on"] or fresh["reverb"]["mix"] != 40.0 or fresh["reverb"]["decay"] != 6.0:
        raise SystemExit(f"fresh fx {fresh['reverb']}")
    radio = render_chain_conf(
        description="Glos efekty",
        channels=1,
        position=["MONO"],
        capture={"node.name": "focusrite.voice-eq.in", "node.passive": True},
        playback={"node.name": "focusrite.voice-eq", "media.class": "Audio/Source"},
        gains=gains,
        effects=voice_fx_controls(fx),
    )
    if "focusrite_radio_voice" not in radio or '"PitchInt" = 0.375' not in radio:
        raise SystemExit("radio conf")
    if '"PitchOn" = 1.000' not in radio or '"GateThr" = 0.600' not in radio:
        raise SystemExit("radio ports")
    if '"GateOn" = 1.000' not in radio or '"RevOn" = 0.000' not in radio:
        raise SystemExit("radio enable")
    if radio.count("output =") != len(BANDS):
        raise SystemExit("radio links")
    legacy_fx = sanitize_voice_fx(None, legacy_on=True, legacy_amount=70)
    if not legacy_fx["comp"]["on"] or legacy_fx["pitch"]["on"]:
        raise SystemExit(f"legacy fx {legacy_fx}")
    if abs(legacy_fx["comp"]["threshold"] + 25.0) > 0.05 or abs(legacy_fx["comp"]["level"] - 7.6) > 0.05:
        raise SystemExit(f"legacy comp {legacy_fx['comp']}")
    if abs(legacy_fx["sat"]["drive"] - 7.0) > 0.05:
        raise SystemExit(f"legacy sat {legacy_fx['sat']}")
    pitch = next(block for block in VOICE_FX if block.key == "pitch")
    if format_fx_value(pitch.params[0], -3) != "−3 st":
        raise SystemExit("format")
    if "CrispOn" not in radio or '"GateHold" = ' not in radio:
        raise SystemExit("crisp ports")
    if "DeessOn" not in radio or "TuneOn" not in radio:
        raise SystemExit("deess tune ports")
    if "EchoOn" not in radio or "HarmOn" not in radio:
        raise SystemExit("echo harm ports")
    deess = next(block for block in VOICE_FX if block.key == "deess")
    if format_fx_value(deess.params[2], 6500) != "6.5 kHz":
        raise SystemExit("deess format")
    if format_fx_value(next(b for b in VOICE_FX if b.key == "tune").params[2], 0) != "C":
        raise SystemExit("note format")
    if format_fx_value(next(b for b in VOICE_FX if b.key == "harm").params[2], 2) != "+tercja":
        raise SystemExit("harm format")
    if clamp_radio_amount(70) != 0.7 or clamp_radio_amount(1.4) != 1.0 or clamp_radio_amount("no") != 0.7:
        raise SystemExit("amount")
    print("OK")


if __name__ == "__main__":
    _selftest()
