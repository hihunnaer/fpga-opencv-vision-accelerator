"""PPA flow for the v3.0 decoder (jpeg_dec_top), reusing scripts/ppa.py with decoder settings.

  python scripts/dec_ppa.py lint     # Yosys parse + latch check of jpeg_dec_top / dec_pnr_wrapper
  python scripts/dec_ppa.py synth    # synth_ecp5 of the core (stats) and of dec_pnr_wrapper (json)
  python scripts/dec_ppa.py pnr      # 3 gate seeds @50 MHz (no --timing-allow-fail) + 3 @74.25 MHz
  python scripts/dec_ppa.py report   # reports/dec/ppa.{json,md}
  python scripts/dec_ppa.py xc7      # yowasp-yosys synth_xilinx estimate -> reports/dec/xc7z020_estimate.md

Outputs go to build/dec_pnr/ and reports/dec/, so the encoder reports are never overwritten.
"""
import glob
import json
import os
import statistics
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import ppa as P  # noqa: E402

ROOT = P.ROOT
RTL = P.RTL
P.BUILD = os.path.join(ROOT, 'build', 'dec_pnr')
P.REPORTS = os.path.join(ROOT, 'reports', 'dec')
P.CORE_TOP = 'jpeg_dec_top'
P.WRAP_TOP = 'dec_pnr_wrapper'
P.NAME = 'jpeg_dec'
P.JSON = os.path.join(P.BUILD, P.NAME + '.json')
P.BIT = os.path.join(P.BUILD, P.NAME + '.bit')
# measured core (v3.0): see reports/dec/ppa.md; the ranges catch accidental blow-ups
P.DEFAULT_RANGES = dict(LUT4=(6000, 16000), DP16KD=(100, 130), MULT18X18D=(20, 60))


def dec_files():
    return sorted(glob.glob(os.path.join(RTL, 'dec', '*.sv'))) + [os.path.join(RTL, 'skid_buf.sv')]


def dec_digest():
    import hashlib
    return {os.path.relpath(f, ROOT): hashlib.sha256(open(f, 'rb').read()).hexdigest()[:16]
            for f in dec_files() + [os.path.join(RTL, 'gen', 'zigzag.svh')]}


P.rtl_files = dec_files
P.rtl_digest = dec_digest
P.read_cmd = lambda files=None: 'read_verilog -sv -I{0} -I{0}/gen -I{0}/dec {1}'.format(
    RTL, ' '.join(files or dec_files()))


def cmd_lint(args):
    """Yosys must parse and elaborate the decoder (Verilator accepts constructs Yosys 0.33 does
    not, bug B26) and no latch may be inferred."""
    os.makedirs(P.REPORTS, exist_ok=True)
    os.makedirs(P.BUILD, exist_ok=True)
    res = {}
    for top in (P.CORE_TOP, P.WRAP_TOP):
        log = os.path.join(P.REPORTS, f'lint_yosys_{top}.log')
        script = (f'{P.read_cmd()}; hierarchy -check -top {top}; proc; '
                  'select -assert-none t:$dlatch t:$adlatch t:$dlatchsr t:$_DLATCH_* t:$_DLATCHSR_*; '
                  'opt_clean; check -assert')
        rc, dt = P.run(['yosys', '-l', log, '-q', '-p', script], check=False)
        ok = rc == 0 and not P.latch_lines(log)
        res[top] = dict(rc=rc, ok=ok, seconds=round(dt, 1), log=os.path.relpath(log, ROOT))
        print(f'lint {top}: {"PASS" if ok else "FAIL"} (rc={rc})')
    log = os.path.join(P.REPORTS, 'lint_verilator.log')
    rc, _ = P.run(['verilator', '--lint-only', '-Wall', '-I' + RTL, '-I' + os.path.join(RTL, 'gen'),
                   '-I' + os.path.join(RTL, 'dec'), '--top-module', P.WRAP_TOP] + dec_files(),
                  log=log, check=False)
    res['verilator_wall'] = dict(rc=rc, ok=rc == 0, log=os.path.relpath(log, ROOT))
    print(f'lint verilator -Wall {P.WRAP_TOP}: {"PASS" if rc == 0 else "FAIL"}')
    P.save('lint.json', res)
    if not all(v['ok'] for v in res.values()):
        sys.exit('decoder lint FAILED (see reports/dec/lint_*.log)')


