#!/usr/bin/env bash
# Bundle non-system Homebrew/third-party dylibs inside a macOS .app bundle,
# ensure Contents/Resources/qt.conf exists, prune unused plugins with missing
# optional Qt frameworks, rewrite LC_ID_DYLIB / LC_LOAD_DYLIB to
# @executable_path/../Frameworks/, strip /opt/homebrew and /usr/local LC_RPATHs,
# verify zero stray external dependencies or RPATHs, and apply codesign.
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

INFO_PLIST="${APP_DIR}/Contents/Info.plist"
if [[ ! -f "${INFO_PLIST}" ]]; then
  echo "Error: missing Contents/Info.plist in ${APP_DIR}." >&2
  echo "Re-run 'cmake --preset macos-arm64-release' to regenerate Info.plist before running deploy_macos." >&2
  exit 1
fi
if ! grep -q "NSCameraUsageDescription" "${INFO_PLIST}"; then
  echo "Error: NSCameraUsageDescription missing from ${INFO_PLIST}." >&2
  exit 1
fi

MACOS_DIR="${APP_DIR}/Contents/MacOS"
FRAMEWORKS_DIR="${APP_DIR}/Contents/Frameworks"
PLUGINS_DIR="${APP_DIR}/Contents/PlugIns"
RESOURCES_DIR="${APP_DIR}/Contents/Resources"
mkdir -p "${FRAMEWORKS_DIR}" "${RESOURCES_DIR}"

# Always write qt.conf so Qt loads bundled plugins from Contents/PlugIns
# even on machines without Homebrew or a local Qt installation.
cat > "${RESOURCES_DIR}/qt.conf" <<'EOF'
[Paths]
Prefix = ..
Plugins = PlugIns
EOF

# Discover all candidate Mach-O binaries inside Contents/MacOS, Contents/Frameworks, Contents/PlugIns.
# Do NOT require -perm -111 because macdeployqt copies Qt*.framework/Versions/A/Qt* with mode 0644.
collect_macho() {
  local dir="$1"
  if [[ -d "${dir}" ]]; then
    find "${dir}" -type f \
      -not -path "*/Headers/*" \
      -not -path "*/Resources/*" \
      -not -path "*/_CodeSignature/*" \
      -not -name "*.prl" \
      -not -name "*.plist" \
      -not -name "*.qm" \
      -not -name "*.conf" \
      -print0
  fi
}

is_macho() {
  file -b "$1" 2>/dev/null | grep -q "Mach-O"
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
  otool -L "$1" 2>/dev/null | awk '/^[[:space:]]/ { print $1 }' | sort -u
}

list_rpaths() {
  otool -l "$1" 2>/dev/null | awk '
    $1 == "cmd" && $2 == "LC_RPATH" { found = 1; next }
    found && $1 == "path" { print $2; found = 0 }
  ' | sort -u
}

resolve_framework_target() {
  local dep="$1"
  if [[ "${dep}" =~ ([^/]+)\.framework/(Versions/[^/]+/[^/]+)$ ]]; then
    local fw_name="${BASH_REMATCH[1]}"
    local fw_rel="${BASH_REMATCH[2]}"
    if [[ -f "${FRAMEWORKS_DIR}/${fw_name}.framework/${fw_rel}" ]]; then
      printf '@executable_path/../Frameworks/%s.framework/%s\n' "${fw_name}" "${fw_rel}"
      return 0
    fi
    if [[ -f "${FRAMEWORKS_DIR}/${fw_name}.framework/Versions/A/${fw_name}" ]]; then
      printf '@executable_path/../Frameworks/%s.framework/Versions/A/%s\n' "${fw_name}" "${fw_name}"
      return 0
    fi
  fi
  return 1
}

