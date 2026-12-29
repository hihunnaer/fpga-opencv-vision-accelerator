#!/usr/bin/env python3
"""Measure RTL throughput (cycles per macroblock) with the Verilator harness,
no back-pressure, two back-to-back natural frames per size; checks the stream
still decodes in FFmpeg. Writes reports/perf.{json,md}."""
import json
import os
import subprocess
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'tb', 'verilator'))
sys.path.insert(0, os.path.join(ROOT, 'golden'))
import run_system as rs  # noqa: E402
from frontend_model import frame_to_beats  # noqa: E402
from oracle import ffmpeg_decode  # noqa: E402

rs.build()
work = os.path.join(ROOT, 'build', 'perf')
os.makedirs(work, exist_ok=True)
rows = []
# P pictures (Stretch 6): 176x144 (largest P size of the default build), IDR + 7 P, camera pan
stim = os.path.join(work, 'p_qcif_gop8.stim')
with open(stim, 'w') as f:
    f.write('W 08 b0\nW 0c 90\nW 04 1c\nW 34 8\nW 00 27\n')
    for t in range(8):
        y, cb, cr = rs.make_frame('pan', 176, 144, np.random.default_rng(0), t)
        for d, u, l in frame_to_beats(y.tolist(), cb.tolist(), cr.tolist()):
            f.write('B %x\n' % (d | (u << 16) | (l << 17)))
    f.write('I\n')                   # wait until the encoder is idle (P MBs drain slowly)
out = subprocess.run([rs.BIN, stim, stim[:-5], '1', '100', '100', '100'], capture_output=True, text=True, check=True)
st = json.loads(out.stdout.strip().splitlines()[-1])
raw = np.fromfile(stim[:-5] + '.264b', dtype=np.uint16)
dec = ffmpeg_decode(bytes((raw & 0xFF).astype(np.uint8).tolist()))
p_row = {'W': 176, 'H': 144, 'qp': 28, 'frames': 8, 'mbs': 8 * 99, 'cycles': st['last_out_cycle'],
         'cycles_per_mb': round(st['last_out_cycle'] / (8 * 99), 1), 'decoded_frames': len(dec), 'bytes': int(len(raw))}
