"""Host-side DMA payloads for inspection. The transport owns packet boundaries."""
import struct
from typing import NamedTuple


class Component(NamedTuple):
    x: int
    y: int
    width: int
    height: int
    area: int
    sum_x: int
    sum_y: int


class Result(NamedTuple):
    frame_id: int
    peak_live: int
    components: list[Component]


def pack_gray(frame):
    """Copy a two-dimensional unsigned-byte buffer into one row-major packet."""
    view = memoryview(frame)
    if view.format != "B" or view.ndim != 2 or not all(3 <= n <= 1024 for n in view.shape):
        raise ValueError("expected a 3..1024 by 3..1024 uint8 frame")
    return view.tobytes(order="C")


def decode_components(packet, *, expected_id=None):
    """Decode one little-endian packet through and including its TLAST word."""
    data = memoryview(packet).cast("B")
    if len(data) < 8 or (len(data) - 8) % 20:
        raise ValueError("incomplete component packet")
    marker, status = struct.unpack_from("<II", data, len(data) - 8)
    frame_id, peak = (marker >> 16) & 255, status >> 16
    count = (len(data) - 8) // 20
    if marker >> 24 != 0xef or marker & 65535 != min(count, 65535) or count > 512**2:
        raise ValueError("bad frame marker or component count")
    if expected_id is not None and frame_id != expected_id:
        raise ValueError("unexpected frame id")
    if status & 65535 or peak > 768:
        raise ValueError("CCL overflow, framing error or invalid status")
    records = []
    for xy, wh, area, sx, sy in struct.iter_unpack("<5I", data[:-8]):
        x, y, w, h = xy & 65535, xy >> 16, wh & 65535, wh >> 16
        if not (1 <= area <= w * h and x + w <= 1024 and y + h <= 1024 and
                x * area <= sx <= (x + w - 1) * area and y * area <= sy <= (y + h - 1) * area):
            raise ValueError("invalid component geometry")
        records.append(Component(x, y, w, h, area, sx, sy))
    return Result(frame_id, peak, records)