def cmd_report(args):
    synth = P.load('synth.json') or {}
    pnr = P.load('pnr.json') or {}
    sim = {}
    sp = os.path.join(ROOT, 'reports', 'dec_sim_summary.json')
    if os.path.exists(sp):
        with open(sp) as f:
            sim = json.load(f)
    runs = pnr.get('runs', [])
    gate = [r for r in runs if r['gate']]
    rep = [r for r in runs if not r['gate']]
    core = synth.get('core', {}).get('cells', {})
    wrap = synth.get('wrapper', {}).get('cells', {})
    out = dict(
        core_cells={k: core.get(k, 0) for k in ('LUT4', 'TRELLIS_FF', 'DP16KD', 'MULT18X18D',
                                                'TRELLIS_DPR16X4', 'CCU2C', 'PFUMX', 'L6MUX21')},
        wrapper_cells={k: wrap.get(k, 0) for k in ('LUT4', 'TRELLIS_FF', 'DP16KD', 'MULT18X18D')},
        gate_freq=P.GATE_FREQ, report_freq=P.REPORT_FREQ,
        gate=[dict(seed=r['seed'], rc=r['rc'], fmax_mhz=r.get('fmax_mhz'), util=r.get('util'),
                   critical_path=r.get('critical_path')) for r in gate],
        report=[dict(seed=r['seed'], rc=r['rc'], fmax_mhz=r.get('fmax_mhz'), timing=r.get('timing'))
                for r in rep],
        gate_pass=bool(gate) and all(r['rc'] == 0 for r in gate),
        fmax_min=min((r['fmax_mhz'] for r in gate if r.get('fmax_mhz')), default=None),
        fmax_median=statistics.median([r['fmax_mhz'] for r in gate if r.get('fmax_mhz')]) if gate else None,
        report_pass=bool(rep) and all(r.get('timing') == 'PASS' for r in rep),
        bitstream=pnr.get('bitstream'),
        rtl_sha256=synth.get('rtl_sha256'),
        throughput=sim.get('throughput'),
    )
    os.makedirs(P.REPORTS, exist_ok=True)
    with open(os.path.join(P.REPORTS, 'ppa.json'), 'w') as f:
        json.dump(out, f, indent=1, sort_keys=True)
    L = ['# Decoder PPA (ECP5 LFE5U-85F-6 CABGA381, Yosys 0.33 + nextpnr-ecp5)', '',
         '## Core cells (synth_ecp5 -top jpeg_dec_top)', '', '| cell | count | of device |', '|---|---|---|']
    for k, v in out['core_cells'].items():
        cap = P.ECP5_CAP.get(k)
        L.append(f'| {k} | {v} | {f"{100 * v / cap:.1f} %" if cap else "-"} |')
    L += ['', f'## P&R of dec_pnr_wrapper: gate {P.GATE_FREQ} MHz without --timing-allow-fail', '',
          '| seed | rc | Fmax MHz | critical path |', '|---|---|---|---|']
    for r in out['gate']:
        cp = r.get('critical_path') or {}
        L.append(f"| {r['seed']} | {r['rc']} | {r['fmax_mhz']} | {cp.get('start', '')} -> {cp.get('end', '')} |")
    L += ['', f'## Report runs at {P.REPORT_FREQ} MHz (--timing-allow-fail, informational)', '',
          '| seed | Fmax MHz | timing |', '|---|---|---|']
    for r in out['report']:
        L.append(f"| {r['seed']} | {r['fmax_mhz']} | {r['timing']} |")
    L += ['', f"Gate: **{'PASS' if out['gate_pass'] else 'FAIL'}**; Fmax min {out['fmax_min']} MHz, "
          f"median {out['fmax_median']} MHz; 74.25 MHz: {'met on all seeds' if out['report_pass'] else 'not met on every seed'}."]
    with open(os.path.join(P.REPORTS, 'ppa.md'), 'w') as f:
        f.write('\n'.join(L) + '\n')
    print('\n'.join(L))
    if not out['gate_pass']:
        sys.exit('decoder P&R gate FAILED')


def cmd_xc7(args):
    P.cmd_xc7(args)
    f = os.path.join(P.REPORTS, 'xc7z020_estimate.md')
    t = open(f).read().replace('`reports/synth_xc7.log`', '`reports/dec/synth_xc7.log`').replace(
        'scripts/vivado/impl_xc7z020.tcl', 'scripts/vivado/impl_dec_xc7z020.tcl')
    open(f, 'w').write(t)


def main():
    import argparse
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('step', choices=['lint', 'synth', 'pnr', 'report', 'xc7'])
    ap.add_argument('--lut4-range')
    ap.add_argument('--dp16kd-range')
    ap.add_argument('--mult-range')
    ap.add_argument('--jobs', type=int, default=3)
    ap.add_argument('--gate-only', action='store_true')
    a = ap.parse_args()
    dict(lint=cmd_lint, synth=P.cmd_synth, pnr=P.cmd_pnr, report=cmd_report, xc7=cmd_xc7)[a.step](a)


if __name__ == '__main__':
    main()
