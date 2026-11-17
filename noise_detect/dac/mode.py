"""DAC mode v1 contract; selector allocation still requires firmware sign-off.

Saturation carries the input; this XU only selects the mapping. Never reuse
legacy selector 0x0c (34-byte curve) for this one-byte protocol.
"""
NORMAL = 0
CALIBRATION_LINEAR = 1
MODE_SELECTOR = 0x0D
MODE_SIZE = 1
MODE_PROTOCOL = 'dac-mode-v1'
# USB descriptor byte order; textual GUID: 41769EA2-04DE-E347-8B2B-F4341AFF003B.
XU_GUID_BYTES = bytes.fromhex('a2 9e 76 41 de 04 47 e3 8b 2b f4 34 1a ff 00 3b')


def mode_units(descriptors: bytes) -> list[int]:
    """Find explicitly advertised mode controls, never infer from product names."""
    units = []
    pos = 0
    while pos < len(descriptors):
        size = descriptors[pos]
        if size < 2 or pos + size > len(descriptors):
            return []
        desc = descriptors[pos:pos + size]
        # CS_INTERFACE / VC_EXTENSION_UNIT, GUID, bNrInPins, baSourceID,
        # bControlSize, bmControls, iExtension (UVC XU descriptor layout).
        if (size >= 24 and desc[1:3] == b'\x24\x06'
                and desc[4:20] == XU_GUID_BYTES):
            control_size_pos = 22 + desc[21]
            if control_size_pos < size:
                control_size = desc[control_size_pos]
                start = control_size_pos + 1
                end = start + control_size
                bit = MODE_SELECTOR - 1
                if (end < size and bit // 8 < control_size
                        and desc[start + bit // 8] & (1 << (bit % 8))):
                    units.append(desc[3])
        pos += size
    return units


def mode(value: object) -> int:
    if type(value) is not int or value not in (NORMAL, CALIBRATION_LINEAR):
        raise ValueError('无效 DAC 模式；需要支持 dac-mode-v1 的固件')
    return value


def decode_mode(payload: bytes) -> int:
    if len(payload) != MODE_SIZE:
        raise ValueError('DAC 模式响应长度错误；请检查固件协议版本')
    return mode(payload[0])


def encode_mode(value: int) -> bytes:
    return bytes([mode(value)])
