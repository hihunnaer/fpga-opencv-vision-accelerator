#!/usr/bin/env python3
"""Demo artefacts produced by the *RTL* (Verilator), not the golden model:
  reports/triptych.png       original | RTL reconstruction | FFmpeg decode (+ diff), via make_triptych.py
  reports/demo.gif           moving sequence: original | RTL recon | FFmpeg decode of the RTL bytes
  samples/*.264              small Annex-B files (play with ffplay / VLC)
  samples/*.recon.yuv        RTL reconstruction (raw yuv420p) for byte-exact checks on the Vivado host
Every sample is verified here: FFmpeg(PyAV) decode == RTL reconstruction."""
import json
import os
import subprocess
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'tb', 'verilator'))
sys.path.insert(0, os.path.join(ROOT, 'golden'))
import run_system as rs  # noqa: E402
import testimages as ti  # noqa: E402
from oracle import ffmpeg_decode, first_mismatch  # noqa: E402


def rgb_to_422(rgb):
    y, cb, cr = ti.rgb_to_ycbcr444(rgb)
    return y.astype(int), ti.chroma444_to_422(cb).astype(int), ti.chroma444_to_422(cr).astype(int)


def pan_rgb(n, W, H):
    """same content as testimages.moving_sequence('pan') but kept in RGB."""
    big = ti.fit_to_size(ti.load_natural_rgb('astronaut'), W + 4 * n + 32, H + 2 * n + 16)
    sq = max(16, min(W, H) // 4)
    out = []
    for i in range(n):
        fr = big[2 * i:2 * i + H, 4 * i:4 * i + W].copy()
        px, py = (i * 7) % max(W - sq, 1), (i * 5) % max(H - sq, 1)
        yy, xx = np.mgrid[0:sq, 0:sq]
        m = ((xx // 4 + yy // 4) & 1).astype(bool)
        fr[py:py + sq, px:px + sq] = np.where(m[..., None], [255, 230, 0], [20, 0, 255])
        out.append(fr)
    return out


def check(name, bs, recs, nframes):
    dec = ffmpeg_decode(bs)
    assert len(dec) == len(recs) == nframes, (name, len(dec), len(recs))
    for k in range(nframes):
        mm = first_mismatch(recs[k], dec[k])
        assert mm is None, (name, k, mm)
    return dec


def save_sample(name, bs, recs):
    os.makedirs(os.path.join(ROOT, 'samples'), exist_ok=True)
    open(os.path.join(ROOT, 'samples', name + '.264'), 'wb').write(bs)
    with open(os.path.join(ROOT, 'samples', name + '.recon.yuv'), 'wb') as f:
        for y, u, v in recs:
            f.write(np.asarray(y, np.uint8).tobytes() + np.asarray(u, np.uint8).tobytes() + np.asarray(v, np.uint8).tobytes())


def main():
    log = {}
    # ---- triptych: astronaut 640x480 QP30 through the RTL
    rgb = ti.fit_to_size(ti.load_natural_rgb('astronaut'), 640, 480)
    f422 = rgb_to_422(rgb)
    bs, recs, st = rs.rtl_encode([f422], 640, 480, 30, 'tri_astronaut')
    check('triptych', bs, recs, 1)
    os.makedirs(os.path.join(ROOT, 'build', 'demo'), exist_ok=True)
    npz = os.path.join(ROOT, 'build', 'demo', 'rtl_astronaut.npz')
    s264 = os.path.join(ROOT, 'build', 'demo', 'rtl_astronaut.264')
    np.savez(npz, Y=recs[0][0], Cb=recs[0][1], Cr=recs[0][2])
    open(s264, 'wb').write(bs)
    subprocess.run([sys.executable, os.path.join(ROOT, 'scripts', 'make_triptych.py'), '--image', 'astronaut',
                    '--size', '640x480', '--qp', '30', '--recon', npz, '--stream', s264, '--label', 'RTL'], check=True)
    save_sample('astronaut_640x480_qp30', bs, recs)
    log['astronaut_640x480_qp30'] = {'bytes': len(bs), 'frames': 1}

    # ---- moving sequence -> GIF + sample
    W, H, N = 176, 144, 16
    frames = pan_rgb(N, W, H)
    bs, recs, st = rs.rtl_encode([rgb_to_422(f) for f in frames], W, H, 30, 'pan_176x144')
    dec = check('pan', bs, recs, N)
    save_sample('pan_176x144_qp30_16f', bs, recs)
    log['pan_176x144_qp30_16f'] = {'bytes': len(bs), 'frames': N}
    import imageio.v2 as imageio

    def yuv2rgb(y, u, v):
        y = y.astype(np.float32); u = np.repeat(np.repeat(u, 2, 0), 2, 1).astype(np.float32) - 128
        v = np.repeat(np.repeat(v, 2, 0), 2, 1).astype(np.float32) - 128
        r = y + 1.402 * v; g = y - 0.344136 * u - 0.714136 * v; b = y + 1.772 * u
        return np.clip(np.stack([r, g, b], -1), 0, 255).astype(np.uint8)
    gif = []
    for k in range(N):
        sep = np.full((H, 4, 3), 255, np.uint8)
        gif.append(np.concatenate([frames[k], sep, yuv2rgb(*recs[k]), sep, yuv2rgb(*dec[k])], 1).repeat(2, 0).repeat(2, 1))
    imageio.mimsave(os.path.join(ROOT, 'reports', 'demo.gif'), gif, duration=0.12, loop=0)

    # ---- tiny / extreme samples
    rng = np.random.default_rng(3)
    for name, W, H, qp, kinds in [('tiny_16x16_qp28', 16, 16, 28, ['img:coffee', 'noise', 'grad']),
                                  ('extreme_64x48_qp0_pcm', 64, 48, 0, ['extreme', 'checker']),
                                  ('text_320x240_qp36', 320, 240, 36, ['img:text'])]:
        fr = [rs.make_frame(k, W, H, rng, i) for i, k in enumerate(kinds)]
        bs, recs, st = rs.rtl_encode(fr, W, H, qp, name)
        check(name, bs, recs, len(kinds))
        save_sample(name, bs, recs)
        log[name] = {'bytes': len(bs), 'frames': len(kinds)}
    json.dump(log, open(os.path.join(ROOT, 'samples', 'samples.json'), 'w'), indent=1)
    print('demo OK:', log)


if __name__ == '__main__':
    main()
