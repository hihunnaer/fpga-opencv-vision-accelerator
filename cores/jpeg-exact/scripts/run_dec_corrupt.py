#!/usr/bin/env python3
"""Decoder robustness campaign: corrupted JPEG files followed by a good file.

Per seed: pick a small base file from data/dec (gray / 4:4:4 / 4:2:0 mix, w*h <= 33*31), corrupt it
with TRUNC at a random length (30 % of truncations inside the headers) and/or FLIP 1..8 random bits
(harness options; flip positions are predicted here with the harness PRNG so absurd SOF sizes can be
re-rolled), then stream a known GOOD file of the same mode. Odd seeds put WAIT_IDLE + register reads
between the two files ("seq"), even seeds stream them back-to-back ("b2b"). Harness --watchdog 200000.

Fatal (exit 1): hang / timeout, harness protocol error, the corrupted file producing more than one
frame or an incomplete frame (unequal lines, missing EOL), the good file not decoding pixel-exact
(or flagged as an error in "seq" mode).
Reported, not fatal: spec consistency notes (ERRCODE vs STATUS bit, header error with a frame, scan
error without a frame, ...) and "no error reported but pixels != golden model of the corrupted bytes".

  python scripts/run_dec_corrupt.py [--seeds 1000] [--first-seed 1] [--jobs 4] [--max-pixels 1023]
         [--harness EXE] [--report-dir DIR] [--run-dir DIR] [--keep]

Reports reports/dec_corrupt.{json,md}; per-seed artefacts in build/dec_corrupt/s<seed>/ (kept for
failing seeds, or all with --keep). Repro: the per-seed script.txt + the printed harness options.
"""
import argparse
import json
import multiprocessing as mp
import os
import random
import shutil
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'golden'))
import numpy as np  # noqa: E402
import dec_cases as DC  # noqa: E402
import run_dec_cases as RD  # noqa: E402

RUN_DIR = os.path.join(RD.ROOT, 'build', 'dec_corrupt')
MAX_FRAME_PX = 1 << 18      # re-roll FLIPs that could produce a larger frame (sim time / memory)
GOLDEN_MAX_PX = 4096        # golden-model cross check only for small decoded sizes
WATCHDOG = 200000
PROFILES = ['100', 'bursty', '90', '50', '10']
GAPS = [0, 20, 50]

# --------------------------------------------------------------------------
# mirror of the harness PRNG (tb/verilator/dec_harness.cpp: Rng, mix_seed, FLIP)
# --------------------------------------------------------------------------
M64 = (1 << 64) - 1


class Rng:
    def __init__(self, seed):
        self.s = seed or 0x9E3779B97F4A7C15
        for _ in range(8):
            self.next()

    def next(self):
        s = self.s
        s ^= s >> 12
        s ^= (s << 25) & M64
        s ^= s >> 27
        self.s = s
        return (s * 0x2545F4914F6CDD1D) & M64

    def below(self, n):
        return ((self.next() >> 32) % n) if n else 0


def mix_seed(seed, stream):
    z = (seed * 0x9E3779B97F4A7C15 + stream * 0xD1B54A32D192ED03 + 0x632BE59BD9B4E019) & M64
    z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & M64
    z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & M64
    return z ^ (z >> 31)


def corrupt_bytes(data, trunc=None, flip=None):
    b = bytearray(data[:trunc] if trunc else data)
    flips = []
    if flip:
        r = Rng(mix_seed(flip[0], 3))
        for _ in range(flip[1]):
            pos = 2 + r.below(len(b) - 2)
            bit = r.below(8)
            b[pos] ^= 1 << bit
            flips.append([pos, bit])
    return bytes(b), flips


def scan_offset(data):
    """Offset of the first byte after the SOS segment (end of headers)."""
    i = 2
    while i + 4 <= len(data):
        if data[i] != 0xFF:
            return i
        m = data[i + 1]
        if m == 0xFF:
            i += 1
            continue
        L = data[i + 2] << 8 | data[i + 3]
        if m == 0xDA:
            return i + 2 + L
        i += 2 + L
    return len(data)


def max_sof_pixels(data):
    """Largest W*H of any FF C0 segment in the bytes (W in 1..2048)."""
    best = 0
    for i in range(len(data) - 8):
        if data[i] == 0xFF and data[i + 1] == 0xC0:
            h = data[i + 5] << 8 | data[i + 6]
            w = data[i + 7] << 8 | data[i + 8]
            if 1 <= w <= 2048:
                best = max(best, w * h)
    return best


