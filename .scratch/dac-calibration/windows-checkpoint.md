# Windows remote validation — 2026-11-15

## Environment and scope

User authorized SSH testing on the Windows machine, preferring D:. No credentials are stored in project files or reports.

- Windows 11 build 26200, AMD64; ordinary `test` account, no elevation.
- Isolated root: `D:\noise-toolkit-test\469eaff-20261115-a7c2`.
- Source application revision: `469eaff`; subsequent changes are test portability annotations, a Windows ABI test and acceptance documentation/scripts. Production source was not changed for this Windows run.
- uv 0.13.5 downloaded from the official GitHub release and checked against its archive SHA256. Managed Python 3.13.17, locked dependencies, virtual environment, uv cache, temporary files and builds placed under the D: test root. No global Python install or PATH changes.
- WMI OS inventory was denied to this account; used non-privileged environment/DriveInfo queries instead. No permission changes were attempted.

## Tests

Initial run: **164 passed, 5 failed**. Failures were tests invoking macOS/POSIX-only code on Windows: POSIX `select()` on decoder pipes and extensionless executable/chmod semantics for the macOS UVC helper. Windows RTSP production routing remains OpenCV; this does not add Windows VideoToolbox support.

Declared platform constraints for the one POSIX pipe test and six macOS-helper filesystem tests (two of those had passed incidentally on Windows without exercising POSIX permissions). Added a Windows-only test loading actual WinDLL bindings and checking KS GUID/property/node sizes, field offsets and 8-byte alignment.

Final Windows result: **163 passed, 7 explicitly skipped**, 20.29 seconds. No DAC/core/UI tests were skipped. The full suite includes simulated complete 17-point workflow, native worker protocol, persistence, recovery and Qt offscreen interaction. This is not a visible desktop or camera-stream acceptance test.

Local macOS regression after these test changes: **169 passed, 1 skipped**; the skipped test is the native Windows ABI check, which passed on Windows.

## Real read-only discovery

Qt Multimedia and native KS interfaces both enumerate **Integrated Webcam**. No supported DAC devices found. The ordinary webcam was correctly rejected as a DAC device; no name-based fallback was used.

No webcam preview was started. No real setpoint was written. Two supported DAC cameras and the calibration preconditions are still needed for hardware acceptance.

## Packaging and native executable smoke

Both Windows x64 onefile binaries built successfully:

- `dist\NoiseDetectTool.exe`: 124,954,258 bytes.
- `dist\NoiseDetectTool_Debug.exe`: 124,958,134 bytes.

Both binaries successfully executed `--dac-worker <request-file> <reply-file>` with read-only `list`: exit 0, `{"ok":true,"value":[]}`, empty stderr. The release binary is a windowed executable, so this also verifies file IPC without standard streams on actual Windows. See `evidence/windows-packaged-smoke.json` for SHA256 and timings (8.19s / 4.48s including cold extraction).

Launcher `run-toolkit.bat` is available in the root, with TEMP/TMP/MPL cache redirected under D:. It was created but not launched: normal application startup currently probes local video devices, and this test did not activate the laptop webcam. Full interactive desktop validation remains a separate step.

## Additional RTSP probe

Tried the previously authorized internal RTSP source with the Windows headless monitor benchmark (60 requested measured frames). It did not produce a successful report. A separate TCP connection check to that source's port 554 timed out after 3 seconds before an RTSP reply could be obtained. Treat this as an uncompleted source-connectivity test, not a decoder pass or proof that the camera service is faulty. No network/firewall/device configuration was changed.

## Artifacts

Project evidence: `evidence/windows-{environment,readonly,packaged-smoke}.json`, `evidence/windows-pytest.txt`.

Full remote logs and JUnit output remain at `<root>\logs`; builds at `<root>\dist`; source and virtual environment at `<root>\repo`. Logs retrieved locally to `/tmp/noise-windows-evidence` for inspection. No camera images or credentials were captured.

Open gates: physical dual-DAC calibration/restoration, interactive packaged GUI, Linux testing and distribution/license review. Windows software/native-ABI/readonly-enumeration/packaging is now measured, not just simulated on macOS.
