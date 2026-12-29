"""huff_opt.py - v4.0: libjpeg-turbo's optimize_coding (two-pass Huffman), golden model.

gen_optimal_table() is jchuff.c jpeg_gen_optimal_table() (T.81 Annex K.2 with libjpeg's
tie rules), checked against the C function itself (scripts/huff_opt_gate.py, ctypes into the
libjpeg-turbo that Pillow bundles):
  * freq[256] = 1 is a pseudo-symbol, so no code word is all ones; it is removed at the end
    from the longest length;
  * each step merges the two smallest non-zero frequencies; ties pick the larger symbol index
    (the scans use <=); v starts at 1,000,000,000, so a frequency or merged sum of 10^9 or
    more is never picked. Precondition: the table's TOTAL count < 10^9 (each count < 10^9 is
    not enough: with a larger total, merged nodes drop out, the tree is incomplete and the
    result differs from libjpeg-turbo 3.2.0's; measured). The encoder holds < 2^29 symbols per
    table (W <= 2048, H <= 65535), far inside;
  * code lengths over 16 are folded back with the Annex K.2 adjust_BITS loop;
  * HUFFVAL is sorted by the *unadjusted* code length, then by symbol value.
Counting happens per table, not per component: Cb and Cr share table 1, so their counts add.
"""

MAX_V = 1000000000


class CodeLengthOverflow(Exception):
    """A code length above 32 (libjpeg: JERR_HUFF_CLEN_OVERFLOW)."""


def code_sizes(freq_in):
    """Huffman code length per symbol 0..256 (256 = pseudo-symbol), before K.2 adjustment."""
    assert len(freq_in) == 256
    freq = [int(x) for x in freq_in] + [1]
    codesize = [0] * 257
    others = [-1] * 257
    while True:
        c1, v = -1, MAX_V                       # smallest non-zero count; ties -> larger index
        for i in range(257):
            if freq[i] and freq[i] <= v:
                v, c1 = freq[i], i
        c2, v = -1, MAX_V                       # next smallest
        for i in range(257):
            if freq[i] and freq[i] <= v and i != c1:
                v, c2 = freq[i], i
        if c2 < 0:
            break
        freq[c1] += freq[c2]
        freq[c2] = 0
        codesize[c1] += 1
        while others[c1] >= 0:
            c1 = others[c1]
            codesize[c1] += 1
        others[c1] = c2
        codesize[c2] += 1
        while others[c2] >= 0:
            c2 = others[c2]
            codesize[c2] += 1
    return codesize


def gen_optimal_table(freq_in):
    """freq_in: 256 counts (symbol 0..255). Returns (bits[16], huffval list)."""
    codesize = code_sizes(freq_in)
    bits = [0] * 33
    for i in range(257):
        if codesize[i]:
            if codesize[i] > 32:
                raise CodeLengthOverflow(codesize[i])
            bits[codesize[i]] += 1
    i = 32
    while i > 16:                               # Annex K.2 adjust_BITS
        while bits[i] > 0:
            j = i - 2
            while bits[j] == 0:
                j -= 1
            bits[i] -= 2
            bits[i - 1] += 1
            bits[j + 1] += 2
            bits[j] -= 1
        i -= 1
    while bits[i] == 0:
        i -= 1
    bits[i] -= 1                                # drop the pseudo-symbol
    huffval = [s for L in range(1, 33) for s in range(256) if codesize[s] == L]
    return bits[1:17], huffval


def symbol_counts(symbols_by_table):
    """[(table_class, table_id, symbol), ...] -> {(class, id): [256 counts]}."""
    out = {}
    for tc, th, s in symbols_by_table:
        out.setdefault((tc, th), [0] * 256)[s] += 1
    return out


def derived_codes(bits, huffval):
    """jpeg_make_c_derived_tbl: symbol -> (code, length)."""
    codes, code, p = {}, 0, 0
    for L in range(1, 17):
        for _ in range(bits[L - 1]):
            codes[huffval[p]] = (code, L)
            code += 1
            p += 1
        code <<= 1
    return codes
