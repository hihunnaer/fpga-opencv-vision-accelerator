#!/usr/bin/env python3
"""Collect every gate with its measured value into reports/summary.json (+ .md).
Exit status 1 if any gate fails or any make step recorded a non-zero status."""
import csv
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
R = os.path.join(ROOT, 'reports')
STATUS = os.path.join(ROOT, 'build', 'status')


def load(name):
    try:
        with open(os.path.join(R, name)) as f:
            return json.load(f)
    except Exception:
        return None


gates = []


def gate(name, value, ok, target, metric=False):
    gates.append(dict(gate=name, value=value, target=target, pass_=bool(ok), metric_only=metric))


# make step statuses
steps = {}
if os.path.isdir(STATUS):
    for s in sorted(os.listdir(STATUS)):
        steps[s] = int(open(os.path.join(STATUS, s)).read().strip() or 1)

v = open(os.path.join(R, 'versions.txt')).read() if os.path.exists(os.path.join(R, 'versions.txt')) else ''
lj = [l.split(': ', 1)[1] for l in v.splitlines() if l.startswith('libjpeg_turbo')]
pv = [l.split(': ', 1)[1] for l in v.splitlines() if l.startswith('pillow')]
gate('oracle versions', f"Pillow {pv[0] if pv else '?'} / libjpeg-turbo {lj[0] if lj else '?'}",
     lj == ['3.2.0'] and pv == ['13.0.0'], 'Pillow 13.0.0 / libjpeg-turbo 3.2.0')

g = load('golden_gate.json')
if g:
    gate('pre-RTL golden == Pillow (gray)', g['b_gray_matches'], g['b_gray_matches'] >= 60 and not g['mismatches'], '>= 60, 0 mismatches')
    gate('pre-RTL golden == Pillow (colour 4:4:4)', g['b_color_matches'], g['b_color_matches'] >= 20 and not g['mismatches'], '>= 20')
    gate('pre-RTL golden == Pillow (random/crafted qtables)', g['c_random_qtable_matches'], g['c_random_qtable_matches'] >= 30, '>= 30')
    gate('marker layout parsed from Pillow', g['a_marker_layout']['pass_'], g['a_marker_layout']['pass_'], 'gray + 4:4:4 layout as spec')
    q = g['d_quantizer_proof']
    gate('reciprocal quantizer exhaustive proof', f"{q['mismatches']} mismatches / {q['cases']} cases", q['mismatches'] == 0, '0 mismatches, |x|<=16384, Q 1..255')
else:
    gate('golden gate', 'missing', False, 'run make golden')

try:
    rows420 = [r for r in csv.DictReader(open(os.path.join(R, 'sha_table.csv'))) if r['case'].startswith('c420')]
    c420 = {r['case'] for r in rows420}
    ok420 = all(r['match'] == 'True' for r in rows420)
    gate('STRETCH 4:2:0 RTL SHA == Pillow default RGB save (subsampling 4:2:0)',
         f"{len(c420)} cases, {sum(r['match'] == 'True' for r in rows420)}/{len(rows420)} runs", ok420 and len(c420) >= 40, '>= 40 cases, all runs')
except Exception as e:  # noqa
    gate('STRETCH 4:2:0 RTL SHA', f'unavailable: {e}', False, '>= 40 cases')
g4 = load('golden420.json')
if g4:
    gate('STRETCH 4:2:0 golden model == Pillow default RGB save (independent case set)', f"{g4['matches']}/{g4['cases']}",
         g4['matches'] == g4['cases'], 'all cases', metric=True)
s = load('sim_summary.json')
if s:
    allok = s['runs_matched'] == s['runs'] and s['cases_matched'] == s['cases_run']
    gate('RTL SHA == golden == Pillow (gray)', s['gray_cases_matched'], s['gray_cases_matched'] >= 100 and allok, '>= 100')
    gate('RTL SHA == golden == Pillow (colour)', s['colour_cases_matched'], s['colour_cases_matched'] >= 40 and allok, '>= 40')
    gate('RTL SHA == golden == Pillow (random/crafted qtables)', s['rqt_cases_matched'], s['rqt_cases_matched'] >= 30 and allok, '>= 30')
    gate('back-pressure runs (5 TREADY profiles x 3 seeds <= 640x480; 1080p 100/90/bursty)',
         f"{s['runs_matched']}/{s['runs']} runs", allok and s.get('campaign') == 'full', 'all runs byte-identical')
    # 1080p coverage of the policy
    rows = list(csv.DictReader(open(os.path.join(R, 'sha_table.csv'))))
    hd = {}
    for r in rows:
        if r['size'] == '1920x1080':
            hd.setdefault(r['case'], set()).add(r['profile'] if r['match'] == 'True' else 'FAIL')
    hd_ok = bool(hd) and all({'100', '90', 'bursty'} <= p and 'FAIL' not in p for p in hd.values())
    gate('1920x1080 at 100% / 90% / bursty TREADY', f'{len(hd)} cases: ' + '; '.join(f"{k}: {sorted(p)}" for k, p in hd.items()), hd_ok, 'pass')
