# 06 — Verified Apple Silicon acceleration

Status: needs-info
Blocked by: 01, 05
Spec: ../spec.md §7.3

## Scope
Integrate only a backend validated against real source formats and total CPU-transfer costs. Retain software fallback and accurate runtime status. Raw USB does not require decode.

## Acceptance
- Runtime evidence distinguishes active hardware, software, not applicable and unknown.
- Unsupported codec/backend fails safely or falls back with explicit state.
- USB and RTSP verified separately; requested acceleration alone is not proof.
- Dependency packaging/licensing checked; benchmark with same source and recording semantics demonstrates benefit.

## Pending external evidence
Actual USB format, RTSP source and device access; performance threshold after baseline. Do not mark resolved using simulated tests.
