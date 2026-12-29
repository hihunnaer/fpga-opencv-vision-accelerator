#!/usr/bin/env python3
"""Full-system regression: Verilator RTL vs Python golden vs FFmpeg.

For every scenario:
  stimulus (4:2:2 AXIS beats, optional protocol errors, CSR writes)
    -> golden/frontend_model.py   (which pictures the front-end produces)
    -> golden/h264_golden.py      (expected Annex-B bytes + reconstruction)
    -> Verilator h264_enc_top     (random valid/ready back-pressure, seeded)
  checks: RTL bytes == golden bytes (byte exact, TLAST on last byte of each picture)
          RTL debug reconstruction == golden reconstruction
          FFmpeg(PyAV) decode of the RTL bytes == RTL reconstruction
          CSR counters (FRAME_CNT, BYTE_CNT, ERR, ERR_FRAMES)
Stops at the first mismatch and prints the MB coordinate.
"""
import argparse
import json
import os
import subprocess
import sys
import time

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, 'golden'))
from h264_golden import encode_frame, crop_offsets  # noqa: E402
from frontend_model import FrontendModel, frame_to_beats  # noqa: E402
from ratecontrol import RateControl  # noqa: E402
import pframe  # noqa: E402

P_MAX_WM, P_MAX_HM = 11, 9          # h264_enc_top P_MAX_W/H = 176 x 144
from oracle import ffmpeg_decode, first_mismatch  # noqa: E402

BUILD = os.path.join(ROOT, 'build', 'verilator')
BIN = os.path.join(BUILD, 'Vh264_enc_top')


def build(force=False):
    srcs = sorted(os.path.join(ROOT, 'rtl', f) for f in os.listdir(os.path.join(ROOT, 'rtl')) if f.endswith('.sv'))
    deps = srcs + [os.path.join(ROOT, 'rtl', f) for f in os.listdir(os.path.join(ROOT, 'rtl')) if f.endswith('.svh')]
    newest = max(os.path.getmtime(s) for s in deps + [os.path.join(ROOT, 'tb', 'verilator', 'harness.cpp')])
    if not force and os.path.exists(BIN) and os.path.getmtime(BIN) > newest:
        return
    os.makedirs(BUILD, exist_ok=True)
    cmd = ['verilator', '--cc', '--exe', '--build', '-O3', '-j', '4', '--x-assign', 'unique', '--x-initial', 'unique',
           '-Wno-fatal', '-Wno-lint', '-Wno-style', '--top-module', 'h264_enc_top', '-I' + os.path.join(ROOT, 'rtl'),
           '--Mdir', BUILD, '-o', 'Vh264_enc_top', '-CFLAGS', '-O2'] + srcs + \
          [os.path.join(ROOT, 'tb', 'verilator', 'harness.cpp')]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL)


# ----------------------------------------------------------------------------- content
def rgb_to_ycc(rgb):
    R, G, B = [rgb[..., i].astype(np.int64) for i in range(3)]
    y = (77 * R + 150 * G + 29 * B + 128) >> 8
    cb = ((-43 * R - 85 * G + 128 * B + 128) >> 8) + 128
    cr = ((128 * R - 107 * G - 21 * B + 128) >> 8) + 128
    return [np.clip(v, 0, 255) for v in (y, cb, cr)]


def to422(c):
    c = c.astype(np.int64)
    return (c[:, 0::2] + c[:, 1::2] + 1) >> 1


_IMG_CACHE = {}


def natural(name):
    if name not in _IMG_CACHE:
        if name in ('china', 'flower'):
            from sklearn.datasets import load_sample_image
            img = load_sample_image(name + '.jpg')
        else:
            import skimage.data
            img = getattr(skimage.data, name)()
        if img.ndim == 2:
            img = np.stack([img] * 3, -1)
        _IMG_CACHE[name] = img[..., :3].astype(np.uint8)
    return _IMG_CACHE[name]


