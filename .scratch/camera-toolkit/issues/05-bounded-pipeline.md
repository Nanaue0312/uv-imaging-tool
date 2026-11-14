# 05 — Bounded preview and background recording

Status: ready-for-agent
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
