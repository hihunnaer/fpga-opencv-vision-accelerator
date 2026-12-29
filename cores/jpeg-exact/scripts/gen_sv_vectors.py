#!/usr/bin/env python3
"""Generate $readmemh vectors for tb/sv/tb_top_smoke.sv from the golden model.

  python scripts/gen_sv_vectors.py [--out tb/sv/vectors] [--case NAME ...]

For each case (from scripts/cases.py) writes <out>/<tag>.{meta,cfg,px,exp}.hex:
  meta: n_cfg, n_px, n_exp, crc32(name)       (32-bit words)
  cfg : {addr[7:0], data[31:0]}               AXI4-Lite writes (same sequence as run_cases.py)
  px  : {tlast, tuser, tdata[23:0]}           one beat per pixel (UG934 RGB packing: R[23:16] B[15:8] G[7:0])
  exp : {tlast, byte}                         expected JPEG bytes from golden/jpeg_ref.py
Default cases: a 17x23 4:4:4 image (tag smoke_c444) and a 17x23 grayscale image (tag smoke_gray),
both with partial MCUs so edge replication is exercised.
"""
import argparse
import os
import sys
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, 'golden'))

import numpy as np  # noqa: E402
import cases as C  # noqa: E402
import jpeg_ref as jr  # noqa: E402

REG = dict(CTRL=0x08, WIDTH=0x0C, HEIGHT=0x10, QTAB_SEL=0x14, QTAB_ADDR=0x18, QTAB_DATA=0x1C)
CTRL_EN, CTRL_SRST, CTRL_MODE = 1, 2, 4
DEFAULT = {'smoke_c444': 'c444_china_17x23_q75', 'smoke_gray': 'gray_camera_17x23_q75'}


def config_writes(w, h, color, qt):
    """Mirror of run_cases.config_lines(): soft reset, MODE, WIDTH, HEIGHT, both tables, enable."""
    mode = CTRL_MODE if color else 0
    W = [(REG['CTRL'], CTRL_SRST), (REG['CTRL'], mode), (REG['WIDTH'], w), (REG['HEIGHT'], h)]
    for t, tab in enumerate([qt[0], qt[1] if len(qt) > 1 else qt[0]]):
        W += [(REG['QTAB_SEL'], t), (REG['QTAB_ADDR'], 0)] + [(REG['QTAB_DATA'], int(v)) for v in tab]
    W.append((REG['CTRL'], mode | CTRL_EN))
    return W


def beats(img):
    img = np.asarray(img, dtype=np.uint32)
    h, w = img.shape[:2]
    out = []
    for y in range(h):
        for x in range(w):
            if img.ndim == 2:
                d = int(img[y, x])
            else:
                r, g, b = (int(v) for v in img[y, x])
                d = (r << 16) | (b << 8) | g
            out.append((int(x == w - 1) << 25) | (int(x == 0 and y == 0) << 24) | d)
    return out


def write_hex(path, words, digits):
    with open(path, 'w') as f:
        f.write(''.join(f'{v:0{digits}x}\n' for v in words))


def gen(case, tag, out):
    img = C.make_image(case['content'], case['w'], case['h'], case['color'])
    jpeg = jr.encode_bytes(img, case['qt'])
    gold = os.path.join(ROOT, 'data', 'golden', case['name'] + '.jpg')
    if os.path.exists(gold):
        with open(gold, 'rb') as f:
            assert f.read() == jpeg, f'golden model disagrees with {gold}'
    cfg = [(a << 32) | v for a, v in config_writes(case['w'], case['h'], case['color'], case['qt'])]
    px = beats(img)
    exp = [b | (0x100 if i == len(jpeg) - 1 else 0) for i, b in enumerate(jpeg)]
    base = os.path.join(out, tag)
    write_hex(base + '.meta.hex', [len(cfg), len(px), len(exp), zlib.crc32(case['name'].encode())], 8)
    write_hex(base + '.cfg.hex', cfg, 10)
    write_hex(base + '.px.hex', px, 7)
    write_hex(base + '.exp.hex', exp, 3)
    print(f'{os.path.relpath(base, ROOT)}: {case["name"]} {case["w"]}x{case["h"]} '
          f'{"4:4:4" if case["color"] else "gray"}: {len(cfg)} writes, {len(px)} pixels, {len(jpeg)} bytes')


def gen_hls(path, nrand=200):
    """Golden vectors for scripts/vitis_hls/dct_quant_tb.cpp: 64 samples, 64 Q, 64 expected coefs."""
    rng = np.random.default_rng(2024)
    blocks = []
    for name in DEFAULT.values():
        case = {c['name']: c for c in C.case_list()}[name]
        img = C.make_image(case['content'], 16, 16, False)
        blocks += [img[y:y + 8, x:x + 8].astype(np.int64) - 128 for y in (0, 8) for x in (0, 8)]
    blocks += [np.full((8, 8), -128, np.int64), np.full((8, 8), 127, np.int64),
               (np.indices((8, 8)).sum(0) % 2) * 255 - 128]
    blocks += [rng.integers(-128, 128, (8, 8)) for _ in range(nrand)]
    tables = [jr.quality_table(75), jr.quality_table(50, True), [1] * 64, [255] * 64]
    lines = []
    for k, b in enumerate(blocks):
        qt = tables[k % len(tables)] if k % 5 else [int(v) for v in rng.integers(1, 256, 64)]
        coefs, _ = jr.fdct_blocks(np.asarray(b, np.int64).reshape(1, 8, 8))
        q = jr.quantize(coefs[0], qt)
        lines.append(' '.join(str(int(v)) for v in list(np.ravel(b)) + list(qt) + list(np.ravel(q))))
    with open(path, 'w') as f:
        f.write('\n'.join(lines) + '\n')
    print(f'{os.path.relpath(path, ROOT)}: {len(lines)} blocks')


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--out', default=os.path.join(ROOT, 'tb', 'sv', 'vectors'))
    ap.add_argument('--case', action='append', help='case name from scripts/cases.py (tag = case name)')
    ap.add_argument('--hls', action='store_true',
                    help='also write scripts/vitis_hls/dct_quant_vectors.txt (DCT+quantizer block vectors)')
    args = ap.parse_args()
    if args.hls:
        gen_hls(os.path.join(HERE, 'vitis_hls', 'dct_quant_vectors.txt'))
    os.makedirs(args.out, exist_ok=True)
    by_name = {c['name']: c for c in C.case_list()}
    sel = {n: n for n in args.case} if args.case else {t: n for t, n in DEFAULT.items()}
    for tag, name in sel.items():
        if name not in by_name:
            sys.exit(f'unknown case {name}')
        gen(by_name[name], tag, args.out)


if __name__ == '__main__':
    main()
