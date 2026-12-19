#!/usr/bin/env bash
# Package an already-deployed macOS .app bundle into a compressed DMG with an Applications symlink.
set -euo pipefail

if [[ $# -lt 2 ]]; then
  echo "Usage: $0 <path-to-UV Imaging Tool.app> <output-dmg-path>" >&2
  exit 1
fi

APP_PATH="$1"
DMG_PATH="$2"
VOL_NAME="${VOL_NAME:-UV Imaging Tool}"

if [[ ! -d "${APP_PATH}" ]]; then
  echo "Error: .app bundle not found: ${APP_PATH}" >&2
  exit 1
fi

STAGE_DIR="$(mktemp -d)"
trap 'rm -rf "${STAGE_DIR}"' EXIT

mkdir -p "$(dirname "${DMG_PATH}")"
rm -f "${DMG_PATH}"

ditto "${APP_PATH}" "${STAGE_DIR}/$(basename "${APP_PATH}")"
ln -s /Applications "${STAGE_DIR}/Applications"

hdiutil create \
  -volname "${VOL_NAME}" \
  -srcfolder "${STAGE_DIR}" \
  -ov \
  -format UDZO \
  "${DMG_PATH}"

echo "Created macOS DMG: ${DMG_PATH}"