else:
    gate('RTL SHA campaign', 'missing', False, 'run make sim')

p = load('protocol.json')
if p:
    n = sum(x['pass_'] for x in p['scenarios'])
    gate('protocol / error injection (TLAST, sticky bits, next frame identical)', f"{n}/{len(p['scenarios'])}", p['pass_'] and n >= 6, '>= 6 scenarios pass')
fz = load('fuzz.json')
if fz:
    gate('random multi-frame fuzz (MODE/size/table/error/soft-reset mixes, every good frame == Pillow)',
         f"{fz['passed']}/{fz['seeds']} seeds x {fz['segments_per_seed']} segments", fz['passed'] == fz['seeds'], 'all seeds pass')
u = load('unit_tests.json')
if u:
    mism = sum(t['mismatches'] for t in u['tests'])
    gate('cocotb tap tests (DCT, quant, symbols, scan, strip, csc, top)',
         f"{len(u['tests'])} tests, {sum(t['compared'] for t in u['tests'])} items, {mism} mismatches", u['all_passed'] and mism == 0, '0 mismatches')
c = load(os.path.join('coverage', 'summary.json'))
if c:
    gate('Verilator line coverage', f"{c['line_coverage_pct']}%", c['line_coverage_pct'] >= 95.0, '>= 95%')
sc = load('symbol_coverage.json')
if sc:
    gate('Annex-K symbol coverage (metric)', '; '.join(f"{k} {v['covered']}/{v['total']}" for k, v in sc.items() if isinstance(v, dict)),
         True, 'DC 12/12, AC >= 90% incl. ZRL/EOB', metric=True)
f = load('formal.json')
if f:
    gate('formal packer/stuffer (abc pdr proof + mutants)', '; '.join(f"{r['design']}: {r['result']}" for r in f['runs']), f['pass_'], 'PASS by pdr')
pp = load('ppa.json')
if pp:
    lint_ok = all(x.get('ok') for k, x in pp.get('lint', {}).items() if isinstance(x, dict) and 'ok' in x)
    gate('yosys check -assert, no latches', lint_ok, lint_ok, 'clean')
    core = pp.get('core', {})
    gate('ECP5 core utilisation', f"LUT4 {core.get('LUT4')}, FF {core.get('TRELLIS_FF')}, DP16KD {core.get('DP16KD')}, MULT18X18D {core.get('MULT18X18D')}",
         all(x['ok'] for x in pp.get('range_checks', {}).values()), 'inside expected ranges')
    gr = [x for x in pp.get('pnr_runs', []) if x.get('gate')]
    gate('nextpnr 50 MHz gate (3 seeds, no --timing-allow-fail)', ', '.join(f"s{x.get('seed')}: {x.get('fmax_mhz')} MHz rc={x.get('rc')}" for x in gr),
         pp.get('gate_pass', False), 'rc=0 on all seeds')
    rep = pp.get('report_fmax') or {}
    gate('Fmax toward 74.25 MHz (report, --timing-allow-fail)', f"max {rep.get('max')} / median {rep.get('median')} MHz", True, 'reported', metric=True)
    gate('nextpnr gate seeds', len(gr), len(gr) == 3, '3 seeds')
# ---- v3.0 decoder ----
psim = load('prog_sim.json')
if psim:
    gate('PROG P3 RTL PROGRESSIVE == Pillow progressive=True (random back-pressure; directed; stress on the large-buffer build)',
         f"{psim['exact']}/{psim['cases']} frames, directed {sum(d['ok'] for d in psim['directed'])}/{len(psim['directed'])}, "
         f"stress {sum(s['match'] for s in psim['stress'])}/{len(psim['stress'])}", psim['pass_'], '>= 100, all exact')
dsim = load('dri_sim.json')
if dsim:
    gate('DRI R1-R3 RTL RESTART == Pillow restart_marker_blocks (baseline + OPTIMIZE, random back-pressure); decoder RTL reads them; directed',
         f"{dsim['exact']}/{dsim['cases']} frames, decoder {dsim['decoder_exact']}/{dsim['decoder_files']}, "
         f"directed {sum(d['ok'] for d in dsim['directed'])}/{len(dsim['directed'])}", dsim['pass_'], '>= 100, all exact')
