# 03 — Snapshot project persistence

Status: ready-for-human
Resolution: resolved
Blocked by: 02
Spec: ../spec.md §5

## Scope
Versioned marker project with unannotated 1080p 8-bit snapshot and mark data, safe metadata, atomic publication and load validation.

## Acceptance
- Public save/load round trip preserves pixels and marks.
- Subsequent source-buffer writes cannot modify snapshot.
- Reject wrong dimensions/dtype/version, corrupt or missing files and unsafe frame paths.
- Failed writes do not replace valid previous project; dirty flag only cleared on successful save.
- No RTSP credentials or complete URLs persisted.

## Evidence
`tests/test_defect_project.py`: 11 passing cases, initial round-trip introduced red-first. Uses immutable bytes-backed RGB snapshot. Immutable content-addressed `frame-<sha256>.png` blobs replace the illustrative fixed `frame.png` name so publishing a new snapshot cannot corrupt the previous manifest on failure. Source kind, capture time and available non-sensitive USB identity / RTSP host label are persisted; full URLs and credential-like identifiers are rejected.
