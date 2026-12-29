"""Divider-free quantizer: libjpeg-turbo compute_reciprocal() scheme.

For divisor d = 8*Q (Q in 1..255):
    b  = floor(log2 d); r = 16 + b
    fq = 2^r // d ; fr = 2^r % d ; c = d // 2
    fr == 0 (d power of two): fq >>= 1, r -= 1
    fr <= c                  : c += 1
    else                     : fq += 1
    |q| = ((|x| + c) * fq) >> r,  sign restored afterwards.
The RTL stores (fq:16, c:11, r:5) in a 256-entry ROM indexed by Q.
"""
import numpy as np


def compute_reciprocal(q):
    d = 8 * q
    b = d.bit_length() - 1
    r = 16 + b
    fq, fr = divmod(1 << r, d)
    c = d // 2
    if fr == 0:
        fq >>= 1
        r -= 1
    elif fr <= c:
        c += 1
    else:
        fq += 1
    assert 0 < fq < (1 << 16) and c < (1 << 11) and r < 32
    return fq, c, r


RECIP = [compute_reciprocal(q) if q else (0, 0, 0) for q in range(256)]


def quant_recip(x, q):
    fq, c, r = RECIP[q]
    a = np.abs(x).astype(np.int64)
    m = ((a + c) * fq) >> r
    return np.where(x < 0, -m, m)


def exhaustive_proof(limit=16384):
    x = np.arange(-limit, limit + 1, dtype=np.int64)
    mism, worst_prod = 0, 0
    for q in range(1, 256):
        d = 8 * q
        a = np.abs(x)
        ref = np.where(x < 0, -((a + d // 2) // d), (a + d // 2) // d)
        got = quant_recip(x, q)
        mism += int(np.count_nonzero(ref != got))
        fq, c, r = RECIP[q]
        worst_prod = max(worst_prod, (limit + c) * fq)
    return dict(cases=int(x.size) * 255, mismatches=mism, max_product_bits=worst_prod.bit_length())


if __name__ == '__main__':
    print(exhaustive_proof())
