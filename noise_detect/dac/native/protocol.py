"""DAC transfer curve model and XU 0x0c wire format (docs/adr/0002).

17 nodes at setpoints x = 0, 256, ..., 3840, 4095; only the output codes y are
transferred, as 17 x uint16 little-endian (34 bytes). The curve must be
non-decreasing and every y must be within 0..4095.

The Saturation / AT setpoint spans SETPOINT_MIN..SETPOINT_MAX. The host
accepts the full 12-bit range; the device firmware must use the same range.
"""
import csv
import io
import struct

NODES = 17
CODE_MIN = 0
CODE_MAX = 4095
WIRE_SIZE = NODES * 2
# Must match DAC_CONTROL_SETPOINT_MIN/MAX in uvc/dac_control.h.
# The host intentionally permits the full 12-bit setpoint range. Firmware
# must be configured consistently or it may clamp/reject low setpoints.
SETPOINT_MIN = 0
SETPOINT_MAX = CODE_MAX

# XU identity, must match sysdrv/.../f_uvc.c and uvc-gadget.h.
XU_UNIT_ID = 6
XU_SELECTOR = 0x0C
# guidExtensionCode exactly as it appears in the USB descriptor.
XU_GUID_BYTES = bytes([0xA2, 0x9E, 0x76, 0x41, 0xDE, 0x04, 0x47, 0xE3,
                       0x8B, 0x2B, 0xF4, 0x34, 0x1A, 0xFF, 0x00, 0x3B])


class CurveError(ValueError):
    pass


def node_x(i):
    return CODE_MAX if i == NODES - 1 else i * 256


NODE_X = tuple(node_x(i) for i in range(NODES))


def identity():
    return list(NODE_X)


def validate(ys):
    ys = list(ys)
    if len(ys) != NODES:
        raise CurveError("需要 %d 个输出码，实际 %d 个" % (NODES, len(ys)))
    for i, y in enumerate(ys):
        if not isinstance(y, int) or not CODE_MIN <= y <= CODE_MAX:
            raise CurveError("y[%d]=%r 超出 %d..%d" % (i, y, CODE_MIN, CODE_MAX))
        if i and y < ys[i - 1]:
            raise CurveError("曲线必须单调不减：y[%d]=%d < y[%d]=%d" % (i, y, i - 1, ys[i - 1]))
    return ys


def encode(ys):
    return struct.pack("<%dH" % NODES, *validate(ys))


def decode(data):
    if len(data) < WIRE_SIZE:
        raise CurveError("设备返回 %d 字节，需要 %d" % (len(data), WIRE_SIZE))
    return list(struct.unpack("<%dH" % NODES, bytes(data[:WIRE_SIZE])))


def apply(ys, setpoint):
    """Output code for a setpoint; mirrors uvc/dac_curve.c exactly."""
    setpoint = max(CODE_MIN, min(CODE_MAX, int(setpoint)))
    k = min(setpoint // 256, NODES - 2)
    x0, x1 = NODE_X[k], NODE_X[k + 1]
    y0, y1 = ys[k], ys[k + 1]
    span = x1 - x0
    return y0 + (2 * (setpoint - x0) * (y1 - y0) + span) // (2 * span)


def clamp_node(ys, i, y):
    """Clamp a new y for node i so the curve stays valid.

    The value is kept between its neighbours (monotonicity) and within the
    valid output-code range.
    """
    lo = ys[i - 1] if i > 0 else CODE_MIN
    hi = ys[i + 1] if i < NODES - 1 else CODE_MAX
    return max(lo, min(hi, int(round(y))))


def to_csv(ys):
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\n")
    w.writerow(["x", "y"])
    for x, y in zip(NODE_X, validate(ys)):
        w.writerow([x, y])
    return out.getvalue()


def from_csv(text):
    rows = [r for r in csv.reader(io.StringIO(text)) if r and any(c.strip() for c in r)]
    if rows and rows[0][0].strip().lower() == "x":
        rows = rows[1:]
    if len(rows) != NODES:
        raise CurveError("CSV 需要 %d 行数据，实际 %d 行" % (NODES, len(rows)))
    ys = []
    for i, row in enumerate(rows):
        try:
            x, y = int(row[0]), int(row[1])
        except (IndexError, ValueError):
            raise CurveError("第 %d 行格式错误：%r" % (i + 1, row))
        if x != NODE_X[i]:
            raise CurveError("第 %d 行 x=%d，应为 %d（x 固定）" % (i + 1, x, NODE_X[i]))
        ys.append(y)
    return validate(ys)
