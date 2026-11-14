# 04 — Exclusive tabs and annotation workflow

Status: ready-for-human
Resolution: resolved
Blocked by: 02, 03
Spec: ../spec.md §§3,6

## Scope
Qt marker canvas and panel; unified source ownership; monitoring/annotation tabs; capture without spot detection in annotation mode.

## Acceptance
- Only actual 1920x1080 frames can be frozen for marking; snapshot stops ongoing capture.
- Point/line, bright/dark, precise deletion, zoom/pan, grid, marks visibility, undo/redo, coordinate/value display.
- Public interaction tests verify geometry including margins and high DPI transforms.
- Project/CAL UI validates errors and offers explicit import behavior.
- Guard unsaved changes, recapture, camera change, tab switch and close.
- Existing recording/file analysis cannot silently stop on tab switch; UVC controls remain functional.

## Evidence
`tests/test_marker_ui.py` covers canvas geometry, drag/undo, exact deletion, tab exclusion, unsaved cancel, failed/cancelled file operations, actual CaptureWorker lifecycle against a fake external RTSP device and background recording through the UI. Offscreen run at QT_SCALE_FACTOR=2 also passed. Existing UVC regression tests pass. A local offscreen screenshot was reviewed; native display and real camera checks remain in 07.
