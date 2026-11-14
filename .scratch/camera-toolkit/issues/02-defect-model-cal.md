# 02 — Defect document and CAL compatibility

Status: ready-for-human
Resolution: resolved
Blocked by: none
Spec: ../spec.md §§3.3,4

## Scope
Implement UI-independent 1080p mark model, click/line edits, undo/redo, import preflight and deterministic atomic CAL export.

## Acceptance
- Tests at public model/file boundary, red then green in vertical slices.
- Strict coordinates/types, unique marks, x/y sorting and exact count.
- Explicit duplicate normalization; conflicts, wrong size/count and malformed records cannot silently mutate document.
- Merge/replace explicit and atomic; empty export blocked pending device semantics.
- Failed writes preserve previous file; known-good literal format round trip verified.

## Evidence
`tests/test_defects.py`: 12 passing cases. Red-first checks recorded for initial interface, undoable line editing, duplicate/conflict handling and atomic export. Existing 1080p samples load with 562 / 1377 unique marks; 720p samples rejected as intended. No real camera correction claim.
