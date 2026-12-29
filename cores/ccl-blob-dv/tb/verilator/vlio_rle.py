"""Result-file reader of tb/verilator/harness_rle.cpp (rle_top). Frame files are written with vlio.write_frames.

Result record (little-endian uint32): 17-word header
    {MAGIC_RES_RLE, idx, frame_id, blob_count, labels_used, framing_err, overflow,
     reg_blob_count, reg_labels_used, reg_stall_cycles, reg_frame_count, reg_status, cycles, nblobs,
     in_stall, accept_span, beats_accepted}
+ nblobs x 7 uint32 {xmin, ymin, w, h, area, sum_x, sum_y} in emission order. The last three header words (and
reg_*) are 0xFFFFFFFF except on the last record of a frame. in_stall = cycles with TVALID=1, TREADY=0 after the
frame's first beat was accepted; accept_span = last - first accepted beat cycle; beats_accepted counts every input
beat of the frame's segment (incl. injected stray / repeated beats).
"""
import struct

import numpy as np

from vlio import RES_FIELDS, write_frames  # noqa: F401

MAGIC_RES_RLE = 0x31454C52
RES_FIELDS_RLE = ("magic",) + RES_FIELDS[1:] + ("in_stall", "accept_span", "beats_accepted")


def read_results_rle(path):
    data = open(path, "rb").read()
    out, off = [], 0
    while off < len(data):
        if off + 68 > len(data):
            raise ValueError("truncated result header")
        hdr = struct.unpack_from("<17I", data, off)
        off += 68
        if hdr[0] != MAGIC_RES_RLE:
            raise ValueError(f"bad magic {hdr[0]:#x}")
        r = dict(zip(RES_FIELDS_RLE, hdr))
        n = r["nblobs"]
        if off + 28 * n > len(data):
            raise ValueError("truncated blob list")
        arr = np.frombuffer(data, dtype="<u4", count=7 * n, offset=off).reshape(n, 7).astype(np.int64)
        off += 28 * n
        r["blobs"] = [tuple(int(v) for v in row) for row in arr]
        out.append(r)
    return out
