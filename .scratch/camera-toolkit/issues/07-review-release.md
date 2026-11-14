# 07 — Review, regression and release acceptance

Status: ready-for-human
Blocked by: 04, 05, 06
Spec: ../spec.md §§8,9

## Scope
Serial independent Standards and Spec review against baseline in map.md, fix findings, update README/build artifacts and execute automated and hardware acceptance.

## Acceptance
- Full offscreen regression and git diff checks pass.
- Review report separates standards from spec gaps and records fixes.
- CAL compatibility verified without claiming camera-side correction success.
- USB/RTSP sustained tests and hardware-specific evidence recorded; missing evidence keeps ticket open.
- Branch, commits, completed/pending tickets and limitations reported honestly.

## Software checkpoint
Serial review and fixes recorded in `../evidence/review.md`. Full suite: 127 passed; 2× DPI marker tests: 7 passed. Debug arm64 PyInstaller build succeeded outside repository. No packaged native camera launch, target performance thresholds, sustained real-device checks or camera-side correction validation yet. This ticket remains open.
