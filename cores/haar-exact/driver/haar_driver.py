"""Host driver for the haar-exact accelerator (pure Python).

Responsibilities (everything that needs double / float32 host arithmetic):
  * build the scale table (scales.scale_table: double factor accumulation, float32 sc)
  * build the INTER_LINEAR_EXACT coefficient tables per scale (double arithmetic)
  * produce the CSR write sequence (shadowed registers + double-buffered tables)
  * decode the output record stream, map (scale, x, y) back to the original image
    with float32 arithmetic, run groupRectangles and clip -- identical to
    cv2.CascadeClassifier.detectMultiScale.
"""
import os
import sys

import numpy as np

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(_HERE, '..', 'golden'))
from haarexact import scales as S, resize as R, group as G, hwmodel as HM  # noqa: E402

# ---------------- register map (byte addresses) ----------------
REG_ID = 0x0000
REG_VERSION = 0x0004
REG_CTRL = 0x0008          # [0] enable  [1] table bank  [2] clear error flags (pulse)  [3] commit (read: pending)
CTRL_COMMIT = 0x8          # load the whole register set + bank at the next SOF; read back 1 while pending
REG_CAPS = 0x002C          # [11:0] MAX_W [23:12] MAX_H [27:24] COEF_AW-8 [31:28] log2(max scales)
REG_IMG_W = 0x000C
REG_IMG_H = 0x0010
REG_NSCALES = 0x0014
REG_MAX_STAGES = 0x0018
REG_NF_THR = 0x001C
REG_MIN_SIZE = 0x0020      # informational (applied by the driver when building the table)
REG_MAX_SIZE = 0x0024
REG_SCALE_FACTOR = 0x0028
REG_FRAME_COUNT = 0x0040
REG_FRAME_CYCLES = 0x0044
REG_POSITIONS = 0x0048
REG_VARPASS = 0x004C
REG_PASSED = 0x0050
REG_STALL_ENG = 0x0054
REG_ERRORS = 0x0058
REG_STATUS = 0x005C        # [0] busy [1] filling [2] commit pending [3] active table bank
REG_STUMPS = 0x0060
REG_OUT_STALL = 0x0064
REG_PROD_STALL = 0x0068
REG_KILLED = 0x006C
REG_SKIPPED = 0x0070
REG_ENG_BUSY = 0x0074
REG_STAGE_EXIT = 0x0080    # 25 words: windows rejected at stage k (k=0..24); +0x64: passed
SCALE_BASE = 0x1000        # bank b, entry i: SCALE_BASE + b*0x800 + 16*i (4 words)
COEF_BASE = 0x20000        # bank b, entry j: COEF_BASE + b*0x10000 + 4*j  (up to 16384 entries/bank)
ID_VALUE = 0x48414152      # 'HAAR'
NF_THR_DEFAULT = HM.NF_MIN_PASS


class Config:
    def __init__(self, W, H, scaleFactor=1.1, minSize=(0, 0), maxSize=(0, 0), max_stages=25,
                 win=(24, 24), max_scales=64, coef_depth=8192):
        self.W, self.H = W, H
        self.scaleFactor = scaleFactor
        self.minSize, self.maxSize = minSize, maxSize
        self.max_stages = max_stages
        self.table = S.scale_table(W, H, scaleFactor, minSize, maxSize, win)
        assert len(self.table) <= max_scales, "too many scales for the hardware table"
        self.coefs = []          # list of (i0, c1)
        self.entries = []        # per scale dict
        for sc in self.table:
            xb = len(self.coefs)
            i0, _, c1 = R.axis_coefs(W, sc.sw)
            self.coefs += list(zip(i0.tolist(), c1.tolist()))
            yb = len(self.coefs)
            i0, _, c1 = R.axis_coefs(H, sc.sh)
            self.coefs += list(zip(i0.tolist(), c1.tolist()))
            self.entries.append(dict(sw=sc.sw, sh=sc.sh, step=sc.step, ylimit=sc.ylimit, xb=xb, yb=yb,
                                     sc_bits=HM.f32bits(sc.sc)))
        assert len(self.coefs) <= coef_depth, "coefficient table too large (%d)" % len(self.coefs)

    def csr_writes(self, bank=0, enable=1):
        """Ordered list of (addr, data): tables to `bank`, then shadowed registers, then CTRL."""
        wr = []
        for i, e in enumerate(self.entries):
            a = SCALE_BASE + bank * 0x800 + 16 * i
            wr.append((a + 0, (e['sw'] & 0xfff) | ((e['sh'] & 0xfff) << 16)))
            wr.append((a + 4, (e['step'] & 3) | ((e['ylimit'] & 0xfff) << 16)))
            wr.append((a + 8, (e['xb'] & 0xffff) | ((e['yb'] & 0xffff) << 16)))
            wr.append((a + 12, e['sc_bits']))
        for j, (i0, c1) in enumerate(self.coefs):
            wr.append((COEF_BASE + bank * 0x10000 + 4 * j, (i0 & 0xfff) | ((c1 & 0x1ff) << 16)))
        wr.append((REG_IMG_W, self.W))
        wr.append((REG_IMG_H, self.H))
        wr.append((REG_NSCALES, len(self.entries)))
        wr.append((REG_MAX_STAGES, self.max_stages))
        wr.append((REG_NF_THR, NF_THR_DEFAULT))
        wr.append((REG_MIN_SIZE, (self.minSize[0] & 0xffff) | ((self.minSize[1] & 0xffff) << 16)))
        wr.append((REG_MAX_SIZE, (self.maxSize[0] & 0xffff) | ((self.maxSize[1] & 0xffff) << 16)))
        wr.append((REG_SCALE_FACTOR, HM.f32bits(np.float32(self.scaleFactor))))
        wr.append((REG_CTRL, (enable & 1) | ((bank & 1) << 1) | CTRL_COMMIT))
        return wr


