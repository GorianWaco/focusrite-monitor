#!/usr/bin/env bash
# Odinstalowanie Focusrite Monitor

set -euo pipefail

APP_ID="focusrite-monitor"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MODE="user"
PREFIX=""

usage() {
  cat <<EOF
Użycie: $0 [opcje]

  (domyślnie)     Usuń instalację użytkownika (~/.local)
  --system        Usuń instalację systemową (/usr/local) — root
  --prefix DIR    Usuń z własnego prefiksu
  -h, --help      Pomoc
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --system) MODE="system"; shift ;;
    --prefix) PREFIX="${2:?}"; MODE="prefix"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Nieznana opcja: $1" >&2; usage >&2; exit 1 ;;
  esac
done

if [[ "$MODE" == "system" ]]; then
  if [[ "$(id -u)" -ne 0 ]]; then
    echo "Wymaga root: sudo $0 --system" >&2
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
ICON_DIR="${SHARE_DIR}/icons/hicolor"

echo "==> Odinstalowywanie Focusrite Monitor z ${PREFIX}"

if [[ "$MODE" == "user" ]]; then
  rm -f "${XDG_CONFIG_HOME:-${HOME}/.config}/autostart/${APP_ID}.desktop"
fi

rm -f "${BIN_DIR}/${APP_ID}"
rm -f "${DESKTOP_DIR}/${APP_ID}.desktop"
# hicolor — tylko jeśli zapisywalny (u Ciebie bywa root:root)
if [[ -w "${ICON_DIR}/scalable/apps/${APP_ID}.svg" ]] 2>/dev/null \
   || [[ -w "${ICON_DIR}/scalable/apps" ]] 2>/dev/null; then
  rm -f "${ICON_DIR}/scalable/apps/${APP_ID}.svg" 2>/dev/null || true
fi
if [[ -w "${ICON_DIR}/128x128/apps" ]] 2>/dev/null; then
  rm -f "${ICON_DIR}/128x128/apps/${APP_ID}.png" 2>/dev/null || true
fi
rm -rf "${APP_DIR}"

# Stary skrót z Projekty (jeśli wskazywał na repo)
OLD_DESKTOP="${HOME}/.local/share/applications/${APP_ID}.desktop"
if [[ -f "$OLD_DESKTOP" ]] && grep -q "Projekty/focusrite-monitor" "$OLD_DESKTOP" 2>/dev/null; then
  rm -f "$OLD_DESKTOP"
  echo "  usunięto stary skrót z Projekty"
fi

if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "${DESKTOP_DIR}" 2>/dev/null || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
  gtk-update-icon-cache -f -t "${ICON_DIR}" 2>/dev/null || true
fi

echo "✓ Usunięto."
