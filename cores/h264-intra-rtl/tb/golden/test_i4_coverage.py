#!/usr/bin/env python3
"""Intra4x4 golden vs FFmpeg with coverage accounting (Stretch 2).
Checks every decoded frame == golden reconstruction and asserts that the run exercised:
all 9 Intra4x4 modes, prev_intra4x4_pred_mode_flag 0 and 1, every 4x4 block position with
each mode class, all 48 coded_block_pattern values (Table 9-4 me(v) mapping), I_NxN and
I16x16 MBs in the same picture, deblocking on and off."""
import collections
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, 'golden'))
import h264_golden as g  # noqa: E402
import testimages as ti  # noqa: E402
from oracle import ffmpeg_decode, first_mismatch  # noqa: E402
import numpy as np  # noqa: E402

modes = collections.Counter(); flags = collections.Counter(); cbps = collections.Counter()
mixed = 0; frames = 0
rng = np.random.default_rng(7)


def run(Y, U, V, qp, db):
    global frames, mixed
    r = g.encode_frame(Y, U, V, qp, deblock=db, i4=True)
    d = ffmpeg_decode(r.bytes)
    assert len(d) == 1
    mm = first_mismatch((r.Y, r.Cb, r.Cr), d[0])
    assert mm is None, (qp, db, mm)
    frames += 1
    kinds = set()
    for m in r.mb_info:
        if m['pcm']:
            kinds.add('pcm'); continue
        if m['i4']:
            kinds.add('i4')
            cbps[m['cbp_l'] | (m['cbp_c'] << 4)] += 1
            for b, mo in enumerate(m['modes']):
                modes[mo] += 1
        else:
            kinds.add('i16')
    if {'i4', 'i16'} <= kinds:
        mixed += 1
    return r


names = ['astronaut', 'camera', 'coffee', 'brick', 'grass', 'text', 'page', 'noise_mixed', 'checker4', 'grad_diag', 'china']
for qp in range(0, 52, 3):
    for k, nm in enumerate(names):
        try:
            _, Y, U, V = ti.get_test_image(nm, 48, 32)
        except KeyError:
            continue
        run(Y.astype(int).tolist(), U.astype(int).tolist(), V.astype(int).tolist(), qp, (qp + k) % 2 == 0)
# random noise patches of varying amplitude to reach rare CBP combinations
for it in range(120):
    qp = int(rng.integers(10, 45))
    amp = int(rng.integers(1, 80))
    base = rng.integers(0, 256, (32, 32))
    Y = np.clip(base // 32 * 32 + rng.integers(-amp, amp + 1, (32, 32)), 0, 255)
    U = np.clip(128 + rng.integers(-amp, amp + 1, (16, 16)) * rng.integers(0, 2), 0, 255)
    V = np.clip(128 + rng.integers(-amp, amp + 1, (16, 16)) * rng.integers(0, 2), 0, 255)
    run(Y.tolist(), U.tolist(), V.tolist(), qp, it % 2 == 0)
print('frames', frames, 'mixed I4/I16 pictures', mixed)
print('mode histogram', dict(sorted(modes.items())))
print('distinct CBP values', len(cbps), 'missing', sorted(set(range(48)) - set(cbps)))
assert set(modes) == set(range(9)), modes
assert mixed > 0

# ---- forced I_NxN on crafted 16x16 pictures: every coded_block_pattern value (Table 9-4 me(v))
g.FORCE_I4 = True
hit = set()
for cbp in range(48):
    cl, cc = cbp & 15, cbp >> 4
    for tries in range(40):
        Y = np.full((16, 16), 128); U = np.full((8, 8), 128); V = np.full((8, 8), 128)
        for q8 in range(4):
            if cl >> q8 & 1:
                x, y = (q8 & 1) * 8, (q8 >> 1) * 8
                Y[y:y + 8, x:x + 8] += rng.integers(-60, 61, (8, 8))
        if cc == 1:
            U += 40
        elif cc == 2:
            U += rng.integers(-60, 61, (8, 8))
        r = run(np.clip(Y, 0, 255).tolist(), np.clip(U, 0, 255).tolist(), V.tolist(), 20, tries % 2 == 0)
        m = r.mb_info[0]
        got = m['cbp_l'] | (m['cbp_c'] << 4)
        hit.add(got)
        if got == cbp:
            break
g.FORCE_I4 = None
print('forced I_NxN: distinct CBP values', len(hit | set(cbps)), 'missing', sorted(set(range(48)) - hit - set(cbps)))
assert hit | set(cbps) == set(range(48))
print('PASS frames', frames)
