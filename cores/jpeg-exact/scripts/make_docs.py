#!/usr/bin/env python3
"""Regenerate the generated blocks of README.md / README.zh-TW.md from reports/.
Blocks are delimited by <!-- GEN:name --> ... <!-- /GEN:name -->."""
import csv
import json
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
R = os.path.join(ROOT, 'reports')


def versions():
    v = dict(l.split(': ', 1) for l in open(os.path.join(R, 'versions.txt')).read().splitlines() if ': ' in l)
    return v


def sha_hero():
    rows = list(csv.DictReader(open(os.path.join(R, 'sha_table.csv'))))
    order = {'10': 0, 'bursty': 1, '50': 2, '90': 3, '100': 4}
    by = {}
    for r in rows:
        by.setdefault(r['case'], []).append(r)
    pick, seen = [], set()
    for case, rs in by.items():
        grp = case.split('_')[0]
        key = (grp, rs[0]['size'])
        if key in seen and rs[0]['size'] != '1920x1080':
            continue
        seen.add(key)
        r = sorted(rs, key=lambda x: (x['match'] == 'True', order.get(x['profile'], 9)))[0]
        pick.append(r)
    v = versions()
    nmatch = sum(r['match'] == 'True' for r in rows)
    out = [f"Oracle: **Pillow {v.get('pillow')} / libjpeg-turbo {v.get('libjpeg_turbo')}** "
           f"(`PIL.features.version('libjpeg_turbo')`). **{nmatch}/{len(rows)} runs** "
           f"({len(by)} cases x TREADY profiles x seeds) are byte-identical; one representative row per "
           f"case group and size is shown (most stressful profile), the full table is "
           f"[reports/sha_table.md](reports/sha_table.md) / [csv](reports/sha_table.csv).", '',
           '| case | size | mode | q / table | TREADY | RTL SHA-256 | Pillow SHA-256 | match |',
           '|---|---|---|---|---|---|---|---|']
    for r in pick:
        prof = r['profile'] + ('%' if r['profile'].isdigit() else '')
        out.append(f"| {r['case']} | {r['size']} | {r['mode']} | {r['tag']} | {prof} | "
                   f"`{r['rtl_sha'][:16]}…` | `{r['pillow_sha'][:16]}…` | {'✅' if r['match'] == 'True' else '❌'} |")
    return '\n'.join(out)


def gates():
    s = json.load(open(os.path.join(R, 'summary.json')))
    out = ['| gate | measured | target | result |', '|---|---|---|---|']
    for x in s['gates']:
        if x['gate'].startswith('make '):
            continue
        res = 'metric' if x['metric_only'] else ('PASS' if x['pass_'] else '**FAIL**')
        out.append(f"| {x['gate']} | {x['value']} | {x['target']} | {res} |")
    return '\n'.join(out)


def ppa():
    p = json.load(open(os.path.join(R, 'ppa.json')))
    c, cap = p['core'], p['capacity']
    out = ['| resource (LFE5U-85F, core `jpeg_enc_top`) | used | available |', '|---|---|---|']
    for k in ('LUT4', 'TRELLIS_FF', 'DP16KD', 'MULT18X18D', 'TRELLIS_DPR16X4'):
        out.append(f"| {k} | {c.get(k)} | {cap.get(k)} |")
    g = [x for x in p['pnr_runs'] if x.get('gate')]
    rp = p.get('report_fmax', {})
    out += ['', '| P&R (nextpnr-ecp5 0.6, --85k CABGA381 speed 6) | result |', '|---|---|']
    out += [f"| gate 50 MHz, seed {x['seed']} (no --timing-allow-fail) | {x['fmax_mhz']} MHz, {x['timing']} |" for x in g]
    out.append(f"| report run at 74.25 MHz (--timing-allow-fail) | max {rp.get('max')} MHz, median {rp.get('median')} MHz |")
    x7 = p.get('xc7z020_estimate') or {}
    if x7:
        out.append(f"| xc7z020 estimate (yowasp-yosys synth_xilinx) | see [reports/xc7z020_estimate.md](reports/xc7z020_estimate.md) |")
    return '\n'.join(out)


def comparison():
    p = os.path.join(ROOT, 'docs', 'comparison.md')
    if not os.path.exists(p):
        return '_docs/comparison.md not generated yet_'
    lines = open(p).read().splitlines()
    tbl = [l for l in lines if l.startswith('|')]
    return '\n'.join(tbl[:12]) + '\n\nSource notes and fetch dates: [docs/comparison.md](docs/comparison.md).'


def fmax_en():
    p = json.load(open(os.path.join(R, 'ppa.json')))
    rr = [x for x in p['pnr_runs'] if not x.get('gate')]
    f = [x['fmax_mhz'] for x in rr]
    k = sum(x >= 74.25 for x in f)
    return (f"Post-route Fmax over 3 seeds: **{min(f):.2f}–{max(f):.2f} MHz** (median {sorted(f)[1]:.2f}); "
            f"the 74.25 MHz (720p60 pixel clock) target is met on **{k}/3 seeds** in this run.")


