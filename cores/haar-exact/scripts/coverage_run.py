#!/usr/bin/env python3
"""Coverage regression (run by scripts/coverage.sh): checked frames + protocol-error frames
on two coverage-instrumented builds.  Every normal frame is still compared with the golden."""
import os
import subprocess
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'golden'))
sys.path.insert(0, os.path.join(ROOT, 'driver'))
sys.path.insert(0, os.path.join(ROOT, 'sim'))
import run_rtl  # noqa: E402
import haar_driver as HD  # noqa: E402
from haarexact import dataset as DS, detect as D  # noqa: E402

COV = os.path.join(ROOT, 'build', 'cov')


def checked(binary, tag, frames, seed, ip, op):
    os.environ['COV_FILE'] = os.path.join(COV, tag + '.dat')
    out = run_rtl.run_frames(binary, frames, os.path.join(ROOT, 'build', 'simrun', 'cov_' + tag), seed, ip, op)
    bad = [r['name'] for r in out['results'] if not (r['match'] and r['stats_match'])]
    print(tag, 'frames', len(frames), 'mismatch', bad, 'proto', out['proto_ok'])
    return len(bad) == 0 and out['proto_ok']


def error_scenario(binary, tag):
    """Protocol errors, invalid configuration, 1-pixel frames, then a normal frame."""
    wd = os.path.join(ROOT, 'build', 'simrun', 'cov_' + tag)
    os.makedirs(wd, exist_ok=True)
    W, H = 64, 48
    img = DS.get_dataset(320, 240)[0][1][:H, :W].copy()
    cfg = HD.Config(W, H)
    sc = ['w 0x%x 0x%x' % (a, d) for a, d in cfg.csr_writes(bank=0)]
    beats = []
    beats += [(7, 0, 0)] * 5                                   # data before SOF (dropped)
    # frame with early EOL in row 0, missing EOL at the end of row 1, then SOF restart
    for y in range(3):
        for x in range(W):
            beats.append((int(img[y, x]), int(x == 0 and y == 0), int((y == 0 and x == 10) or (y == 2 and x == W - 1))))
    # restarted complete frame (SOF mid-frame -> restart)
    for y in range(H):
        for x in range(W):
            beats.append((int(img[y, x]), int(x == 0 and y == 0), int(x == W - 1)))
    bp = os.path.join(wd, 'beats1.txt')
    open(bp, 'w').write('\n'.join('%d %d %d' % b for b in beats) + '\n')
    sc.append('b %s 1' % bp)
    sc.append('stats')
    sc.append('r 0x58')
    # invalid configuration (W > MAX_W): processed as an empty 1x1 frame
    sc.append('w 0x%x 0x%x' % (HD.REG_IMG_W, 1000))
    sc.append('w 0x%x 0x%x' % (HD.REG_CTRL, 1 | HD.CTRL_COMMIT))
    p1 = os.path.join(wd, 'beats2.txt')
    open(p1, 'w').write('9 1 1\n')
    sc.append('b %s 1' % p1)
    sc.append('stats')
    # valid 1x1 and 1x2 frames, clear errors at SOF
    sc.append('w 0x%x 0x%x' % (HD.REG_IMG_W, 1))
    sc.append('w 0x%x 0x%x' % (HD.REG_NSCALES, 0))
    sc.append('w 0x%x 0x%x' % (HD.REG_IMG_H, 1))
    sc.append('w 0x%x 0x%x' % (HD.REG_CTRL, 1 | 4 | HD.CTRL_COMMIT))
    sc.append('b %s 1' % p1)
    sc.append('w 0x%x 0x%x' % (HD.REG_IMG_H, 2))
    sc.append('w 0x%x 0x%x' % (HD.REG_CTRL, 1 | HD.CTRL_COMMIT))
    p2 = os.path.join(wd, 'beats3.txt')
    open(p2, 'w').write('9 1 1\n10 0 0\n')
    sc.append('b %s 1' % p2)
    sc.append('stats')
    sc.append('r 0x58')
    # back to a normal frame (bank 1), must match the golden model
    for a, d in cfg.csr_writes(bank=1):
        sc.append('w 0x%x 0x%x' % (a, d))
    fp = os.path.join(wd, 'normal.raw')
    run_rtl.write_frame(fp, img)
    sc.append('f %s' % fp)
    sc.append('stats')
    for a in range(0, 0x30, 4):
        sc.append('r 0x%x' % a)
    sc.append('idle 50')
    sp = os.path.join(wd, 'script.txt')
    open(sp, 'w').write('\n'.join(sc) + '\n')
    os.environ['COV_FILE'] = os.path.join(COV, tag + '.dat')
    outp = os.path.join(wd, 'out.txt')
    r = subprocess.run([binary, sp, outp, '5', '70', '60'], capture_output=True, text=True)
    lines = open(outp).read().split('\n')
    words = [int(l.split()[1], 16) for l in lines if l.startswith('o ')]
    frames = HD.decode_records(words)
    graw, _ = D.detect_raw(img, run_rtl.casc())
    errs = [l for l in lines if l.startswith('r 58')]
    # expected sticky flags: 0x17 = SOF inside frame|early EOL|missing EOL|data before SOF;
    # after the clear pulse only the 1x2 frame's missing EOL (0x4) remains
    ok = (r.returncode == 0 and len(frames) == 5 and frames[-1] == graw and frames[0] == graw and
          frames[1] == [] and frames[2] == [] and frames[3] == [] and errs == ['r 58 17', 'r 58 4'])
    print(tag, 'error scenario frames', len(frames), 'last frame match', frames[-1] == graw if frames else None,
          'error regs', errs, 'rc', r.returncode)
    return ok


