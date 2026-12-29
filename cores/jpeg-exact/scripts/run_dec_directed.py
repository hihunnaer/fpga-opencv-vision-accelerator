"""Directed decoder tests (v3.0): crafted error / unsupported streams and multi-file sequences.

Each test streams a crafted file, reads the registers, then streams a good file and checks that
its pixels equal Pillow (the next file always starts clean). Expected ERRCODE / frame count come
from docs/dec_spec.md section 4. The crafted files are also run through the golden model and
Pillow, and the table records all three verdicts.

  python scripts/run_dec_directed.py      -> reports/dec_directed.{json,md}; exit 1 on failure
"""
import io
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'golden'))
import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402
import cases as C  # noqa: E402
import dec_cases as DC  # noqa: E402
import jpeg_dec_ref as G  # noqa: E402
import run_dec_cases as RD  # noqa: E402

OUT = os.path.join(RD.ROOT, 'build', 'dec_directed')


def seg(data, marker):
    i = 2
    while i < len(data):
        m, L = data[i + 1], data[i + 2] << 8 | data[i + 3]
        if m == marker:
            return i
        if m == 0xDA:
            break
        i += 2 + L
    raise KeyError(hex(marker))


def gray_base():
    return DC.pil_encode(C.make_image('astronaut', 17, 9, False), 'gray', 75, False)


def colour_base(sub):
    return DC.pil_encode(C.make_image('coffee', 33, 17, True), sub, 75, False)


def patch(data, off, val):
    b = bytearray(data)
    b[off] = val
    return bytes(b)


def move_count(data, which, frm, to, n):
    """Move n codes between BITS lengths of the which-th DHT table (keeps the segment length)."""
    i = seg(data, 0xC4)
    for _ in range(which):
        i += 2 + (data[i + 2] << 8 | data[i + 3])
    b = bytearray(data)
    b[i + 5 + frm] -= n
    b[i + 5 + to] += n
    return bytes(b)


def insert_before_sos(data, segment):
    i = seg(data, 0xDA)
    return data[:i] + segment + data[i:]