def fmax_zh():
    p = json.load(open(os.path.join(R, 'ppa.json')))
    f = [x['fmax_mhz'] for x in p['pnr_runs'] if not x.get('gate')]
    k = sum(x >= 74.25 for x in f)
    return (f"3 個 seed 的 post-route Fmax：**{min(f):.2f}–{max(f):.2f} MHz**（中位數 {sorted(f)[1]:.2f}）；"
            f"本次執行中 74.25 MHz（720p60 像素時脈）目標在 **{k}/3 個 seed** 達成。")


def dec():
    """v3.0 decoder results table (both READMEs)."""
    ld = lambda n: json.load(open(os.path.join(R, n)))  # noqa: E731
    ds, dr, dc, db, dd, dg = (ld('dec_sim_summary.json'), ld('dec_roundtrip.json'), ld('dec_corrupt.json'),
                              ld('dec_backpressure.json'), ld('dec_directed.json'), ld('dec_golden_gate.json'))
    rows = list(csv.DictReader(open(os.path.join(R, 'dec_pixel_table.csv'))))
    out = ['| check | result |', '|---|---|',
           f"| golden decoder == Pillow decode | {dg['matches']}/{dg['cases']} files |",
           f"| RTL pixels == Pillow ({' / '.join(ds['by_mode'])}) | {ds['cases_matched']}/{ds['cases_run']} files "
           f"({', '.join(str(v['matched']) for v in ds['by_mode'].values())}), {ds['runs_matched']}/{ds['runs']} runs "
           f"incl. TREADY 100/90/50/10/bursty + TVALID gaps |",
           f"| round trip: RTL encoder -> RTL decoder == Pillow decode | {dr['matched']}/{dr['cases']} |",
           f"| corrupt files (truncation, bit flips) | {dc['passed']}/{dc['seeds']} seeds, {dc['hangs']} hangs, next file exact in {dc['good_file_ok']} |",
           f"| random input / output back-pressure | {db['matched']}/{db['runs']} runs ({db['seeds']} seeds) |",
           f"| directed error / unsupported streams | {dd['passed']}/{dd['tests']} runs |"]
    big = [r for r in rows if r['profile'] == '100' and r['size'] in ('641x479', '640x480')]
    if big:
        out += ['', '| mode (640x480-class files, TREADY 100%) | clk/pixel | symbols/clk |', '|---|---|---|']
        for m in ('gray', '444', '420'):
            rs = [r for r in big if r['mode'] == m]
            if rs:
                cp = [float(r['cycles_per_px']) for r in rs]
                sc = [float(r['symbols_per_clk']) for r in rs]
                out.append(f"| {m} | {min(cp):.3f} – {max(cp):.3f} | {min(sc):.3f} – {max(sc):.3f} |")
    try:
        pp = ld(os.path.join('dec', 'ppa.json'))
        c = pp['core_cells']
        out += ['', '| decoder core (LFE5U-85F) | LUT4 | FF | DP16KD | MULT18X18D | P&R gate 50 MHz (3 seeds) |',
                '|---|---|---|---|---|---|',
                f"| `jpeg_dec_top` | {c['LUT4']} | {c['TRELLIS_FF']} | {c['DP16KD']} | {c['MULT18X18D']} | "
                f"{'PASS' if pp['gate_pass'] else 'FAIL'}: " + ', '.join(f"{g['fmax_mhz']}" for g in pp['gate']) + ' MHz |']
    except Exception as e:  # noqa
        out.append(f'_decoder PPA unavailable: {e}_')
    return '\n'.join(out)


BLOCKS = dict(dec=dec, fmax_en=fmax_en, fmax_zh=fmax_zh, sha_hero=sha_hero, gates=gates, status=gates, ppa=ppa, comparison=comparison)


def main():
    gen = {}
    for k, f in BLOCKS.items():
        try:
            gen[k] = f()
        except Exception as e:  # noqa
            gen[k] = f'_block {k} unavailable: {e}_'
    for fn in ('README.md', 'README.zh-TW.md', 'STATUS.md'):
        p = os.path.join(ROOT, fn)
        if not os.path.exists(p):
            continue
        s = open(p).read()
        for k, v in gen.items():
            s = re.sub(rf'(<!-- GEN:{k} -->)(.*?)(<!-- /GEN:{k} -->)', lambda m: f'{m.group(1)}\n{v}\n{m.group(3)}', s,
                       flags=re.S)
        open(p, 'w').write(s)
    print('docs regenerated:', ', '.join(gen))


if __name__ == '__main__':
    main()