# --------------------------------------------------------------------------
def pools(max_px):
    cs = [c for c in DC.case_list() if c['w'] * c['h'] <= max_px]
    base = {m: [c for c in cs if c['mode'] == m] for m in ('gray', '444', '420')}
    good = {}
    for m in base:
        cand = [c for c in DC.case_list() if c['src'] == 'pil' and c['mode'] == m and (c['w'], c['h']) == (17, 9)
                and c['q'] == 75 and not c['opt']]
        good[m] = cand[0]
    return base, good


def plan_seed(seed, base, good):
    rnd = random.Random(seed * 7919 + 17)
    mode = ['gray', '444', '420'][seed % 3]
    c = rnd.choice(base[mode])
    data = open(RD.case_jpg(c['name']), 'rb').read()
    u = rnd.random()
    kind = 'trunc' if u < 0.4 else ('flip' if u < 0.9 else 'trunc+flip')
    trunc = flip = None
    if 'trunc' in kind:
        hdr = scan_offset(data)
        if rnd.random() < 0.3:
            trunc = rnd.randint(1, max(1, hdr))
        else:
            trunc = rnd.randint(1, len(data) - 1)
    rerolls = 0
    if 'flip' in kind and trunc is not None and trunc <= 2:
        kind = 'trunc'                     # nothing after the SOI to flip
    if 'flip' in kind:
        n = rnd.randint(1, 8)
        fseed = seed
        while True:
            cb, _ = corrupt_bytes(data, trunc, (fseed, n))
            if max_sof_pixels(cb) <= MAX_FRAME_PX:
                flip = (fseed, n)
                break
            rerolls += 1
            fseed += 1000003
    return dict(seed=seed, base=c['name'], base_mode=mode, base_size=f"{c['w']}x{c['h']}", good=good[mode]['name'],
                kind=kind, trunc=trunc, flip=flip, rerolls=rerolls, order='seq' if seed % 2 else 'b2b',
                profile=PROFILES[seed % len(PROFILES)], gap=GAPS[(seed // 5) % len(GAPS)])


def golden_outcome(cb):
    import jpeg_dec_ref as G
    if max_sof_pixels(cb) > GOLDEN_MAX_PX:
        return 'skipped', None
    try:
        g = G.decode(cb)
        return 'ok', g['pixels']
    except G.Unsupported:
        return 'Unsupported', None
    except G.Corrupt:
        return 'Corrupt', None
    except Exception as e:  # noqa
        return type(e).__name__, None


def run_seed(job):
    p, harness, run_dir, keep = job
    seed = p['seed']
    rdir = os.path.join(run_dir, f's{seed}')
    os.makedirs(rdir, exist_ok=True)
    fmt = 'ycc' if p['base_mode'] == 'gray' else 'rgb'   # ycc: gray output tolerated even if Nf is corrupted
    L = [f"# corrupt seed {seed}: {p['kind']} of {p['base']} then {p['good']} ({p['order']})"]
    L += RD.setup_lines(0)
    L.append(RD.file_line(RD.case_jpg(p['base']), fmt, trunc=p['trunc'], flip=p['flip']))
    if p['order'] == 'seq':
        L += ['WAIT_IDLE'] + RD.readback_lines(['STATUS', 'ERRCODE', 'FRAMES', 'ERRORS', 'WIDTH', 'HEIGHT'], '_A')
        L += [f"W 0x{RD.REG['STATUS']:02X} 0xFFFFFF00   # W1C error bits"]
        L += RD.readback_lines(['STATUS'], '_CLR')
    L.append(RD.file_line(RD.case_jpg(p['good']), fmt))
    L += ['WAIT_IDLE'] + RD.readback_lines(['STATUS', 'ERRCODE', 'FRAMES', 'ERRORS', 'WIDTH', 'HEIGHT'], '_B')
    script = os.path.join(rdir, 'script.txt')
    with open(script, 'w') as f:
        f.write('\n'.join(L) + '\n')
    gdata = open(RD.case_jpg(p['good']), 'rb').read()
    res, regs = RD.run_dec(script, rdir, seed=seed, profile=p['profile'], gap=p['gap'], harness=harness,
                           watchdog=WATCHDOG, max_cycles=RD.max_cycles_for(MAX_FRAME_PX * 2, 4096, p['profile']),
                           timeout=3600)
    row = dict(p)
    fatal, notes = [], []
    fatal += res.get('errors', [])
    if res.get('rc') not in (0, 1) and not res.get('errors'):
        fatal.append(f"harness rc={res.get('rc')}")
    row['hang'] = bool(res.get('hang'))
    row['timeout'] = bool(res.get('timeout'))
    files = res.get('files', [])
    if files:
        row['flips'] = files[0].get('flips')
        row['corrupt_bytes'] = files[0].get('bytes')
    frames = res.get('frames', [])
    gfr = None
    if p['order'] == 'seq':
        cfr = [i for i, f in enumerate(frames) if f['file'] == 0]
        gfi = [i for i, f in enumerate(frames) if f['file'] == 1]
        if len(gfi) != 1:
            fatal.append(f'good file produced {len(gfi)} frames')
        else:
            gfr = gfi[0]
    else:
        if not frames:
            fatal.append('no frame at all (good file missing)')
            cfr = []
        else:
            gfr = len(frames) - 1
            cfr = list(range(len(frames) - 1))
    row['corrupt_frames'] = len(cfr)
    if len(cfr) > 1:
        fatal.append(f'corrupted file produced {len(cfr)} frames')
    for i in cfr:
        if not frames[i]['complete']:
            fatal.append(f"corrupted file's frame incomplete ({frames[i]['w']}x{frames[i]['h']}, "
                         f"{frames[i]['pixels']} px)")
    # good file pixels
    gref = RD.case_ref(p['good'])
    if p['base_mode'] == 'gray':
        gref = np.stack([gref, np.zeros_like(gref), np.zeros_like(gref)], axis=2)
    if len(files) > 1 and files[1]['accepted'] != files[1]['bytes']:
        fatal.append(f"good file: only {files[1]['accepted']}/{files[1]['bytes']} bytes accepted")
    good_ok = False
    if gfr is not None:
        d = RD.pixel_diff(RD.read_frame(rdir, gfr), gref)
        good_ok = d is None
        if d is not None:
            fatal.append('good file mismatch: ' + RD.diff_str(d, 'Y00' if p['base_mode'] == 'gray' else 'RGB'))
    row['good_ok'] = good_ok
    # registers / error classification
    if p['order'] == 'seq':
        st, code = regs.get('STATUS_A'), regs.get('ERRCODE_A')
        if regs.get('ERRORS_B') != regs.get('ERRORS_A'):
            fatal.append(f"good file counted as an error (ERRORS {regs.get('ERRORS_A')} -> {regs.get('ERRORS_B')})")
        if regs.get('FRAMES_B') != (regs.get('FRAMES_A') or 0) + 1:
            notes.append(f"FRAMES {regs.get('FRAMES_A')} -> {regs.get('FRAMES_B')} for the good file")
        if (regs.get('STATUS_B') or 0) & RD.STATUS_ERR_MASK:
            notes.append(f"STATUS after good file {RD.status_str(regs.get('STATUS_B'))} "
                         f"(after W1C: {RD.status_str(regs.get('STATUS_CLR'))})")
        if regs.get('FRAMES_A') is not None and regs['FRAMES_A'] != len(cfr):
            notes.append(f"FRAMES_A={regs['FRAMES_A']} but {len(cfr)} frame(s) seen")
        nerr = regs.get('ERRORS_A')
    else:
        st, code = regs.get('STATUS_B'), regs.get('ERRCODE_B')
        nerr = regs.get('ERRORS_B')
        if regs.get('FRAMES_B') is not None and regs['FRAMES_B'] != len(frames):
            notes.append(f"FRAMES={regs['FRAMES_B']} but {len(frames)} frame(s) seen")
    st = st or 0
    err_bits = st & RD.STATUS_ERR_MASK
    has_err = bool(err_bits)
    code = code if has_err else (code or 0)
    row['status'] = st
    row['errcode'] = code if has_err else 0
    row['errors_reg'] = nerr
    if has_err:
        if code not in RD.ERRCODE_BIT:
            notes.append(f'error bits set but ERRCODE={code}')
        elif not st >> RD.ERRCODE_BIT[code] & 1:
            notes.append(f'ERRCODE={code} but STATUS bit {RD.ERRCODE_BIT[code]} clear ({RD.status_str(st)})')
        if bin(err_bits).count('1') > 1:
            notes.append(f'several error bits: {RD.status_str(st)}')
        if code in (1, 2, 3, 7) and cfr:
            notes.append(f'header error {code} but a frame was output')
        if code in (4, 5, 6) and not cfr:
            notes.append(f'scan error {code} but no frame was output')
        if nerr is not None and nerr < 1:
            notes.append('error reported but ERRORS == 0')
    elif not cfr:
        notes.append('no error reported and no frame output')
    ename = RD.ERRCODE_NAME.get(row['errcode'], f"code{row['errcode']}")
    row['outcome'] = ('frame:' if cfr else 'no_frame:') + ename
    # golden model of the corrupted bytes (informational)
    cb, _ = corrupt_bytes(open(RD.case_jpg(p['base']), 'rb').read(), p['trunc'], p['flip'])
    gout, gpx = golden_outcome(cb)
    row['golden'] = gout
    row['noerr_check'] = None
    if not has_err and cfr and gout == 'ok':
        exp = gpx if gpx.ndim == 3 else np.stack([gpx, np.zeros_like(gpx), np.zeros_like(gpx)], axis=2)
        d = RD.pixel_diff(RD.read_frame(rdir, cfr[0]), exp)
        row['noerr_check'] = 'match' if d is None else 'MISMATCH ' + RD.diff_str(
            d, 'Y00' if p['base_mode'] == 'gray' else 'RGB')
    row['fatal'] = fatal
    row['notes'] = notes
    row['ok'] = not fatal and not row['hang'] and not row['timeout']
    row['wall_s'] = res.get('wall_s')
    row['repro'] = (f"{harness} {script} {rdir} --seed {seed} --tready {p['profile']} --tvalid-gap {p['gap']} "
                    f"--watchdog {WATCHDOG}")
    if row['ok'] and not keep and not notes and not (row['noerr_check'] or '').startswith('MISMATCH'):
        shutil.rmtree(rdir, ignore_errors=True)
    return row


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--seeds', type=int, default=1000)
    ap.add_argument('--first-seed', type=int, default=1)
    ap.add_argument('--jobs', type=int, default=4)
    ap.add_argument('--max-pixels', type=int, default=33 * 31, help='base file size limit (w*h)')
    ap.add_argument('--keep', action='store_true', help='keep every per-seed directory')
    RD.common_args(ap)
    args = ap.parse_args()
    RD.apply_common(args)
    run_dir = os.path.abspath(args.run_dir) if args.run_dir else RUN_DIR
    harness = args.harness or RD.HARNESS
    RD.check_harness(harness)
    base, good = pools(args.max_pixels)
    plans = [plan_seed(s, base, good) for s in range(args.first_seed, args.first_seed + args.seeds)]
    print(f"{len(plans)} seeds, {args.jobs} jobs; good files: {', '.join(g['name'] for g in good.values())}",
          flush=True)
    t0 = time.time()
    rows = []
    with mp.Pool(args.jobs) as pool:
        for i, r in enumerate(pool.imap_unordered(run_seed, [(p, harness, run_dir, args.keep) for p in plans]), 1):
            rows.append(r)
            if not r['ok'] or i % 100 == 0:
                print(f"[{i}/{len(plans)}] {'ok  ' if r['ok'] else 'FAIL'} s{r['seed']} {r['kind']} {r['base']} "
                      f"-> {r['outcome']}" + ('' if r['ok'] else '  ' + '; '.join(r['fatal'])[:400]), flush=True)
    rows.sort(key=lambda r: r['seed'])

    def tally(key):
        out = {}
        for r in rows:
            k = str(key(r))
            out[k] = out.get(k, 0) + 1
        return dict(sorted(out.items()))

    fails = [r for r in rows if not r['ok']]
    noted = [r for r in rows if r['notes']]
    mism = [r for r in rows if (r['noerr_check'] or '').startswith('MISMATCH')]
    res = dict(
        seeds=len(rows), first_seed=args.first_seed, passed=len(rows) - len(fails),
        hangs=sum(r['hang'] for r in rows), timeouts=sum(r['timeout'] for r in rows),
        good_file_ok=sum(r['good_ok'] for r in rows), watchdog=WATCHDOG, max_frame_px=MAX_FRAME_PX,
        good_files={m: g['name'] for m, g in good.items()},
        by_errcode=tally(lambda r: RD.ERRCODE_NAME.get(r['errcode'], r['errcode'])),
        by_outcome=tally(lambda r: r['outcome']), by_kind=tally(lambda r: r['kind']),
        by_kind_outcome=tally(lambda r: f"{r['kind']} {r['outcome']}"),
        by_base_mode=tally(lambda r: r['base_mode']), by_order=tally(lambda r: r['order']),
        golden_vs_dut=tally(lambda r: f"golden {r['golden']} / dut {'error' if r['errcode'] else 'no error'}"),
        noerr_golden_check=tally(lambda r: 'n/a' if r['noerr_check'] is None else r['noerr_check'][:8]),
        flip_rerolls=sum(r['rerolls'] for r in rows),
        failures=[dict(seed=r['seed'], base=r['base'], kind=r['kind'], trunc=r['trunc'], flip=r['flip'],
                       flips=r.get('flips'), order=r['order'], profile=r['profile'], gap=r['gap'],
                       errors=r['fatal'], repro=r['repro']) for r in fails],
        spec_notes=[dict(seed=r['seed'], base=r['base'], kind=r['kind'], outcome=r['outcome'], notes=r['notes'])
                    for r in noted][:200],
        spec_notes_count=len(noted),
        noerr_mismatches=[dict(seed=r['seed'], base=r['base'], kind=r['kind'], flips=r.get('flips'),
                               trunc=r['trunc'], check=r['noerr_check'], repro=r['repro']) for r in mism],
        wall_seconds=round(time.time() - t0, 1),
        rows=[{k: r[k] for k in ('seed', 'base', 'kind', 'trunc', 'flip', 'order', 'profile', 'gap', 'outcome',
                                 'errcode', 'status', 'corrupt_frames', 'good_ok', 'golden', 'noerr_check', 'ok')}
              for r in rows])
    os.makedirs(RD.REPORTS, exist_ok=True)
    with open(os.path.join(RD.REPORTS, 'dec_corrupt.json'), 'w') as f:
        json.dump(res, f, indent=1)

    def table(title, d):
        return [f'### {title}', '', '| key | count |', '|---|---|'] + [f'| {k} | {v} |' for k, v in d.items()] + ['']
    md = ['# Decoder corruption campaign', '',
          f"{res['seeds']} seeds (first {args.first_seed}); base files w*h <= {args.max_pixels}; watchdog "
          f"{WATCHDOG} cycles. Each corrupted file is followed by a good file of the same mode.", '',
          f"- passed: **{res['passed']}/{res['seeds']}**, hangs {res['hangs']}, timeouts {res['timeouts']}, "
          f"good file pixel-exact {res['good_file_ok']}/{res['seeds']}",
          f"- spec consistency notes: {res['spec_notes_count']} seeds; no-error-but-pixels-differ-from-golden: "
          f"{len(mism)}", '']
    md += table('By error code', res['by_errcode']) + table('By outcome', res['by_outcome'])
    md += table('By corruption kind and outcome', res['by_kind_outcome'])
    md += table('Golden model vs DUT', res['golden_vs_dut'])
    if fails:
        md += ['## Failures', ''] + [f"- seed {r['seed']} ({r['kind']} {r['base']}, trunc={r['trunc']}, "
                                     f"flips={r.get('flips')}): {'; '.join(r['fatal'])[:500]}  \n  repro: `{r['repro']}`"
                                     for r in fails[:50]] + ['']
    if noted:
        md += ['## Spec consistency notes (first 30)', ''] + [f"- seed {r['seed']} {r['kind']} {r['base']} "
                                                              f"{r['outcome']}: {'; '.join(r['notes'])}"
                                                              for r in noted[:30]] + ['']
    if mism:
        md += ['## No error reported but pixels differ from the golden model (first 30)', '']
        md += [f"- seed {r['seed']} {r['kind']} {r['base']} flips={r.get('flips')} trunc={r['trunc']}: "
               f"{r['noerr_check']}" for r in mism[:30]]
    with open(os.path.join(RD.REPORTS, 'dec_corrupt.md'), 'w') as f:
        f.write('\n'.join(md) + '\n')
    print(f"{res['passed']}/{res['seeds']} seeds ok, hangs {res['hangs']}, good file ok {res['good_file_ok']}, "
          f"notes {res['spec_notes_count']}, noerr mismatches {len(mism)} in {res['wall_seconds']}s -> "
          f"{RD.REPORTS}/dec_corrupt.{{json,md}}")
    print('by error code:', res['by_errcode'])
    sys.exit(1 if fails else 0)


if __name__ == '__main__':
    main()