print('P', p_row, flush=True)
for (W, H, qp, i4) in [(640, 480, 28, 0), (1280, 720, 28, 0), (640, 480, 16, 0),
                       (640, 480, 28, 1), (1280, 720, 28, 1), (640, 480, 16, 1)]:
    rng = np.random.default_rng(0)
    stim = os.path.join(work, 'p%dx%d_q%d_i%d.stim' % (W, H, qp, i4))
    with open(stim, 'w') as f:
        f.write('W 00 %x\nW 08 %x\nW 0c %x\nW 04 %x\n' % (7 | (8 if i4 else 0), W, H, qp))
        for name in ('img:astronaut', 'img:chelsea'):
            y, cb, cr = rs.make_frame(name, W, H, rng)
            for d, u, l in frame_to_beats(y.tolist(), cb.tolist(), cr.tolist()):
                f.write('B %x\n' % (d | (u << 16) | (l << 17)))
    pre = stim[:-5]
    out = subprocess.run([rs.BIN, stim, pre, '1', '100', '100', '100'], capture_output=True, text=True, check=True)
    st = json.loads(out.stdout.strip().splitlines()[-1])
    raw = np.fromfile(pre + '.264b', dtype=np.uint16)
    dec = ffmpeg_decode(bytes((raw & 0xFF).astype(np.uint8).tolist()))
    mbs = 2 * (W // 16) * (H // 16)
    cyc = st['last_out_cycle']
    cpm = cyc / mbs
    rows.append({'W': W, 'H': H, 'qp': qp, 'i4': i4, 'frames': 2, 'mbs': mbs, 'cycles': cyc, 'cycles_per_mb': round(cpm, 1),
                 'decoded_frames': len(dec), 'bytes': int(len(raw))})
    print(rows[-1], flush=True)
# CABAC (v2.0, CTRL[6]): cycles per MB and bins per clock; the RTL codes exactly the golden's bins
import h264_golden as g  # noqa: E402
import pframe as pf  # noqa: E402
cab_rows = []
for (W, H, qp, gop) in [(320, 240, 16, 0), (320, 240, 28, 0), (320, 240, 40, 0), (176, 144, 28, 8)]:
    rng = np.random.default_rng(0)
    stim = os.path.join(work, 'cab%dx%d_q%d_g%d.stim' % (W, H, qp, gop))
    kinds = ['pan'] * 8 if gop else ['img:astronaut', 'img:chelsea']
    frames = []
    with open(stim, 'w') as f:
        f.write('W 08 %x\nW 0c %x\nW 04 %x\n' % (W, H, qp))
        if gop:
            f.write('W 34 %x\n' % gop)
        f.write('W 00 %x\n' % (7 | 8 | 64 | (32 if gop else 0)))
        for t, name in enumerate(kinds):
            y, cb, cr = rs.make_frame(name, W, H, rng if not gop else np.random.default_rng(0), t)
            frames.append((y.tolist(), cb.tolist(), cr.tolist()))
            for d, u, l in frame_to_beats(y.tolist(), cb.tolist(), cr.tolist()):
                f.write('B %x\n' % (d | (u << 16) | (l << 17)))
        f.write('I\n')
    pre = stim[:-5]
    out = subprocess.run([rs.BIN, stim, pre, '1', '100', '100', '100'], capture_output=True, text=True, check=True)
    st = json.loads(out.stdout.strip().splitlines()[-1])
    raw = np.fromfile(pre + '.264b', dtype=np.uint16)
    rtl = bytes((raw & 0xFF).astype(np.uint8).tolist())
    dec = ffmpeg_decode(rtl)
    padded = []
    for y, cb, cr in frames:
        Y, U, V, _ = g.pad_to_mbs(y, cb, cr)
        padded.append((Y, U, V))
    gr = pf.encode_gop(padded, qp, gop=gop if gop else 1, cabac=True, i4=True)
    assert b''.join(r.bytes for r in gr) == rtl, 'perf CABAC stream != golden'
    bins = sum(r.cabac.e.bins for r in gr)
    mbs = len(frames) * (W // 16) * (H // 16)
    cyc = st['last_out_cycle']
    cab_rows.append({'W': W, 'H': H, 'qp': qp, 'gop': gop, 'frames': len(frames), 'mbs': mbs, 'cycles': cyc,
                     'cycles_per_mb': round(cyc / mbs, 1), 'bins': bins, 'bins_per_mb': round(bins / mbs, 1),
                     'bins_per_clk': round(bins / cyc, 3), 'decoded_frames': len(dec), 'bytes': len(rtl)})
    print('CABAC', cab_rows[-1], flush=True)
cpm = max(r['cycles_per_mb'] for r in rows if not r['i4'])
cpm4 = max(r['cycles_per_mb'] for r in rows if r['i4'])
fmax_file = os.path.join(ROOT, 'reports', 'synth_ecp5.json')
fmax = json.load(open(fmax_file))['fmax_mhz'] if os.path.exists(fmax_file) else None
res = {'rows': rows, 'worst_cycles_per_mb': cpm, 'worst_cycles_per_mb_i4': cpm4, 'fmax_mhz': fmax, 'p_gop8_qcif': p_row,
       'cabac_rows': cab_rows}
md = ['# Throughput (Verilator, no back-pressure, deblocking on)', '',
      '| size | QP | Intra4x4 (CTRL[3]) | MBs | cycles | cycles/MB |', '|---|---|---|---|---|---|']
for r in rows:
    md.append('| %dx%d x2 | %d | %s | %d | %d | %.1f |' % (r['W'], r['H'], r['qp'], 'on' if r['i4'] else 'off', r['mbs'],
                                                       r['cycles'], r['cycles_per_mb']))
for f in ([50.0] + ([fmax] if fmax else [])):
    for tag, c in (('I16 only', cpm), ('Intra4x4 on', cpm4)):
        md.append('')
        md.append('%s, at %.1f MHz with %.0f cycles/MB: 720p (3600 MB) = %.1f fps, 1080p (8160 MB, 1920x1088 coded) = %.1f fps' % (
            tag, f, c, f * 1e6 / c / 3600, f * 1e6 / c / 8160))
    res['fps_%g' % f] = {'720p': f * 1e6 / cpm / 3600, '1080p': f * 1e6 / cpm / 8160,
                         '720p_i4': f * 1e6 / cpm4 / 3600, '1080p_i4': f * 1e6 / cpm4 / 8160}
md += ['', 'P pictures (IDR + 7 P, 176x144 pan, ME full search +-8): %.0f cycles/MB on average -> %.0f fps at 50 MHz, '
       '%d bytes for 8 pictures, %d pictures decoded by FFmpeg' % (p_row['cycles_per_mb'], 50e6 / p_row['cycles_per_mb'] / 99,
                                                                    p_row['bytes'], p_row['decoded_frames'])]
md += ['', '## CABAC (CTRL[6], Intra4x4 on, deblocking on; bins = golden bin count, RTL stream == golden)', '',
       '| content | QP | MBs | cycles/MB | bins/MB | bins per clock (whole encoder) | FFmpeg pictures |',
       '|---|---|---|---|---|---|---|']
for r in cab_rows:
    md.append('| %s %dx%d x%d | %d | %d | %.1f | %.1f | %.3f | %d |' % (
        'IDR + 7 P pan' if r['gop'] else 'photos', r['W'], r['H'], r['frames'], r['qp'], r['mbs'],
        r['cycles_per_mb'], r['bins_per_mb'], r['bins_per_clk'], r['decoded_frames']))
md += ['', 'The arithmetic engine takes 1 bin per clock (decision, bypass, terminate); the binarizer adds 4-6 idle '
       'cycles per coded 4x4 block (coefficient load).  Stage B (entropy coding) runs in parallel with stage A '
       '(prediction / transform), so cycles/MB = max(stage A, stage B).']
json.dump(res, open(os.path.join(ROOT, 'reports', 'perf.json'), 'w'), indent=1)
open(os.path.join(ROOT, 'reports', 'perf.md'), 'w').write('\n'.join(md) + '\n')
print('\n'.join(md))
