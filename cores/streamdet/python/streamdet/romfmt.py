"""ROM / parameter hex formats shared by the RTL generator, the conv engines and their testbenches.

Weight ROM (one file per conv layer), $readmemh format, one word per line, `depth = fold` lines.
  fold address a = pe_grp*(CIN//SIMD) + simd_grp
  word width     = PE*SIMD*KK*4 bits, KK = 9 (3x3) or 1 (1x1)
  nibble index   = (pe*SIMD + simd)*KK + t        (t = ky*3+kx for 3x3, 0 for 1x1)
  nibble value   = w[co = pe_grp*PE + pe, ci = simd_grp*SIMD + simd, ky, kx] as 4-bit two's complement
  bit offset of nibble i = 4*i  (nibble 0 is the LSB of the word)

Requant parameter ROM (one file per conv layer), COUT lines of 64 bits:
  [63:32] bias (int32, two's complement)   [31:16] M0 (uint16)   [5:0] shift   (other bits 0)
  line index = output channel co
"""
from __future__ import annotations

import numpy as np


def fold_params(cin: int, cout: int, interval: int):
    """Contract §5: smallest power-of-two P=SIMD*PE with CIN*COUT/P <= interval."""
    p = 1
    while cin * cout // p > interval and p < cin * cout:
        p *= 2
    simd = min(cin, p)
    pe = p // simd
    return simd, pe, cin * cout // p


def layer_intervals(F: int):
    return [F, 4 * F, 16 * F, 64 * F, 64 * F]


def weight_words(w: np.ndarray, simd: int, pe: int):
    """w: (COUT, CIN, k, k) int in [-8,7]. Returns list of python ints (one per fold address)."""
    cout, cin, k, _ = w.shape
    kk = k * k
    assert cin % simd == 0 and cout % pe == 0
    words = []
    for pg in range(cout // pe):
        for sg in range(cin // simd):
            v = 0
            for p in range(pe):
                for s in range(simd):
                    for t in range(kk):
                        val = int(w[pg * pe + p, sg * simd + s, t // k, t % k]) & 0xF
                        v |= val << (4 * ((p * simd + s) * kk + t))
            words.append(v)
    return words


def write_hex(path: str, words, width_bits: int):
    nd = (width_bits + 3) // 4
    with open(path, "w") as f:
        for v in words:
            assert 0 <= v < (1 << width_bits)
            f.write(f"{v:0{nd}x}\n")


def write_weight_rom(path: str, w: np.ndarray, simd: int, pe: int):
    k = w.shape[2]
    write_hex(path, weight_words(w, simd, pe), pe * simd * k * k * 4)


def write_weight_rom_serial(path: str, w: np.ndarray):
    """Nano tap-serial engine (rtl/sd_nano_conv.sv): one 4-bit weight per word, address = flat
    index of w[co, ci, ky, kx] (co outer ... kx inner), depth COUT*CIN*k*k."""
    write_hex(path, [int(v) & 0xF for v in np.asarray(w).reshape(-1)], 4)


def qparam_words(bias, m0, sh):
    out = []
    for b, m, s in zip(bias, m0, sh):
        b, m, s = int(b), int(m), int(s)
        assert -(1 << 31) <= b < (1 << 31) and 1 <= m <= 65535 and 1 <= s <= 47
        out.append(((b & 0xFFFFFFFF) << 32) | (m << 16) | s)
    return out


def write_qparam_rom(path: str, bias, m0, sh):
    write_hex(path, qparam_words(bias, m0, sh), 64)
