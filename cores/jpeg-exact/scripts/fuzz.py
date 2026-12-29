#!/usr/bin/env python3
"""Random multi-frame fuzz for jpeg_enc_top (written by the second independent review).
Usage: fuzz.py SEED [NSEG]. Each run streams NSEG frames/segments with random MODE, sizes,
tables, images, TREADY profile and TVALID gaps, injected framing errors, bad WIDTH/HEIGHT and
soft resets; every good frame must equal Pillow, every error file must end with TLAST on FF D9,
and the counters must match a model. Exit 1 on any failure. See scripts/fuzz_campaign.py."""
import io, os, sys, json, random
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'scripts'))
sys.path.insert(0, os.path.join(ROOT, 'golden'))
import numpy as np
from PIL import Image
import run_cases as RC
import pillow_ref as P

HERE = os.path.dirname(os.path.abspath(__file__))
EXE = os.environ.get('VH', os.path.join(ROOT, 'build', 'verilator', 'Vjpeg_enc_top'))


def mode_of(color):
    return RC.CTRL_MODE420 if color == '420' else (RC.CTRL_MODE if color else 0)


def rand_img(rng, w, h, color):
    shp = (h, w, 3) if color else (h, w)
    k = rng.random()
    if k < 0.15:
        a = np.full(shp, rng.integers(0, 256), np.int64)
        m = rng.random(shp) < 0.02
        a[m] = rng.integers(0, 256, m.sum())
        return a.astype(np.uint8)
    if k < 0.35:
        return np.asarray(rng.integers(0, 256, shp), np.uint8)
    if k < 0.5:
        return np.full(shp, rng.integers(0, 256), np.uint8)
    yy, xx = np.mgrid[0:h, 0:w]
    base = (xx * rng.integers(1, 9) + yy * rng.integers(1, 9)) % 256
    if color:
        base = np.stack([base, (base * 3) % 256, 255 - base], -1)
    noise = rng.integers(-20, 21, shp)
    return np.clip(base + noise, 0, 255).astype(np.uint8)


def rand_qt(rng):
    k = rng.random()
    if k < 0.3:
        return [int(v) for v in rng.integers(1, 256, 64)]
    if k < 0.5:
        return [1] * 64
    if k < 0.6:
        return [255] * 64
    return [int(v) for v in rng.integers(1, 40, 64)]


