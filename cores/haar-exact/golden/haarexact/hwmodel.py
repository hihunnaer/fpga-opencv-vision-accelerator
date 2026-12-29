"""Bit-level models of the arithmetic blocks used by the RTL (integer-only formulations).

Every function here is cross-checked against the float reference (numpy float32 /
OpenCV semantics) by tests/test_hwmodel.py.
"""
import struct

import numpy as np

# nf values in [23425601, 3808124100] where (float)(1/sqrt((double)nf)) is NOT the
# correctly rounded nf^-1/2.  Found by an exhaustive search (scripts/vnf_exhaustive.c);
# value = ulp correction to apply to the correctly rounded result.
VNF_EXCEPTIONS = {
    274349613: +1,
    1097398452: +1,    # the only one reachable from a 22x22 8-bit window
    1433373338: +1,
    1715443077: -1,
    3288334385: -1,
}
NF_MIN_PASS = 23425600       # variance gate: nf > 484^2 * 100


def f32bits(v):
    return struct.unpack('<I', struct.pack('<f', float(np.float32(v))))[0]


def bits2f32(b):
    return np.float32(struct.unpack('<f', struct.pack('<I', b & 0xffffffff))[0])


def isqrt(n):
    import math
    return math.isqrt(n)


def rsqrt_hw(nf):
    """vnf bits as the RTL computes them: correctly rounded nf^-1/2 + exception table.
    Valid for 2^24 < nf < 2^32."""
    assert (1 << 24) < nf < (1 << 32)
    rem, q = 1 << 24, 0
    for _ in range(58):
        rem <<= 1
        q <<= 1
        if rem >= nf:
            rem -= nf
            q |= 1
    r = isqrt(q)
    L = r.bit_length()
    r25 = r >> (L - 25)
    M = (r25 + 1) >> 1
    E = L + 85
    if M == (1 << 24):
        M >>= 1
        E += 1
    b = (E << 23) | (M & 0x7fffff)
    return b + VNF_EXCEPTIONS.get(nf, 0)


def fmul_int_f32(v, vb):
    """float32 bits of RN((float)v * vnf) for integer v (|v| < 2^20) and positive normal vnf bits."""
    if v == 0:
        return 0
    s = 1 if v < 0 else 0
    a = -v if v < 0 else v
    Ev = (vb >> 23) & 0xff
    Mv = (vb & 0x7fffff) | 0x800000
    P = a * Mv
    L = P.bit_length()          # 24..44
    sh = L - 24
    m = P >> sh
    if sh > 0:
        rem = P & ((1 << sh) - 1)
        half = 1 << (sh - 1)
        if rem > half or (rem == half and (m & 1)):
            m += 1
    E = Ev + sh
    if m == (1 << 24):
        m >>= 1
        E += 1
    return (s << 31) | (E << 23) | (m & 0x7fffff)


def f32_key(b):
    """Map float32 bits to a signed integer with the same ordering (+0 == -0)."""
    mag = b & 0x7fffffff
    return -mag if (b >> 31) else mag


def f32_lt(a, b):
    return f32_key(a) < f32_key(b)


def leaf_fixed(b):
    """float32 bits -> integer in units of 2^-38 (hardware shift; requires 112 <= E <= 133)."""
    mag = b & 0x7fffffff
    if mag == 0:
        return 0
    E = (b >> 23) & 0xff
    M = (b & 0x7fffff) | 0x800000
    assert 112 <= E <= 133
    v = M << (E - 112)
    return -v if (b >> 31) else v


def to_signed(v, bits):
    v &= (1 << bits) - 1
    return v - (1 << bits) if v >> (bits - 1) else v
