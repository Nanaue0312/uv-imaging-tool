# DAC native adapters: provenance and distribution notes

`noise_detect/dac/native/` adapts the user-supplied local repository `dac-curve-gui`, clean source commit `4d2e1d03df592b2df7ab2614e4c8f7bc89823176`.

Imported primitives: `backend_linux.py`, `backend_windows.py`, `backend_macos.py`, `macos_native.py`, `macos_iohost.m`, `protocol.py`. Integration changes include private user-cache helper compilation, compile/transfer deadlines and refusal of ambiguous macOS USB locations. Legacy curve GET is retained only as a capability probe; application IPC exposes only enumeration and setpoint read/write, never curve write or LUT upload.

The supplied source tree has no root license file. Reuse was requested by the user for this project; this is not a declaration of public redistribution rights. Resolve source licensing before public distribution.

Dependencies added: PyUSB and libusb-package, with their package metadata included in the PyInstaller specs. Review the bundled libusb license/source distribution obligations before distributing an executable. Qt Multimedia adds its Qt/FFmpeg runtime components under their applicable licenses; do not treat the existing PyAV FFmpeg license review as a review of every additional multimedia binary.

macOS currently bundles helper source and requires Xcode Command Line Tools to compile into `~/Library/Caches/noise-detect-tool/dac-helper/`. Compilation and packaged-worker entry have been checked locally, not actual dual-device control. A precompiled/signed helper and removal of the compiler prerequisite can be addressed separately before wider distribution.

Windows native code has now been exercised on a Windows 11 x64 host: KS ABI checks, read-only interface enumeration and both packaged worker variants passed. The host had only an Integrated Webcam, not DAC devices; actual DAC control and calibration remain unverified. Linux native execution remains unverified. See `.scratch/dac-calibration/windows-checkpoint.md`; none of these software checks substitutes for dual-device acceptance or resolves distribution licensing.
