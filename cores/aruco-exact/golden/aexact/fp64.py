"""Integer-only model of the few IEEE-754 binary64 operations the front-end needs.

approxPolyDP / the corner-distance test compare *integers* against products of
doubles (eps = n*rate, eps^2, eps^2*L). The hardware reproduces these with a small
sequential double multiplier (round-to-nearest-even, positive normal operands
only) plus an int->double converter; positive doubles order like their bit
patterns, so every comparison becomes an unsigned 64-bit compare.

Everything here is pure integer arithmetic so it maps 1:1 onto RTL, and is
checked against numpy float64 in tests/g1_oracle.py.
"""
import struct

BIAS = 1023


def f2b(x):
    return struct.unpack("<Q", struct.pack("<d", float(x)))[0]


def b2f(b):
    return struct.unpack("<d", struct.pack("<Q", b))[0]


def i2d(v):
    """Exact unsigned int (< 2^53) -> double bits."""
    assert 0 <= v < (1 << 53)
    if v == 0:
        return 0
    msb = v.bit_length() - 1
    mant = (v << (52 - msb)) & ((1 << 52) - 1)
    return ((msb + BIAS) << 52) | mant


MIN_NORMAL = 1 << 52
MAX_FINITE = 0x7FEFFFFFFFFFFFFF


def fmul(a, b):
    """Product of two non-negative doubles given as bits; RNE. Zero handled,
    denormals/inf/nan not supported (never reached by this design)."""
    ea, eb = (a >> 52) & 0x7FF, (b >> 52) & 0x7FF
    if ea == 0 or eb == 0:
        # +0, or a denormal operand: treated as 0 (RTL looks at the exponent only)
        return 0
    ma = (a & ((1 << 52) - 1)) | (1 << 52)
    mb = (b & ((1 << 52) - 1)) | (1 << 52)
    p = ma * mb                      # 105 or 106 bits
    e = ea + eb - BIAS
    if p >> 105:                     # 1x.xxx -> normalise
        sh = 53
        e += 1
    else:
        sh = 52
    q = p >> sh
    rem = p & ((1 << sh) - 1)
    half = 1 << (sh - 1)
    if rem > half or (rem == half and (q & 1)):
        q += 1
        if q >> 53:
            q >>= 1
            e += 1
    # saturate instead of producing denormals / inf (RTL does the same). For the only use
    # in this design -- comparisons against non-negative integers -- a positive result
    # below 2^-1022 behaves like any denormal and a result >= 2^1024 like +inf, so the
    # comparison outcome is the IEEE one unless the IEEE product rounds to exactly 0.
    if e <= 0:
        return MIN_NORMAL
    if e >= 0x7FF:
        return MAX_FINITE
    return (e << 52) | (q & ((1 << 52) - 1))


def half(a):
    """0.5 * a (exact for normal a)."""
    if a == 0 or a == MIN_NORMAL:     # min normal / 2 is a denormal: flush to 0 (RTL too);
        return 0                      # le_int(m, 0) == le_int(m, tiny) for any integer m
    return a - (1 << 52)


def le_int(m, dbits):
    """m (unsigned int) <= double(dbits)  (dbits >= 0)."""
    return i2d(m) <= dbits


def lt_int(m, dbits):
    return i2d(m) < dbits