def make_tests():
    g = gray_base()
    i_sof = seg(g, 0xC0)
    i_dht = seg(g, 0xC4)
    T = []
    # Huffman tables libjpeg rejects (jpeg_make_d_derived_tbl) -> ERRCODE 7, no frame
    T.append(('dc_table_overfull', move_count(g, 0, 2, 1, 3), 7, 0))          # 4 codes of length 2
    T.append(('ac_table_overfull', move_count(g, 1, 15, 1, 2), 7, 0))         # 4 codes of length 2
    T.append(('dc_table_symbol_16', patch(g, i_dht + 21, 16), 7, 0))
    # a bad table that the scan does not use is accepted (libjpeg checks used tables only)
    bad = bytes([0xFF, 0xC4, 0x00, 0x17, 0x01] + [4] + [0] * 15 + [0, 1, 2, 3])   # DC1: 4 codes of length 1
    T.append(('unused_bad_table_ok', insert_before_sos(g, bad), 0, 1))
    # sampling factors
    T.append(('gray_sampling_0x19', patch(g, i_sof + 11, 0x19), 3, 0))
    T.append(('gray_sampling_0x50', patch(g, i_sof + 11, 0x50), 3, 0))
    T.append(('gray_sampling_0x22_ok', patch(g, i_sof + 11, 0x22), 0, 1))
    # T.81 limits the decoder enforces (libjpeg only warns): DC size 12 used by the data
    # DC symbol 0 -> 12: the scan now runs out of data (libjpeg: warning + zero padding) -> 5
    T.append(('dc_symbol_12_runs_out', patch(g, i_dht + 21, 12), 5, 1))
    # unsupported
    T.append(('sof_precision_12', patch(g, i_sof + 4, 12), 2, 0))
    T.append(('sof2_progressive', patch(g, i_sof + 1, 0xC2), 2, 0))
    T.append(('sof9_arithmetic', patch(g, i_sof + 1, 0xC9), 2, 0))
    # restart markers: a Pillow file with RST every MCU; one RST renumbered / one removed
    r = DC.pil_encode(C.make_image('coffee', 40, 24, True), '420', 75, False, restart_marker_blocks=1)
    T.append(('dri_ok_420', r, 0, 1))
    i_scan = seg(r, 0xDA)
    k1 = r.index(b'\xff\xd1', i_scan)
    T.append(('dri_wrong_rst_index', r[:k1 + 1] + b'\xd3' + r[k1 + 2:], 5, 1))   # RST1 -> RST3
    T.append(('dri_missing_rst', r[:k1] + r[k1 + 2:], 5, 1))                    # RST1 removed
    # DRI interval 1 but no RSTn in the data: the decoder waits for RST0, sees EOI -> 5 (libjpeg warns)
    T.append(('dri_without_rst_markers', insert_before_sos(g, bytes([0xFF, 0xDD, 0x00, 0x04, 0x00, 0x01])), 5, 1))
    T.append(('dqt_16bit', patch(g, seg(g, 0xDB) + 4, 0x10), 2, 0))
    b = io.BytesIO()
    Image.fromarray(C.make_image('coffee', 16, 16, True)).convert('CMYK').save(b, 'JPEG', quality=75)
    T.append(('cmyk_4_components', b.getvalue(), 2, 0))
    b = io.BytesIO()
    Image.fromarray(C.make_image('coffee', 16, 16, True)).save(b, 'JPEG', quality=75, subsampling=1)
    T.append(('ycc_422_ok', b.getvalue(), 0, 1))                   # supported since stretch 2
    b = io.BytesIO()
    Image.fromarray(C.make_image('coffee', 24, 16, True)).save(b, 'JPEG', quality=75, progressive=True)
    T.append(('pillow_progressive', b.getvalue(), 2, 0))
    hb = bytearray(g)
    hb[i_sof + 5:i_sof + 7] = (65501).to_bytes(2, 'big')
    T.append(('height_65501', bytes(hb), 2, 0))                      # libjpeg JPEG_MAX_DIMENSION
    hb[i_sof + 5:i_sof + 7] = (65535).to_bytes(2, 'big')
    T.append(('height_65535', bytes(hb), 2, 0))                      # was a hang (review finding)
    T.append(('width_2049', DC.pil_encode(C.make_image('noise', 2049, 2, False), 'gray', 50, False), 2, 0))
    # syntax / truncation
    T.append(('no_soi', g[2:], 1, 0))
    T.append(('eoi_in_header', g[:i_dht] + b'\xff\xd9', 3, 0))
    T.append(('scan_truncated', g[:seg(g, 0xDA) + 14 + 10], 5, 1))           # SOS + 10 scan bytes
    # good files of each mode (sanity for the sequence)
    T.append(('good_444', colour_base('444'), 0, 1))
    T.append(('good_420', colour_base('420'), 0, 1))
    # legal syntax corners (libjpeg accepts them): fill bytes before markers in the header and the
    # scan, a zero-length APP segment, a DHT table with no codes
    i_dqt = seg(g, 0xDB)
    T.append(('fill_bytes_ok', g[:i_dqt] + b'\xff' + g[i_dqt:-2] + b'\xff\xff\xd9', 0, 1))
    T.append(('zero_length_app_ok', g[:2] + b'\xff\xe1\x00\x02' + g[2:], 0, 1))
    T.append(('empty_dht_table_ok', insert_before_sos(g, bytes([0xFF, 0xC4, 0x00, 0x13, 0x01] + [0] * 16)), 0, 1))
    return T


def pil_verdict(data):
    try:
        im = Image.open(io.BytesIO(data))
        im.load()
        return 'ok'
    except Exception as e:  # noqa
        return 'error: ' + str(e)[:60]


def gold_verdict(data):
    try:
        G.decode(data)
        return 'ok'
    except Exception as e:  # noqa
        return type(e).__name__ + ': ' + str(e)[:60]


