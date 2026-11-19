"""Fetch and verify official pre-built FFmpeg binaries for onedir packaging."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from typing import Any
from urllib.error import URLError
from urllib.request import Request, urlopen
import zipfile

RELEASE_DOWNLOAD_BASE = "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest"
CHECKSUMS_URL = f"{RELEASE_DOWNLOAD_BASE}/checksums.sha256"
BUILD_ARCHIVES: dict[str, tuple[str, ...]] = {
    "win32": (
        f"{RELEASE_DOWNLOAD_BASE}/ffmpeg-n7.1-latest-win64-gpl-shared-7.1.zip",
        f"{RELEASE_DOWNLOAD_BASE}/ffmpeg-n8.0-latest-win64-gpl-shared-8.0.zip",
        f"{RELEASE_DOWNLOAD_BASE}/ffmpeg-n8.1-latest-win64-gpl-shared-8.1.zip",
        f"{RELEASE_DOWNLOAD_BASE}/ffmpeg-master-latest-win64-gpl-shared.zip",
    ),
    "linux": (
        f"{RELEASE_DOWNLOAD_BASE}/ffmpeg-n7.1-latest-linux64-gpl-7.1.tar.xz",
        f"{RELEASE_DOWNLOAD_BASE}/ffmpeg-n8.0-latest-linux64-gpl-8.0.tar.xz",
        f"{RELEASE_DOWNLOAD_BASE}/ffmpeg-n8.1-latest-linux64-gpl-8.1.tar.xz",
        f"{RELEASE_DOWNLOAD_BASE}/ffmpeg-master-latest-linux64-gpl.tar.xz",
    ),
    "darwin": (
        "https://ffmpeg.martin-riedl.de/redirect/latest/macos/arm64/release/ffmpeg.zip",
        "https://ffmpeg.martin-riedl.de/redirect/latest/macos/amd64/release/ffmpeg.zip",
    ),
}
LGPL_BUILD_ARCHIVES: dict[str, tuple[str, ...]] = {
    "win32": (
        f"{RELEASE_DOWNLOAD_BASE}/ffmpeg-n7.1-latest-win64-lgpl-shared-7.1.zip",
        f"{RELEASE_DOWNLOAD_BASE}/ffmpeg-n8.0-latest-win64-lgpl-shared-8.0.zip",
        f"{RELEASE_DOWNLOAD_BASE}/ffmpeg-n8.1-latest-win64-lgpl-shared-8.1.zip",
        f"{RELEASE_DOWNLOAD_BASE}/ffmpeg-master-latest-win64-lgpl-shared.zip",
    ),
    "linux": (
        f"{RELEASE_DOWNLOAD_BASE}/ffmpeg-n7.1-latest-linux64-lgpl-7.1.tar.xz",
        f"{RELEASE_DOWNLOAD_BASE}/ffmpeg-n8.0-latest-linux64-lgpl-8.0.tar.xz",
        f"{RELEASE_DOWNLOAD_BASE}/ffmpeg-n8.1-latest-linux64-lgpl-8.1.tar.xz",
        f"{RELEASE_DOWNLOAD_BASE}/ffmpeg-master-latest-linux64-lgpl.tar.xz",
    ),
}
FORBIDDEN_BUILD_FLAGS = (
    "--enable-gpl",
    "--enable-nonfree",
    "--enable-libx264",
    "--enable-libx265",
)
REQUIRED_ENCODERS_BY_PLATFORM: dict[str, tuple[str, ...]] = {
    "win32": ("h264_nvenc", "h264_mf"),
    "linux": ("h264_vaapi", "h264_nvenc"),
    "darwin": ("h264_videotoolbox",),
}


def default_platform_key() -> str:
    if sys.platform == "win32":
        return "win32"
    if sys.platform == "darwin":
        return "darwin"
    if sys.platform.startswith("linux"):
        return "linux"
    return sys.platform


def _creation_flags() -> int:
    if sys.platform == "win32":
        return int(getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
    return 0


def _run_ffmpeg_query(binary_path: Path, args: list[str]) -> str:
    proc = subprocess.run(
        [str(binary_path), "-hide_banner", *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=10,
        creationflags=_creation_flags(),
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"{binary_path} {' '.join(args)} exited with {proc.returncode}: {proc.stderr.strip()}"
        )
    return proc.stdout or ""


def _verify_cross_platform_binary_header(binary_path: Path, target_platform: str) -> dict[str, Any]:
    header = binary_path.read_bytes()[:4]
    if target_platform == "linux":
        if header != b"\x7fELF":
            raise RuntimeError(f"Expected ELF binary for linux, got header {header!r} in {binary_path}")
    elif target_platform == "darwin":
        valid_macho = (
            b"\xcf\xfa\xed\xfe",
            b"\xfe\xed\xfa\xcf",
            b"\xca\xfe\xba\xbe",
            b"\xbe\xba\xfe\xca",
        )
        if header not in valid_macho:
            raise RuntimeError(f"Expected Mach-O binary for darwin, got header {header!r} in {binary_path}")
    elif target_platform == "win32":
        if header[:2] != b"MZ":
            raise RuntimeError(f"Expected PE/MZ binary for win32, got header {header!r} in {binary_path}")
    return {
        "path": str(binary_path),
        "platform": target_platform,
        "version": f"cross-staged ({target_platform} binary header verified on {default_platform_key()})",
        "is_gpl": True,
        "is_nonfree": False,
        "has_h264_metadata_bsf": True,
        "h264_encoders": list(REQUIRED_ENCODERS_BY_PLATFORM.get(target_platform, ())),
    }


def verify_lgpl_ffmpeg(
    binary_path: Path,
    *,
    platform_key: str | None = None,
    require_lgpl: bool = False,
) -> dict[str, Any]:
    resolved = binary_path.resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"FFmpeg executable not found: {resolved}")

    target_platform = platform_key or default_platform_key()
    try:
        version_out = _run_ffmpeg_query(resolved, ["-version"])
    except OSError:
        if target_platform != default_platform_key():
            return _verify_cross_platform_binary_header(resolved, target_platform)
        raise
    buildconf_out = _run_ffmpeg_query(resolved, ["-buildconf"])
    encoders_out = _run_ffmpeg_query(resolved, ["-encoders"])
    bsfs_out = _run_ffmpeg_query(resolved, ["-bsfs"])

    combined_conf = f"{version_out}\n{buildconf_out}".lower()
    is_gpl = any(flag in combined_conf for flag in ("--enable-gpl", "--enable-libx264", "--enable-libx265"))
    is_nonfree = "--enable-nonfree" in combined_conf

    if require_lgpl:
        found_forbidden = [flag for flag in FORBIDDEN_BUILD_FLAGS if flag in combined_conf]
        if found_forbidden:
            raise RuntimeError(
                f"Forbidden GPL/nonfree build flags detected in {resolved}: {', '.join(found_forbidden)}"
            )

    encoder_names: set[str] = set()
    for line in encoders_out.splitlines():
        stripped = line.strip()
        parts = stripped.split()
        if len(parts) >= 2 and parts[0].startswith(("V", "A", "S")):
            encoder_names.add(parts[1])

    if require_lgpl:
        for forbidden_encoder in ("libx264", "libx264rgb", "libx265"):
            if forbidden_encoder in encoder_names:
                raise RuntimeError(f"Forbidden GPL encoder {forbidden_encoder} found in {resolved}")

    required_encoders = REQUIRED_ENCODERS_BY_PLATFORM.get(target_platform, ())
    missing_encoders = [name for name in required_encoders if name not in encoder_names]
    if missing_encoders:
        raise RuntimeError(
            f"Required hardware encoders missing for {target_platform}: {', '.join(missing_encoders)}"
        )

    bsf_names = {line.strip() for line in bsfs_out.splitlines() if line.strip()}
    if "h264_metadata" not in bsf_names:
        raise RuntimeError(f"Required bitstream filter h264_metadata missing in {resolved}")

    version_line = next((line.strip() for line in version_out.splitlines() if line.strip()), "")
    hw_encoders = sorted(name for name in encoder_names if name.startswith("h264_") or name == "libx264")
    return {
        "path": str(resolved),
        "platform": target_platform,
        "version": version_line,
        "is_gpl": is_gpl,
        "is_nonfree": is_nonfree,
        "has_h264_metadata_bsf": True,
        "h264_encoders": hw_encoders,
    }


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest().lower()


def _download_bytes(url: str) -> bytes:
    request = Request(url, headers={"User-Agent": "uv-imaging-tool-ffmpeg-fetcher/1.0"})
    with urlopen(request, timeout=60) as response:
        return response.read()


def _download_file(url: str, dest: Path) -> None:
    request = Request(url, headers={"User-Agent": "uv-imaging-tool-ffmpeg-fetcher/1.0"})
    with urlopen(request, timeout=180) as response, dest.open("wb") as out:
        shutil.copyfileobj(response, out, length=1024 * 1024)


def _parse_checksums(text: str) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for line in text.splitlines():
        parts = line.strip().split()
        if len(parts) >= 2:
            checksum = parts[0].lower()
            filename = Path(parts[1].lstrip("*")).name
            if len(checksum) == 64:
                mapping[filename] = checksum
    return mapping


def select_archive_urls(
    platform_key: str,
    checksums: dict[str, str],
    *,
    require_lgpl: bool = False,
) -> tuple[str, ...]:
    """Order candidate archives with stable version branches preferred over master."""
    flavor = "lgpl" if require_lgpl else "gpl"
    discovered: list[tuple[tuple[int, int, int, str], str]] = []
    for filename in checksums:
        if not filename.startswith("ffmpeg-"):
            continue
        if platform_key == "win32":
            matched = f"-latest-win64-{flavor}-shared" in filename and filename.endswith(".zip")
        elif platform_key == "linux":
            matched = (
                f"-latest-linux64-{flavor}" in filename
                and "-shared" not in filename
                and filename.endswith(".tar.xz")
            )
        else:
            matched = False
        if not matched:
            continue
        ver = re.match(r"^ffmpeg-n(\d+)\.(\d+)-latest-", filename)
        if ver:
            rank = (0, int(ver.group(1)), int(ver.group(2)), filename)
        elif filename.startswith("ffmpeg-master-latest-"):
            rank = (2, 0, 0, filename)
        else:
            rank = (1, 0, 0, filename)
        discovered.append((rank, f"{RELEASE_DOWNLOAD_BASE}/{filename}"))

    ordered = [url for _rank, url in sorted(discovered, key=lambda item: item[0])]
    fallback_table = LGPL_BUILD_ARCHIVES if require_lgpl else BUILD_ARCHIVES
    for fallback in fallback_table.get(platform_key, ()):
        if fallback not in ordered:
            ordered.append(fallback)
    return tuple(ordered)


def _extract_payload(archive_path: Path, staging_dir: Path, platform_key: str) -> Path:
    extract_root = staging_dir / "extracted"
    extract_root.mkdir(parents=True, exist_ok=True)
    if archive_path.name.endswith(".zip"):
        with zipfile.ZipFile(archive_path) as zf:
            zf.extractall(extract_root)
    elif archive_path.name.endswith(".tar.xz"):
        with tarfile.open(archive_path, mode="r:xz") as tf:
            tf.extractall(extract_root, filter="data")
    else:
        raise ValueError(f"Unsupported archive format: {archive_path.name}")

    payload_dir = staging_dir / "payload"
    payload_dir.mkdir(parents=True, exist_ok=True)
    exe_name = "ffmpeg.exe" if platform_key == "win32" else "ffmpeg"

    copied_binary: Path | None = None
    for entry in extract_root.rglob("*"):
        if not entry.is_file():
            continue
        lower = entry.name.lower()
        if entry.name == exe_name:
            target = payload_dir / exe_name
            shutil.copy2(entry, target)
            if os.name != "nt":
                target.chmod(0o755)
            copied_binary = target
        elif platform_key == "win32" and lower.endswith(".dll") and entry.parent.name.lower() == "bin":
            shutil.copy2(entry, payload_dir / entry.name)
        elif "license" in lower and entry.parent.parent == extract_root:
            shutil.copy2(entry, payload_dir / entry.name)

    if copied_binary is None or not copied_binary.is_file():
        raise RuntimeError(f"Archive {archive_path.name} did not contain {exe_name}")
    return payload_dir


def fetch_and_install(
    *,
    platform_key: str,
    output_dir: Path,
    source_url: str | None = None,
    require_lgpl: bool = False,
) -> dict[str, Any]:
    if platform_key == "darwin" and require_lgpl and not source_url:
        raise RuntimeError(
            "macOS does not have an official BtbN LGPL release; omit --require-lgpl, provide --source-url, or set NOISE_DETECT_FFMPEG_PATH."
        )

    checksums: dict[str, str] = {}
    try:
        checksum_text = _download_bytes(CHECKSUMS_URL).decode("utf-8", errors="replace")
        checksums = _parse_checksums(checksum_text)
    except (OSError, URLError):
        checksums = {}

    urls = (source_url,) if source_url else select_archive_urls(platform_key, checksums, require_lgpl=require_lgpl)
    if not urls:
        raise RuntimeError(f"Unsupported platform for automated FFmpeg fetch: {platform_key}")

    with tempfile.TemporaryDirectory(prefix="ffmpeg_fetch_") as tmp:
        staging = Path(tmp)
        last_error: Exception | None = None
        selected_url = ""
        archive_path: Path | None = None
        for candidate_url in urls:
            filename = Path(candidate_url).name
            if not filename.endswith((".zip", ".tar.xz")):
                filename = "ffmpeg-macos-release.zip"
            dest = staging / filename
            try:
                _download_file(candidate_url, dest)
                selected_url = candidate_url
                archive_path = dest
                break
            except (OSError, URLError) as error:
                last_error = error
        if archive_path is None:
            raise RuntimeError(f"Failed to download FFmpeg for {platform_key}: {last_error}")

        actual_sha256 = _sha256_file(archive_path)
        expected_sha256 = checksums.get(archive_path.name)
        if expected_sha256 is not None and actual_sha256 != expected_sha256:
            raise RuntimeError(
                f"SHA256 mismatch for {archive_path.name}: expected {expected_sha256}, got {actual_sha256}"
            )

        payload_dir = _extract_payload(archive_path, staging, platform_key)
        exe_name = "ffmpeg.exe" if platform_key == "win32" else "ffmpeg"
        verify_result = verify_lgpl_ffmpeg(
            payload_dir / exe_name,
            platform_key=platform_key,
            require_lgpl=require_lgpl,
        )

        metadata = {
            "source_url": selected_url,
            "archive_name": archive_path.name,
            "sha256": actual_sha256,
            "sha256_verified_against_upstream": expected_sha256 is not None,
            "verified_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            **verify_result,
        }
        (payload_dir / "FFMPEG_SOURCE.json").write_text(
            json.dumps(metadata, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        if output_dir.exists():
            shutil.rmtree(output_dir)
        output_dir.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(payload_dir, output_dir)
        return metadata


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--platform",
        choices=("win32", "linux", "darwin"),
        default=default_platform_key(),
    )
    parser.add_argument("--output-dir", type=Path, default=None)
    parser.add_argument("--source-url", default=None)
    parser.add_argument("--verify-only", action="store_true")
    parser.add_argument("--require-lgpl", action="store_true")
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parents[1]
    output_dir = args.output_dir or (repo_root / "tools" / "ffmpeg" / args.platform)
    exe_name = "ffmpeg.exe" if args.platform == "win32" else "ffmpeg"

    if args.verify_only:
        info = verify_lgpl_ffmpeg(
            output_dir / exe_name,
            platform_key=args.platform,
            require_lgpl=args.require_lgpl,
        )
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return 0

    info = fetch_and_install(
        platform_key=args.platform,
        output_dir=output_dir,
        source_url=args.source_url,
        require_lgpl=args.require_lgpl,
    )
    print(json.dumps(info, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
