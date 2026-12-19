#!/usr/bin/env bash
set -euo pipefail

QT_VERSION="${QT_VERSION:-6.8.3}"
OUTPUT_DIR="${OUTPUT_DIR:-$HOME/Library/Caches/uv-imaging-tool/Qt}"
ARCH="clang_64"
QT_PREFIX="${OUTPUT_DIR}/${QT_VERSION}/macos"
QT_CONFIG="${QT_PREFIX}/lib/cmake/Qt6/Qt6Config.cmake"

if [[ ! -f "${QT_CONFIG}" ]]; then
  mkdir -p "${OUTPUT_DIR}"
  if command -v aqt >/dev/null 2>&1; then
    AQT=(aqt)
  elif command -v uvx >/dev/null 2>&1; then
    AQT=(uvx --from aqtinstall aqt)
  else
    echo "Error: neither 'aqt' nor 'uvx' found on PATH." >&2
    exit 1
  fi

  echo "Installing Qt ${QT_VERSION} (${ARCH}) to ${OUTPUT_DIR} ..."
  "${AQT[@]}" install-qt mac desktop "${QT_VERSION}" "${ARCH}" \
    -m qtmultimedia qtshadertools qtimageformats \
    -O "${OUTPUT_DIR}"
else
  echo "Qt ${QT_VERSION} already installed at ${QT_PREFIX}"
fi

if [[ ! -f "${QT_CONFIG}" ]]; then
  echo "Error: Qt6Config.cmake not found at ${QT_CONFIG}" >&2
  exit 1
fi

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
printf "%s" "${QT_PREFIX}" > "${REPO_ROOT}/.cmake-qt-path"
echo "Qt prefix recorded in .cmake-qt-path: ${QT_PREFIX}"
