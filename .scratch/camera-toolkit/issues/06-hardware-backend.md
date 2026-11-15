# 06 — Verified Apple Silicon acceleration

Status: ready-for-human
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
Real USB and RTSP short tests now available; see `../evidence/live-results.md`. Isolated PyAV/VideoToolbox H.264 adapter, strict first-frame evidence, software/OpenCV fallback and safe process lifecycle implemented; remains opt-in because combined CPU benefit is small in the short live comparison. Persistent RTSP verification, final packaging/runtime and performance acceptance remain open. Do not mark resolved based on the short test alone.
