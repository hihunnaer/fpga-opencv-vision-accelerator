#!/usr/bin/env python3
"""ULX3S DVI demo: generate the on-chip ROM contents (and the golden expectation).

For each demo image size it writes into <outdir>:
  img_<W>x<H>.hex        8-bit gray test image, raster order, one byte per line ($readmemh)
  cfg_<W>x<H>_data.hex   32-bit data words of Config(W, H).csr_writes(bank=0), in order
  cfg_<W>x<H>_seg.hex    run-length address segments {addr[17:0], count[15:0]} (34 bits):
                         write k of a segment goes to addr + 4*k.  The generator checks that
                         segments + data reproduce the driver's (addr, data) write list exactly
                         (the last segment is the CTRL write with enable|bank0|commit).
  cfg_<W>x<H>_ref.txt    the driver's write list "addr data" (hex), for the simulation check
  scl_<W>x<H>.hex        DISPLAY-ONLY per-scale lookup {sc_q[16:0] (UQ4.13), win[8:0]}:
                         the overlay draws a raw window at (round(x*sc), round(y*sc), win, win)
                         with an integer approximation of the float32 scale.  The exact
                         detections remain the record stream (driver.raw_rects uses float32).
  exp_<W>x<H>.json       golden raw detections (scale, x, y) = the expected record stream
                         (bit-exact model, see golden/haarexact) and the display rectangles.
usage: gen_demo_data.py <outdir> [--sim-only] [--no-golden]
"""
import json
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..', '..'))
sys.path.insert(0, os.path.join(ROOT, 'golden'))
sys.path.insert(0, os.path.join(ROOT, 'driver'))
import haar_driver as HD  # noqa: E402
from haarexact import dataset as DS, cascade as C, detect as D, scales as S  # noqa: E402

SCQ_FRAC = 13          # sc_q = round(sc * 2^13), 17 bits unsigned (sc < 16)

# (W, H, crop box (x0, y0, x1, y1) in the 512x512 skimage astronaut, 4:3)
IMAGES = {
    'board': (320, 240, (64, 0, 448, 288)),     # full demo image: whole upper body
    'sim':   (96, 72, (130, 40, 290, 160)),     # reduced image for the full-chip simulation
}


def make_image(W, H, box):
    import cv2
    x0, y0, x1, y1 = box
    src = DS.base_photos()['astronaut'][y0:y1, x0:x1]
    return np.ascontiguousarray(cv2.resize(src, (W, H), interpolation=cv2.INTER_AREA))


def segments(writes):
    segs, data = [], []
    for a, d in writes:
        if segs and segs[-1][0] + 4 * segs[-1][1] == a and segs[-1][1] < 0xffff:
            segs[-1][1] += 1
        else:
            segs.append([a, 1])
        data.append(d)
    # self-check: expand again
    exp = [(a + 4 * k) for a, n in segs for k in range(n)]
    assert exp == [a for a, _ in writes] and len(data) == len(writes)
    return segs, data


def disp_rect(sc_q, win, x, y):
    half = 1 << (SCQ_FRAC - 1)
    return ((x * sc_q + half) >> SCQ_FRAC, (y * sc_q + half) >> SCQ_FRAC, win, win)


def gen(outdir, W, H, box, golden=True):
    tag = '%dx%d' % (W, H)
    img = make_image(W, H, box)
    with open(os.path.join(outdir, 'img_%s.hex' % tag), 'w') as f:
        f.write('\n'.join('%02x' % v for v in img.reshape(-1).tolist()) + '\n')

    cfg = HD.Config(W, H)
    wr = cfg.csr_writes(bank=0)
    assert wr[-1] == (HD.REG_CTRL, 1 | HD.CTRL_COMMIT), wr[-1]
    segs, data = segments(wr)
    assert len(segs) <= 8 and len(data) <= 8192
    with open(os.path.join(outdir, 'cfg_%s_data.hex' % tag), 'w') as f:
        f.write('\n'.join('%08x' % d for d in data) + '\n')
    with open(os.path.join(outdir, 'cfg_%s_seg.hex' % tag), 'w') as f:
        f.write('\n'.join('%09x' % ((a << 16) | n) for a, n in segs) + '\n')
    with open(os.path.join(outdir, 'cfg_%s_ref.txt' % tag), 'w') as f:
        f.write('\n'.join('%05x %08x' % (a, d) for a, d in wr) + '\n')

    # display-only scale lookup
    lut = []
    for s in cfg.table:
        q = int(round(float(s.sc) * (1 << SCQ_FRAC)))
        assert q < (1 << 17) and s.win_w == s.win_h and s.win_w < 512
        lut.append((q, s.win_w))
    with open(os.path.join(outdir, 'scl_%s.hex' % tag), 'w') as f:
        f.write('\n'.join('%07x' % ((q << 9) | w) for q, w in lut) + '\n')
    # how far is the display approximation from the exact float32 mapping (all positions)?
    worst = 0
    for si, s in enumerate(cfg.table):
        q, w = lut[si]
        for v in range(0, max(s.sw, s.sh)):
            exact = S.cvround(np.float32(v) * s.sc)
            approx = (v * q + (1 << (SCQ_FRAC - 1))) >> SCQ_FRAC
            worst = max(worst, abs(exact - approx))
    info = dict(W=W, H=H, crop=box, writes=len(wr), segments=[['0x%05x' % a, n] for a, n in segs],
                nscales=len(cfg.table), ncoefs=len(cfg.coefs), sc_frac_bits=SCQ_FRAC,
                display_max_abs_err_px=int(worst))
    if golden:
        casc = C.load(C.default_path())
        raw, table = D.detect_raw(img, casc, table=cfg.table)
        info['raw'] = [list(map(int, r)) for r in raw]
        info['records'] = ['%08x' % ((si << 24) | (y << 12) | x) for si, x, y in raw] + \
                          ['%08x' % ((1 << 31) | len(raw))]
        info['exact_rects'] = [list(map(int, r)) for r in HD.raw_rects(raw, cfg)]
        info['display_rects'] = [list(disp_rect(lut[si][0], lut[si][1], x, y)) for si, x, y in raw]
        info['grouped'] = [list(map(int, r)) for r in HD.detections(raw, cfg)]
    with open(os.path.join(outdir, 'exp_%s.json' % tag), 'w') as f:
        json.dump(info, f, indent=1)
    print('%s: %d CSR writes in %d segments, %d scales, display err <= %d px, %s raw windows' %
          (tag, len(wr), len(segs), len(cfg.table), worst, len(info.get('raw', [])) if golden else 'n/a'))


def main():
    outdir = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, 'gen')
    os.makedirs(outdir, exist_ok=True)
    golden = '--no-golden' not in sys.argv
    for name, (W, H, box) in IMAGES.items():
        if '--sim-only' in sys.argv and name != 'sim':
            continue
        gen(outdir, W, H, box, golden)


if __name__ == '__main__':
    main()
