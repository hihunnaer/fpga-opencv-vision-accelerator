"""ctypes oracle for v4.0: jpeg_gen_optimal_table() from the libjpeg-turbo that Pillow bundles,
plus the frequency-distribution families used by gate G2 (scripts/huff_opt_gate.py).

The C function only touches cinfo on an error exit (code length > 32), so callers only pass
distributions the Python model accepts; cinfo is a zeroed buffer. Every distribution keeps the
table's total count below 10^9: above that, merged nodes can no longer be picked (v starts at
10^9), the tree is left incomplete and the C code and the model diverge (both tables are then
invalid anyway). The encoder never gets there: a table holds < 2^29 symbols (W <= 2048,
H <= 65535).
"""
import ctypes
import glob
import os

import numpy as np
import PIL

_LIB = None


class JHUFF_TBL(ctypes.Structure):
    _fields_ = [('bits', ctypes.c_uint8 * 17), ('huffval', ctypes.c_uint8 * 256), ('sent_table', ctypes.c_int)]


def lib_path():
    d = os.path.join(os.path.dirname(os.path.dirname(PIL.__file__)), 'pillow.libs')
    return sorted(glob.glob(os.path.join(d, 'libjpeg-*.so*')))[0]


def c_gen_optimal_table(freq):
    """freq: 256 counts -> (bits[16], huffval) computed by libjpeg-turbo's C code."""
    global _LIB
    if _LIB is None:
        _LIB = ctypes.CDLL(lib_path())
        _LIB.jpeg_gen_optimal_table.restype = None
        _LIB.jpeg_gen_optimal_table.argtypes = [ctypes.c_void_p, ctypes.POINTER(JHUFF_TBL), ctypes.POINTER(ctypes.c_long)]
    cinfo = ctypes.create_string_buffer(4096)
    tbl = JHUFF_TBL()
    f = (ctypes.c_long * 257)(*[int(x) for x in freq], 0)
    _LIB.jpeg_gen_optimal_table(cinfo, ctypes.byref(tbl), f)
    bits = list(tbl.bits[1:17])
    return bits, list(tbl.huffval[:sum(bits)])


FAMILIES = ['sparse', 'dense', 'ties', 'one', 'two', 'dc_like', 'ac_like', 'fibonacci', 'geometric', 'huge']


def distribution(rng, family):
    """256 counts (every count < 10^9) of the given family."""
    f = np.zeros(256, np.int64)
    if family == 'sparse':
        k = int(rng.integers(1, 20))
        f[rng.choice(256, k, replace=False)] = rng.integers(1, 1000, k)
    elif family == 'dense':
        f[:] = rng.integers(0, 100000, 256) * (rng.random(256) < rng.uniform(0.3, 1.0))
    elif family == 'ties':
        k = int(rng.integers(2, 256))
        f[rng.choice(256, k, replace=False)] = rng.choice([1, 2, 3, 5, 8], k) * int(rng.integers(1, 50))
    elif family == 'one':
        f[int(rng.integers(0, 256))] = int(rng.integers(1, 10 ** 9))
    elif family == 'two':
        f[rng.choice(256, 2, replace=False)] = rng.integers(1, 10 ** 6, 2)
    elif family == 'dc_like':          # categories 0..11, peaked
        c = rng.uniform(0.5, 8)
        k = np.arange(12)
        f[:12] = (rng.integers(1, 10 ** 6) * np.exp(-(k - c) ** 2 / rng.uniform(1, 9))).astype(np.int64)
    elif family == 'ac_like':          # (run << 4) | size, EOB and ZRL heavy, long tail
        scale = rng.integers(100, 10 ** 7)
        for r in range(16):
            for s in range(1, 11):
                f[(r << 4) | s] = int(scale * np.exp(-0.45 * r - 0.8 * s) * rng.uniform(0, 2))
        f[0x00] = int(scale * rng.uniform(0.5, 3))
        f[0xF0] = int(scale * rng.uniform(0, 0.05))
    elif family == 'fibonacci':        # extreme skew: unadjusted code lengths far above 16
        k = int(rng.integers(18, 44))
        idx = rng.choice(256, k, replace=False)
        a, b = 1, 1
        for i in idx:
            f[i] = a
            a, b = b, a + b
            if a >= 10 ** 9:
                break
        f[rng.choice(256, int(rng.integers(0, 60)), replace=False)] += rng.integers(0, 3)
    elif family == 'geometric':
        k = int(rng.integers(10, 257))
        idx = rng.choice(256, min(k, 256), replace=False)
        r = rng.uniform(1.2, 2.2)
        for n, i in enumerate(idx):
            f[i] = max(1, int(min(r ** n, 9.9e8)))
    elif family == 'huge':             # large counts (sums pass 10^9: merged nodes never picked again)
        k = int(rng.integers(2, 256))
        f[rng.choice(256, k, replace=False)] = rng.integers(10 ** 7, 10 ** 9, k)
    f = np.minimum(f, 10 ** 9 - 1)
    if f.sum() >= 10 ** 9:             # domain: the table's total count < 10^9 (see huff_opt.py)
        f = np.where(f > 0, np.maximum(1, f * (10 ** 9 - 1 - 257) // int(f.sum())), 0)
    return [int(x) for x in f]