def restart_scenario(binary, tag):
    """Partial 128x96 frame, then (after its SOF) a new committed configuration 64x48 and a
    new SOF that restarts the frame with the NEW size; then W=1 with a mid-frame SOF."""
    wd = os.path.join(ROOT, 'build', 'simrun', 'cov_' + tag)
    os.makedirs(wd, exist_ok=True)
    big = DS.get_dataset(320, 240)[3][1][:96, :128].copy()
    small = DS.get_dataset(320, 240)[0][1][:48, :64].copy()
    ca, cb = HD.Config(128, 96), HD.Config(64, 48)
    sc = ['w 0x%x 0x%x' % (a, d) for a, d in ca.csr_writes(bank=0)]
    beats = [(int(big[y, x]), int(x == 0 and y == 0), int(x == 127)) for y in range(3) for x in range(128)]
    bp = os.path.join(wd, 'partial.txt')
    open(bp, 'w').write('\n'.join('%d %d %d' % b for b in beats) + '\n')
    sc.append('b %s 0' % bp)
    sc.append('ws 1')
    sc += ['w 0x%x 0x%x' % (a, d) for a, d in cb.csr_writes(bank=1)]
    fp = os.path.join(wd, 'small.raw')
    run_rtl.write_frame(fp, small)
    sc.append('f %s' % fp)
    sc.append('wait')
    # W=1, H=3, no scales: SOF, SOF again (restart), then a complete 1x3 frame
    sc += ['w 0x%x 0x%x' % (HD.REG_IMG_W, 1), 'w 0x%x 0x%x' % (HD.REG_IMG_H, 3),
           'w 0x%x 0x%x' % (HD.REG_NSCALES, 0), 'w 0x%x 0x%x' % (HD.REG_CTRL, 1 | HD.CTRL_COMMIT)]
    p2 = os.path.join(wd, 'w1.txt')
    open(p2, 'w').write('5 1 1\n6 1 1\n7 0 1\n8 0 1\n')
    sc.append('b %s 1' % p2)
    sc.append('wait')
    sc.append('r 0x58')
    sp = os.path.join(wd, 'script.txt')
    open(sp, 'w').write('\n'.join(sc) + '\n')
    os.environ['COV_FILE'] = os.path.join(COV, tag + '.dat')
    outp = os.path.join(wd, 'out.txt')
    r = subprocess.run([binary, sp, outp, '7', '80', '70', '200000000'], capture_output=True, text=True)
    lines = open(outp).read().split('\n')
    words = [int(l.split()[1], 16) for l in lines if l.startswith('o ')]
    frames = HD.decode_records(words)
    graw, _ = D.detect_raw(small, run_rtl.casc())
    ok = (r.returncode == 0 and len(frames) == 2 and frames[0] == graw and frames[1] == [] and
          [l for l in lines if l.startswith('r 58')] == ['r 58 1'])     # only 'SOF inside a frame'
    print(tag, 'restart scenario frames', len(frames), 'restarted frame match', bool(frames) and frames[0] == graw,
          'rc', r.returncode, [l for l in lines if l.startswith('r 58')])
    return ok


def main():
    os.makedirs(COV, exist_ok=True)
    ds = DS.get_dataset(320, 240)
    st = DS.stress_patterns(320, 240)
    ok = True
    for binname, tag in (('vl_cov', 'c1'), ('vl_cov2', 'c2')):
        b = os.path.join(ROOT, 'build', binname, 'Vhaar_top')
        fr = [dict(name=n, img=im) for (n, im) in [ds[i] for i in (0, 5, 26, 60, 140)]]
        fr += [dict(name=n, img=im) for (n, im) in st if n.startswith('tiny') or n in ('stress_black', 'stress_checker_p2', 'stress_manyfaces_40')]
        fr += [dict(name=ds[0][0] + '_ms1', img=ds[0][1], max_stages=1),
               dict(name=ds[0][0] + '_ms3', img=ds[0][1], max_stages=3),
               dict(name=ds[0][0] + '_min', img=ds[0][1], minSize=(60, 60), maxSize=(120, 120))]
        ok &= checked(b, tag + '_frames', fr, 3, 60, 40)
        ok &= error_scenario(b, tag + '_errors')
        ok &= restart_scenario(b, tag + '_restart')
    sys.exit(0 if ok else 1)


if __name__ == '__main__':
    main()
