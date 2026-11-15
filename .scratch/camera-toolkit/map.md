# Camera toolkit implementation graph

Spec: [spec.md](spec.md)
Integration branch: `integration/camera-toolkit`
Review baseline: `acc4c1ea5cd5d1d2199065d4615a9d05ebef2003`

## Execution agreement

User approved preserving existing app changes as a baseline commit, serial execution in this environment, and recommended spec defaults. No subagent tool is available. No worktrees are needed for serial execution. Existing unrelated `install-snow-shot-macos.sh` remains untracked and untouched.

Baseline: `QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q` → 87 passed.

Use the five repository triage values in `Status`. `Resolution: resolved` closes a ticket only when all acceptance checks pass; pending external checks remain open with `Status: ready-for-human` or `needs-info`. Do not close hardware acceptance based on mocks.

## Task graph

- 01 baseline instrumentation / backend feasibility (independent)
- 02 defect model + CAL compatibility (independent)
- 03 project persistence (blocked by 02)
- 04 annotation Tab and capture lifecycle (blocked by 02, 03)
- 05 bounded monitoring / background recording (blocked by 01, 04)
- 06 verified hardware backend (blocked by 01, 05; real-source evidence required)
- 07 review, regression, packaging and acceptance (blocked by 04, 05, 06)

Initial frontier: 01, 02. Software resolutions: 01, 02, 03, 04, 05. Current frontier: 06, isolated hardware adapter implemented and real USB/RTSP evidence captured; awaiting sustained RTSP and final-policy release acceptance. See evidence/live-results.md. 07 remains open; automated review can proceed before its final hardware gate.

The 01 software instrumentation and feasibility milestone is distinct from the real-device benchmark gate in 06/07. Recorder tests were developed alongside the final instrumentation work; no hardware backend was selected ahead of evidence.

## Confirmed test seams

User confirmed all four software seams and separate real-device acceptance before new tests were written.

1. Defect document + CAL public API: edits, undo/redo, geometry, import validation and export contract; does not prove physical Sensor correspondence.
2. Project save/load public API: snapshot fidelity and transactional persistence; does not validate device identity supplied by hardware.
3. Capture/recording public lifecycle with fake external devices: bounded memory, matching frame IDs, stop/errors and artifact compatibility; does not prove real hardware decode.
4. Qt user interaction: tabs, snapshot, view-to-pixel mapping and dirty-state prompts; offscreen tests do not prove native display quality.
5. Separate real-device benchmarks: USB/RTSP codec, hardware evidence, CPU/memory and sustained recording; cannot run without available authorized sources.