def main():
    os.makedirs(OUT, exist_ok=True)
    good = colour_base('420')
    good_path = os.path.join(OUT, 'good_follow.jpg')
    open(good_path, 'wb').write(good)
    good_ref = np.asarray(Image.open(io.BytesIO(good)).convert('RGB'))
    rows, fails = [], []
    for name, data, exp_code, exp_frames in make_tests():
        p = os.path.join(OUT, name + '.jpg')
        open(p, 'wb').write(data)
        d = os.path.join(OUT, name)
        for back_to_back in (False, True):
            lines = RD.setup_lines() + RD.readback_lines(['ID', 'VERSION', 'CTRL'], '_0') + [RD.file_line(p, 'rgb')]
            if not back_to_back:
                lines += ['WAIT_IDLE'] + RD.readback_lines(['STATUS', 'ERRCODE', 'FRAMES', 'ERRORS'], '_A')
            lines += [RD.file_line(good_path, 'rgb'), 'WAIT_IDLE'] + \
                RD.readback_lines(['STATUS', 'ERRCODE', 'FRAMES', 'ERRORS'], '_B')
            sd = d + ('_b2b' if back_to_back else '')
            os.makedirs(sd, exist_ok=True)
            sp = os.path.join(sd, 'script.txt')
            open(sp, 'w').write('\n'.join(lines) + '\n')
            # back-to-back at 10 % TREADY: the next SOI arrives while the frame is still draining
            res, regs = RD.run_dec(sp, sd, profile='10' if back_to_back else '100', max_cycles=6_000_000,
                                   watchdog=400000)
            nfr = len(res.get('frames', []))
            last = RD.read_frame(sd, nfr - 1) if nfr else None
            good_ok = last is not None and last.shape == good_ref.shape and bool((last == good_ref).all())
            bad_frames = nfr - 1
            code_b = regs.get('ERRCODE_B')
            errs_b = regs.get('ERRORS_B')
            ok = (regs.get('ID_0') == 0x4A504744 and regs.get('VERSION_0') == 0x00030000 and regs.get('CTRL_0') == 1 and
                  not res.get('hang') and not res.get('timeout') and good_ok and bad_frames == exp_frames and
                  code_b == exp_code and errs_b == (1 if exp_code else 0) and
                  (regs.get('STATUS_B', 0) & 1) == 0)
            if not back_to_back:
                ok = ok and regs.get('ERRCODE_A') == exp_code
            # an accepted crafted file must also decode exactly (vs the golden model)
            gv = gold_verdict(data)
            if ok and exp_code == 0 and exp_frames == 1:
                fr = RD.read_frame(sd, 0)               # FMT rgb: gray Y is in the G byte
                gp = G.decode(data)['pixels']
                ok = (fr is not None and fr.ndim == 3 and fr.shape[:2] == gp.shape[:2] and
                      bool(((fr[..., 1] if gp.ndim == 2 else fr) == gp).all()))
            row = dict(test=name, order='back-to-back' if back_to_back else 'idle between',
                       expect_code=exp_code, errcode=code_b, expect_frames=exp_frames, frames=bad_frames,
                       next_file_exact=good_ok, golden=gv, pillow=pil_verdict(data), ok=bool(ok),
                       hang=bool(res.get('hang')), errors_reg=errs_b)
            rows.append(row)
            print(f"{'ok  ' if ok else 'FAIL'} {name:24s} {row['order']:13s} code={code_b} (exp {exp_code}) "
                  f"frames={bad_frames} (exp {exp_frames}) next={'exact' if good_ok else 'WRONG'} "
                  f"golden={gv[:30]} pillow={row['pillow'][:30]}")
            if not ok:
                fails.append(row)
    # soft reset requested while file 1 streams and files 2, 3 are queued: file 1 completes,
    # the reset is applied between files, files 2 and 3 decode exactly (B32)
    f444, f420 = colour_base('444'), colour_base('420')
    pa, pb = os.path.join(OUT, 'srst_a.jpg'), os.path.join(OUT, 'srst_b.jpg')
    open(pa, 'wb').write(f444)
    open(pb, 'wb').write(f420)
    refs = [np.asarray(Image.open(io.BytesIO(x)).convert('RGB')) for x in (f444, f420, f444)]
    for prof in ('100', 'bursty', '10'):
        sd = os.path.join(OUT, f'soft_reset_queued_{prof}')
        os.makedirs(sd, exist_ok=True)
        sp = os.path.join(sd, 'script.txt')
        lines = RD.setup_lines() + [RD.file_line(pa, 'rgb'), RD.file_line(pb, 'rgb'), RD.file_line(pa, 'rgb'),
                                    'W 0x08 0x3   # soft reset + enable while file 1 streams', 'WAIT_IDLE'] + \
            RD.readback_lines(['STATUS', 'FRAMES', 'ERRORS'], '_B')
        open(sp, 'w').write('\n'.join(lines) + '\n')
        res, regs = RD.run_dec(sp, sd, profile=prof, max_cycles=6_000_000, watchdog=400000)
        frs = [RD.read_frame(sd, k) for k in range(len(res.get('frames', [])))]
        exact = len(frs) == 3 and all(f is not None and f.shape == r.shape and bool((f == r).all())
                                      for f, r in zip(frs, refs))
        ok = exact and not res.get('hang') and not res.get('timeout') and regs.get('ERRORS_B') == 0 \
            and regs.get('FRAMES_B') == 2 and (regs.get('STATUS_B', 1) & 1) == 0
        row = dict(test='soft_reset_queued', order=f'TREADY {prof}', expect_code=0, errcode=None,
                   expect_frames=3, frames=len(frs), next_file_exact=exact, golden='-', pillow='ok',
                   ok=bool(ok), hang=bool(res.get('hang')), errors_reg=regs.get('ERRORS_B'))
        rows.append(row)
        print(f"{'ok  ' if ok else 'FAIL'} soft_reset_queued TREADY {prof}: frames={len(frs)} exact={exact} regs={regs}")
        if not ok:
            fails.append(row)
    # a soft reset clears STATUS sticky bits and ERRCODE left by an earlier error file
    sd = os.path.join(OUT, 'soft_reset_clears_status')
    os.makedirs(sd, exist_ok=True)
    pbad = os.path.join(OUT, 'no_soi.jpg')
    lines = RD.setup_lines() + [RD.file_line(pbad, 'rgb'), 'WAIT_IDLE'] + RD.readback_lines(['STATUS', 'ERRCODE'], '_A') + \
        ['W 0x08 0x3   # soft reset + enable', RD.file_line(pa, 'rgb'), 'WAIT_IDLE'] + \
        RD.readback_lines(['STATUS', 'ERRCODE', 'FRAMES', 'ERRORS'], '_B')
    sp = os.path.join(sd, 'script.txt')
    open(sp, 'w').write('\n'.join(lines) + '\n')
    res, regs = RD.run_dec(sp, sd, max_cycles=3_000_000)
    fr = RD.read_frame(sd, 0)
    ok = (regs.get('ERRCODE_A') == 1 and regs.get('STATUS_B') == 0 and regs.get('ERRCODE_B') == 0 and
          regs.get('FRAMES_B') == 1 and regs.get('ERRORS_B') == 0 and fr is not None and
          fr.shape == refs[0].shape and bool((fr == refs[0]).all()))
    rows.append(dict(test='soft_reset_clears_status', order='-', expect_code=0, errcode=regs.get('ERRCODE_B'),
                     expect_frames=1, frames=len(res.get('frames', [])), next_file_exact=ok, golden='-',
                     pillow='ok', ok=bool(ok), hang=bool(res.get('hang')), errors_reg=regs.get('ERRORS_B')))
    print(f"{'ok  ' if ok else 'FAIL'} soft_reset_clears_status regs={regs}")
    if not ok:
        fails.append(rows[-1])
    out = dict(tests=len(rows), passed=sum(r['ok'] for r in rows), failures=fails, rows=rows)
    json.dump(out, open(os.path.join(RD.REPORTS, 'dec_directed.json'), 'w'), indent=1)
    md = ['# Decoder directed tests', '', f"{out['passed']}/{out['tests']} pass", '',
          '| test | order | ERRCODE (exp) | frames (exp) | next file | golden | Pillow | result |',
          '|---|---|---|---|---|---|---|---|']
    md += [f"| {r['test']} | {r['order']} | {r['errcode']} ({r['expect_code']}) | {r['frames']} ({r['expect_frames']}) | "
           f"{'exact' if r['next_file_exact'] else 'WRONG'} | {r['golden']} | {r['pillow']} | {'PASS' if r['ok'] else 'FAIL'} |"
           for r in rows]
    open(os.path.join(RD.REPORTS, 'dec_directed.md'), 'w').write('\n'.join(md) + '\n')
    print(f"{out['passed']}/{out['tests']} directed runs pass -> reports/dec_directed.{{json,md}}")
    sys.exit(0 if not fails else 1)


if __name__ == '__main__':
    main()
