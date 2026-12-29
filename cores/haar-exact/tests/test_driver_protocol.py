#!/usr/bin/env python3
"""HaarDevice protocol test against a small behavioural model of the CSR commit/bank logic
(same rules as rtl/haar_csr.sv + rtl/haar_top.sv): the driver never writes the active bank and
never re-arms a commit before it was consumed, whatever the SOF timing."""
import os
import random
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'driver'))
import haar_driver as HD  # noqa: E402


class CsrModel:
    def __init__(self, rng):
        self.rng = rng
        self.regs = {HD.REG_ID: HD.ID_VALUE, HD.REG_CAPS: (6 << 28) | (5 << 24) | (240 << 12) | 320}
        self.pending = False
        self.active_bank = 0
        self.next_bank = 0
        self.violations = 0

    def sof(self):
        if self.pending:
            self.active_bank = self.next_bank
            self.pending = False

    def tick(self):
        if self.rng.random() < 0.02:     # SOFs arrive at random times
            self.sof()

    def read(self, a):
        self.tick()
        if a == HD.REG_CTRL:
            return (HD.CTRL_COMMIT if self.pending else 0) | (self.next_bank << 1) | 1
        if a == HD.REG_STATUS:
            return self.active_bank << 3
        return self.regs.get(a, 0)

    def write(self, a, d):
        self.tick()
        if HD.SCALE_BASE <= a < HD.SCALE_BASE + 0x1000:
            bank = (a - HD.SCALE_BASE) >> 11
            if bank == self.active_bank:
                self.violations += 1
        if a >= HD.COEF_BASE:
            bank = (a - HD.COEF_BASE) >> 16
            if bank == self.active_bank:
                self.violations += 1
        if a == HD.REG_CTRL:
            if self.pending and (d & HD.CTRL_COMMIT):
                self.violations += 1      # commit re-armed before the previous one was consumed
            self.next_bank = (d >> 1) & 1
            if d & HD.CTRL_COMMIT:
                self.pending = True


def main():
    rng = random.Random(3)
    m = CsrModel(rng)
    dev = HD.HaarDevice(m.read, m.write)
    sizes = [(320, 240), (160, 120), (200, 150), (64, 48)]
    for k in range(40):
        w, h = sizes[k % len(sizes)]
        dev.configure(w, h, scaleFactor=rng.choice([1.1, 1.2, 1.3]))
    try:
        dev.configure(640, 480)
        too_big = False
    except ValueError:
        too_big = True
    print('configurations: 40, protocol violations:', m.violations, 'oversize rejected:', too_big)
    assert m.violations == 0 and too_big


if __name__ == '__main__':
    main()
