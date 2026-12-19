#!/usr/bin/env bash
# Bundle non-system Homebrew/third-party dylibs inside a macOS .app bundle,
# rewrite LC_ID_DYLIB / LC_LOAD_DYLIB to @executable_path/../Frameworks/,
# verify zero stray /opt/homebrew or /usr/local dependencies, and apply ad-hoc codesign.
set -euo pipefail

if [[ $# -lt 1 ]]; then
  echo "Usage: $0 <path-to-App.app>" >&2
  exit 1
fi

APP_DIR="$1"
if [[ ! -d "${APP_DIR}" ]]; then
  echo "Error: .app bundle not found: ${APP_DIR}" >&2
  exit 1
fi

MACOS_DIR="${APP_DIR}/Contents/MacOS"
FRAMEWORKS_DIR="${APP_DIR}/Contents/Frameworks"
PLUGINS_DIR="${APP_DIR}/Contents/PlugIns"
mkdir -p "${FRAMEWORKS_DIR}"

# Discover all Mach-O binaries inside Contents/MacOS, Contents/Frameworks, Contents/PlugIns
collect_macho() {
  local dir="$1"
  if [[ -d "${dir}" ]]; then
    find "${dir}" -type f \( -perm -111 -o -name "*.dylib" \) -print0
  fi
}

is_system_lib() {
  local p="$1"
  case "${p}" in
    /System/*|/usr/lib/*|@executable_path/*|@loader_path/*|@rpath/*)
      return 0
      ;;
    *)
      return 1
      ;;
  esac
}

list_deps() {
  otool -L "$1" 2>/dev/null | tail -n +2 | awk '{print $1}'
}

# Iteratively copy any non-system dylibs (e.g. /opt/homebrew/..., /usr/local/...)
# that macdeployqt did not bundle (notably FFmpeg and its transitive codecs).
changed=1
while [[ "${changed}" -eq 1 ]]; do
  changed=0
  while IFS= read -r -d '' bin; do
    if ! file -b "${bin}" | grep -q "Mach-O"; then
      continue
    fi
    while IFS= read -r dep; do
      [[ -z "${dep}" ]] && continue
      if is_system_lib "${dep}"; then
        continue
      fi
      if [[ ! -f "${dep}" ]]; then
        echo "Warning: referenced dylib missing on disk: ${dep} (from ${bin})" >&2
        continue
      fi
      base="$(basename "${dep}")"
      target="${FRAMEWORKS_DIR}/${base}"
      if [[ ! -f "${target}" ]]; then
        cp -L "${dep}" "${target}"
        chmod u+w "${target}"
        changed=1
      fi
    done < <(list_deps "${bin}")
  done < <(collect_macho "${MACOS_DIR}"; collect_macho "${FRAMEWORKS_DIR}"; collect_macho "${PLUGINS_DIR}")
done

# Rewrite install names in all bundled Frameworks dylibs and executables/plugins
while IFS= read -r -d '' dylib; do
  if ! file -b "${dylib}" | grep -q "Mach-O"; then
    continue
  fi
  chmod u+w "${dylib}" || true
  base="$(basename "${dylib}")"
  install_name_tool -id "@executable_path/../Frameworks/${base}" "${dylib}" 2>/dev/null || true
done < <(find "${FRAMEWORKS_DIR}" -maxdepth 1 -type f -name "*.dylib" -print0)

while IFS= read -r -d '' bin; do
  if ! file -b "${bin}" | grep -q "Mach-O"; then
    continue
  fi
  chmod u+w "${bin}" || true
  while IFS= read -r dep; do
    [[ -z "${dep}" ]] && continue
    if is_system_lib "${dep}"; then
      continue
    fi
    base="$(basename "${dep}")"
    if [[ -f "${FRAMEWORKS_DIR}/${base}" ]]; then
      install_name_tool -change "${dep}" "@executable_path/../Frameworks/${base}" "${bin}"
    fi
  done < <(list_deps "${bin}")
done < <(collect_macho "${MACOS_DIR}"; collect_macho "${FRAMEWORKS_DIR}"; collect_macho "${PLUGINS_DIR}")

# Verify zero external Homebrew/local links remain
stray=0
while IFS= read -r -d '' bin; do
  if ! file -b "${bin}" | grep -q "Mach-O"; then
    continue
  fi
  while IFS= read -r dep; do
    [[ -z "${dep}" ]] && continue
    if ! is_system_lib "${dep}"; then
      echo "ERROR: Unbundled external dependency in ${bin}: ${dep}" >&2
      stray=1
    fi
  done < <(list_deps "${bin}")
done < <(collect_macho "${MACOS_DIR}"; collect_macho "${FRAMEWORKS_DIR}"; collect_macho "${PLUGINS_DIR}")

if [[ "${stray}" -ne 0 ]]; then
  exit 1
fi

# Re-sign the bundle (Apple Silicon requires valid signatures after install_name_tool)
if [[ -n "${CODESIGN_IDENTITY:-}" ]]; then
  codesign --force --deep --options runtime --timestamp --sign "${CODESIGN_IDENTITY}" "${APP_DIR}"
else
  codesign --force --deep --sign - "${APP_DIR}"
fi
codesign --verify --deep --strict --verbose=2 "${APP_DIR}"

echo "macOS bundle verified and signed: ${APP_DIR}"
