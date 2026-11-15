# Device inventory refresh policy

User requested one device-list refresh at application startup, then explicit manual refresh only; entering DAC must not enumerate devices again.

Implemented:
- Cache OpenCV and Qt video inventories at startup.
- Switching between DAC and other tabs only repopulates from cached inventories; no device discovery runs on tab entry/exit.
- Preserve separate target selections and the reference selection. Explicit refresh preserves still-present devices; a removed reference becomes unselected, never a different camera.
- DAC manual refresh enumerates Qt devices without running OpenCV's capture probe. Normal-mode manual refresh updates its capture inventory and the Qt inventory.
- Read-only disconnect checks while streams are connected remain enabled; they do not repopulate the selection lists. DAC control discovery is still explicit, and connection/control identity invalidation remains intact.

Verification:
- New public UI test counts both enumerators: once at startup, unchanged through repeated tab switches, increment only on manual refresh; checks preserved selection and safe handling of reference removal.
- Local macOS: 170 passed, 1 Windows-only skip.
- Remote Windows: 164 passed, 7 macOS/POSIX-only skips (12.28s).
- Windows Release build succeeded in a new sibling directory; existing source/binaries were not overwritten. No real preview or DAC writes during this validation.

New launcher:
`D:\noise-toolkit-test\469eaff-20261115-a7c2\manual-refresh\run-toolkit.bat`

Binary: `manual-refresh\dist\NoiseDetectTool.exe`, 124954700 bytes.
SHA256: `ae01a2daa7459af4d864e2817346a814b42eb3fabed004da7b06e5efda409606`.
Remote test/build logs: `manual-refresh\logs`. Built from base 0e756b3 plus this refresh-policy patch.
