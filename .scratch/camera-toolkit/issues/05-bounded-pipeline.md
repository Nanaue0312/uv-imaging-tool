# 05 — Bounded preview and background recording

Status: ready-for-human
Resolution: resolved
Blocked by: 01, 04
Spec: ../spec.md §§6,7.2

## Scope
Frame ownership/identity, latest-result preview, bounded loss-explicit background recording, minimized redundant display conversion.

## Acceptance
- Detection, preview and records match frame IDs; no raw frame buffer reuse corruption.
- UI does not JPEG-encode or write frame files.
- Recording retains every accepted frame and old CSV/session semantics.
- Overload explicitly stops and preserves completed output; no silent statistical loss or unbounded queues.
- Stop/drain/errors tested at lifecycle boundary; old history/video analysis regressions pass.

## Evidence
`tests/test_capture_pipeline.py`, `tests/test_async_recording.py`, UI workflow and existing video/history tests pass. Live and file-analysis previews use single latest slots; 8-frame recording queue explicitly fails and drains on overflow. Detection annotations are lazy, recording runs off the UI thread, frame IDs/timestamps survive through recorder metadata. Metadata records retain existing linear-in-session-length storage for history; frame buffers/queues are bounded. RTSP option leakage into later file analysis was exposed by regression and fixed.
