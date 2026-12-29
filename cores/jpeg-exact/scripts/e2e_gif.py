#!/usr/bin/env python3
"""Stretch 4: "camera" -> RTL encoder -> RTL decoder, end to end, as a GIF.

A synthetic camera (a slow pan / zoom over a photo, 4:2:0 colour, q 75) produces N frames.
Each frame is encoded by the encoder RTL (Verilator harness, bursty TREADY), the .jpg must be
byte-identical to Pillow's save; the same bytes are decoded by the decoder RTL (bursty TREADY)
and the pixels must equal Pillow's decode. Output: docs/img/e2e.gif (camera | decoded by RTL)
and reports/e2e.json. Exit 1 on any mismatch.
"""
import hashlib
import io
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'golden'))
import numpy as np  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402
import cases as C  # noqa: E402
import jpeg_ref as jr  # noqa: E402
import pillow_ref as PR  # noqa: E402
import run_cases as RC  # noqa: E402
import run_dec_cases as RD  # noqa: E402

W, H, N, Q = 192, 144, 24, 75
OUT = os.path.join(RD.ROOT, 'build', 'e2e')


def camera(k):
    """Frame k of a slow pan + zoom over the 'chelsea' photo with a moving disc."""
    src = C.make_image('chelsea', 451, 300, True).astype(np.float64)
    s = 1.0 + 0.25 * k / (N - 1)
    cw, ch = int(W * 1.6 / s), int(H * 1.6 / s)
    x0 = int((451 - cw) * k / (N - 1))
    y0 = int((300 - ch) * 0.5 * (1 + np.sin(2 * np.pi * k / N)) / 1.0)
    y0 = min(max(y0, 0), 300 - ch)
    crop = Image.fromarray(src[y0:y0 + ch, x0:x0 + cw].astype(np.uint8)).resize((W, H), Image.BILINEAR)
    a = np.asarray(crop).copy()
    yy, xx = np.mgrid[0:H, 0:W]
    cx, cy = 20 + (W - 40) * k / (N - 1), H / 2 + 40 * np.cos(2 * np.pi * k / N)
    a[(xx - cx) ** 2 + (yy - cy) ** 2 < 12 ** 2] = (240, 60, 40)
    return a


def main():
    os.makedirs(OUT, exist_ok=True)
    case = dict(name='e2e', w=W, h=H, color=True, sub='420', q=Q, qt=[jr.quality_table(Q), jr.quality_table(Q, True)])
    rows, frames, ok_all = [], [], True
    for k in range(N):
        img = camera(k)
        d = os.path.join(OUT, f'f{k:02d}')
        edir, ddir = os.path.join(d, 'enc'), os.path.join(d, 'dec')
        os.makedirs(edir, exist_ok=True)
        os.makedirs(ddir, exist_ok=True)
        pnm = os.path.join(d, 'cam.ppm')
        RC.write_pnm(pnm, img)
        es = os.path.join(edir, 'script.txt')
        open(es, 'w').write(RC.case_script(case, pnm))
        RC.run_harness(es, edir, seed=k + 1, profile='bursty', gap=20)
        jpg = os.path.join(edir, 'out_0.jpg')
        data = open(jpg, 'rb').read() if os.path.exists(jpg) else b''
        ref_jpg = PR.pillow_jpeg(img, case)
        sha_ok = hashlib.sha256(data).hexdigest() == hashlib.sha256(ref_jpg).hexdigest()
        ds = os.path.join(ddir, 'script.txt')
        open(ds, 'w').write('\n'.join(RD.setup_lines() + [RD.file_line(jpg, 'rgb'), 'WAIT_IDLE']) + '\n')
        RD.run_dec(ds, ddir, seed=k + 1, profile='bursty', max_cycles=20_000_000)
        dec = RD.read_frame(ddir, 0)
        ref_px = np.asarray(Image.open(io.BytesIO(data))) if data else None
        px_ok = dec is not None and ref_px is not None and dec.shape == ref_px.shape and bool((dec == ref_px).all())
        ok_all &= sha_ok and px_ok
        rows.append(dict(frame=k, bytes=len(data), sha_equal_pillow=sha_ok, pixels_equal_pillow=px_ok))
        print(f"frame {k:2d}: {len(data)} bytes, encoder SHA == Pillow {sha_ok}, decoder pixels == Pillow {px_ok}")
        canvas = Image.new('RGB', (2 * W + 12, H + 30), (24, 24, 24))
        canvas.paste(Image.fromarray(img), (4, 26))
        if dec is not None:
            canvas.paste(Image.fromarray(dec), (W + 8, 26))
        dr = ImageDraw.Draw(canvas)
        dr.text((4, 4), f"camera  frame {k:2d}", fill=(230, 230, 230))
        dr.text((W + 8, 4), f"RTL enc -> RTL dec  {len(data)} B  {'SHA ok' if sha_ok else 'SHA DIFF'} "
                f"{'px ok' if px_ok else 'px DIFF'}", fill=(140, 230, 140) if sha_ok and px_ok else (255, 90, 90))
        frames.append(canvas)
    gif = os.path.join(RD.ROOT, 'docs', 'img', 'e2e.gif')
    frames[0].save(gif, save_all=True, append_images=frames[1:], duration=180, loop=0)
    res = dict(frames=N, size=f'{W}x{H}', mode='4:2:0', quality=Q, all_ok=ok_all, rows=rows,
               note='camera -> encoder RTL (bursty TREADY) -> decoder RTL (bursty TREADY); '
                    'encoder bytes == Pillow save, decoder pixels == Pillow decode')
    json.dump(res, open(os.path.join(RD.REPORTS, 'e2e.json'), 'w'), indent=1)
    print(f"{sum(r['sha_equal_pillow'] and r['pixels_equal_pillow'] for r in rows)}/{N} frames end-to-end exact -> {gif}")
    sys.exit(0 if ok_all else 1)


if __name__ == '__main__':
    main()
