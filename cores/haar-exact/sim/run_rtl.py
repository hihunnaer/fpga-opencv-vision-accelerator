#!/usr/bin/env python3
"""Run frames through the Verilator model of haar_top and compare with the golden model.

Library use: run_frames(binary, frames, workdir, seed, in_pct, out_pct) where frames is a
list of dicts {name, img, sf, minSize, maxSize, max_stages}.  Returns per-frame results
with RTL raw windows, golden raw windows, statistics and a match flag.
"""
import argparse
import json
import os
import subprocess
import sys
import time

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'golden'))
sys.path.insert(0, os.path.join(ROOT, 'driver'))
from haarexact import cascade as C, detect as D  # noqa: E402
import haar_driver as HD  # noqa: E402

STAT_NAMES = ['frame_count', 'frame_cycles', 'positions', 'varpass', 'passed', 'stall_eng', 'errors',
              'status', 'stumps', 'out_stall', 'prod_stall', 'killed', 'skipped', 'eng_busy', 'r78', 'r7c']

_CASC = None


def casc():
    global _CASC
    if _CASC is None:
        _CASC = C.load(C.default_path())
    return _CASC


def write_frame(path, img):
    h, w = img.shape
    with open(path, 'wb') as f:
        f.write(np.array([w, h], np.uint32).tobytes())
        f.write(np.ascontiguousarray(img, np.uint8).tobytes())


