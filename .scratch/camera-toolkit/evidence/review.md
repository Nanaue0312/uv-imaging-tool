# Integration review (software checkpoint)

Fixed point: `acc4c1ea5cd5d1d2199065d4615a9d05ebef2003`.
Reviewed implementation commits: `3422a71`, `090dd63`, plus the follow-up fixes described below.
Diff command: `git diff acc4c1e...HEAD`.
Spec: `../spec.md`. Standards: root `AGENTS.md`, `docs/agents/*`, `GLOSSARY.md`, TDD public seams confirmed in `../map.md`, Fowler smell baseline from code-review skill.

Method: serial direct-source review, not independent subagents (unavailable; user approved serial execution). Graph indexing and coverage calls failed because the configured executable is missing; direct source, diff inspection and tests were used. This is bounded review, not proof of exhaustiveness.

## Standards

- No repository-specific hard violation identified in the reviewed changes.
- Possible Divergent Change: `MainWindow` still owns UI composition and source/recording lifecycle. This predates the work; new annotation model, file I/O, canvas, panel and recorder are separate modules. A further controller extraction is optional follow-up, not a new framework added speculatively.
- Removed redundant video-analysis enablement assignment found during review.
- Existing UVC work and unrelated script preserved; new test seams agreed before tests. Red-first cycles exercised public CAL/model, project, canvas, capture, recording and diagnostic boundaries.

## Spec

### Fixed before this checkpoint

1. A source-disconnect exception could leave background recording marked `completed`. Added a red regression at capture/recorder lifecycle boundary, propagated safe failure to the recorder, drained accepted frames and verified `status=failed`.
2. Session resolution could be based on backend-reported dimensions rather than actual accepted pixels. Recorder now sets resolution from the first successfully written frame.
3. Late UVC signals from a previous device could update the new device's controls. Added stale-sender guards consistent with camera-open/error/finished guards.
4. RTSP low-latency environment options previously leaked into later file analysis, dropping its first frame. Scoped options at open and restored prior environment; three-frame file tests pass.
5. Failed benchmark recording finalization initially lacked a failed status. Red-first regression now verifies an interrupted diagnostic is not reported completed.

### Still open, not presented as complete

- **06 hardware backend**: no production VideoToolbox adapter or verified hardware/software fallback path integrated. Current UI accurately says unknown. System FFmpeg capability is not active decode proof.
- **06/07 performance acceptance**: no real USB / RTSP five-minute baseline, 30-minute recording test, target performance thresholds or real-source end-to-end benefit demonstrated. Diagnostics and short synthetic runs are available.
- **07 real-device/release acceptance**: `.cal` software compatibility checked, not actual camera-side correction. Offscreen Qt interactions and debug arm64 build checked, not packaged native interaction, minimum-OS deployment, production signing or cross-platform delivery.

## Verification

- `QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q`: **127 passed**.
- `QT_QPA_PLATFORM=offscreen QT_SCALE_FACTOR=2 .venv/bin/python -m pytest tests/test_marker_ui.py -q`: **7 passed**.
- `git diff --check`: passed.
- PyInstaller debug arm64 build succeeded using the existing spec, with work/dist paths under `/tmp/noise-toolkit-build.DMgCBV/`; binary is `/tmp/noise-toolkit-build.DMgCBV/dist/NoiseDetectTool_Debug` (~95 MB).
- Build warning list was inspected: platform/optional/dynamic package imports; no newly added `noise_detect` module reported missing. Build success alone does not certify packaged runtime.
- Packaged application was NOT launched because startup scans/opens cameras; target-device authorization is still pending.
- Offscreen annotation screenshot inspected locally at `/tmp/noise-toolkit-marker.png` (synthetic pixels only).

## UI changes (review summary)

| Before | After |
| --- | --- |
| One monitoring workflow | Two exclusive tabs with shared source/PU controls |
| No annotation canvas | Pixel-coordinate Qt canvas, zoom/pan/grid, bright/dark marks, exact delete and undo/redo |
| No editable marker project | Snapshot project with dirty-state prompts and separate CAL export |
| Frame encoding/writing in UI callback | Bounded background recorder and asynchronous drain |
| Two full display objects per live frame | Selected-view rendering and lazy annotations |
| No decode evidence status | Explicit unknown status; no unsupported hardware claim |

Summary: Standards — 0 identified hard violations, 1 nonblocking architectural heuristic. Spec — 5 findings fixed, 3 external/hardware/release gaps remain open. Tickets 06 and 07 are not resolved.