else:
    gate('DRI RTL campaign', 'missing', False, 'run make dri_sim')
dg =load('dec_golden_gate.json')
if dg:
    gate('DEC golden decoder == Pillow decode', f"{dg['matches']}/{dg['cases']}", dg['matches'] == dg['cases'] and dg['cases'] >= 300, '>= 300, all')
else:
    gate('DEC golden gate', 'missing', False, 'run make dec_golden')
ds = load('dec_sim_summary.json')
if ds:
    bm = ds['by_mode']
    gate('DEC RTL pixels == Pillow (cases; q 1..100, gray/444/420/422, optimize, odd sizes, DRI, encoder files, crafted)',
         f"{ds['cases_matched']}/{ds['cases_run']} cases ({', '.join(f'{m} {v['matched']}' for m, v in bm.items())}), "
         f"{ds['runs_matched']}/{ds['runs']} runs", ds['cases_matched'] == ds['cases_run'] >= 300 and ds['runs_matched'] == ds['runs']
         and ds.get('campaign') == 'full', '>= 300 files, every run')
    gate('DEC measured clk/px and symbols/clk (TREADY 100%)',
         f"clk/px min {ds['cycles_per_px_profile100']['min']}, symbols/clk max {ds['symbols_per_clk_profile100']['max']}",
         True, 'reported', metric=True)
else:
    gate('DEC RTL campaign', 'missing', False, 'run make dec_sim')
dr = load('dec_roundtrip.json')
if dr:
    gate('DEC round trip: RTL encoder -> RTL decoder == Pillow decode', f"{dr['matched']}/{dr['cases']}", dr['matched'] == dr['cases'] > 0, 'all')
dc = load('dec_corrupt.json')
if dc:
    gate('DEC corrupt input (truncation / bit flips): finishes, frame closes, next file exact',
         f"{dc['passed']}/{dc['seeds']} seeds, hangs {dc['hangs']}, timeouts {dc['timeouts']}",
         dc['passed'] == dc['seeds'] >= 1000 and dc['hangs'] == 0 and dc['timeouts'] == 0, '>= 1000 seeds, 0 hangs')
db = load('dec_backpressure.json')
if db:
    gate('DEC random input/output back-pressure', f"{db['matched']}/{db['runs']} runs, {db['seeds']} seeds",
         db['matched'] == db['runs'] > 0 and db['seeds'] >= 5, '>= 5 seeds, all exact')
dd = load('dec_directed.json')
if dd:
    gate('DEC directed: bad tables, sampling, unsupported (SOF2/9, 12-bit, CMYK, 16-bit DQT, W>2048, H>65500), restart markers, truncation, soft reset; next file exact',
         f"{dd['passed']}/{dd['tests']} runs", dd['passed'] == dd['tests'] > 0, 'all')
dcv = load(os.path.join('dec_coverage', 'summary.json'))
if dcv:
    gate('DEC Verilator line coverage (rtl/dec, zero-hit points)', f"{dcv['line_coverage_pct']}% over {dcv['runs']} runs",
         dcv['line_coverage_pct'] >= 95.0, '>= 95%')
dp = load(os.path.join('dec', 'ppa.json'))
if dp:
    cc = dp['core_cells']
    gate('DEC ECP5 core cells', f"LUT4 {cc['LUT4']}, FF {cc['TRELLIS_FF']}, DP16KD {cc['DP16KD']}, MULT18X18D {cc['MULT18X18D']}",
         True, 'reported', metric=True)
    gate('DEC nextpnr 50 MHz gate (3 seeds, no --timing-allow-fail)',
         ', '.join(f"s{x['seed']}: {x['fmax_mhz']} MHz rc={x['rc']}" for x in dp['gate']),
         dp['gate_pass'] and len(dp['gate']) == 3, 'rc=0 on all seeds')
else:
    gate('DEC P&R', 'missing', False, 'run make dec_pnr')
og = load('opt_golden.json')
if og:
    sm = og['summary']
    po, co = sm['pillow_opt'], sm['opencv_opt']
    gate('OPT G1 golden == libjpeg optimize_coding, whole file (Pillow optimize=True; gray/444/422/420, DRI, q 1..100, odd sizes)',
         f"Pillow {po['match']}/{po['files']} ({po['dri']} with DRI), OpenCV {co['match']}/{co['files']}",
         og['pass_'], '>= 1000 Pillow + >= 300 OpenCV, all exact')
    gate('OPT G2 golden table generator == jpeg_gen_optimal_table (C, ctypes)',
         f"{og['g2']['distributions']} distributions, {og['g2']['mismatches']} mismatches, {og['g2']['over16']} with length > 16",
         og['g2']['mismatches'] == 0 and og['g2']['distributions'] >= 10000, '>= 10000, 0 mismatches')
