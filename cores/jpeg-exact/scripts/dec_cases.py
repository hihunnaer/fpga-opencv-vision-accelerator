"""Decoder (v3.0) case matrix: JPEG files to decode, all regenerated deterministically.

Sources:
  pil_*   : Pillow-encoded files (quality 1..100, gray / 4:4:4 / 4:2:0, optimize False/True
            -> custom Huffman tables, odd sizes)
  enc_*   : files produced by this project's encoder (golden == RTL by the encoder SHA gate),
            listed from scripts/cases.py and written by golden/jpeg_ref.py / jpeg420.py
  rt_*    : round trip (made at run time from the RTL encoder output, see run_dec_cases.py)
"""
import io
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'golden'))
import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402
import cases as C  # noqa: E402
import craft_jpeg as CJ  # noqa: E402

QS = [1, 5, 10, 25, 50, 75, 90, 95, 100]
SIZES = [(1, 1), (7, 5), (17, 9), (33, 31), (641, 479)]
MODES = ['gray', '444', '420']
CONTENT = ['camera', 'astronaut', 'coffee', 'chelsea', 'noise', 'checker', 'ramp', 'china', 'moon']


def pil_encode(img, mode, q, optimize, **extra):
    b = io.BytesIO()
    kw = dict(quality=q, optimize=optimize, progressive=False, **extra)
    if mode != 'gray':
        kw['subsampling'] = {'444': 0, '422': 1, '420': 2}[mode]
    Image.fromarray(img).save(b, 'JPEG', **kw)
    return b.getvalue()


def case_list():
    cs = []
    k = 0
    for (w, h) in SIZES:
        for mode in MODES:
            for q in QS:
                for opt in (False, True):
                    # keep 641x479 to a subset (Python golden + simulation time)
                    if w == 641 and (q not in (1, 50, 100) or opt):
                        continue
                    content = CONTENT[k % len(CONTENT)]
                    k += 1
                    cs.append(dict(name=f"pil_{mode}_{content}_{w}x{h}_q{q}{'_opt' if opt else ''}",
                                   src='pil', mode=mode, w=w, h=h, q=q, opt=opt, content=content))
    # extra sizes around block / MCU boundaries and wide frames
    for i, (w, h) in enumerate([(2, 2), (3, 3), (4, 4), (5, 5), (8, 8), (15, 15), (16, 16), (31, 17),
                                (100, 3), (3, 100), (2048, 9), (1023, 33)]):
        for mode in MODES:
            q = QS[(i * 3) % len(QS)]
            cs.append(dict(name=f"pil_{mode}_noise_{w}x{h}_q{q}_opt", src='pil', mode=mode, w=w, h=h,
                           q=q, opt=True, content='noise'))
    # gray files whose SOF sampling byte is patched to another legal H/V (1..4): a single-
    # component scan is non-interleaved, so libjpeg decodes them exactly like 0x11 (bug B27)
    for i, hv in enumerate([0x22, 0x14, 0x41, 0x33, 0x44]):
        w, h = [(17, 9), (33, 31), (7, 5), (40, 24), (1, 1)][i]
        cs.append(dict(name=f"pil_gray_samp{hv:02x}_noise_{w}x{h}_q75", src='pil', mode='gray', w=w, h=h,
                       q=75, opt=False, content='noise', samp=hv))
    # 4:2:2 (stretch 2): Pillow subsampling=1 (Y 2x1, chroma 1x1), h2v1 fancy upsampling
    for i, (w, h) in enumerate([(1, 1), (2, 3), (3, 2), (4, 4), (5, 7), (7, 5), (16, 8), (17, 9), (31, 17),
                                (33, 31), (100, 3), (641, 479), (2048, 9), (65, 40)]):
        for j, q in enumerate((5, 50, 95) if w < 600 else (50,)):
            opt = bool((i + j) % 2)
            cs.append(dict(name=f"pil_422_{CONTENT[(i + j) % len(CONTENT)]}_{w}x{h}_q{q}{'_opt' if opt else ''}",
                           src='pil', mode='422', w=w, h=h, q=q, opt=opt, content=CONTENT[(i + j) % len(CONTENT)]))
    # restart intervals (DRI / RSTn): Pillow restart_marker_blocks / restart_marker_rows
    for i, (w, h, mode, rkind, rn) in enumerate([
            (17, 9, 'gray', 'blocks', 1), (33, 31, 'gray', 'rows', 1), (100, 60, 'gray', 'blocks', 7),
            (33, 31, '444', 'blocks', 2), (65, 40, '444', 'rows', 2), (16, 16, '444', 'blocks', 1),
            (33, 31, '420', 'blocks', 3), (65, 40, '420', 'rows', 1), (200, 120, '420', 'blocks', 11),
            (641, 479, '420', 'rows', 4), (8, 8, 'gray', 'blocks', 1), (47, 23, '420', 'blocks', 1)]):
        q = QS[(i * 2) % len(QS)]
        cs.append(dict(name=f"pil_{mode}_dri_{rkind}{rn}_{w}x{h}_q{q}", src='pil', mode=mode, w=w, h=h, q=q,
                       opt=bool(i % 2), content=CONTENT[i % len(CONTENT)], restart={f'restart_marker_{rkind}': rn}))
    # crafted streams (scripts/craft_jpeg.py): extreme coefficients, libjpeg's coefficient
    # rules, RGB colour space, DHT-less files (review findings B33-B36)
    for i in range(40):
        cs.append(dict(name=f'craft_coef_{i:02d}', src='craft', kind='coef', seed=i, mode='gray', w=0, h=0))
    for n in CJ.SPECIALS:
        cs.append(dict(name=f'craft_{n}', src='craft', kind='special', special=n, mode='gray', w=0, h=0))
    for n in CJ.COLOURS:
        cs.append(dict(name=f'craft_{n}', src='craft', kind='colour', special=n,
                       mode='420' if n.endswith('420') else '444', w=45, h=27))
    # encoder-produced files (a deterministic subset of the encoder matrix, <= 640x480)
    for c in C.case_list():
        if c['w'] * c['h'] <= 640 * 480:
            cs.append(dict(name='enc_' + c['name'], src='enc', enc_case=c['name'],
                           mode=('420' if c.get('sub') == '420' else '444') if c['color'] else 'gray',
                           w=c['w'], h=c['h']))
    return cs


def make_file(case):
    """Return JPEG bytes for a pil_* / craft_* case (enc_* files come from data/golden)."""
    if case['src'] == 'craft':
        if case['kind'] == 'coef':
            return CJ.coef_case(case['seed'])
        if case['kind'] == 'special':
            return CJ.special_case(case['special'])
        return CJ.colour_case(case['special'], C.make_image('chelsea', case['w'], case['h'], True))
    img = C.make_image(case['content'], case['w'], case['h'], case['mode'] != 'gray')
    data = pil_encode(img, case['mode'], case['q'], case['opt'], **case.get('restart', {}))
    if 'samp' in case:
        i = data.index(b'\xff\xc0')
        assert data[i + 4] == 8 and data[i + 9] == 1          # P = 8, Nf = 1
        data = data[:i + 11] + bytes([case['samp']]) + data[i + 12:]
    return data
