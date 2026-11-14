# 01 — Performance baseline and backend feasibility

Status: ready-for-agent
Blocked by: none
Spec: ../spec.md §§7,8

## Scope
Add a reproducible, credential-safe benchmark entry point for actual capture and processing; document environment, OpenCV backend capabilities and candidate Apple Silicon acceleration. Do not open devices or transmit RTSP credentials without an available authorized source. Separate software instrumentation completion from external measurements.

## Acceptance
- Baseline test suite and environment recorded.
- Benchmark reports stage timings, throughput, CPU accounting and memory; no sensitive URLs in output.
- USB and RTSP real-codec / hardware evidence recorded if available; otherwise explicitly pending.
- Hardware choice grounded in measured support rather than backend name.
