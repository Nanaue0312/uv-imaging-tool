# DAC integration checkpoint

## Implemented

- Third mutually exclusive DAC tab, stable top target connection bar, page-local reference selection and file/calibration controls.
- Whole-frame grayscale dual previews through Qt Multimedia, one latest-frame slot each, delivery-thread monotonic timestamps, no duplicate OpenCV capture while the DAC page is open.
- Manual 17-point input selection, slider/spin plus explicit apply, fresh-sample recording, full valid LUT preview/export, partial project save/load.
- Background serialized control jobs and native subprocess deadlines. No curve writes or automatic upload in the application API.
- macOS IOUSBLib, Windows KS/VideoProcAmp, Linux V4L2 implementations adapted from the reference project; no runtime dependency on its path.
- Exact capture/control association, persistent USB serial identity separated from attachment/route and connection-only IDs. Duplicated or absent serials do not become trustworthy persistent identities; ambiguous physical pairs are rejected.
- Activity locks shared device/PU controls and tab switching; disconnect/stale previews stop calibration and attempt independent restoration. Shutdown waits for restoration. Failed readback/restoration is not reported as success.

## Verification

- `QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q`: **169 passed**.
- `QT_QPA_PLATFORM=offscreen QT_SCALE_FACTOR=2 .venv/bin/python -m pytest tests/test_dac_ui.py tests/test_compact_layout.py -q`: **9 passed**.
- Pure interpolation against firmware golden fixture: 13 curves × 4096 entries, all equal (earlier core checkpoint; `golden-comparison.json`).
- UI simulation: complete 17-point flow, restoration, save, switching; identity mismatch; stale samples; camera-error disconnect with one restoration failure; unapplied input gating; close waits for restoration; rescan errors remain visible.
- Public device tests: exact matching/ambiguity, duplicate serial downgrade, subprocess timeout, closed connection, Windows-windowed file IPC, replacement rejected before write.
- `git diff --check` and Python compile checks passed.
- 1280×800 offscreen screenshot inspected, stored outside repo at `/tmp/noise-toolkit-dac-layout.png`; device enumeration mocked, no real camera activated.
- macOS arm64 Debug build completed: `/tmp/noise-toolkit-dac-build.7bpjao/dist/NoiseDetectTool_Debug` (~123 MB). Final log: `/tmp/noise-toolkit-dac-build.7bpjao/build-final.log`.
- Final packaged `--dac-worker <request-file> <reply-file>` entry successfully returned the expected unsupported-operation response. This loads native dependencies but does not enumerate/control devices or launch the GUI.
- macOS native helper compiled successfully into the user cache. No USB operation executed.

## Limitations / open acceptance

No real DAC write or dual-camera calibration was performed. Windows/Linux native code has not run in those OS environments; mocked packaging branches do not establish OS driver compatibility. Packaged full GUI/hardware operation remains to be verified.

No fresh-context review agent or knowledge graph was available; review used direct source inspection and tests. Fixed during serial review: record button enabling for unapplied inputs, stale-stream shutdown without driver error, native routing without a macOS location, old restore results masking new discovery failures, connection-only identities surviving implicit disconnect, and windowed-worker standard-stream assumptions.

Real device identities and calibration preconditions must be confirmed before hardware writes. Public distribution still requires source/dependency license review; see `docs/third-party/dac-native.md`. macOS currently needs CLT for first helper compilation.