def main():
    seed = int(sys.argv[1])
    nseg = int(sys.argv[2]) if len(sys.argv) > 2 else 12
    rng = np.random.default_rng(seed)
    pr = random.Random(seed)
    d = os.path.join(ROOT, 'build', 'fuzz', f's{seed}')
    os.makedirs(d, exist_ok=True)
    L = []
    expect = []          # list of (kind, data) per output file: ('good', bytes) or ('err', hdr_bytes)
    checks = []          # (regname, expected) for counter/sticky checks
    st = dict(frames=0, errors=0, sticky=0, drop=False, bytes=None)
    cfg = None
    nimg = 0

    def img_path(img):
        nonlocal nimg
        nimg += 1
        p = os.path.join(d, f'i{nimg}' + ('.ppm' if img.ndim == 3 else '.pgm'))
        RC.write_pnm(p, img)
        return p

    def program(color, w, h, qt, srst):
        L.extend(RC.config_lines(w, h, color, qt, soft_reset=srst))
        if srst:
            st.update(frames=0, errors=0, sticky=0, drop=False, bytes=None)

    def checkpoint():
        nonlocal_ck = len(checks)
        L.append('WAIT_IDLE')
        for n in ('STATUS', 'FRAMES', 'ERRORS', 'BYTES_OUT'):
            L.append(f'R 0x{RC.REG[n]:02X} {n}_{nonlocal_ck}')
        checks.append(dict(frames=st['frames'], errors=st['errors'], sticky=st['sticky'], bytes=st['bytes']))

    def pick_size(color):
        k = pr.random()
        if k < 0.1:
            return 2048, pr.randint(1, 3)
        if k < 0.15:
            return pr.randint(100, 300), pr.randint(9, 40)
        if k < 0.25:
            return pr.randint(1, 3), pr.randint(1, 3)
        if k < 0.35:
            return pr.randint(1, 9), pr.randint(1, 70)
        return pr.randint(1, 72), pr.randint(1, 40)

    for seg in range(nseg):
        color = (False, True, '420')[min(2, int(pr.random() * 3))]
        w, h = pick_size(color)
        qt = [rand_qt(rng), rand_qt(rng)]
        kind = pr.choice(['good'] * 5 + ['b2b'] * 3 + ['trunc', 'short', 'long', 'nosof', 'badcfg',
                                                       'srst_mid', 'srst_idle', 'srst_waiting'])
        L.append(f'# seg {seg} {kind} {w}x{h} color={color}')
        program(color, w, h, qt, srst=pr.random() < 0.2)
        cfg = (color, w, h, qt)
        img = rand_img(rng, w, h, color)
        ref = P.pillow_jpeg(img, dict(qt=qt, sub='420' if color == '420' else None))
        hdr = ref[:next(off for m, _, _, off in P.parse_markers(ref) if m == 'SCAN')]
        p = img_path(img)

        def good():
            L.append(f'FRAME {p}')
            expect.append(('good', ref))
            st['frames'] += 1
            st['bytes'] = len(ref)
            st['drop'] = False

        if kind == 'good':
            good()
        elif kind == 'b2b':
            # frame A, then reconfigure MODE/WIDTH/HEIGHT (same tables) while A streams; B back-to-back
            good()
            for _ in range(10):
                L.append('R 0x00 ID')
            color2 = (False, True, '420')[min(2, int(pr.random() * 3))]
            w2, h2 = pick_size(color2)
            mode2 = mode_of(color2)
            L.append(f'W 0x08 0x{mode2:X}')
            L.append(f'W 0x0C {w2}')
            L.append(f'W 0x10 {h2}')
            img2 = rand_img(rng, w2, h2, color2)
            ref2 = P.pillow_jpeg(img2, dict(qt=qt, sub='420' if color2 == '420' else None))
            L.append(f'FRAME {img_path(img2)}')
            L.append(f'W 0x08 0x{mode2 | 1:X}')
            expect.append(('good', ref2))
            st['frames'] += 1
            st['bytes'] = len(ref2)
        elif kind in ('trunc', 'short', 'long'):
            n = w * h
            if kind == 'trunc':
                if n < 2:
                    good(); checkpoint(); continue
                idx = pr.randint(1, n - 1)
            elif kind == 'short':
                cand = [i for i in range(n) if i % w != w - 1]
                if not cand:
                    good(); checkpoint(); continue
                idx = pr.choice(cand)
            else:
                idx = pr.randint(0, n - 1)
            L.append(f'FRAME {img_path(rand_img(rng, w, h, color))} ERR {kind} {idx}')
            expect.append(('err', hdr))
            st['frames'] += 1
            st['errors'] += 1
            st['sticky'] |= {'trunc': 1 << 11, 'short': 1 << 8, 'long': 1 << 9}[kind]
            st['drop'] = True
            good()   # trunc needs a following frame; others: back-to-back recovery
        elif kind == 'nosof':
            L.append('WAIT_IDLE')
            L.append(f'FRAME {img_path(rand_img(rng, w, h, color))} ERR nosof 0')
            if not st['drop']:
                st['errors'] += 1
                st['sticky'] |= 1 << 10
            st['drop'] = True
            L.append('WAIT_IDLE')
            good()
        elif kind == 'badcfg':
            bw, bh = pr.choice([(0, h), (2049, h), (4096, h), (65535, h), (w, 0), (0, 0)])
            L.append(f'W 0x0C {bw}')
            L.append(f'W 0x10 {bh}')
            L.append(f'FRAME {p}')
            st['errors'] += 1
            st['sticky'] |= 1 << 12
            st['drop'] = True
            L.append('WAIT_IDLE')
            L.append(f'W 0x0C {w}')
            L.append(f'W 0x10 {h}')
            good()
        elif kind == 'srst_mid':
            L.append('WAIT_IDLE')
            good()
            # enough register reads that frame A's SOF is accepted before the reset request
            # even with 80 % TVALID gaps (fewer reads raced the SOF: third review, finding 1)
            for _ in range(pr.randint(40, 60)):
                L.append('R 0x00 ID')
            for _ in range(pr.randint(1, 3)):
                L.append(f'W 0x08 0x{mode_of(color) | 3:X}')
            # counters cleared after this frame's TLAST
            st.update(frames=0, errors=0, sticky=0, drop=False, bytes=None)
            good()
        elif kind == 'srst_idle':
            L.append('WAIT_IDLE')
            L.append(f'W 0x08 0x{mode_of(color) | 3:X}')
            L.append(f'W 0x08 0x{mode_of(color) | 2:X}')   # soft reset with enable=0
            st.update(frames=0, errors=0, sticky=0, drop=False, bytes=None)
            L.append('R 0x20 STATUS_PEND')
            L.append(f'W 0x08 0x{mode_of(color) | 1:X}')
            good()
        elif kind == 'srst_waiting':
            # SOF waiting (enable=0), then soft reset, then enable
            L.append('WAIT_IDLE')
            mode = mode_of(color)
            L.append(f'W 0x08 0x{mode:X}')
            good()
            for _ in range(5):
                L.append('R 0x00 ID')
            L.append(f'W 0x08 0x{mode | 2:X}')
            st.update(frames=1, errors=0, sticky=0, drop=False, bytes=len(ref))
            L.append(f'W 0x08 0x{mode | 1:X}')
        checkpoint()

    script = os.path.join(d, 'script.txt')
    open(script, 'w').write('\n'.join(L) + '\n')
    prof = pr.choice(['100', '90', '50', '10', 'bursty'])
    gap = pr.choice([0, 20, 50])
    res, regs = RC.run_harness(script, d, seed=seed, profile=prof, gap=gap, harness=EXE,
                               timeout=3000)
    errs = list(res.get('errors', []))
    files = [open(os.path.join(d, f'out_{i}.jpg'), 'rb').read() for i in range(res.get('files') or 0)]
    if len(files) != len(expect):
        errs.append(f'files {len(files)} != expected {len(expect)}')
    for i, (f, (k, ref)) in enumerate(zip(files, expect)):
        if k == 'good':
            if f != ref:
                errs.append(f'file {i}: good frame mismatch first diff {RC.first_diff(f, ref)} '
                            f'(rtl {len(f)} ref {len(ref)})')
        else:
            if not f.startswith(ref):
                errs.append(f'file {i}: error-file header mismatch')
            try:
                Image.open(io.BytesIO(f)).load()
            except Exception as e:
                errs.append(f'file {i}: error-file not decodable: {e}')
            if f[-2:] != b'\xff\xd9':
                errs.append(f'file {i}: no EOI')
    for ck, c in enumerate(checks):
        s = regs.get(f'STATUS_{ck}', -1)
        if s & 1:
            errs.append(f'ck{ck}: busy')
        if (s & 0x1F00) != c['sticky']:
            errs.append(f'ck{ck}: sticky 0x{s & 0x1F00:X} != 0x{c["sticky"]:X}')
        if regs.get(f'FRAMES_{ck}') != c['frames']:
            errs.append(f'ck{ck}: FRAMES {regs.get(f"FRAMES_{ck}")} != {c["frames"]}')
        if regs.get(f'ERRORS_{ck}') != c['errors']:
            errs.append(f'ck{ck}: ERRORS {regs.get(f"ERRORS_{ck}")} != {c["errors"]}')
        if c['bytes'] is not None and regs.get(f'BYTES_OUT_{ck}') != c['bytes']:
            errs.append(f'ck{ck}: BYTES_OUT {regs.get(f"BYTES_OUT_{ck}")} != {c["bytes"]}')
    print(json.dumps(dict(seed=seed, prof=prof, gap=gap, files=len(files), cycles=res.get('cycles'),
                          ok=not errs, errs=errs[:12])))
    sys.exit(0 if not errs else 1)


if __name__ == '__main__':
    main()
