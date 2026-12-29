#!/usr/bin/env python3
"""Triptych: original / encoder reconstruction / FFmpeg decode (+ difference panels).

By default the reconstruction comes from the golden model.  To show the RTL
instead, pass the RTL debug-port reconstruction as an .npz with arrays
Y (HxW), and Cb/Cr (or U/V) (H/2 x W/2), uint8-compatible, together with the
bitstream the RTL produced:

  scripts/make_triptych.py --recon rtl_recon.npz --stream rtl_out.264 --label RTL

If only --recon is given, the stream is produced by the golden encoder (so the
FFmpeg panel shows the golden bitstream's decode).  If --stream holds several
frames, --frame selects one.  --save-npz writes the golden recon in the same
.npz format (useful as a template / for RTL comparison).

Output: reports/triptych.png (override with --out).
"""
import argparse
import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'golden'))
import h264_golden as g    # noqa: E402
import oracle              # noqa: E402
import testimages as ti    # noqa: E402


def yuv420_to_rgb(Y, U, V):
    """display only: BT.601 full-range inverse (float), nearest chroma upsampling."""
    Y = np.asarray(Y, np.float64)
    U = np.repeat(np.repeat(np.asarray(U, np.float64), 2, 0), 2, 1) - 128
    V = np.repeat(np.repeat(np.asarray(V, np.float64), 2, 0), 2, 1) - 128
    R = Y + 1.402 * V
    G = Y - 0.344136 * U - 0.714136 * V
    B = Y + 1.772 * U
    return np.clip(np.stack([R, G, B], -1) + 0.5, 0, 255).astype(np.uint8)


def psnr(a, b):
    d = np.asarray(a, np.float64) - np.asarray(b, np.float64)
    m = (d * d).mean()
    return float('inf') if m == 0 else 10 * np.log10(255 ** 2 / m)


def psnr_yuv(src, rec):
    se = sum(float(((np.asarray(a, np.float64) - np.asarray(b, np.float64)) ** 2).sum()) for a, b in zip(src, rec))
    n = sum(np.asarray(a).size for a in src)
    m = se / n
    return float('inf') if m == 0 else 10 * np.log10(255 ** 2 / m)


