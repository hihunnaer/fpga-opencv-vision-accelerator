"""v3 golden: cv2.BFMatcher(NORM_HAMMING)-exact brute-force matcher + the exact output stream of
rtl/fbe_bfm.sv (docs/spec_v3.md).

Reference semantics (measured on opencv 5.1.0, checked by model/check_bfm_golden.py):
  match : j* = argmin_j d(i, j), ties -> smallest j; one result per query, ordered by i
  knn   : the k smallest (d, j) in lexicographic order (stable argsort)
  cross : keep i iff argmin_i' d(i', f(i)) == i (ties -> smallest i), f = forward match
  ratio : pass iff a second neighbour exists and den*d1 < num*d2 (integers)
  M == 0 or N == 0 : no results

Descriptors are (n, 32) uint8 arrays in OpenCV layout (byte b = bits [8b+7:8b] of the 256-bit
descriptor; 64-bit word w = bytes 8w..8w+7 little endian, model/brief_golden.words_to_bytes).

RTL stream format (fixed here and in the header comment of rtl/fbe_bfm.sv)
--------------------------------------------------------------------------
Input (s_t_axis train / s_q_axis query, 64-bit): 4 beats per descriptor, word w = descriptor bits
[64w+63:64w]; tlast ends the set. tlast on word position 3 ends the set after that descriptor;
tlast on position 0 is a pure terminator beat (its data is ignored; an empty set is a single
terminator beat); tlast on position 1 or 2 drops the partial descriptor and sets the fmt flag.
Train descriptors beyond max_t and query descriptors beyond max_q are not used (flags t_ovf / q_ovf).

Output record (m_axis, 64-bit, one per emitted result, in query order):
  [63:60] 4'h3
  [59]    pass    = valid2_int & (den*d1 < num*d2)   (computed in every mode, from the true second)
  [58]    valid2  = (mode != 0) & (M >= 2)
  [57:49] d2      second distance        (0 when valid2 == 0)
  [48:39] j2      second train index     (0 when valid2 == 0)
  [38:30] d1      best distance
  [29:20] j1      best train index
  [19:10] 0
  [9:0]   i       query index
  Emitted: mode 0/1: every query (M >= 1); mode 2/3 (crossCheck): queries with b(f(i)) == i;
  with ratio_en additionally only records with pass = 1.
Footer (one per query set, tlast = 1):
  [63:60] 4'hF   [59:58] mode   [57] ratio_en   [56] t_ovf   [55] q_ovf
  [54]    fmt    (partial descriptor dropped in the query set or in the train set of the read bank)
  [53:43] records emitted   [42:32] N (stored queries)   [31:21] M (train set size)
  [20:0]  cycles (saturating; implementation-defined -> masked in comparisons, FOOTER_CYC_MASK)
"""
import numpy as np

POP = np.array([bin(i).count("1") for i in range(256)], np.int64)
POP8 = POP.astype(np.uint8)
REC_TAG, FTR_TAG = 0x3, 0xF
FOOTER_CYC_MASK = (1 << 21) - 1
MAX_T, MAX_Q = 1024, 1024


