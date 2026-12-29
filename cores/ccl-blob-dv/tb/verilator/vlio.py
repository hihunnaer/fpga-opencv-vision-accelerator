"""Binary I/O helpers for the Verilator harness (tb/verilator/harness.cpp --file) and bfs_gate.

Frame file (little-endian uint32), per frame:
    {MAGIC_FRM, w, h, thresh, polarity, mask_mode, morph_en, min_area, flags} + w*h uint8 pixels
    (raster order) zero-padded to a multiple of 4 bytes.
    flags[7:0] = injection type (INJ_*), flags[31:8] = injection argument (position, see harness.cpp).

Result file (harness --out), one record per EOF marker received, little-endian uint32:
    {MAGIC_RES, idx, frame_id, blob_count, labels_used, framing_err, overflow,
     reg_blob_count, reg_labels_used, reg_stall_cycles, reg_frame_count, reg_status, cycles, nblobs}
    + nblobs x 7 uint32 {xmin, ymin, w, h, area, sum_x, sum_y} in emission order.
    idx = index of the input frame. An INJ_MID_SOF frame yields two records (aborted attempt, then the
    full re-sent frame). reg_* are read after the last marker of a frame; on earlier records they are
    0xFFFFFFFF. reg_status is the value before the W1C clear. cycles = cycles from the frame's first
    beat being offered until its marker's TLAST beat.

BFS gate output (bfs_gate): per frame uint32 nblobs + nblobs x 7 int64 (canonical sorted order).
"""
from __future__ import annotations

import struct

import numpy as np

MAGIC_FRM = 0x314D5246
MAGIC_RES = 0x31534552
INJ_NONE, INJ_EARLY_EOL, INJ_LATE_EOL, INJ_MID_SOF, INJ_STRAY = 0, 1, 2, 3, 4
RES_FIELDS = ("magic", "idx", "frame_id", "blob_count", "labels_used", "framing_err", "overflow",
              "reg_blob_count", "reg_labels_used", "reg_stall_cycles", "reg_frame_count", "reg_status",
              "cycles", "nblobs")


def write_frames(path, frames):
    """frames: iterable of dicts {img (HxW uint8), thresh=127, polarity=0, mask_mode=0, morph_en=0,
    min_area=0, inj=0, inj_arg=0}."""
    with open(path, "wb") as f:
        for fr in frames:
            img = np.ascontiguousarray(fr["img"], dtype=np.uint8)
            h, w = img.shape
            flags = (int(fr.get("inj", 0)) & 0xFF) | ((int(fr.get("inj_arg", 0)) & 0xFFFFFF) << 8)
            f.write(struct.pack("<9I", MAGIC_FRM, w, h, int(fr.get("thresh", 127)), int(fr.get("polarity", 0)),
                                int(fr.get("mask_mode", 0)), int(fr.get("morph_en", 0)),
                                int(fr.get("min_area", 0)), flags))
            b = img.tobytes()
            f.write(b + b"\0" * ((-len(b)) % 4))


def read_results(path):
    """Returns a list of dicts (RES_FIELDS + 'blobs': list of 7-tuples in emission order)."""
    data = open(path, "rb").read()
    out, off = [], 0
    while off < len(data):
        hdr = struct.unpack_from("<14I", data, off)
        off += 56
        assert hdr[0] == MAGIC_RES, hex(hdr[0])
        r = dict(zip(RES_FIELDS, hdr))
        n = r["nblobs"]
        arr = np.frombuffer(data, dtype="<u4", count=7 * n, offset=off).reshape(n, 7).astype(np.int64)
        off += 28 * n
        r["blobs"] = [tuple(int(v) for v in row) for row in arr]
        out.append(r)
    return out


MAGIC_RES_RC = 0x52534552
RES_FIELDS_RC = RES_FIELDS + ("reg_allocs", "early")


def read_results_rc(path):
    """Result file of harness_rc.cpp (ccl_top_rc): 16-word header (RES_FIELDS + reg_allocs, early) + blobs.
    labels_used = peak live labels (docs/spec_rc.md); blob_count saturates at 0xFFFF, nblobs does not."""
    data = open(path, "rb").read()
    out, off = [], 0
    while off < len(data):
        hdr = struct.unpack_from("<16I", data, off)
        off += 64
        assert hdr[0] == MAGIC_RES_RC, hex(hdr[0])
        r = dict(zip(RES_FIELDS_RC, hdr))
        n = r["nblobs"]
        arr = np.frombuffer(data, dtype="<u4", count=7 * n, offset=off).reshape(n, 7).astype(np.int64)
        off += 28 * n
        r["blobs"] = [tuple(int(v) for v in row) for row in arr]
        out.append(r)
    return out


def read_bfs(path):
    """bfs_gate output -> list (per frame) of lists of 7-tuples."""
    data = open(path, "rb").read()
    out, off = [], 0
    while off < len(data):
        (n,) = struct.unpack_from("<I", data, off)
        off += 4
        arr = np.frombuffer(data, dtype="<i8", count=7 * n, offset=off).reshape(n, 7)
        off += 56 * n
        out.append([tuple(int(v) for v in row) for row in arr])
    return out
