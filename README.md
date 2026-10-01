# Focusrite Monitor

Sterowanie **głośnością odsłuchu** na Focusrite Scarlett 8i6 (Linux).

- Osobne suwaki **Mic 1** i **Mic 2** (oba uszy)
- Suwaki **kanału 3** (tylko lewy) i **kanału 4** (tylko prawy) — np. Helix
- **Transmisja na żywo** — gitara z IN3/IN4 + podkład (Brave itd.) jako mikrofon w Discord / Second Life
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
sudo pacman -S python-gobject gtk4 libadwaita gtk3 alsa-utils pipewire-pulse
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
| **Transmisja na Discord / Second Life** | Wirtualny mikrofon `Gitara+podklad` |
| Przycisk minimalizacji | Schowaj do traya |
| ✕ zamknięcie okna | Też chowa do traya (nie kończy programu) |

### Tray

| Akcja | Efekt |
|--------|--------|
| LPM | Pokaż / ukryj okno |
| PPM (menu) | Mute Mic 1 / Mic 2, transmisja na żywo, Zakończ |
| Scroll | Głośność Mic 1 |

**Gain wejścia** nadal ustawiasz pokrętłem na Scarlett.

## Gitara na Discordzie (wejścia 3 i 4)

Discord na Linuksie nagrywa **tylko kanały USB 1 i 2** (AUX0/AUX1). Surowe IN3/IN4 są na kanałach 3/4 — Discord ich nie widzi.

Program (odpowiednik Focusrite Control) wkłada gitarę do miksu USB:

- Mix C = Analog 3 (lewy) + Analog 1 (mikrofon, gdy włączony)
- Mix D = Analog 4 (prawy) + Analog 1
- **PCM 01 = Mix C**, **PCM 02 = Mix D**
- bez powrotu dźwięku z komputera (żeby nie było pętli)

To działa **zawsze**, nawet z wyłączoną „Transmisją na żywo”. Mikrofon (IN1) musi być w Mix C/D — skrypt `scarlett-discord-mic` (usługa użytkownika) wstawia go tam i wystawia stereo **`Scarlett Discord (mic)`**, żeby Discord nie zgniatał 10 kanałów USB do ciszy.

W Discordzie urządzenie wejściowe = **Scarlett Discord (mic)** albo **Scarlett 8i6**. Wyłącz Krisp / tłumienie szumów — inaczej gitara znika jako szum.

Suche IN3/IN4 zostają na PCM 03/04 dla DAW.

## Transmisja na żywo (Discord / Second Life)

Sygnał: **gitara → Line 6 Helix → XLR → Scarlett**.

Na 8i6 gniazda **XLR są tylko z przodu (wejścia 1 i 2)**. Tylne 3/4 to jacki Line. W oknie wybierasz, gdzie wpięty jest Helix (domyślnie XLR 1/2).

Po włączeniu przełącznika program składa wirtualny mikrofon:

1. stereo z Helixa (wejścia 1/2 albo 3/4)
2. podkład z Brave / Firefox / VLC / Spotify… (albo ręcznie z innego programu)

Ludzie na Discordzie albo w Second Life słyszą ten miks **jak z mikrofonu**. Głos innych osób zostaje u Ciebie w słuchawkach i **nie wraca** do miksu (nie ma pętli).

### Jak użyć

1. Włącz **Transmisja na Discord / Second Life**.
2. Odtwórz podkład w Brave (albo VLC / Firefox). Program sam przerzuci ten dźwięk na wyjście `Podklad`.
3. W **Discord**: Ustawienia → Głos i wideo → Urządzenie wejściowe → **`Gitara+podklad`**.
4. W **Firestorm** (Second Life): Preferences → Sound → input / Input device → **`Gitara+podklad`**.
5. Zaznacz **Ustaw jako domyślny mikrofon**, jeśli Discord / Firestorm bierze urządzenie systemowe.

Inny program (np. odtwarzacz bez automatycznego przechwycenia): `pavucontrol` → Odtwarzanie → wyjście tego programu → **`Podklad`**.

Odsłuch Helixa w słuchawkach: **Mic 1 / Mic 2** gdy XLR z przodu, albo suwaki kanału 3/4 gdy jacki z tyłu — direct monitor, bez latencji. Podkład słyszysz przez Scarlett jak zwykły dźwięk z komputera.

Helix nie potrzebuje **48V phantom**.

### Czego nie ruszać

- **Nie** ustawiaj Discorda / Firestorm na wyjście `Podklad` — wtedy inni słyszeliby samych siebie.
- Chrome/Chromium nie jest przechwytywany automatycznie (Discord na Linuksie często udaje Chromium). Brave i Firefox tak.

## Mapowanie ALSA (8i6)

| UI | Kontrole |
|----|----------|
| Mic 1 | `Mix A/B Input 01` ← `Mixer Input 01` = Analogue 1 |
| Mic 2 | `Mix A/B Input 02` ← `Mixer Input 02` = Analogue 2 |
| Kanał 3 L | `Mix A Input 03` ← `Mixer Input 03` = Analogue 3 (`Mix B Input 03` = 0) |
| Kanał 4 R | `Mix B Input 06` ← `Mixer Input 06` = Analogue 4 (`Mix A Input 06` = 0) |
| PC | `Mix A/B Input 04–05` (PCM 1/2) |
| Słuchawki | `Line 01/02 (Headphones 1)` |
| Discord USB | `PCM 01` = Mix C, `PCM 02` = Mix D (IN1+IN3+IN4, bez PC) |
| Capture CH3/CH4 | `PCM 03` = Analogue 3, `PCM 04` = Analogue 4 (suche tory do DAW) |

## CLI

```bash
amixer -c USB sset 'Mix A Input 01' 50%
amixer -c USB sset 'Mix B Input 01' 50%
```