# ----------------------------------------------------------------------------- reference semantics
def ham(q, t):
    """(N,32) x (M,32) uint8 -> (N,M) int64 distances (row-chunked POP[q ^ t] sum, the reference)."""
    q = np.asarray(q, np.uint8).reshape(-1, 32)
    t = np.asarray(t, np.uint8).reshape(-1, 32)
    out = np.zeros((len(q), len(t)), np.int64)
    if len(q) == 0 or len(t) == 0:
        return out
    step = max(1, (1 << 22) // max(1, len(t) * 32))
    for a in range(0, len(q), step):
        out[a:a + step] = POP8[q[a:a + step, None, :] ^ t[None, :, :]].sum(axis=2, dtype=np.int64)
    return out


def match(q, t, d=None):
    d = ham(q, t) if d is None else d
    if d.shape[0] == 0 or d.shape[1] == 0:
        return []
    return [(i, int(np.argmin(d[i])), int(d[i].min())) for i in range(len(d))]


def knn(q, t, k, d=None):
    d = ham(q, t) if d is None else d
    if d.shape[0] == 0 or d.shape[1] == 0:
        return []
    return [[(i, int(j), int(d[i, j])) for j in np.argsort(d[i], kind="stable")[:k]] for i in range(len(d))]


def cross(q, t, d=None):
    d = ham(q, t) if d is None else d
    if d.shape[0] == 0 or d.shape[1] == 0:
        return []
    f = np.argmin(d, 1)
    b = np.argmin(d, 0)
    return [(i, int(f[i]), int(d[i, f[i]])) for i in range(len(d)) if b[f[i]] == i]


def ratio_pass(d1, d2, num, den, has_second=True):
    """Integer Lowe ratio test: second neighbour exists and den*d1 < num*d2."""
    return bool(has_second) and den * int(d1) < num * int(d2)


# ----------------------------------------------------------------------------- RTL stream
def rec_beat(i, j1, d1, j2, d2, valid2, ok):
    return ((REC_TAG << 60) | (int(ok) << 59) | (int(valid2) << 58) | (int(d2) << 49) | (int(j2) << 39)
            | (int(d1) << 30) | (int(j1) << 20) | int(i))


def ftr_beat(mode, ratio_en, t_ovf, q_ovf, fmt, count, n, m, cycles=0):
    return ((FTR_TAG << 60) | ((mode & 3) << 58) | (int(ratio_en) << 57) | (int(t_ovf) << 56) | (int(q_ovf) << 55)
            | (int(fmt) << 54) | (count << 43) | (n << 32) | (m << 21) | min(cycles, FOOTER_CYC_MASK))


def decode_rec(b):
    b = int(b)
    return dict(tag=b >> 60, ok=(b >> 59) & 1, valid2=(b >> 58) & 1, d2=(b >> 49) & 0x1FF, j2=(b >> 39) & 0x3FF,
                d1=(b >> 30) & 0x1FF, j1=(b >> 20) & 0x3FF, rsv=(b >> 10) & 0x3FF, i=b & 0x3FF)


def decode_ftr(b):
    b = int(b)
    return dict(tag=b >> 60, mode=(b >> 58) & 3, ratio_en=(b >> 57) & 1, t_ovf=(b >> 56) & 1, q_ovf=(b >> 55) & 1,
                fmt=(b >> 54) & 1, count=(b >> 43) & 0x7FF, n=(b >> 32) & 0x7FF, m=(b >> 21) & 0x7FF,
                cycles=b & FOOTER_CYC_MASK)


def bfm_frame(train, query, mode, ratio_en, num, den, max_t=MAX_T, max_q=MAX_Q, t_fmt=False, q_fmt=False,
              d=None):
    """Expected m_axis beats of fbe_bfm for one query set against one train set.

    train/query: (M,32)/(N,32) uint8 descriptors exactly as they arrive (before the capacity cut).
    t_fmt/q_fmt: a partial descriptor was dropped in the train / query set (footer fmt flag).
    Returns (beats, tlast, mask): lists of python ints; mask = bits to compare (cycle field excluded
    on the footer)."""
    train = np.asarray(train, np.uint8).reshape(-1, 32)
    query = np.asarray(query, np.uint8).reshape(-1, 32)
    t_ovf, q_ovf = len(train) > max_t, len(query) > max_q
    T, Q = train[:max_t], query[:max_q]
    M, N = len(T), len(Q)
    mode &= 3
    if d is None:
        d = ham(Q, T)
    else:
        d = d[:N, :M]
    beats = []
    if M and N:
        top = knn(Q, T, 2, d)
        keep = set(i for i, _, _ in cross(Q, T, d)) if mode >= 2 else None
        for i in range(N):
            (_, j1, d1) = top[i][0]
            has2 = len(top[i]) > 1
            j2, d2 = (top[i][1][1], top[i][1][2]) if has2 else (0, 0)
            ok = ratio_pass(d1, d2, num, den, has2)
            if keep is not None and i not in keep:
                continue
            if ratio_en and not ok:
                continue
            v2 = has2 and mode != 0
            beats.append(rec_beat(i, j1, d1, j2 if v2 else 0, d2 if v2 else 0, v2, ok))
    full = (1 << 64) - 1
    mask = [full] * len(beats)
    beats.append(ftr_beat(mode, ratio_en, t_ovf, q_ovf, t_fmt or q_fmt, len(beats), N, M))
    mask.append(full & ~FOOTER_CYC_MASK)
    tlast = [0] * (len(beats) - 1) + [1]
    return beats, tlast, mask


def desc_to_beats(desc):
    """(n,32) uint8 -> list of 4n 64-bit words (word w = bytes 8w..8w+7 little endian)."""
    desc = np.ascontiguousarray(np.asarray(desc, np.uint8).reshape(-1, 32))
    return [int(v) for v in np.frombuffer(desc.tobytes(), "<u8")]