def run_frames(binary, frames, workdir, seed=1, in_pct=100, out_pct=100, max_cycles=None,
               golden=True, timeout=None, stream=False):
    """stream=True: frames are sent back to back (no wait / register read between frames);
    a configuration change for frame i is written right after frame i-1's SOF was accepted
    (the commit then applies at frame i's SOF).  Per-frame statistics are not checked."""
    os.makedirs(workdir, exist_ok=True)
    script = []
    cfgs = []
    prev_key = None
    bank = 0
    for i, fr in enumerate(frames):
        h, w = fr['img'].shape
        key = (w, h, fr.get('sf', 1.1), tuple(fr.get('minSize', (0, 0))), tuple(fr.get('maxSize', (0, 0))),
               fr.get('max_stages', 25))
        cfg = HD.Config(w, h, fr.get('sf', 1.1), fr.get('minSize', (0, 0)), fr.get('maxSize', (0, 0)),
                        fr.get('max_stages', 25), coef_depth=fr.get('coef_depth', 8192))
        cfgs.append(cfg)
        if key != prev_key:
            if stream and i > 0:
                script.append('ws %d' % i)   # frame i-1 started: its commit is consumed
            bank ^= 1   # write the idle bank, switch at the next SOF (commit)
            for a, d in cfg.csr_writes(bank=bank):
                script.append('w 0x%x 0x%x' % (a, d))
            prev_key = key
        p = os.path.join(workdir, 'frame_%04d.raw' % i)
        write_frame(p, fr['img'])
        script.append('f %s' % p)
        if not stream:
            script.append('stats')
    if stream:
        script.append('wait')
    sp = os.path.join(workdir, 'script.txt')
    open(sp, 'w').write('\n'.join(script) + '\n')
    outp = os.path.join(workdir, 'out.txt')
    args = [binary, sp, outp, str(seed), str(in_pct), str(out_pct)]
    if max_cycles:
        args.append(str(max_cycles))
    t0 = time.time()
    r = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    dt = time.time() - t0
    lines = open(outp).read().split('\n')
    words, stats, tusers, tlasts = [], [], [], []
    total_cycles = None
    axis_errors = None
    for ln in lines:
        if ln.startswith('o '):
            _, wd, tl, tu = ln.split()
            words.append(int(wd, 16))
            tlasts.append(int(tl))
            tusers.append(int(tu))
        elif ln.startswith('s '):
            v = [int(x, 16) for x in ln.split()[1:]]
            st = dict(zip(STAT_NAMES, v[:16]))
            st['exit'] = v[16:41]
            st['passed_reg'] = v[41]
            stats.append(st)
        elif ln.startswith('c '):
            total_cycles = int(ln.split()[1])
        elif ln.startswith('e '):
            axis_errors = int(ln.split()[1])
    ok_proto = (r.returncode == 0)
    # framing checks: TUSER on first beat of each frame, TLAST exactly on trailers
    first = True
    for wd, tl, tu in zip(words, tlasts, tusers):
        if tu != (1 if first else 0):
            ok_proto = False
        if tl != ((wd >> 31) & 1):
            ok_proto = False
        first = bool(tl)
    rtl_frames = HD.decode_records(words)
    if len(rtl_frames) != len(frames):        # every input frame must produce exactly one trailer
        ok_proto = False
    results = []
    for i, fr in enumerate(frames):
        res = dict(name=fr.get('name', str(i)), w=fr['img'].shape[1], h=fr['img'].shape[0])
        res['rtl_raw'] = rtl_frames[i] if i < len(rtl_frames) else None
        res['stats'] = stats[i] if i < len(stats) else None
        if golden:
            gst = D.Stats()
            graw, _ = D.detect_raw(fr['img'], casc(), fr.get('sf', 1.1), fr.get('minSize', (0, 0)),
                                   fr.get('maxSize', (0, 0)), fr.get('max_stages', None) if fr.get('max_stages', 25) != 25 else None,
                                   stats=gst)
            res['golden_raw'] = graw
            res['match'] = (res['rtl_raw'] == graw)
            st = res['stats']
            if st is not None:
                ev_ok = gst.evaluated - gst.var_reject     # windows that entered stage 0
                exp = dict(positions=gst.positions, varpass=gst.hw_queue, passed=gst.passed,
                           skipped=gst.hw_queue - ev_ok)
                exits = [0] * 25
                nst = fr.get('max_stages', 25)
                for k in range(nst):
                    nxt = gst.stage_enter[k + 1] if k + 1 < nst else gst.passed
                    exits[k] = int(gst.stage_enter[k] - nxt)
                exp['exit'] = exits
                got = dict(positions=st['positions'], varpass=st['varpass'], passed=st['passed'],
                           skipped=st['skipped'], exit=st['exit'])
                res['stats_match'] = (got == exp)
                res['stats_expected'] = exp
            elif stream:
                res['stats_match'] = True        # not checked in stream mode
                res['stats_checked'] = False
            res['cfg'] = cfgs[i]
        results.append(res)
    return dict(results=results, total_cycles=total_cycles, wall=dt, proto_ok=ok_proto,
                axis_errors=axis_errors, returncode=r.returncode, stderr=r.stderr[-2000:])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--bin', default=os.path.join(ROOT, 'build', 'vl_e4c2', 'Vhaar_top'))
    ap.add_argument('--image', default='astronaut')
    ap.add_argument('--w', type=int, default=320)
    ap.add_argument('--h', type=int, default=240)
    ap.add_argument('--seed', type=int, default=1)
    ap.add_argument('--inp', type=int, default=100)
    ap.add_argument('--outp', type=int, default=100)
    ap.add_argument('--maxcyc', type=int, default=60000000)
    a = ap.parse_args()
    import cv2
    import skimage.data as SD
    im = getattr(SD, a.image)()
    if im.ndim == 3:
        im = cv2.cvtColor(im, cv2.COLOR_RGB2GRAY)
    img = cv2.resize(im, (a.w, a.h), interpolation=cv2.INTER_AREA)
    out = run_frames(a.bin, [dict(name=a.image, img=img)], os.path.join(ROOT, 'build', 'simrun', 'cli'),
                     a.seed, a.inp, a.outp, max_cycles=a.maxcyc)
    for r in out['results']:
        print(r['name'], 'match', r['match'], 'stats_match', r.get('stats_match'), 'nraw', len(r['golden_raw']),
              'rtl', None if r['rtl_raw'] is None else len(r['rtl_raw']))
        print(' stats', json.dumps({k: v for k, v in (r['stats'] or {}).items() if k != 'exit'}))
        if not r.get('stats_match'):
            print(' expected', r.get('stats_expected'))
            print(' got exit', (r['stats'] or {}).get('exit'))
        if not r['match'] and r['rtl_raw'] is not None:
            g, t = set(r['golden_raw']), set(r['rtl_raw'])
            print(' missing', sorted(g - t)[:10], 'extra', sorted(t - g)[:10])
    print('cycles', out['total_cycles'], 'wall %.1fs' % out['wall'], 'proto', out['proto_ok'], 'rc', out['returncode'])
    print(out['stderr'])


if __name__ == '__main__':
    main()