else:
    gate('OPT golden', 'missing', False, 'run make opt_golden')
ot = load('opt_tgen.json')
if ot:
    gate('OPT G2 RTL table generator (Verilator) == jpeg_gen_optimal_table (C)',
         f"{ot['distributions']} distributions, {ot['mismatches']} mismatches, {ot['over16']} with length > 16",
         ot['pass_'], '>= 10000, 0 mismatches')
else:
    gate('OPT table generator', 'missing', False, 'run make opt_tgen')
osim = load('opt_sim.json')
if osim:
    gate('OPT G3 RTL OPTIMIZE == Pillow optimize=True (frame streamed twice, random back-pressure); decoder RTL reads them',
         f"{osim['opt_exact']}/{osim['cases']} exact, OPTIMIZE=0 {osim['std_exact']}/{osim['cases']}, decoder {osim['decoder_exact']}/{osim['decoder_files']}",
         osim['pass_'], '>= 100, all exact')
else:
    gate('OPT RTL campaign', 'missing', False, 'run make opt_sim')
op = load('opt_perf.json')
if op:
    rows = op['rows']
    photo = [r for r in rows if r['content'] != 'noise']
    gate('OPT G4 two-pass cost / gain (TREADY 100 %, photos 320x240 / 640x480)',
         f"time x{min(r['ratio'] for r in photo)}..x{max(r['ratio'] for r in photo)}, table gen {min(r['opt_gen_cycles'] for r in rows)}..{max(r['opt_gen_cycles'] for r in rows)} clk, "
         f"files {min(r['size_pct'] for r in photo)}..{max(r['size_pct'] for r in photo)} % smaller",
         op['pass_'], 'reported', metric=True)
pg = load('prog_golden.json')
if pg:
    po, co = pg['summary']['pillow'], pg['summary']['opencv']
    gate('PROG P1 golden progressive == libjpeg-turbo, whole file (Pillow progressive=True; OpenCV incl. 4:1:1 / 4:4:0 / DRI)',
         f"Pillow {po['match']}/{po['files']}, OpenCV {co['match']}/{co['files']}", po['match'] == po['files'] >= 1000 and co['match'] == co['files'] >= 300,
         '>= 1000 + >= 300, all exact')
    gate('PROG P2 stress: early EOBRUN (correction bits) and EOBRUN 0x7FFF, whole file',
         '; '.join(f"{s['name']}: {'exact' if s['match'] else 'DIFF'}, early {s['early']}, forced {s['forced']}" for s in pg['stress']),
         all(s['match'] for s in pg['stress']), 'all exact')
df = load('dec_formal.json')
if df:
    gate(f"DEC formal (stretch): Huffman builder + lookup == Annex C decoder (<= {df['ns']} symbols; A builder, B lookup; mutants FAIL)",
         '; '.join(f"{r['proof']} {r['design']}: {r['result']}" for r in df['runs']), df['pass_'], 'real PASS, mutants FAIL')
de = load('e2e.json')
if de:
    ok_n = sum(r['sha_equal_pillow'] and r['pixels_equal_pillow'] for r in de['rows'])
    gate('DEC end to end (stretch): camera -> RTL encoder (SHA == Pillow) -> RTL decoder (pixels == Pillow)',
         f"{ok_n}/{de['frames']} frames", de['all_ok'], 'all')
for st, rc in steps.items():
    gate(f'make {st}', f'rc={rc}', rc == 0, 'rc=0')

ok = all(x['pass_'] for x in gates)
out = dict(pass_=ok, gates=gates, make_steps=steps)
os.makedirs(R, exist_ok=True)
json.dump(out, open(os.path.join(R, 'summary.json'), 'w'), indent=1)
md = ['# Gate summary', '', f"Overall: **{'PASS' if ok else 'FAIL'}**", '', '| gate | measured | target | result |', '|---|---|---|---|']
md += [f"| {x['gate']} | {x['value']} | {x['target']} | {'metric' if x['metric_only'] else ('PASS' if x['pass_'] else '**FAIL**')} |" for x in gates]
open(os.path.join(R, 'summary.md'), 'w').write('\n'.join(md) + '\n')
print('\n'.join(md))
sys.exit(0 if ok else 1)