def load_recon(fn):
    z = np.load(fn)
    Y = z['Y']
    U = z['Cb'] if 'Cb' in z else z['U']
    V = z['Cr'] if 'Cr' in z else z['V']
    return np.asarray(Y, np.uint8), np.asarray(U, np.uint8), np.asarray(V, np.uint8)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--image', default='astronaut')
    ap.add_argument('--size', default='640x480')
    ap.add_argument('--qp', type=int, default=30)
    ap.add_argument('--recon', help='.npz with Y, Cb/Cr (or U/V): encoder (e.g. RTL) reconstruction')
    ap.add_argument('--stream', help='Annex-B file produced by that encoder (default: golden encode)')
    ap.add_argument('--frame', type=int, default=0)
    ap.add_argument('--label', default=None, help="name of the reconstruction source (default 'golden' or 'RTL')")
    ap.add_argument('--save-npz', help='write the golden recon to this .npz')
    ap.add_argument('--out', default=os.path.join(ROOT, 'reports', 'triptych.png'))
    a = ap.parse_args()
    W, H = map(int, a.size.split('x'))

    _, sY, sU, sV = ti.get_test_image(a.image, W, H)
    src = (sY, sU, sV)
    gold = None
    if a.recon is None or a.stream is None:
        gold = g.encode_frame(sY.tolist(), sU.tolist(), sV.tolist(), a.qp)
    if a.recon:
        rec = load_recon(a.recon)
        label = a.label or 'RTL'
    else:
        rec = tuple(np.array(p, np.uint8) for p in (gold.Y, gold.Cb, gold.Cr))
        label = a.label or 'golden'
    if a.save_npz and gold is not None:
        np.savez_compressed(a.save_npz, Y=np.array(gold.Y, np.uint8), Cb=np.array(gold.Cb, np.uint8),
                            Cr=np.array(gold.Cr, np.uint8))
    if a.stream:
        with open(a.stream, 'rb') as fh:
            stream = fh.read()
    else:
        stream = gold.bytes
    dec = oracle.ffmpeg_decode(stream)[a.frame]
    if rec[0].shape != sY.shape:
        sys.exit(f'recon shape {rec[0].shape} != source {sY.shape} (check --image/--size)')

    mism = oracle.first_mismatch(rec, dec)
    nmis = sum(int((np.asarray(r, np.int32) != np.asarray(d, np.int32)).sum()) for r, d in zip(rec, dec))
    p_rec, p_dec = psnr(sY, rec[0]), psnr(sY, dec[0])
    py_rec, py_dec = psnr_yuv(src, rec), psnr_yuv(src, dec)
    kbit = len(stream) * 8 / 1000 / max(1, len(oracle.ffmpeg_decode(stream)))

    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    fig, ax = plt.subplots(2, 3, figsize=(15, 9.6), dpi=110)
    ax[0, 0].imshow(yuv420_to_rgb(*src))
    ax[0, 0].set_title(f'original ({a.image}, {W}x{H}, 4:2:0)')
    ax[0, 1].imshow(yuv420_to_rgb(*rec))
    ax[0, 1].set_title(f'{label} reconstruction, QP {a.qp}\nPSNR-Y {p_rec:.2f} dB, PSNR-YUV {py_rec:.2f} dB')
    ax[0, 2].imshow(yuv420_to_rgb(*dec))
    ax[0, 2].set_title(f'FFmpeg decode of the bitstream ({kbit:.0f} kbit/frame)\n'
                       f'PSNR-Y {p_dec:.2f} dB, PSNR-YUV {py_dec:.2f} dB')
    err = np.abs(sY.astype(np.int32) - rec[0].astype(np.int32))
    ax[1, 0].imshow(np.clip(err * 8, 0, 255), cmap='gray', vmin=0, vmax=255)
    ax[1, 0].set_title(f'|original - {label}| luma x8 (max {err.max()})')
    d = np.abs(rec[0].astype(np.int32) - dec[0].astype(np.int32))
    ax[1, 1].imshow(np.clip(d * 64, 0, 255), cmap='gray', vmin=0, vmax=255)
    if nmis == 0:
        ax[1, 1].set_title(f'|{label} recon - FFmpeg| luma x64')
        ax[1, 1].text(0.5, 0.5, f'0 mismatching samples\n(Y, Cb, Cr)\n{label} recon == FFmpeg decode',
                      transform=ax[1, 1].transAxes, ha='center', va='center', fontsize=15, color='#00b894',
                      bbox=dict(facecolor='black', alpha=0.6, edgecolor='none'))
    else:
        ax[1, 1].set_title(f'|{label} recon - FFmpeg| luma x64: {nmis} samples differ\n{mism}', color='#c0392b',
                           fontsize=8)
    # zoom: 4x crop around the image centre-ish (shows Intra16x16 blocking, no deblocking)
    cy, cx = (H // 2) // 16 * 16 - 48, (W // 2) // 16 * 16 - 64
    cy, cx = max(cy, 0), max(cx, 0)
    zw, zh = min(128, W), min(96, H)
    z = np.concatenate([yuv420_to_rgb(*src)[cy:cy + zh, cx:cx + zw],
                        np.full((zh, 4, 3), 255, np.uint8),
                        yuv420_to_rgb(*rec)[cy:cy + zh, cx:cx + zw]], 1)
    ax[1, 2].imshow(z, interpolation='nearest')
    ax[1, 2].set_title(f'zoom ({zw}x{zh} at x={cx}, y={cy}): original | {label}')
    for x in ax.ravel():
        x.set_xticks([]); x.set_yticks([])
    fig.suptitle(f'H.264 Baseline Intra16x16 encoder, QP {a.qp}: original / {label} reconstruction / FFmpeg decode',
                 fontsize=13)
    fig.tight_layout()
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    fig.savefig(a.out)
    print(f'{a.out}: {label} PSNR-Y {p_rec:.2f} dB, FFmpeg PSNR-Y {p_dec:.2f} dB, mismatching samples {nmis}')
    return 0 if nmis == 0 else 1


if __name__ == '__main__':
    sys.exit(main())