class HaarDevice:
    """The configuration protocol on top of any AXI4-Lite read(addr)/write(addr, data) pair.

    configure() (1) checks the request against CAPS, (2) waits until no commit is pending,
    (3) writes the tables into the bank that is NOT active (STATUS[3]), (4) writes the
    registers and commits; the next SOF loads the whole set.  The bank in use by the frame in
    flight is never written, and a commit is never overwritten before it was consumed."""

    def __init__(self, read, write, poll_limit=10_000_000):
        self.read, self.write, self.poll_limit = read, write, poll_limit
        assert self.read(REG_ID) == ID_VALUE, "not a haar-exact core"
        caps = self.read(REG_CAPS)
        self.max_w, self.max_h = caps & 0xfff, (caps >> 12) & 0xfff
        self.coef_depth = 1 << (((caps >> 24) & 0xf) + 8)
        self.max_scales = 1 << ((caps >> 28) & 0xf)

    def wait_commit_consumed(self):
        for _ in range(self.poll_limit):
            if not (self.read(REG_CTRL) & CTRL_COMMIT):
                return
        raise TimeoutError('commit still pending (no SOF arrived)')

    def configure(self, W, H, scaleFactor=1.1, minSize=(0, 0), maxSize=(0, 0), max_stages=25):
        if W > self.max_w or H > self.max_h:
            raise ValueError('frame %dx%d exceeds the core maximum %dx%d' % (W, H, self.max_w, self.max_h))
        cfg = Config(W, H, scaleFactor, minSize, maxSize, max_stages,
                     max_scales=self.max_scales, coef_depth=self.coef_depth)
        self.wait_commit_consumed()
        bank = 1 - ((self.read(REG_STATUS) >> 3) & 1)      # the idle bank
        for a, d in cfg.csr_writes(bank=bank):
            self.write(a, d)
        return cfg


def decode_records(words):
    """Split the 32-bit output record stream into frames.
    Window record: [31]=0, [29:24]=scale, [23:12]=y, [11:0]=x.  Trailer: [31]=1, [23:0]=count."""
    frames, cur = [], []
    for w in words:
        if (w >> 31) & 1:
            cnt = w & 0xffffff
            assert cnt == len(cur), "trailer count %d != %d records" % (cnt, len(cur))
            frames.append(cur)
            cur = []
        else:
            cur.append(((w >> 24) & 0x3f, w & 0xfff, (w >> 12) & 0xfff))
    assert not cur, "records after the last trailer"
    return frames


def raw_rects(raw, cfg):
    """(scale, x, y) -> unclipped rectangles in the original image (float32 mapping)."""
    return [S.to_rect(cfg.table[si], x, y) for (si, x, y) in raw]


def detections(raw, cfg, minNeighbors=3, eps=0.2):
    """Final detectMultiScale output: group the unclipped raw windows, then clip."""
    return G.postprocess(raw_rects(raw, cfg), cfg.W, cfg.H, minNeighbors, eps)


def raw_detections(raw, cfg):
    """detectMultiScale(img, sf, minNeighbors=0) output: clipped raw windows."""
    return G.clip_rects(raw_rects(raw, cfg), cfg.W, cfg.H)
