# 08 — Default automatic hardware-first decoder

Status: ready-for-human
Resolution: resolved
Blocked by: none

## User decision
Use hardware-first automatic selection rather than performance races. No environment variable required. macOS RTSP tries strict verified H.264 VideoToolbox, then software, then OpenCV. Other platforms preserve existing OpenCV. USB unchanged. Runtime failure still stops incomplete recording instead of silent reconnect.

## Implementation and evidence
Changed open_rtsp_capture default to auto, retained explicit overrides and existing first-frame evidence/fallback mechanism. Added default-mac and auto-other-platform tests; existing external-device tests explicitly choose OpenCV so no real subprocess/network is accidentally accessed. Full offscreen suite: 133 passed.

Updated README and ADR. Latest real-stream smoke attempt failed: source did not produce a frame via isolated hardware/software and OpenCV open timed out. This does not invalidate earlier real hardware evidence, but this attempt is NOT a successful automatic end-to-end acceptance. No camera configuration or reboot performed. Real-source stability remains tracked under 06/07.
