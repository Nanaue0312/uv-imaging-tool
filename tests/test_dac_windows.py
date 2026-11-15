"""Native Windows ABI check; imports real WinDLL bindings without device I/O."""
import ctypes
import sys

import pytest


@pytest.mark.skipif(sys.platform != 'win32', reason='Requires native Windows ctypes/KS ABI')
def test_windows_ks_structures_match_sdk_alignment():
    from noise_detect.dac.native.backend_windows import (
        GUID, KSPROPERTY, KSP_NODE,
        KSPROPERTY_VIDEOPROCAMP_S, KSPROPERTY_VIDEOPROCAMP_NODE_S,
    )
    assert ctypes.sizeof(GUID) == 16
    assert ctypes.sizeof(KSPROPERTY) == 24
    assert ctypes.alignment(KSPROPERTY) == 8
    assert ctypes.sizeof(KSP_NODE) == 32
    assert KSP_NODE.NodeId.offset == 24
    assert KSP_NODE.Reserved.offset == 28
    assert ctypes.sizeof(KSPROPERTY_VIDEOPROCAMP_S) == 40
    assert KSPROPERTY_VIDEOPROCAMP_S.Value.offset == 24
    assert ctypes.sizeof(KSPROPERTY_VIDEOPROCAMP_NODE_S) == 48
    assert KSPROPERTY_VIDEOPROCAMP_NODE_S.Value.offset == 32