# Step 1: Fix LC_ID_DYLIB for already-bundled Frameworks (both *.framework and *.dylib)
# before copying external dylibs, so self-IDs are not mistaken for missing dependencies.
while IFS= read -r -d '' bin; do
  if ! is_macho "${bin}"; then
    continue
  fi
  chmod u+w "${bin}" || true
  if [[ "${bin}" == "${FRAMEWORKS_DIR}/"*.framework/Versions/* ]]; then
    rel="${bin#${FRAMEWORKS_DIR}/}"
    install_name_tool -id "@executable_path/../Frameworks/${rel}" "${bin}" 2>/dev/null || true
  elif [[ "${bin}" == "${FRAMEWORKS_DIR}/"*.dylib ]]; then
    base="$(basename "${bin}")"
    install_name_tool -id "@executable_path/../Frameworks/${base}" "${bin}" 2>/dev/null || true
  fi
done < <(collect_macho "${FRAMEWORKS_DIR}")

# Step 2: Prune unused optional Qt plugins referencing @rpath/<Fw>.framework that is not bundled
# (e.g. libqpdf.dylib, libqtvirtualkeyboardplugin.dylib).
if [[ -d "${PLUGINS_DIR}" ]]; then
  while IFS= read -r -d '' plugin; do
    if ! is_macho "${plugin}"; then
      continue
    fi
    remove_plugin=0
    missing_fw=""
    while IFS= read -r dep; do
      [[ -z "${dep}" ]] && continue
      if [[ "${dep}" =~ ^@rpath/([^/]+)\.framework/ ]]; then
        fw_name="${BASH_REMATCH[1]}"
        if [[ ! -d "${FRAMEWORKS_DIR}/${fw_name}.framework" ]]; then
          remove_plugin=1
          missing_fw="${fw_name}.framework"
          break
        fi
      fi
    done < <(list_deps "${plugin}")
    if [[ "${remove_plugin}" -eq 1 ]]; then
      echo "Pruning unused plugin (missing ${missing_fw}): ${plugin}"
      rm -f "${plugin}"
    fi
  done < <(find "${PLUGINS_DIR}" -type f -name "*.dylib" -print0)
fi

# Step 3: Iteratively copy any non-system dylibs (e.g. /opt/homebrew/..., /usr/local/...)
# that macdeployqt did not bundle (notably FFmpeg and its transitive codecs).
changed=1
while [[ "${changed}" -eq 1 ]]; do
  changed=0
  while IFS= read -r -d '' bin; do
    if ! is_macho "${bin}"; then
      continue
    fi
    while IFS= read -r dep; do
      [[ -z "${dep}" ]] && continue
      if is_system_lib "${dep}"; then
        continue
      fi
      if resolve_framework_target "${dep}" >/dev/null; then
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

# Step 4: Normalize LC_ID_DYLIB for any newly copied dylibs under Contents/Frameworks.
while IFS= read -r -d '' dylib; do
  if ! is_macho "${dylib}"; then
    continue
  fi
  chmod u+w "${dylib}" || true
  base="$(basename "${dylib}")"
  install_name_tool -id "@executable_path/../Frameworks/${base}" "${dylib}" 2>/dev/null || true
done < <(find "${FRAMEWORKS_DIR}" -maxdepth 1 -type f -name "*.dylib" -print0)

# Step 5: Strip Homebrew/local LC_RPATHs and rewrite non-system / bundled-framework LC_LOAD_DYLIBs.
while IFS= read -r -d '' bin; do
  if ! is_macho "${bin}"; then
    continue
  fi
  chmod u+w "${bin}" || true

  while IFS= read -r rpath; do
    [[ -z "${rpath}" ]] && continue
    case "${rpath}" in
      /opt/homebrew*|/usr/local*)
        install_name_tool -delete_rpath "${rpath}" "${bin}" 2>/dev/null || true
        ;;
    esac
  done < <(list_rpaths "${bin}")

  while IFS= read -r dep; do
    [[ -z "${dep}" ]] && continue
    if is_system_lib "${dep}"; then
      if [[ "${dep}" == @rpath/*.framework/* ]]; then
        if fw_target="$(resolve_framework_target "${dep}")"; then
          install_name_tool -change "${dep}" "${fw_target}" "${bin}"
        fi
      fi
      continue
    fi
    if fw_target="$(resolve_framework_target "${dep}")"; then
      install_name_tool -change "${dep}" "${fw_target}" "${bin}"
      continue
    fi
    base="$(basename "${dep}")"
    if [[ -f "${FRAMEWORKS_DIR}/${base}" ]]; then
      install_name_tool -change "${dep}" "@executable_path/../Frameworks/${base}" "${bin}"
    fi
  done < <(list_deps "${bin}")
done < <(collect_macho "${MACOS_DIR}"; collect_macho "${FRAMEWORKS_DIR}"; collect_macho "${PLUGINS_DIR}")

# Step 6: Verify zero external Homebrew/local links or LC_RPATHs remain.
stray=0
while IFS= read -r -d '' bin; do
  if ! is_macho "${bin}"; then
    continue
  fi
  while IFS= read -r dep; do
    [[ -z "${dep}" ]] && continue
    if ! is_system_lib "${dep}"; then
      echo "ERROR: Unbundled external dependency in ${bin}: ${dep}" >&2
      stray=1
    fi
  done < <(list_deps "${bin}")
  while IFS= read -r rpath; do
    [[ -z "${rpath}" ]] && continue
    case "${rpath}" in
      /opt/homebrew*|/usr/local*)
        echo "ERROR: Stray external LC_RPATH in ${bin}: ${rpath}" >&2
        stray=1
        ;;
    esac
  done < <(list_rpaths "${bin}")
done < <(collect_macho "${MACOS_DIR}"; collect_macho "${FRAMEWORKS_DIR}"; collect_macho "${PLUGINS_DIR}")

if [[ "${stray}" -ne 0 ]]; then
  exit 1
fi

# Step 7: Re-sign the bundle (Apple Silicon requires valid signatures after install_name_tool).
if [[ -n "${CODESIGN_IDENTITY:-}" ]]; then
  codesign --force --deep --options runtime --timestamp --sign "${CODESIGN_IDENTITY}" "${APP_DIR}"
else
  codesign --force --deep --sign - "${APP_DIR}"
fi
codesign --verify --deep --strict --verbose=2 "${APP_DIR}"

echo "macOS bundle verified and signed: ${APP_DIR}"