def make_frame(kind, W, H, rng, t=0):
    """returns (Y, Cb422, Cr422) as int numpy arrays (H x W, H x ceil(W/2)); any W, H >= 1."""
    if W % 2:
        y, cb, cr = make_frame(kind, W + 1, H, rng, t)
        return y[:, :W], cb, cr
    if H < 2 or W < 2:
        y, cb, cr = make_frame(kind, max(W, 2), max(H, 2), rng, t)
        return y[:H, :W], cb[:H, :max(W // 2, 1)], cr[:H, :max(W // 2, 1)]
    if kind == 'pan':                # camera pan over a photo: 3 px right, 2 px down per picture
        img = natural('astronaut')
        oy, ox = 40 + 2 * t, 60 + 3 * t
        y, cb, cr = rgb_to_ycc(img[oy:oy + H, ox:ox + W])
        return y, to422(cb), to422(cr)
    if kind.startswith('img:'):
        img = natural(kind[4:])
        ih, iw = img.shape[:2]
        oy = (ih - H) // 2 if ih >= H else 0
        ox = (iw - W) // 2 if iw >= W else 0
        oy = min(max(oy + int(rng.integers(-8, 9)) * (t % 3), 0), max(ih - H, 0))
        crop = img[oy:oy + H, ox:ox + W]
        if crop.shape[0] < H or crop.shape[1] < W:
            crop = np.pad(crop, ((0, H - crop.shape[0]), (0, W - crop.shape[1]), (0, 0)), mode='edge')
        y, cb, cr = rgb_to_ycc(crop)
        return y, to422(cb), to422(cr)
    if kind == 'noise':
        y = rng.integers(0, 256, (H, W)); cb = rng.integers(0, 256, (H, W // 2)); cr = rng.integers(0, 256, (H, W // 2))
    elif kind == 'black':
        y = np.zeros((H, W), int); cb = np.zeros((H, W // 2), int); cr = np.zeros((H, W // 2), int)
    elif kind == 'white':
        y = np.full((H, W), 255); cb = np.full((H, W // 2), 255); cr = np.full((H, W // 2), 255)
    elif kind == 'extreme':     # 0/255 blocks: maximal residuals, provokes I_PCM at low QP
        yy, xx = np.mgrid[0:H, 0:W]
        y = (((xx // 16) + (yy // 16)) % 2) * 255
        cb = (((np.arange(W // 2)[None, :] // 8) + (np.arange(H)[:, None] // 16)) % 2) * 255
        cr = 255 - cb
    elif kind == 'checker':
        yy, xx = np.mgrid[0:H, 0:W]
        y = ((xx + yy) % 2) * 255
        cb = np.where((np.arange(W // 2)[None, :] + np.arange(H)[:, None]) % 2, 0, 255)
        cr = 255 - cb
    elif kind == 'grad':
        yy, xx = np.mgrid[0:H, 0:W]
        y = (xx * 3 + yy * 2 + 7 * t) % 256
        cb = ((np.arange(W // 2)[None, :] * 4 + np.arange(H)[:, None]) % 256)
        cr = ((np.arange(W // 2)[None, :] + np.arange(H)[:, None] * 3) % 256)
    elif kind == 'moving':
        yy, xx = np.mgrid[0:H, 0:W]
        y = np.clip(128 + 100 * np.sin((xx + 4 * t) / 9.0) * np.cos((yy - 2 * t) / 7.0), 0, 255).astype(int)
        cb = np.clip(128 + 60 * np.sin((np.arange(W // 2)[None, :] + t) / 5.0) + 0 * np.arange(H)[:, None], 0, 255).astype(int)
        cr = np.clip(128 + 60 * np.cos(np.arange(H)[:, None] / 6.0 + t) + 0 * np.arange(W // 2)[None, :], 0, 255).astype(int)
    else:
        raise ValueError(kind)
    return y.astype(int), cb.astype(int), cr.astype(int)


# ----------------------------------------------------------------------------- scenarios
def inject(beats, kind, W, H, rng):
    beats = list(beats)
    n = len(beats)
    if kind == 'early_eol':
        y = int(rng.integers(0, H)); x = int(rng.integers(0, W - 1))
        d, u, _ = beats[y * W + x]; beats[y * W + x] = (d, u, 1)
    elif kind == 'missing_eol':
        y = int(rng.integers(0, H)); i = y * W + W - 1
        d, u, _ = beats[i]; beats[i] = (d, u, 0)
    elif kind == 'sof_mid':
        i = int(rng.integers(1, n)); d, _, l = beats[i]; beats[i] = (d, 1, l)
    elif kind == 'garbage_before':
        beats = [(int(rng.integers(0, 65536)), 0, int(rng.integers(0, 2))) for _ in range(int(rng.integers(1, 40)))] + beats
    elif kind == 'truncate':          # frame cut short, next SOF arrives mid-frame
        beats = beats[:int(rng.integers(1, n))]
    elif kind == 'first_pixel_eol':
        d, u, _ = beats[0]; beats[0] = (d, u, 1)
    elif kind == 'last_line_missing':
        i = n - 1; d, u, _ = beats[i]; beats[i] = (d, u, 0)
    return beats


def _segments(sc):
    """a scenario is a list of segments; each segment = one CSR configuration."""
    if 'segments' in sc:
        return sc['segments']
    return [dict(W=sc['W'], H=sc['H'], qp=sc['qp'], kinds=sc['kinds'], errors=sc.get('errors', {}))]


def run_scenario(sc, workdir, verbose=True):
    """sc: dict(name, seed, pv, pbs, prec, [rec_en], and either W,H,qp,kinds,errors
    or segments=[dict(W,H,qp,kinds,errors), ...]). CSR writes for a segment are issued
    before its first beat; the front-end samples them at the next SOF."""
    rng = np.random.default_rng(sc['seed'])
    rec_en = sc.get('rec_en', True)
    dbk = sc.get('deblock', True)
    i4 = sc.get('i4', False)
    stim = os.path.join(workdir, sc['name'] + '.stim')
    exp_bytes, exp_recon, sizes, disp = [], [], [], []
    sticky, frame_err = 0, 0
    fc = 0
    n_i4 = f_i4 = 0
    rc_state, rc_qps = None, []
    # picture-type state, identical to h264_mb_core (S_IDLE): P if enabled, GOP > 1, position != 0,
    # same size as the previous picture and within the reference store
    gpos, prev_size, idr_par, ref = 0, None, 0, None
    prev_cab, prev_crop = False, None
    n_p = n_skip = 0
    n_cab = n_zw = 0
    with open(stim, 'w') as f:
        f.write('W 00 %x\nW 18 1f\n' % (1 | (2 if rec_en else 0) | (4 if dbk else 0) | (8 if i4 else 0)))
        for seg in _segments(sc):
            W, H, qp = seg['W'], seg['H'], seg['qp']
            s_dbk, s_i4 = seg.get('deblock', dbk), seg.get('i4', i4)
            s_rc = seg.get('rc', sc.get('rc'))     # dict(target, qp_min, qp_max) or None
            s_gop = seg.get('gop', sc.get('gop', 0))   # P pictures enabled when gop is given
            s_cab = seg.get('cab', sc.get('cab', False))   # CABAC (v2.0, CTRL[6])
            s_cidc = seg.get('cidc', sc.get('cidc', 0))    # cabac_init_idc (CTRL[8:7])
            s_slr = seg.get('slr', sc.get('slr', 0))       # MB rows per slice (v2.1, CTRL[16:9]; 0 = one slice)
            if s_rc and rc_state is None:
                rc_state = RateControl(qp, s_rc['target'], s_rc.get('qp_min', 10), s_rc.get('qp_max', 51))
            beats = []
            for i, kind in enumerate(seg['kinds']):
                y, cb, cr = make_frame(kind, W, H, rng, i)
                fb = frame_to_beats(y.tolist(), cb.tolist(), cr.tolist())
                ek = seg.get('errors', {}).get(i)
                if ek:
                    fb = inject(fb, ek, W, H, rng)
                beats += fb
            # golden: front-end model then encoder
            fm = FrontendModel(W, H)
            frames = fm.run(beats)
            sticky |= fm.sticky
            frame_err += fm.frame_err
            for (Y, U, V, _flags), crop in zip(frames, fm.crops):
                fqp = rc_state.qp_for_next() if s_rc else qp
                wm_, hm_ = len(Y[0]) // 16, len(Y) // 16
                want_p = bool(s_gop) and s_gop > 1 and gpos != 0 and prev_size == (wm_, hm_) and \
                    wm_ <= P_MAX_WM and hm_ <= P_MAX_HM and prev_cab == bool(s_cab) and prev_crop == crop_offsets(wm_, hm_, crop)
                if want_p:
                    r = pframe.encode_p_frame(Y, U, V, ref, fqp, gpos & 15, deblock=s_dbk, cabac=s_cab,
                                              cabac_init_idc=s_cidc, slice_rows=s_slr)
                    n_p += 1
                    n_skip += sum(m['skip'] for m in r.mb_info)
                else:
                    r = encode_frame(Y, U, V, fqp, idr_pic_id=idr_par, deblock=s_dbk, i4=s_i4, crop=crop, cabac=s_cab,
                                     slice_rows=s_slr)
                    idr_par ^= 1
                if s_cab:
                    n_cab += 1
                    n_zw += getattr(r, 'cabac_zero_words', 0)
                if s_gop and s_gop > 1:
                    base = gpos if want_p else 0
                    gpos = 0 if base + 1 == s_gop else base + 1
                else:
                    gpos = 0
                prev_size = (wm_, hm_)
                prev_cab = bool(s_cab)
                prev_crop = crop_offsets(wm_, hm_, crop)
                ref = (r.Y, r.Cb, r.Cr)
                if s_rc:
                    rc_state.done(len(r.bytes))
                    rc_qps.append(fqp)
                n_i4 += sum(1 for m in r.mb_info if m.get('i4'))
                f_i4 += int(s_i4)
                fc += 1
                exp_bytes.append(r.bytes)
                exp_recon.append((np.array(r.Y), np.array(r.Cb), np.array(r.Cr)))
                sizes.append((len(Y[0]), len(Y)))          # coded (padded) size
                disp.append((W + W % 2, H + H % 2))        # decoded size after cropping
                assert all(m.get('range_ok', True) for m in r.mb_info), 'golden range check failed'
            last_ctrl = 1 | (2 if rec_en else 0) | (4 if s_dbk else 0) | (8 if s_i4 else 0) | (16 if s_rc else 0) | \
                (32 if s_gop else 0) | (64 if s_cab else 0) | (s_cidc << 7) | (s_slr << 9)
            f.write('W 08 %x\nW 0c %x\nW 04 %x\n' % (W, H, qp))
            if s_gop:
                f.write('W 34 %x\n' % s_gop)
            if s_rc:
                f.write('W 28 %x\nW 2c %x\n' % (s_rc['target'], s_rc.get('qp_min', 10) | (s_rc.get('qp_max', 51) << 8)))
            f.write('W 00 %x\n' % last_ctrl)            # CTRL last: rate control starts from this QP
            for d, u, l in beats:
                f.write('B %x\n' % (d | (u << 16) | (l << 17)))
        f.write('I\nR 10\nR 14\nR 18\nR 1c\nR 20\nR 24\nR 00\n')
    pre = os.path.join(workdir, sc['name'])
    t0 = time.time()
    out = subprocess.run([BIN, stim, pre, str(sc['seed']), str(sc['pv']), str(sc['pbs']), str(sc['prec']),
                          str(sc.get('max_cycles', 400_000_000))], capture_output=True, text=True, check=True)
    st = json.loads(out.stdout.strip().splitlines()[-1])
    st['sim_s'] = time.time() - t0
    nfr = len(exp_bytes)
    W0, H0 = sizes[0] if sizes else (0, 0)
    res = {'name': sc['name'], 'W': W0, 'H': H0, 'qp': _segments(sc)[0]['qp'], 'frames': nfr,
           'sizes': sorted(set(sizes)), 'qps': sorted(set(sg['qp'] for sg in _segments(sc))),
           'bytes': sum(len(b) for b in exp_bytes), 'seed': sc['seed'], 'pv': sc['pv'], 'pbs': sc['pbs'],
           'prec': sc['prec'], 'rec_en': rec_en, 'deblock': dbk, 'i4': i4, 'i4_frames': f_i4, 'i4_mbs': n_i4, 'rc_qps': rc_qps, 'p_frames': n_p, 'p_skip_mbs': n_skip,
           'cabac_frames': n_cab, 'cabac_zero_words': n_zw,
           'stats': st}
    if st.get('timeout'):
        res['fail'] = 'simulation timeout'
        return res
    # ---------------- compare bytes (+ TLAST on the last byte of every picture)
    raw = np.fromfile(pre + '.264b', dtype=np.uint16)
    rtl = bytes((raw & 0xFF).astype(np.uint8).tolist())
    last_pos = np.nonzero(raw & 0x100)[0].tolist()
    exp = b''.join(exp_bytes)
    exp_last = [int(x) for x in np.cumsum([len(b) for b in exp_bytes]) - 1]
    if rtl != exp:
        n = min(len(rtl), len(exp))
        i = next((j for j in range(n) if rtl[j] != exp[j]), n)
        fr = int(np.searchsorted(np.array(exp_last), i))
        res['fail'] = 'bitstream mismatch at byte %d (frame %d): rtl=%s exp=%s (len rtl %d exp %d)' % (
            i, fr, rtl[i:i + 8].hex(), exp[i:i + 8].hex(), len(rtl), len(exp))
        return res
    if [int(x) for x in last_pos] != exp_last:
        res['fail'] = 'TLAST positions differ: %s vs %s' % (last_pos[:5], exp_last[:5])
        return res
    # ---------------- compare recon (debug port), MB order
    rw = np.fromfile(pre + '.rec', dtype=np.uint64)
    if not rec_en:
        if len(rw):
            res['fail'] = 'debug port disabled but %d words came out' % len(rw)
            return res
        rtl_recon = exp_recon      # FFmpeg is then compared against the golden recon
    else:
        total = sum((w // 16) * (h // 16) * 96 for w, h in sizes)
        if len(rw) != total:
            res['fail'] = 'recon word count %d != %d' % (len(rw), total)
            return res
        rtl_recon = []
        off = 0
        for k, (W, H) in enumerate(sizes):
            wm, hm = W // 16, H // 16
            per = wm * hm * 96
            words = rw[off:off + per]
            off += per
            if not (words[0] >> 32) & 1 or np.count_nonzero((words >> 32) & 1) != 1:
                res['fail'] = 'recon TUSER wrong in frame %d' % k
                return res
            if np.count_nonzero((words >> 33) & 1) != wm * hm or not all((words[95::96] >> 33) & 1):
                res['fail'] = 'recon TLAST wrong in frame %d' % k
                return res
            b = np.zeros((len(words), 4), np.uint8)
            for j in range(4):
                b[:, j] = (words >> (8 * j)) & 0xFF
            b = b.reshape(hm, wm, 96, 4)
            Yr = b[:, :, :64, :].reshape(hm, wm, 16, 16).transpose(0, 2, 1, 3).reshape(H, W)
            Ur = b[:, :, 64:80, :].reshape(hm, wm, 8, 8).transpose(0, 2, 1, 3).reshape(H // 2, W // 2)
            Vr = b[:, :, 80:96, :].reshape(hm, wm, 8, 8).transpose(0, 2, 1, 3).reshape(H // 2, W // 2)
            mm = first_mismatch(exp_recon[k], (Yr, Ur, Vr))
            if mm:
                res['fail'] = 'RTL recon != golden recon, frame %d: %s' % (k, mm)
                return res
            rtl_recon.append((Yr, Ur, Vr))
    # ---------------- FFmpeg oracle (strict err_detect) on the RTL bytes vs the RTL's own recon
    dec = ffmpeg_decode(rtl)
    if len(dec) != nfr:
        res['fail'] = 'FFmpeg decoded %d frames, expected %d' % (len(dec), nfr)
        return res
    for k in range(nfr):
        we, he = disp[k]
        a = rtl_recon[k]
        mm = first_mismatch((a[0][:he, :we], a[1][:he // 2, :we // 2], a[2][:he // 2, :we // 2]), dec[k])
        if mm:
            res['fail'] = 'FFmpeg decode != RTL recon, frame %d: %s' % (k, mm)
            return res
    # ---------------- CSR counters + idle status
    csr = {}
    for line in open(pre + '.csr'):
        a_, v = line.split()
        csr[int(a_, 16)] = int(v, 16)
    want = {0x10: nfr, 0x14: len(exp), 0x18: sticky, 0x1c: frame_err, 0x20: 0, 0x24: 0x48323634,
            0x00: last_ctrl}
    bad = {hex(k): (csr.get(k), v) for k, v in want.items() if csr.get(k) != v}
    if bad:
        res['fail'] = 'CSR mismatch (got, expected): %s' % bad
        return res
    res['csr'] = {hex(k): v for k, v in csr.items()}
    res['ok'] = True
    return res


BP_PROFILES = [(75, 55, 65), (70, 50, 60), (90, 30, 95), (50, 90, 20), (85, 65, 75)]   # (valid%, bs ready%, rec ready%)


def scenario_list(quick=False, seeds=(1, 2, 3, 4, 5)):
    nat = ['camera', 'astronaut', 'coffee', 'chelsea', 'rocket', 'brick', 'grass', 'gravel', 'text', 'page', 'china', 'flower']
    syn = ['noise', 'grad', 'moving', 'checker', 'extreme', 'black', 'white']
    scs = []
    sizes = [(16, 16), (48, 32), (64, 48), (176, 144), (96, 80)]
    qps = [0, 10, 22, 28, 36, 51]
    k = 0
    for si, seed in enumerate(seeds):
        for qi, qp in enumerate(qps):
            W, H = sizes[(si + qi) % len(sizes)]
            kinds = [('img:' + nat[(k + j) % len(nat)]) if j % 3 != 2 else syn[(k + j) % 7] for j in range(4)]
            k += 1
            pv, pbs, prec = BP_PROFILES[si % 5]
            scs.append(dict(name='s%d_q%d_%dx%d' % (seed, qp, W, H), W=W, H=H, qp=qp, kinds=kinds, seed=seed * 100 + qp,
                            pv=pv, pbs=pbs, prec=prec, deblock=(si % 2 == 0),     # seeds 2,4: deblocking off
                            i4=(qi % 2 == 0)))                                     # QP 0, 22, 36: Intra4x4 on
    # edge cases
    scs.append(dict(name='edge_16x16_extremes', W=16, H=16, qp=0, kinds=['black', 'white', 'extreme', 'checker', 'noise', 'white'],
                    seed=7, pv=100, pbs=100, prec=100))                    # the one run without back-pressure
    scs.append(dict(name='edge_qp51_extremes', W=32, H=32, qp=51, kinds=['white', 'black', 'checker', 'extreme', 'noise'],
                    seed=8, pv=60, pbs=40, prec=50))
    scs.append(dict(name='edge_qp0_pcm', W=64, H=32, qp=0, kinds=['extreme', 'checker', 'noise', 'img:camera'],
                    seed=9, pv=80, pbs=70, prec=90))
    scs.append(dict(name='b2b_moving_48x48', W=48, H=48, qp=26, kinds=['moving'] * 12, seed=10, pv=95, pbs=85, prec=90))
    scs.append(dict(name='proto_errors', W=48, H=32, qp=28,
                    kinds=['img:astronaut'] * 10, seed=11, pv=80, pbs=60, prec=70,
                    errors={1: 'early_eol', 3: 'missing_eol', 5: 'sof_mid', 6: 'garbage_before', 8: 'first_pixel_eol', 9: 'last_line_missing'}))
    scs.append(dict(name='proto_truncate', W=32, H=32, qp=30, kinds=['grad', 'noise', 'img:coffee', 'grad', 'moving'], seed=12,
                    pv=90, pbs=50, prec=50, errors={0: 'garbage_before', 1: 'truncate', 3: 'sof_mid'}))
    scs.append(dict(name='cfg_changes_qp_size', seed=15, pv=80, pbs=60, prec=70, segments=[
        dict(W=64, H=48, qp=0, kinds=['img:camera', 'noise']),
        dict(W=176, H=144, qp=51, kinds=['img:coffee']),
        dict(W=16, H=16, qp=10, kinds=['grad', 'extreme']),
        dict(W=48, H=32, qp=37, kinds=['img:china'], errors={0: 'early_eol'}),
        dict(W=32, H=64, qp=28, kinds=['moving', 'img:text'])]))
    # Intra4x4: CSR toggling per segment (I4 on/off, deblocking on/off), sizes with top-right edge cases
    scs.append(dict(name='i4_cfg_toggle', seed=22, pv=85, pbs=70, prec=80, segments=[
        dict(W=64, H=48, qp=28, kinds=['img:brick', 'img:text'], i4=True),
        dict(W=64, H=48, qp=28, kinds=['img:brick'], i4=False),
        dict(W=16, H=48, qp=12, kinds=['img:camera', 'checker'], i4=True, deblock=False),
        dict(W=80, H=16, qp=40, kinds=['img:astronaut', 'grad'], i4=True),
        dict(W=48, H=32, qp=0, kinds=['extreme', 'noise'], i4=True),        # I_PCM with Intra4x4 enabled
        dict(W=96, H=80, qp=33, kinds=['img:flower', 'moving'], i4=True, deblock=False)]))
    scs.append(dict(name='i4_b2b_qp_sweep', seed=25, pv=92, pbs=80, prec=88, i4=True, segments=[
        dict(W=48, H=32, qp=q, kinds=['moving', 'img:gravel', 'img:page', 'moving', 'img:rocket', 'grad'])
        for q in (4, 16, 26, 38, 48)]))
    scs.append(dict(name='i4_starve_qp20', W=64, H=32, qp=20, kinds=['img:grass', 'img:page', 'noise'], seed=23,
                    pv=4, pbs=3, prec=5, i4=True))
    # frame cropping (Stretch 3): sizes that are not multiples of 16, odd sizes, 1x1, protocol errors
    scs.append(dict(name='crop_small_sizes', seed=26, pv=85, pbs=70, prec=80, segments=[
        dict(W=1, H=1, qp=20, kinds=['img:camera', 'noise']),
        dict(W=17, H=9, qp=28, kinds=['img:astronaut', 'grad'], i4=True),
        dict(W=2, H=2, qp=0, kinds=['noise', 'extreme']),
        dict(W=15, H=15, qp=36, kinds=['img:coffee'], deblock=False),
        dict(W=33, H=2, qp=12, kinds=['moving', 'img:text'], i4=True),
        dict(W=3, H=64, qp=24, kinds=['grad', 'img:china']),
        dict(W=100, H=75, qp=30, kinds=['img:flower', 'noise'], i4=True),
        dict(W=31, H=33, qp=51, kinds=['extreme', 'img:brick'])]))
    scs.append(dict(name='crop_errors', seed=27, pv=80, pbs=60, prec=70, segments=[
        dict(W=17, H=9, qp=26, kinds=['img:camera'] * 5, errors={1: 'early_eol', 2: 'missing_eol', 3: 'sof_mid'}),
        dict(W=45, H=21, qp=30, kinds=['grad'] * 5, errors={0: 'truncate', 2: 'first_pixel_eol', 4: 'last_line_missing'}),
        dict(W=1, H=3, qp=22, kinds=['noise'] * 4, errors={1: 'garbage_before'})]))
    scs.append(dict(name='crop_starve_odd', W=49, H=35, qp=18, kinds=['img:rocket', 'noise', 'moving'], seed=28,
                    pv=4, pbs=3, prec=5, i4=True))
    # rate control (Stretch 4): the QP sequence follows from the byte counts of earlier pictures, so
    # the RTL bytes match the golden only if the RTL QP choice is independent of timing
    scs.append(dict(name='rc_scene_change', W=64, H=48, qp=40, seed=30, pv=70, pbs=20, prec=60,
                    rc=dict(target=1800, qp_min=12, qp_max=48), i4=True,
                    kinds=['img:camera'] * 6 + ['noise'] * 4 + ['grad'] * 5 + ['img:brick'] * 5))
    scs.append(dict(name='rc_starved_tiny', W=16, H=16, qp=51, seed=31, pv=90, pbs=2, prec=3,
                    rc=dict(target=120, qp_min=0, qp_max=51),
                    kinds=['moving'] * 8 + ['noise'] * 6 + ['black'] * 4))
    scs.append(dict(name='rc_fast_out_crop', W=33, H=17, qp=20, seed=32, pv=100, pbs=100, prec=100,
                    rc=dict(target=500, qp_min=20, qp_max=40),
                    kinds=['img:astronaut', 'img:coffee', 'moving', 'moving', 'noise', 'img:text'] * 2))
    # P pictures (Stretch 6): GOPs of IDR + P, integer ME, P_Skip, I_PCM in P, odd mvs, size changes
    scs.append(dict(name='p_pan_gop8', W=64, H=48, qp=28, gop=8, seed=33, pv=85, pbs=70, prec=80, deblock=False,
                    kinds=['pan'] * 10))
    scs.append(dict(name='p_mixed', seed=34, pv=80, pbs=60, prec=70, segments=[
        dict(W=48, H=32, qp=22, gop=4, kinds=['moving'] * 6),
        dict(W=176, H=144, qp=30, gop=6, kinds=['pan'] * 4, i4=True),          # maximum P size, I4 in IDRs
        dict(W=192, H=32, qp=30, gop=4, kinds=['moving'] * 3),                  # wider than the store: all IDR
        dict(W=33, H=17, qp=36, gop=3, kinds=['moving', 'grad', 'grad', 'noise']),   # cropping + P
        dict(W=32, H=32, qp=0, gop=5, kinds=['noise'] * 3)]))                    # I_PCM in P slices
    scs.append(dict(name='p_pan_dbk_qp36', W=96, H=64, qp=36, gop=6, seed=36, pv=90, pbs=75, prec=85,
                    kinds=['pan'] * 7 + ['moving'] * 5))                         # deblocked P: bS 0..4
    scs.append(dict(name='p_starve_rc', W=48, H=48, qp=30, gop=5, seed=35, pv=90, pbs=3, prec=4,
                    rc=dict(target=900, qp_min=10, qp_max=48), kinds=['pan'] * 8 + ['moving'] * 4))
    # CABAC (v2.0): Main profile streams, I16 / I4 / P / P_Skip / I_PCM, cabac_init_idc 0..2
    scs.append(dict(name='cab_intra_i4', W=64, H=48, qp=28, cab=True, i4=True, seed=40, pv=85, pbs=60, prec=75,
                    kinds=['img:astronaut', 'img:camera', 'grad', 'noise', 'img:coffee', 'checker', 'img:text', 'black']))
    scs.append(dict(name='cab_p_gop6', W=64, H=48, qp=26, gop=6, cab=True, seed=41, pv=85, pbs=70, prec=80,
                    kinds=['pan'] * 18 + ['moving'] * 6))
    scs.append(dict(name='cab_idc_mixed', seed=42, pv=80, pbs=50, prec=70, segments=[
        dict(W=48, H=32, qp=22, gop=4, cab=True, cidc=1, kinds=['moving'] * 8),
        dict(W=48, H=32, qp=37, gop=5, cab=True, cidc=2, kinds=['pan'] * 6, i4=True),
        dict(W=33, H=17, qp=10, gop=3, cab=True, cidc=0, kinds=['moving', 'grad', 'noise', 'img:brick', 'moving', 'grad']),
        dict(W=32, H=32, qp=51, gop=4, cab=True, cidc=1, kinds=['extreme', 'noise', 'moving', 'grad']),
        dict(W=48, H=32, qp=30, gop=4, cab=False, kinds=['moving'] * 3),        # back to CAVLC
        dict(W=48, H=32, qp=30, gop=4, cab=True, cidc=2, kinds=['moving'] * 4)]))
    scs.append(dict(name='cab_qp0_pcm_zerowords', seed=43, pv=90, pbs=40, prec=60, segments=[
        dict(W=32, H=32, qp=0, gop=4, cab=True, kinds=['noise'] * 4),             # cabac_zero_words, I_PCM
        dict(W=32, H=32, qp=0, gop=3, cab=True, cidc=1, kinds=['extreme', 'white', 'black', 'extreme']),
        dict(W=17, H=9, qp=0, cab=True, i4=True, kinds=['noise', 'checker'])]))
    scs.append(dict(name='cab_qcif_p_i4', W=176, H=144, qp=30, gop=5, cab=True, i4=True, seed=44, pv=90, pbs=75,
                    prec=85, kinds=['pan'] * 10))
    scs.append(dict(name='cab_rc_crop', W=49, H=35, qp=30, cab=True, gop=4, seed=45, pv=85, pbs=60, prec=70,
                    rc=dict(target=700, qp_min=12, qp_max=48), kinds=['moving'] * 6 + ['img:rocket'] * 4 + ['noise'] * 3))
    scs.append(dict(name='cab_starve', W=48, H=48, qp=24, gop=4, cab=True, cidc=2, i4=True, seed=46, pv=97, pbs=3, prec=4,
                    kinds=['pan'] * 6 + ['noise', 'img:camera']))
    scs.append(dict(name='cab_big_320x240', W=320, H=240, qp=22, cab=True, i4=True, seed=47, pv=95, pbs=80, prec=90,
                    kinds=['img:astronaut', 'img:coffee']))
    # multi-slice (v2.1): slices of slr MB rows; the slice height may change from picture to picture
    # without an IDR; zero words counted over all slices of a picture
    scs.append(dict(name='slc_cavlc_i4_1row', W=64, H=48, qp=28, i4=True, slr=1, seed=50, pv=85, pbs=60, prec=75,
                    kinds=['img:astronaut', 'grad', 'noise', 'moving']))
    scs.append(dict(name='slc_cab_qcif_p_2rows', W=176, H=144, qp=30, gop=5, cab=True, i4=True, slr=2, seed=51,
                    pv=90, pbs=70, prec=85, kinds=['pan'] * 7))
    scs.append(dict(name='slc_mixed', seed=52, pv=85, pbs=50, prec=70, segments=[
        dict(W=48, H=64, qp=26, gop=6, slr=3, kinds=['pan'] * 3),                      # CAVLC P, last slice 1 row
        dict(W=48, H=64, qp=26, gop=6, slr=1, kinds=['pan'] * 2),                      # slice height change in the GOP
        dict(W=48, H=64, qp=34, gop=4, cab=True, cidc=1, slr=2, kinds=['moving'] * 4),
        dict(W=33, H=41, qp=22, cab=True, i4=True, slr=1, kinds=['img:brick', 'img:camera']),   # cropped
        dict(W=32, H=48, qp=0, gop=3, cab=True, slr=1, kinds=['extreme', 'noise', 'extreme']),  # I_PCM, zero words
        dict(W=48, H=32, qp=30, gop=4, cab=True, slr=9, kinds=['moving'] * 3)]))       # slr > rows: one slice
    scs.append(dict(name='slc_cab_starve', W=48, H=48, qp=24, gop=4, cab=True, i4=True, slr=1, seed=53, pv=97, pbs=3,
                    prec=4, kinds=['pan'] * 5 + ['noise']))
    scs.append(dict(name='debug_port_disabled', W=64, H=48, qp=24, kinds=['img:chelsea', 'noise', 'grad'], seed=16,
                    pv=85, pbs=60, prec=0, rec_en=False))
    # starvation: 1-5 % ready on the outputs so stage A really waits for the recon bank / level packets
    scs.append(dict(name='starve_rec_bs_qp0_51', seed=19, pv=97, pbs=3, prec=2, segments=[
        dict(W=48, H=32, qp=0, kinds=['noise', 'img:camera']), dict(W=48, H=32, qp=51, kinds=['extreme', 'grad']),
        dict(W=48, H=32, qp=0, kinds=['checker'])]))
    scs.append(dict(name='starve_input_pcm', W=32, H=32, qp=0, kinds=['extreme', 'noise', 'white'], seed=20,
                    pv=3, pbs=5, prec=4))
    scs.append(dict(name='starve_rec_off', W=64, H=32, qp=20, kinds=['img:coffee', 'noise'], seed=21,
                    pv=90, pbs=1, prec=50, rec_en=False))
    if not quick:
        scs.append(dict(name='max_width_2048x32', W=2048, H=32, qp=30, kinds=['img:astronaut', 'grad'], seed=17,
                        pv=90, pbs=70, prec=80))
        scs.append(dict(name='tall_16x2048', W=16, H=2048, qp=22, kinds=['moving'], seed=18, pv=85, pbs=75, prec=85))
        scs.append(dict(name='cab_max_width_2048x32', W=2048, H=32, qp=30, cab=True, i4=True, kinds=['img:astronaut', 'noise'],
                        seed=48, pv=90, pbs=70, prec=80))
        scs.append(dict(name='big_640x480', W=640, H=480, qp=28, kinds=['img:astronaut', 'img:china'], seed=13,
                        pv=95, pbs=80, prec=90))
        scs.append(dict(name='big_320x240_q22', W=320, H=240, qp=22, kinds=['img:coffee', 'img:flower', 'img:rocket'], seed=14,
                        pv=85, pbs=70, prec=80))
        scs.append(dict(name='crop_641x479', W=641, H=479, qp=30, kinds=['img:astronaut', 'img:china'], seed=29,
                        pv=90, pbs=80, prec=85, i4=True))
        scs.append(dict(name='big_320x240_i4', W=320, H=240, qp=30, kinds=['img:astronaut', 'img:brick', 'img:text'], seed=24,
                        pv=90, pbs=75, prec=85, i4=True))
    else:
        # one regular scenario per QP (different seeds/sizes), plus every edge/protocol/config scenario
        keep = {'s%d_q%d' % (i % 5 + 1, qp) for i, qp in enumerate(qps)}
        scs = [s for s in scs if s['name'].rsplit('_', 1)[0] in keep or not s['name'].startswith('s')]
    return scs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--quick', action='store_true')
    ap.add_argument('--only', default=None)
    ap.add_argument('--jobs', type=int, default=4)
    ap.add_argument('--out', default=os.path.join(ROOT, 'reports', 'gate_rtl_system.json'))
    args = ap.parse_args()
    build()
    work = os.path.join(ROOT, 'build', 'sys')
    os.makedirs(work, exist_ok=True)
    scs = scenario_list(args.quick)
    if args.only:
        scs = [s for s in scs if args.only in s['name']]
    t0 = time.time()
    from concurrent.futures import ProcessPoolExecutor
    results = []
    with ProcessPoolExecutor(args.jobs) as ex:
        futs = [ex.submit(run_scenario, s, work) for s in scs]
        for f in futs:
            r = f.result()
            results.append(r)
            st = r['stats']
            print('%-28s %4dx%-4d qp%-2d frames %3d bytes %8d cycles %10d  %s' % (
                r['name'], r['W'], r['H'], r['qp'], r['frames'], r['bytes'], st['cycles'],
                'OK' if r.get('ok') else 'FAIL: ' + r.get('fail', '?')), flush=True)
    nfail = sum(1 for r in results if not r.get('ok'))
    total_frames = sum(r['frames'] for r in results)
    seeds = sorted(set(r['seed'] for r in results))
    bp = sorted(set((r['pv'], r['pbs'], r['prec']) for r in results))
    summary = {'scenarios': len(results), 'failed': nfail, 'frames': total_frames, 'seeds': len(seeds),
               'backpressure_profiles': [list(x) for x in bp],
               'frames_with_backpressure': sum(r['frames'] for r in results if (r['pv'], r['pbs'], r['prec']) != (100, 100, 100)),
               'i4_frames': sum(r.get('i4_frames', 0) for r in results), 'i4_mbs': sum(r.get('i4_mbs', 0) for r in results),
               'bytes': sum(r['bytes'] for r in results), 'runtime_s': round(time.time() - t0, 1), 'results': results}
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    json.dump(summary, open(args.out, 'w'), indent=1, default=str)
    print('SUMMARY scenarios=%d failed=%d frames=%d (with back-pressure %d) rng_seeds=%d bp_profiles=%d bytes=%d '
          'i4_frames=%d i4_mbs=%d time=%.0fs' % (
              len(results), nfail, total_frames, summary['frames_with_backpressure'], len(seeds), len(bp), summary['bytes'],
              summary['i4_frames'], summary['i4_mbs'], time.time() - t0))
    sys.exit(1 if nfail else 0)


if __name__ == '__main__':
    main()


# ----------------------------------------------------------------------------- helper for demo scripts
def rtl_encode(frames422, W, H, qp, name, workdir=None):
    """Run the RTL on a list of (Y, Cb422, Cr422) frames (no back-pressure).
    returns (annexb_bytes, [(Y, U, V) RTL reconstruction], stats)."""
    build()
    workdir = workdir or os.path.join(ROOT, 'build', 'demo')
    os.makedirs(workdir, exist_ok=True)
    stim = os.path.join(workdir, name + '.stim')
    with open(stim, 'w') as f:
        f.write('W 08 %x\nW 0c %x\nW 04 %x\n' % (W, H, qp))
        for (y, cb, cr) in frames422:
            for d, u, l in frame_to_beats(np.asarray(y).tolist(), np.asarray(cb).tolist(), np.asarray(cr).tolist()):
                f.write('B %x\n' % (d | (u << 16) | (l << 17)))
    pre = os.path.join(workdir, name)
    out = subprocess.run([BIN, stim, pre, '1', '100', '100', '100'], capture_output=True, text=True, check=True)
    st = json.loads(out.stdout.strip().splitlines()[-1])
    raw = np.fromfile(pre + '.264b', dtype=np.uint16)
    bs = bytes((raw & 0xFF).astype(np.uint8).tolist())
    rw = np.fromfile(pre + '.rec', dtype=np.uint64)
    wm, hm = W // 16, H // 16
    per = wm * hm * 96
    recs = []
    for k in range(len(rw) // per):
        words = rw[k * per:(k + 1) * per]
        b = np.zeros((per, 4), np.uint8)
        for j in range(4):
            b[:, j] = (words >> (8 * j)) & 0xFF
        b = b.reshape(hm, wm, 96, 4)
        recs.append((b[:, :, :64].reshape(hm, wm, 16, 16).transpose(0, 2, 1, 3).reshape(H, W),
                     b[:, :, 64:80].reshape(hm, wm, 8, 8).transpose(0, 2, 1, 3).reshape(H // 2, W // 2),
                     b[:, :, 80:96].reshape(hm, wm, 8, 8).transpose(0, 2, 1, 3).reshape(H // 2, W // 2)))
    return bs, recs, st
