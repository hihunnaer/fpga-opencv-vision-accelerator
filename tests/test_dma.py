"""Portable packet tests. The RTL flow-control test is verification/test_dma.sh."""
import struct

import numpy as np
import pytest

from drivers.dma import Component, Result, decode_components, pack_gray


def test_gray_packet_skips_stride_padding():
    a = np.arange(30, dtype=np.uint8).reshape(5, 6)
    assert pack_gray(a[::-1, ::2]) == bytes(a[::-1, ::2].ravel())


@pytest.mark.parametrize("frame", [
    np.zeros((3, 3), np.uint16), np.zeros((3, 3, 3), np.uint8),
    np.zeros((2, 3), np.uint8), np.zeros((1025, 3), np.uint8),
])
def test_bad_frame(frame):
    with pytest.raises(ValueError):
        pack_gray(frame)


def words(*values):
    return struct.pack(f"<{len(values)}I", *values)


def test_empty_and_one_box():
    assert decode_components(words(0xefff0000, 0)) == Result(255, 0, [])
    data = words(2 << 16 | 1, 2 << 16 | 3, 6, 12, 15, 0xef000001, 1 << 16)
    assert decode_components(data, expected_id=0) == Result(0, 1, [Component(1, 2, 3, 2, 6, 12, 15)])
    with pytest.raises(ValueError, match="frame id"):
        decode_components(data, expected_id=1)


@pytest.mark.parametrize("bad", [
    b"", b"partial", words(0, 0), words(0xef000001, 0), words(0xef000000, 1),
    words(0xef000000, 2), words(0xef000000, 769 << 16),
    words(0, 0x00010001, 2, 0, 0, 0xef000001, 1 << 16),
    words(0, 0x00010001, 1, 9, 0, 0xef000001, 1 << 16),
])
def test_bad_packets(bad):
    with pytest.raises(ValueError):
        decode_components(bad)


def test_saturated_count_does_not_truncate():
    records = bytearray()
    for y in range(0, 512, 2):
        for x in range(0, 512, 2):
            records.extend(words(y << 16 | x, 0x00010001, 1, x, y))
    records.extend(words(0xef00ffff, 256 << 16))
    frame = decode_components(records)
    assert len(frame.components) == 65536
    assert frame.components[-1] == Component(510, 510, 1, 1, 1, 510, 510)
