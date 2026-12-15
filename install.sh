#!/usr/bin/env bash
# Instalator Focusrite Monitor
# Domyślnie: katalog użytkownika (~/.local)
# Systemowo:  sudo ./install.sh --system

set -euo pipefail

APP_ID="focusrite-monitor"
APP_NAME="Focusrite Monitor"
VERSION="1.9.0"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MODE="user"
PREFIX=""
DRY_RUN=0

usage() {
  cat <<EOF
Użycie: $0 [opcje]

  (domyślnie)     Instalacja dla użytkownika (~/.local)
  --system        Instalacja systemowa (/usr/local) — wymaga root
  --prefix DIR    Własny prefiks (bin=DIR/bin, share=DIR/share)
  --dry-run       Pokaż co zostałoby zrobione
  -h, --help      Ta pomoc

Po instalacji:
  focusrite-monitor
  albo z menu aplikacji: „Focusrite Monitor”
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --system) MODE="system"; shift ;;
    --prefix) PREFIX="${2:?}"; MODE="prefix"; shift 2 ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Nieznana opcja: $1" >&2; usage >&2; exit 1 ;;
  esac
done

if [[ "$MODE" == "system" ]]; then
  if [[ "$(id -u)" -ne 0 ]]; then
    echo "Instalacja systemowa wymaga root. Uruchom: sudo $0 --system" >&2
    exit 1
  fi
  PREFIX="/usr/local"
elif [[ "$MODE" == "user" ]]; then
  PREFIX="${HOME}/.local"
fi

BIN_DIR="${PREFIX}/bin"
SHARE_DIR="${PREFIX}/share"
APP_DIR="${SHARE_DIR}/${APP_ID}"
DESKTOP_DIR="${SHARE_DIR}/applications"
ICON_HICOLOR="${SHARE_DIR}/icons/hicolor"
ICON_SVG_DIR="${ICON_HICOLOR}/scalable/apps"
ICON_PNG_DIR="${ICON_HICOLOR}/128x128/apps"

run() {
  if [[ "$DRY_RUN" -eq 1 ]]; then
    echo "  [dry-run] $*"
  else
    "$@"
  fi
}

echo "==> ${APP_NAME} v${VERSION}"
echo "    tryb: ${MODE}  prefiks: ${PREFIX}"
echo

# Zależności (tylko ostrzeżenie)
missing=()
for cmd in python3 amixer pactl gcc; do
  command -v "$cmd" >/dev/null 2>&1 || missing+=("$cmd")
done
pkg-config --exists rnnoise 2>/dev/null || missing+=("rnnoise (Crisp jak Krisp)")
python3 -c "import gi; gi.require_version('Gtk','4.0'); gi.require_version('Adw','1')" 2>/dev/null \
  || missing+=("python-gobject+gtk4+libadwaita")
python3 -c "import gi; gi.require_version('Gtk','3.0')" 2>/dev/null \
  || missing+=("gtk3 (tray)")

