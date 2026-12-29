"""Cycle-level model of the RTL CABAC arithmetic encoder (rtl/h264_cabac_engine.sv).

Per bin (one cycle of stage S2) the encoder performs the standard's EncodeDecision / EncodeBypass /
EncodeTerminate with the RenormE loop unrolled (decision: <= 6 steps; flush renorm: 7 steps); the
PutBit events of that cycle are summarised in one *output record*

    (sup, b0, run, tail_len, tail)   meaning: b0 (dropped if sup), then `run` copies of !b0, then tail bits

so an arbitrarily long bitsOutstanding run never stalls the bin pipeline: `run` is the bitsOutstanding
counter at the first PutBit of the cycle.  An expander turns records into <= 32-bit packer commands.
EncodeFlush takes two cycles: renorm with range = 2, then PutBit((low >> 9) & 1) + 2 raw bits.

tb/golden/test_cabac_hw_model.py checks that the expanded bits equal golden/cabac.py's bit-serial
encoder for millions of random bins (and the G5 formal harness compares the RTL with the same
bit-serial algorithm).
"""
from cabac_tables import RANGE_LPS, TRANS_LPS, TRANS_MPS


class HwEncoder:
    def __init__(self):
        self.records = []
        self.max_os = 0
        self.init_engine()

    def init_engine(self):
        self.low, self.range, self.os, self.first = 0, 510, 0, True

    # one S2 cycle: list of events -> record
    def _cycle(self, events):
        """events: ('p', b) PutBit, ('i',) outstanding++, ('r', b) raw bit (flush only)."""
        rec = None
        tail = []
        for ev in events:
            if ev[0] == 'i':
                self.os += 1
            elif ev[0] == 'p':
                if rec is None:
                    self.max_os = max(self.max_os, self.os)
                    rec = [self.first, ev[1], self.os]
                    self.first = False
                else:
                    tail.append(ev[1])
                    tail.extend([1 - ev[1]] * self.os)
                self.os = 0
            else:
                assert rec is not None
                tail.append(ev[1])
        self.max_os = max(self.max_os, self.os)
        if rec is not None:
            assert len(tail) <= 7, tail
            self.records.append((rec[0], rec[1], rec[2], len(tail), tail))

    @staticmethod
    def _renorm_events(low, s):
        ev = []
        for _ in range(s):
            if low >= 512:
                ev.append(('p', 1)); low -= 512
            elif low < 256:
                ev.append(('p', 0))
            else:
                ev.append(('i',)); low -= 256
            low <<= 1
        return ev, low

    def decision(self, st, mps, b):
        """returns the new (state, valMPS)"""
        q = (self.range >> 6) & 3
        rl = RANGE_LPS[st][q]
        rm = self.range - rl
        if b == mps:
            r, low = rm, self.low
            nst, nmps = TRANS_MPS[st], mps
        else:
            r, low = rl, self.low + rm
            nst, nmps = TRANS_LPS[st], (1 - mps if st == 0 else mps)
        s = 9 - r.bit_length()
        assert 0 <= s <= 6
        ev, low = self._renorm_events(low, s)
        self.low, self.range = low, r << s
        self._cycle(ev)
        return nst, nmps

    def bypass(self, b):
        low = (self.low << 1) + (self.range if b else 0)
        if low >= 1024:
            ev = [('p', 1)]; low -= 1024
        elif low < 512:
            ev = [('p', 0)]
        else:
            ev = [('i',)]; low -= 512
        self.low = low
        self._cycle(ev)

    def terminate(self, b):
        r = self.range - 2
        if b:
            low = self.low + r
            ev, low = self._renorm_events(low, 7)       # flush cycle 1: range = 2, RenormE
            self._cycle(ev)
            self._cycle([('p', (low >> 9) & 1), ('r', (low >> 8) & 1), ('r', 1)])   # cycle 2
            self.low, self.range = low, 2 << 7
        else:
            s = 9 - r.bit_length()
            ev, low = self._renorm_events(self.low, s)
            self.low, self.range = low, r << s
            self._cycle(ev)


def expand(records):
    bits = []
    for sup, b0, run, n, tail in records:
        if not sup:
            bits.append(b0)
        bits.extend([1 - b0] * run)
        bits.extend(tail)
    return bits


def commands(records, maxlen=32):
    """the expander: records -> (len, value) commands of <= maxlen bits (what the packer receives)."""
    out = []
    for sup, b0, run, n, tail in records:
        seq = ([] if sup else [b0]) + [1 - b0] * run + list(tail)
        for i in range(0, len(seq), maxlen):
            ch = seq[i:i + maxlen]
            v = 0
            for x in ch:
                v = (v << 1) | x
            out.append((len(ch), v))
    return out
