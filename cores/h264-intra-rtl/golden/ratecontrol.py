"""Frame-level rate control (Stretch 4), bit-exact model of rtl/h264_rc.sv.

QP of picture n (n counted from the moment rate control is enabled):
    QP[0] = QP[1] = QP_init (the CSR QP)
    QP[n] = clamp(QP[n-1] + delta(bytes[n-2], T), QP_MIN, QP_MAX)      n >= 2
bytes[k] = all bytes of picture k on the output stream (SPS + PPS + slice, incl. emulation
prevention), T = RC_TARGET (bytes per picture).  The lag of two pictures is what a pipelined
encoder can guarantee deterministically: stage A starts picture n while picture n-1 is still
being entropy-coded, so the hardware makes stage A wait (if necessary) until picture n-2 has
left the encoder; the QP then never depends on back-pressure or timing.

delta (integer comparisons only, dead band 7/8 .. 9/8):
    b >= 2T    -> +3      b >= 3T/2 -> +2      8b >= 9T -> +1
    4b <= T    -> -3      2b <= T   -> -2      8b <= 7T -> -1      else 0
"""


def delta(b, T):
    if b >= 2 * T:
        return 3
    if 2 * b >= 3 * T:
        return 2
    if 8 * b >= 9 * T:
        return 1
    if 4 * b <= T:
        return -3
    if 2 * b <= T:
        return -2
    if 8 * b <= 7 * T:
        return -1
    return 0


class RateControl:
    def __init__(self, qp_init, target, qp_min=10, qp_max=51):
        self.q = qp_init
        self.target, self.qp_min, self.qp_max = target, qp_min, qp_max
        self.sizes = []

    def qp_for_next(self):
        n = len(self.sizes)            # pictures already coded = index of the next one
        if n >= 2:
            self.q = min(self.qp_max, max(self.qp_min, self.q + delta(self.sizes[n - 2], self.target)))
        return self.q

    def done(self, nbytes):
        self.sizes.append(nbytes)


def encode_sequence(frames, qp_init, target, encode, qp_min=10, qp_max=51):
    """frames: list of (Y, U, V[, crop]); encode(Y, U, V, qp, k) -> FrameResult.
    returns (results, qps)."""
    rc = RateControl(qp_init, target, qp_min, qp_max)
    res, qps = [], []
    for k, f in enumerate(frames):
        qp = rc.qp_for_next()
        r = encode(f, qp, k)
        rc.done(len(r.bytes))
        res.append(r)
        qps.append(qp)
    return res, qps
