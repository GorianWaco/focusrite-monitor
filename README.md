# Focusrite Monitor

Sterowanie **głośnością odsłuchu** na Focusrite Scarlett 8i6 (Linux).

- Osobne suwaki **Mic 1** i **Mic 2** (oba uszy)
- Suwaki **kanału 3** (tylko lewy) i **kanału 4** (tylko prawy) — np. Helix
- Ikona w **trayu** (panel GNOME z Tray Icons Reloaded)
- Direct monitoring w hardware (ALSA scarlett2) — **bez latencji** PipeWire

## Instalacja

### Szybka (zalecana) — katalog użytkownika

```bash
cd ~/Projekty/focusrite-monitor
./install.sh
```

Instaluje do `~/.local`:

| Co | Gdzie |
|----|--------|
| Program | `~/.local/share/focusrite-monitor/` |
| Komenda | `focusrite-monitor` (`~/.local/bin/`) |
| Menu | Focusrite Monitor |
| Ikona | hicolor theme |

### Systemowo (dla wszystkich użytkowników)

```bash
sudo ./install.sh --system
```

### Pakiet Arch / CachyOS

```bash
cd packaging
makepkg -si
```

### Odinstalowanie

```bash
./uninstall.sh              # użytkownik
sudo ./uninstall.sh --system  # system
# albo: sudo pacman -R focusrite-monitor
```

## Uruchomienie

```bash
focusrite-monitor
```

Albo z menu aplikacji: **Focusrite Monitor**.

Po starcie ikona powinna pojawić się w panelu (Tray Icons Reloaded). Zamknięcie okna chowa do traya — pełne wyjście: tray → **Zakończ**.

## Wymagania

```bash
sudo pacman -S python-gobject gtk4 libadwaita gtk3 alsa-utils
```

Tray: helper GTK3 (`tray_helper.py`) + **Tray Icons: Reloaded**.

## Sterowanie

### Okno

| Element | Opis |
|--------|------|
| **Mic 1 / Mic 2** | Poziom w miksie monitora (Mix A/B Input 01/02), oba uszy |
| **Kanał 3 · lewy** | IN3 → tylko lewe ucho |
| **Kanał 4 · prawy** | IN4 → tylko prawe ucho |
| Źródło `← Analogue N` | Aktualne routowanie Mixer Input |
| **Odsłuch z komputera** | PCM 1/2 w miksie |
| **Słuchawki 1** | Master Headphones |
| Przycisk minimalizacji | Schowaj do traya |
| ✕ zamknięcie okna | Też chowa do traya (nie kończy programu) |

### Tray

| Akcja | Efekt |
|--------|--------|
| LPM | Pokaż / ukryj okno |
| PPM (menu) | Mute Mic 1 / Mic 2, Zakończ |
| Scroll | Głośność Mic 1 |

**Gain wejścia** nadal ustawiasz pokrętłem na Scarlett.

## Mapowanie ALSA (8i6)

| UI | Kontrole |
|----|----------|
| Mic 1 | `Mix A/B Input 01` ← `Mixer Input 01` = Analogue 1 |
| Mic 2 | `Mix A/B Input 02` ← `Mixer Input 02` = Analogue 2 |
| Kanał 3 L | `Mix A Input 03` ← `Mixer Input 03` = Analogue 3 (`Mix B Input 03` = 0) |
| Kanał 4 R | `Mix B Input 06` ← `Mixer Input 06` = Analogue 4 (`Mix A Input 06` = 0) |
| PC | `Mix A/B Input 04–05` (PCM 1/2) |
| Słuchawki | `Line 01/02 (Headphones 1)` |

## CLI

```bash
amixer -c USB sset 'Mix A Input 01' 50%
amixer -c USB sset 'Mix B Input 01' 50%
```