if [[ ${#missing[@]} -gt 0 ]]; then
  echo "⚠  Brakujące zależności (instalacja i tak przejdzie):"
  for m in "${missing[@]}"; do echo "    - $m"; done
  echo "    Arch/CachyOS: sudo pacman -S python-gobject gtk4 libadwaita gtk3 alsa-utils pipewire-pulse gcc rnnoise"
  echo
fi

# Pliki źródłowe
need=(focusrite_monitor.py control_pages.py tray_helper.py eq_chain.py dsp/radio_voice.c)
for f in "${need[@]}"; do
  if [[ ! -f "${SCRIPT_DIR}/${f}" ]]; then
    echo "Brak pliku: ${SCRIPT_DIR}/${f}" >&2
    exit 1
  fi
done

echo "→ katalog aplikacji: ${APP_DIR}"
run mkdir -p "$APP_DIR" "$BIN_DIR" "$DESKTOP_DIR" "${APP_DIR}/icons"

echo "→ kopiowanie plików"
run install -m 755 "${SCRIPT_DIR}/focusrite_monitor.py" "${APP_DIR}/focusrite_monitor.py"
run install -m 755 "${SCRIPT_DIR}/control_pages.py" "${APP_DIR}/control_pages.py"
run install -m 755 "${SCRIPT_DIR}/tray_helper.py" "${APP_DIR}/tray_helper.py"
run install -m 644 "${SCRIPT_DIR}/eq_chain.py" "${APP_DIR}/eq_chain.py"
run mkdir -p "${APP_DIR}/dsp"
run install -m 644 "${SCRIPT_DIR}/dsp/radio_voice.c" "${APP_DIR}/dsp/radio_voice.c"
if [[ -f "${SCRIPT_DIR}/README.md" ]]; then
  run install -m 644 "${SCRIPT_DIR}/README.md" "${APP_DIR}/README.md"
fi

# Ikona — zawsze w katalogu aplikacji (absolutna ścieżka w .desktop)
ICON_DESKTOP="${APP_ID}"
if [[ -f "${SCRIPT_DIR}/icons/focusrite-monitor.svg" ]]; then
  run install -m 644 "${SCRIPT_DIR}/icons/focusrite-monitor.svg" \
    "${APP_DIR}/icons/${APP_ID}.svg"
  ICON_DESKTOP="${APP_DIR}/icons/${APP_ID}.svg"
fi
if [[ -f "${SCRIPT_DIR}/icons/focusrite-monitor-128.png" ]]; then
  run install -m 644 "${SCRIPT_DIR}/icons/focusrite-monitor-128.png" \
    "${APP_DIR}/icons/${APP_ID}.png"
fi

# Dodatkowo hicolor — tylko gdy faktycznie da się zapisać plik
if [[ -f "${SCRIPT_DIR}/icons/focusrite-monitor.svg" ]] && [[ "$DRY_RUN" -eq 0 ]]; then
  if mkdir -p "$ICON_SVG_DIR" 2>/dev/null \
     && install -m 644 "${SCRIPT_DIR}/icons/focusrite-monitor.svg" \
          "${ICON_SVG_DIR}/${APP_ID}.svg" 2>/dev/null; then
    ICON_DESKTOP="${APP_ID}"
    echo "→ ikona hicolor: OK"
  else
    echo "→ ikona hicolor: brak zapisu (używam ścieżki bezwzględnej)"
  fi
fi
if [[ -f "${SCRIPT_DIR}/icons/focusrite-monitor-128.png" ]] && [[ "$DRY_RUN" -eq 0 ]]; then
  mkdir -p "$ICON_PNG_DIR" 2>/dev/null \
    && install -m 644 "${SCRIPT_DIR}/icons/focusrite-monitor-128.png" \
         "${ICON_PNG_DIR}/${APP_ID}.png" 2>/dev/null || true
fi

# Wrapper w PATH
WRAPPER="${BIN_DIR}/${APP_ID}"
echo "→ launcher: ${WRAPPER}"
if [[ "$DRY_RUN" -eq 1 ]]; then
  echo "  [dry-run] write ${WRAPPER}"
else
  cat > "$WRAPPER" <<EOF
#!/usr/bin/env bash
exec python3 "${APP_DIR}/focusrite_monitor.py" "\$@"
EOF
  chmod 755 "$WRAPPER"
fi

if [[ -f "${SCRIPT_DIR}/scarlett-discord-mic" ]]; then
  echo "→ Discord mic: ${BIN_DIR}/scarlett-discord-mic"
  run install -m 755 "${SCRIPT_DIR}/scarlett-discord-mic" "${BIN_DIR}/scarlett-discord-mic"
fi

if [[ "$MODE" == "user" && "$DRY_RUN" -eq 0 && -x "${BIN_DIR}/scarlett-discord-mic" ]]; then
  UNIT_DIR="${HOME}/.config/systemd/user"
  UNIT="${UNIT_DIR}/scarlett-discord-mic.service"
  echo "→ usługa użytkownika: ${UNIT}"
  mkdir -p "$UNIT_DIR"
  cat > "$UNIT" <<EOF
[Unit]
Description=Scarlett Discord microphone (Mix C/D + stereo remap)
After=pipewire-pulse.service
Wants=pipewire-pulse.service

[Service]
Type=oneshot
ExecStart=${BIN_DIR}/scarlett-discord-mic
RemainAfterExit=yes

[Install]
WantedBy=default.target
EOF
  systemctl --user daemon-reload
  systemctl --user enable --now scarlett-discord-mic.service >/dev/null
fi

# Desktop entry
DESKTOP_FILE="${DESKTOP_DIR}/${APP_ID}.desktop"
echo "→ skrót menu: ${DESKTOP_FILE}"
echo "→ ikona: ${ICON_DESKTOP}"
if [[ "$DRY_RUN" -eq 1 ]]; then
  echo "  [dry-run] write ${DESKTOP_FILE}"
else
  cat > "$DESKTOP_FILE" <<EOF
[Desktop Entry]
Version=1.0
Type=Application
Name=Focusrite Control
Name[pl]=Focusrite Control
GenericName=Microphone Monitor
GenericName[pl]=Odsłuch mikrofonu
Comment=Scarlett routing, mixer and headphone control, with a GNOME top bar
Comment[pl]=Sterowanie Scarlett: routing, mikser, wejścia i pasek GNOME
Exec=${WRAPPER}
Icon=${ICON_DESKTOP}
Terminal=false
Categories=AudioVideo;Audio;Mixer;
Keywords=focusrite;scarlett;monitor;microphone;mic;alsa;odsłuch;discord;guitar;podkład;
StartupNotify=true
StartupWMClass=focusrite-monitor
X-GNOME-UsesNotifications=false
EOF
  if command -v desktop-file-validate >/dev/null 2>&1; then
    desktop-file-validate "$DESKTOP_FILE" || true
  fi
fi

if [[ "$MODE" == "user" ]]; then
  AUTOSTART_DIR="${XDG_CONFIG_HOME:-${HOME}/.config}/autostart"
  AUTOSTART_FILE="${AUTOSTART_DIR}/${APP_ID}.desktop"
  echo "→ autostart: ${AUTOSTART_FILE}"
  if [[ "$DRY_RUN" -eq 1 ]]; then
    echo "  [dry-run] write ${AUTOSTART_FILE}"
  else
    mkdir -p "$AUTOSTART_DIR"
    cat > "$AUTOSTART_FILE" <<EOF
[Desktop Entry]
Type=Application
Name=${APP_NAME}
GenericName=Odsłuch mikrofonu
Comment=Odsłuch Scarlett w trayu po zalogowaniu
Exec=${WRAPPER} --background
Icon=${ICON_DESKTOP}
Terminal=false
X-GNOME-Autostart-enabled=true
X-GNOME-Autostart-Delay=4
EOF
    if command -v desktop-file-validate >/dev/null 2>&1; then
      desktop-file-validate "$AUTOSTART_FILE" || true
    fi
  fi
fi

# Rozszerzenie górnego paska GNOME
EXT_SRC="${SCRIPT_DIR}/gnome-shell/focusrite-control@gorian"
if [[ "$MODE" == "user" && -d "$EXT_SRC" ]]; then
  EXT_DST="${HOME}/.local/share/gnome-shell/extensions/focusrite-control@gorian"
  echo "→ pasek GNOME: ${EXT_DST}"
  if [[ "$DRY_RUN" -eq 1 ]]; then
    echo "  [dry-run] copy extension"
  else
    rm -rf "$EXT_DST"
    mkdir -p "$EXT_DST"
    cp -a "${EXT_SRC}/." "$EXT_DST/"
    if command -v gnome-extensions >/dev/null 2>&1; then
      gnome-extensions enable focusrite-control@gorian >/dev/null 2>&1 || \
        echo "    Ikona na pasku włączy się po następnym zalogowaniu (GNOME czyta nowe rozszerzenia przy starcie sesji)."
    fi
    if command -v gsettings >/dev/null 2>&1; then
      python3 - "$HOME" << 'PY'
import json, subprocess, sys
uuid = "focusrite-control@gorian"
raw = subprocess.check_output(["gsettings", "get", "org.gnome.shell", "enabled-extensions"], text=True).strip()
arr = json.loads(raw.replace("'", '"'))
if uuid not in arr:
    arr.append(uuid)
    variant = "[" + ", ".join("'" + item + "'" for item in arr) + "]"
    subprocess.check_call(["gsettings", "set", "org.gnome.shell", "enabled-extensions", variant])
PY
    fi
  fi
fi

# Aktualizacja cache
if [[ "$DRY_RUN" -eq 0 ]]; then
  if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "${DESKTOP_DIR}" 2>/dev/null || true
  fi
  if [[ -d "${ICON_HICOLOR}" ]] && [[ -w "${ICON_HICOLOR}" ]]; then
    if command -v gtk-update-icon-cache >/dev/null 2>&1; then
      gtk-update-icon-cache -f -t "${ICON_HICOLOR}" 2>/dev/null || true
    fi
  fi
fi

# Metadane instalacji
META="${APP_DIR}/install-meta"
if [[ "$DRY_RUN" -eq 0 ]]; then
  cat > "$META" <<EOF
VERSION=${VERSION}
PREFIX=${PREFIX}
MODE=${MODE}
ICON=${ICON_DESKTOP}
INSTALLED_AT=$(date -Iseconds)
EOF
fi

echo
echo "✓ Zainstalowano ${APP_NAME} v${VERSION}"
echo
echo "  Uruchom:     ${APP_ID}"
echo "  Albo:        ${WRAPPER}"
echo "  Menu:        ${APP_NAME}"
echo "  Pliki:       ${APP_DIR}"
echo
if [[ "$MODE" == "system" ]]; then
  echo "  Odinstaluj:  sudo ${SCRIPT_DIR}/uninstall.sh --system"
elif [[ "$MODE" == "prefix" ]]; then
  echo "  Odinstaluj:  ${SCRIPT_DIR}/uninstall.sh --prefix ${PREFIX}"
else
  echo "  Odinstaluj:  ${SCRIPT_DIR}/uninstall.sh"
fi
echo

# PATH check
if [[ ":$PATH:" != *":${BIN_DIR}:"* ]]; then
  echo "⚠  ${BIN_DIR} nie jest w PATH."
  if [[ "$MODE" == "user" ]]; then
    echo "    Dodaj do ~/.bashrc / config.fish:"
    echo "      export PATH=\"\$HOME/.local/bin:\$PATH\""
  fi
  echo
fi
