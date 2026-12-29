#!/usr/bin/env python3
"""Run every jpeg-exact cocotb unit test on Icarus and write reports/unit_tests.json.

  . .venv/bin/activate
  python tb/cocotb/run_all.py [--jobs 4] [--only dct,quant,...] [--seed N] [--report FILE]
  pytest -q tb/cocotb/test_runner.py            # same tests, one pytest item each
  RTL_DIR=/path/to/rtl python tb/cocotb/run_all.py   # run against another RTL copy

Sim build dirs: build/cocotb/<test>/ ; per-test counters: build/cocotb/results/<test>.json
Exit status 1 if any test fails.
"""
import argparse
import json
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
RTL = os.path.abspath(os.environ.get('RTL_DIR', os.path.join(ROOT, 'rtl')))   # RTL_DIR=... for mutants
BUILD = os.path.join(ROOT, 'build', 'cocotb')
RESULTS = os.path.join(BUILD, 'results')
REPORT = os.path.join(ROOT, 'reports', 'unit_tests.json')


def rtl(*names):
    return [os.path.join(RTL, n + '.sv') for n in names]


def tb(*names):
    return [os.path.join(HERE, n + '.sv') for n in names]


# test name -> (toplevel, sources)
TESTS = {
    'test_dct': ('dct2d', rtl('dct1d', 'dct2d')),
    'test_quant': ('tb_quant', rtl('quantizer') + tb('tb_quant')),
    'test_symbols': ('symbol_gen', rtl('symbol_gen')),
    'test_scan': ('tb_scan', rtl('huff_enc', 'skid_buf', 'bit_packer', 'byte_stuffer') + tb('tb_scan')),
    'test_strip_reader': ('strip_reader', rtl('strip_reader')),
    'test_rgb2ycc': ('rgb2ycc', rtl('rgb2ycc')),
    'test_top_small': ('jpeg_enc_top', [os.path.join(RTL, f) for f in sorted(os.listdir(RTL))
                                        if f.endswith('.sv')]),
}
# longest first for better packing on the pool
ORDER = ['test_top_small', 'test_dct', 'test_symbols', 'test_scan', 'test_strip_reader',
         'test_quant', 'test_rgb2ycc']


def run_one(name, seed=0):
    """Build + run one cocotb test module; returns a summary dict (never raises)."""
    os.environ.setdefault('SIM', 'icarus')
    from cocotb_test.simulator import run
    toplevel, sources = TESTS[name]
    t0 = time.time()
    res_file = os.path.join(RESULTS, name + '.json')
    if os.path.exists(res_file):
        os.remove(res_file)
    err = None
    try:
        run(simulator=None, toplevel=toplevel, module=name, verilog_sources=sources,
            includes=[RTL, os.path.join(RTL, 'gen')], python_search=[HERE],
            toplevel_lang='verilog', sim_build=os.path.join(BUILD, name), work_dir=os.path.join(BUILD, name),
            timescale='1ns/1ps', force_compile=True, waves=False, extra_env={'TB_SEED': str(seed)})
    except BaseException as e:  # cocotb_test raises SystemExit / SimFailure on failures
        err = f'{type(e).__name__}: {e}'
    summary = dict(test=name, toplevel=toplevel, passed=False, mismatches=None, compared=None,
                   unit=None, cycles=None, sim_wall_s=round(time.time() - t0, 1), error=err, cases=[])
    if os.path.exists(res_file):
        with open(res_file) as f:
            r = json.load(f)
        summary.update(mismatches=r['mismatches'], compared=r['compared'], unit=r['unit'],
                       cycles=r['cycles'], cases=r['cases'], notes=r.get('notes', {}),
                       first_errors=r.get('first_errors', []))
        summary['passed'] = err is None and r['passed']
    elif err is None:
        summary['error'] = 'no results file written (test did not complete)'
    return summary


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('--jobs', type=int, default=4)
    ap.add_argument('--only', default='')
    ap.add_argument('--seed', type=int, default=0, help='traffic seed offset (0 = the reference patterns)')
    ap.add_argument('--report', default=REPORT, help='output JSON (default reports/unit_tests.json)')
    a = ap.parse_args(argv)
    report = os.path.abspath(a.report)
    names = [n for n in ORDER if not a.only or any(n == o or n == 'test_' + o for o in a.only.split(','))]
    os.makedirs(RESULTS, exist_ok=True)
    t0 = time.time()
    with ProcessPoolExecutor(max_workers=a.jobs) as ex:
        out = list(ex.map(run_one, names, [a.seed] * len(names)))
    wall = round(time.time() - t0, 1)
    out.sort(key=lambda d: list(TESTS).index(d['test']))
    rep = dict(simulator='icarus', tb_seed=a.seed, generated=time.strftime('%Y-%m-%d %H:%M:%S'), wall_s=wall,
               all_passed=all(d['passed'] for d in out), tests=out)
    prev = {}
    if a.only and os.path.exists(report):
        with open(report) as f:
            prev = {d['test']: d for d in json.load(f).get('tests', [])}
        prev.update({d['test']: d for d in out})
        rep['tests'] = [prev[n] for n in TESTS if n in prev]
        rep['all_passed'] = all(d['passed'] for d in rep['tests'])
    rep['rtl_dir'] = os.path.relpath(RTL, ROOT)
    os.makedirs(os.path.dirname(report), exist_ok=True)
    with open(report, 'w') as f:
        json.dump(rep, f, indent=1)
    print(f'\n{"test":20s} {"result":6s} {"compared":>10s} {"unit":14s} {"mism":>5s} {"cycles":>8s} {"wall":>6s}')
    for d in out:
        print(f'{d["test"]:20s} {"PASS" if d["passed"] else "FAIL":6s} {str(d["compared"]):>10s} '
              f'{str(d["unit"]):14s} {str(d["mismatches"]):>5s} {str(d["cycles"]):>8s} {d["sim_wall_s"]:6.1f}'
              + (f'  {d["error"]}' if d['error'] else ''))
    print(f'total wall {wall}s -> {report}')
    return 0 if rep['all_passed'] else 1


if __name__ == '__main__':
    sys.exit(main())
