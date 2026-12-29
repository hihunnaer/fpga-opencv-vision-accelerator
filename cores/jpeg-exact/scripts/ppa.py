#!/usr/bin/env python3
"""PPA flow for jpeg_enc_top: lint, ECP5 synthesis, nextpnr P&R (3 seeds), bitstream,
xc7z020 synthesis estimate, report.

  python scripts/ppa.py all        # lint + synth + pnr + bit + xc7 + report
  python scripts/ppa.py lint       # hierarchy -check; proc; check -assert; no latches
  python scripts/ppa.py synth      # synth_ecp5 of the core (stats) and of pnr_wrapper (json)
  python scripts/ppa.py pnr        # 3 gate seeds @50 MHz + 3 report seeds @74.25 MHz, ecppack
  python scripts/ppa.py xc7        # yowasp-yosys synth_xilinx -family xc7 -> reports/xc7z020_estimate.md
  python scripts/ppa.py report     # reports/ppa.md + reports/ppa.json from the saved results

Gate (exit status 1 on violation):
  * lint: `check -assert` passes, no $dlatch cells, no "Latch inferred" in any Yosys log;
  * core utilisation inside the ranges below (override on the command line or via env
    PPA_LUT4_RANGE / PPA_DP16KD_RANGE / PPA_MULT_RANGE, format "lo:hi");
  * nextpnr at --freq 50 without --timing-allow-fail exits 0 on every gate seed.
The 74.25 MHz runs use --timing-allow-fail and are reported only.

Tools: apt Yosys 0.33 (`yosys`) for the gate flow, nextpnr-ecp5 0.6, ecppack; yowasp-yosys
(0.71, from .venv) only for the xc7 estimate.
"""
import argparse
import concurrent.futures as cf
import glob
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
RTL = os.path.join(ROOT, 'rtl')
BUILD = os.path.join(ROOT, 'build', 'pnr')
REPORTS = os.path.join(ROOT, 'reports')

CORE_TOP = 'jpeg_enc_top'
WRAP_TOP = 'pnr_wrapper'
NAME = 'jpeg_exact'
JSON = os.path.join(BUILD, NAME + '.json')
LPF = os.path.join(HERE, 'pnr_wrapper.lpf')
BIT = os.path.join(BUILD, NAME + '.bit')

GATE_FREQ = 50.0
REPORT_FREQ = 74.25
SEEDS = [1, 2, 3]
DEVICE = ['--85k', '--package', 'CABGA381', '--speed', '6']

# LFE5U-85F capacities (Lattice DS1044 / nextpnr device database)
ECP5_CAP = dict(LUT4=83640, TRELLIS_FF=83640, DP16KD=208, MULT18X18D=156, TRELLIS_SLICE=41820,
                TRELLIS_DPR16X4=10455)  # DPR16X4: 669 kbit distributed RAM / 64 bit
# xc7z020 (Zynq-7020) capacities
XC7_CAP = dict(LUT=53200, FF=106400, BRAM36=140, DSP48E1=220, LUTRAM=17400)

DEFAULT_RANGES = dict(LUT4=(6000, 15000), DP16KD=(80, 208), MULT18X18D=(0, 40))   # v4.1: + progressive coefficient buffer (~88 EBR)

LATCH_RE = re.compile(r'^\s*Latch inferred', re.M)
FMAX_RE = re.compile(r"Max frequency for clock\s+'([^']+)':\s+([\d.]+) MHz \((PASS|FAIL) at ([\d.]+) MHz\)")


def rtl_files():
    fs = sorted(glob.glob(os.path.join(RTL, '*.sv')))
    if not fs:
        sys.exit('no RTL in ' + RTL)
    return fs


def rtl_digest():
    """sha256 per RTL source (rtl/*.sv, rtl/gen/*.svh) so a result can be tied to an RTL snapshot."""
    import hashlib
    fs = rtl_files() + sorted(glob.glob(os.path.join(RTL, 'gen', '*.svh')))
    return {os.path.relpath(f, ROOT): hashlib.sha256(open(f, 'rb').read()).hexdigest()[:16] for f in fs}


def read_cmd(files=None):
    files = files or rtl_files()
    return 'read_verilog -sv -I{0} -I{0}/gen {1}'.format(RTL, ' '.join(files))


def run(cmd, log=None, cwd=ROOT, check=True):
    """Run cmd (list); stdout+stderr go to `log` if given. Returns (rc, seconds)."""
    t0 = time.time()
    print('+ ' + ' '.join(cmd).replace(ROOT + '/', '') + (f'  > {os.path.relpath(log, ROOT)}' if log else ''), flush=True)
    if log:
        with open(log, 'w') as f:
            rc = subprocess.call(cmd, cwd=cwd, stdout=f, stderr=subprocess.STDOUT)
    else:
        rc = subprocess.call(cmd, cwd=cwd)
    dt = time.time() - t0
    if check and rc != 0:
        tail = ''
        if log and os.path.exists(log):
            with open(log, errors='replace') as f:
                tail = ''.join(f.readlines()[-20:])
        sys.exit(f'FAILED (rc={rc}): {" ".join(cmd)}\n{tail}')
    return rc, dt


def save(name, obj):
    os.makedirs(BUILD, exist_ok=True)
    with open(os.path.join(BUILD, name), 'w') as f:
        json.dump(obj, f, indent=1, sort_keys=True)


def load(name):
    p = os.path.join(BUILD, name)
    if not os.path.exists(p):
        return None
    with open(p) as f:
        return json.load(f)


def stat_cells(stat_json, top):
    """Cell counts from `stat -json` (Yosys 0.33 and 0.71 layouts)."""
    with open(stat_json) as f:
        d = json.load(f)
    if 'design' in d and 'num_cells_by_type' in d['design']:
        cells = d['design']['num_cells_by_type']
    else:
        cells = d['modules'][('\\' + top) if ('\\' + top) in d['modules'] else top]['num_cells_by_type']
    return {k: int(v) for k, v in cells.items()}


def latch_lines(log):
    with open(log, errors='replace') as f:
        return LATCH_RE.findall(f.read())


def parse_range(s, default):
    if s is None:
        return default
    lo, hi = s.split(':')
    return (int(lo), int(hi))


# ---------------------------------------------------------------------------
def cmd_lint(args):
    os.makedirs(REPORTS, exist_ok=True)
    os.makedirs(BUILD, exist_ok=True)
    res = {}
    for top in (CORE_TOP, WRAP_TOP):
        log = os.path.join(REPORTS, f'lint_yosys_{top}.log')
        script = (f'{read_cmd()}; hierarchy -check -top {top}; proc; '
                  'select -assert-none t:$dlatch t:$adlatch t:$dlatchsr t:$_DLATCH_* t:$_DLATCHSR_*; '
                  'opt_clean; check -assert')
        rc, dt = run(['yosys', '-l', log, '-q', '-p', script], check=False)
        latches = latch_lines(log)
        ok = rc == 0 and not latches
        res[top] = dict(rc=rc, latch_lines=len(latches), ok=ok, seconds=round(dt, 1),
                        log=os.path.relpath(log, ROOT))
        print(f'lint {top}: {"PASS" if ok else "FAIL"} (rc={rc}, latches={len(latches)})')
    # the wrapper must also obey docs/coding-rules.md for the other two front ends
    extra = {}
    if shutil.which('iverilog'):
        out = os.path.join(BUILD, 'iverilog_wrapper.vvp')
        rc, _ = run(['iverilog', '-g2012', '-I', RTL, '-I', os.path.join(RTL, 'gen'), '-s', WRAP_TOP,
                     '-o', out] + rtl_files(), log=os.path.join(REPORTS, 'lint_iverilog_wrapper.log'),
                    check=False)
        extra['iverilog'] = rc == 0
    if shutil.which('verilator'):
        vlt = os.path.join(ROOT, 'tb', 'verilator', 'lint.vlt')
        cmd = ['verilator', '--lint-only', '-Wall', '-I' + RTL, '-I' + os.path.join(RTL, 'gen'),
               '--top-module', WRAP_TOP] + ([vlt] if os.path.exists(vlt) else []) + rtl_files()
        rc, _ = run(cmd, log=os.path.join(REPORTS, 'lint_verilator_wrapper.log'), check=False)
        extra['verilator'] = rc == 0
    res['wrapper_frontends'] = extra
    save('lint.json', res)
    ok = all(v['ok'] for k, v in res.items() if k != 'wrapper_frontends')
    if not ok:
        sys.exit('lint FAILED (see reports/lint_yosys_*.log)')
    for k, v in extra.items():
        if not v:
            print(f'warning: {k} did not accept rtl/pnr_wrapper.sv (see reports/lint_{k}_wrapper.log)')


def cmd_synth(args):
    os.makedirs(REPORTS, exist_ok=True)
    os.makedirs(BUILD, exist_ok=True)
    core_stat = os.path.join(BUILD, 'core_stat.json')
    wrap_stat = os.path.join(BUILD, 'wrapper_stat.json')
    jobs = {
        'core': (['yosys', '-l', os.path.join(REPORTS, 'synth_ecp5_core.log'), '-q', '-p',
                  f'{read_cmd()}; synth_ecp5 -top {CORE_TOP}; tee -o {core_stat} stat -json; stat'],
                 os.path.join(REPORTS, 'synth_ecp5_core.log')),
        'wrapper': (['yosys', '-l', os.path.join(REPORTS, 'synth_ecp5.log'), '-q', '-p',
                     f'{read_cmd()}; synth_ecp5 -top {WRAP_TOP} -json {JSON}; '
                     f'tee -o {wrap_stat} stat -json; stat'],
                    os.path.join(REPORTS, 'synth_ecp5.log')),
    }
    with cf.ThreadPoolExecutor(2) as ex:
        futs = {k: ex.submit(run, c, None, ROOT, False) for k, (c, _) in jobs.items()}
        rcs = {k: f.result() for k, f in futs.items()}
    out, fail = {}, []
    for k, (rc, dt) in rcs.items():
        log = jobs[k][1]
        if rc != 0:
            fail.append(f'{k}: yosys rc={rc} (see {os.path.relpath(log, ROOT)})')
            continue
        top = CORE_TOP if k == 'core' else WRAP_TOP
        cells = stat_cells(core_stat if k == 'core' else wrap_stat, top)
        with open(log, errors='replace') as f:
            txt = f.read()
        mems = re.findall(r'^(mapping memory \S+ via \S+|using FF mapping for memory \S+)', txt, re.M)
        latches = latch_lines(log)
        if latches:
            fail.append(f'{k}: {len(latches)} "Latch inferred" lines in {os.path.relpath(log, ROOT)}')
        if any(c.startswith('$_DLATCH') or c.startswith('$dlatch') for c in cells):
            fail.append(f'{k}: latch cells after synthesis')
        out[k] = dict(cells=cells, seconds=round(dt, 1), memories=mems, latches=len(latches),
                      warnings=sorted(set(re.findall(r'^Warning: (.*)$', txt, re.M))))
        print(f'synth {k} ({dt:.0f} s): ' + ', '.join(f'{c}={n}' for c, n in sorted(cells.items())))
    if fail:
        save('synth.json', out)
        sys.exit('synth FAILED: ' + '; '.join(fail))
    ranges = dict(LUT4=parse_range(args.lut4_range or os.environ.get('PPA_LUT4_RANGE'), DEFAULT_RANGES['LUT4']),
                  DP16KD=parse_range(args.dp16kd_range or os.environ.get('PPA_DP16KD_RANGE'),
                                     DEFAULT_RANGES['DP16KD']),
                  MULT18X18D=parse_range(args.mult_range or os.environ.get('PPA_MULT_RANGE'),
                                         DEFAULT_RANGES['MULT18X18D']))
    checks = {}
    for cell, (lo, hi) in ranges.items():
        n = out['core']['cells'].get(cell, 0)
        checks[cell] = dict(value=n, lo=lo, hi=hi, ok=lo <= n <= hi)
        print(f'range {cell}: {n} in [{lo}, {hi}] -> {"OK" if lo <= n <= hi else "OUT OF RANGE"}')
    out['range_checks'] = checks
    out['rtl_sha256'] = rtl_digest()
    save('synth.json', out)
    bad = [k for k, v in checks.items() if not v['ok']]
    if bad:
        sys.exit('synth FAILED: core utilisation out of range: ' + ', '.join(
            f'{k}={checks[k]["value"]} not in [{checks[k]["lo"]},{checks[k]["hi"]}]' for k in bad))


def parse_pnr_log(log):
    with open(log, errors='replace') as f:
        txt = f.read()
    fm = FMAX_RE.findall(txt)
    util = {}
    blocks = txt.split('Device utilisation:')
    if len(blocks) > 1:
        for m in re.finditer(r'^Info:\s+(\w+):\s+(\d+)/\s*(\d+)\s+(\d+)%', blocks[-1], re.M):
            util.setdefault(m.group(1), [int(m.group(2)), int(m.group(3))])
    r = dict(util=util)
    # last (post-route) intra-clock critical path: first source, last sink, logic/routing split
    parts = re.split(r"Critical path report for clock '[^']+' \(posedge -> posedge\):", txt)
    if len(parts) > 1:
        body = parts[-1].split('Critical path report for')[0]
        src = re.findall(r'Source (\S+)', body)
        snk = re.findall(r'Sink (\S+)', body)
        lr = re.search(r'([\d.]+) ns logic, ([\d.]+) ns routing', body)
        if src and snk:
            r['critical_path'] = dict(start=src[0], end=snk[-1], cells=len(src),
                                      logic_ns=float(lr.group(1)) if lr else None,
                                      routing_ns=float(lr.group(2)) if lr else None)
    if fm:
        clk, mhz, verdict, tgt = fm[-1]
        r.update(clock=clk, fmax_mhz=float(mhz), timing=verdict, target_mhz=float(tgt))
    return r


def pnr_job(tag, seed, freq, gate):
    cfg = os.path.join(BUILD, f'{NAME}_s{seed}.config' if gate else f'{NAME}74_s{seed}.config')
    log = os.path.join(REPORTS, f'pnr_seed{seed}.log' if gate else f'pnr74_seed{seed}.log')
    rep = os.path.join(BUILD, f'nextpnr_report_{tag}.json')
    cmd = ['nextpnr-ecp5'] + DEVICE + ['--json', JSON, '--lpf', LPF, '--textcfg', cfg,
                                       '--seed', str(seed), '--freq', str(freq), '--report', rep]
    if not gate:
        cmd.append('--timing-allow-fail')
    rc, dt = run(cmd, log=log, check=False)
    r = parse_pnr_log(log)
    r.update(tag=tag, seed=seed, freq=freq, gate=gate, rc=rc, seconds=round(dt, 1),
             log=os.path.relpath(log, ROOT), config=os.path.relpath(cfg, ROOT),
             cmd=' '.join(os.path.relpath(c, ROOT) if c.startswith(ROOT) else c for c in cmd))
    print(f'pnr {tag}: rc={rc} fmax={r.get("fmax_mhz")} MHz ({r.get("timing")}) in {dt:.0f} s', flush=True)
    return r


def cmd_pnr(args):
    if not os.path.exists(JSON):
        sys.exit(f'{JSON} missing: run `python scripts/ppa.py synth` first')
    os.makedirs(REPORTS, exist_ok=True)
    jobs = [(f'gate_s{s}', s, GATE_FREQ, True) for s in SEEDS]
    if not args.gate_only:
        jobs += [(f'r74_s{s}', s, REPORT_FREQ, False) for s in SEEDS]
    with cf.ThreadPoolExecutor(args.jobs) as ex:
        res = list(ex.map(lambda j: pnr_job(*j), jobs))
    out = dict(runs=res)
    # bitstream from gate seed 1
    cfg1 = os.path.join(BUILD, f'{NAME}_s1.config')
    if os.path.exists(cfg1) and res[0]['rc'] == 0:
        rc, dt = run(['ecppack', cfg1, BIT], log=os.path.join(REPORTS, 'ecppack.log'), check=False)
        out['bitstream'] = dict(rc=rc, path=os.path.relpath(BIT, ROOT),
                                bytes=os.path.getsize(BIT) if rc == 0 and os.path.exists(BIT) else None,
                                seconds=round(dt, 1))
    else:
        out['bitstream'] = dict(rc=None, path=None, bytes=None, note='gate seed 1 failed, no bitstream')
    save('pnr.json', out)
    gate_fail = [r for r in res if r['gate'] and r['rc'] != 0]
    if gate_fail:
        sys.exit('P&R gate FAILED at %.2f MHz: ' % GATE_FREQ + ', '.join(
            f'seed {r["seed"]} rc={r["rc"]} fmax={r.get("fmax_mhz")}' for r in gate_fail))
    if out['bitstream'].get('rc') not in (0,):
        sys.exit('ecppack FAILED (see reports/ecppack.log)')


# ---------------------------------------------------------------------------
XC7_LUTRAM_LUTS = {'RAM32M': 4, 'RAM64M': 4, 'RAM32M16': 8, 'RAM64M8': 8, 'RAM32X1D': 2, 'RAM64X1D': 2,
                   'RAM128X1D': 4, 'RAM256X1D': 8, 'RAM32X1S': 1, 'RAM64X1S': 1, 'RAM128X1S': 2,
                   'RAM256X1S': 4, 'SRL16E': 1, 'SRLC16E': 1, 'SRLC32E': 1}


def cmd_xc7(args):
    yy = shutil.which('yowasp-yosys') or os.path.join(ROOT, '.venv', 'bin', 'yowasp-yosys')
    os.makedirs(REPORTS, exist_ok=True)
    os.makedirs(BUILD, exist_ok=True)
    stat_json = os.path.join(BUILD, 'xc7_stat.json')
    log = os.path.join(REPORTS, 'synth_xc7.log')
    # paths relative to ROOT: yowasp (WASI) only sees the working directory tree
    files = [os.path.relpath(f, ROOT) for f in rtl_files() if not f.endswith('pnr_wrapper.sv')]
    script = (f'read_verilog -sv -Irtl -Irtl/gen {" ".join(files)}; '
              f'synth_xilinx -family xc7 -flatten -top {CORE_TOP}; '
              f'tee -o {os.path.relpath(stat_json, ROOT)} stat -json; stat')
    rc, dt = run([yy, '-l', os.path.relpath(log, ROOT), '-q', '-p', script], check=False)
    if rc != 0:
        sys.exit(f'xc7 synthesis FAILED (rc={rc}), see reports/synth_xc7.log')
    cells = stat_cells(stat_json, CORE_TOP)
    ver = subprocess.run([yy, '-V'], capture_output=True, text=True).stdout.strip().splitlines()[-1]
    lut_logic = sum(n for c, n in cells.items() if re.fullmatch(r'LUT[1-6]', c))
    lutram = sum(n * XC7_LUTRAM_LUTS[c] for c, n in cells.items() if c in XC7_LUTRAM_LUTS)
    ff = sum(n for c, n in cells.items() if c in ('FDRE', 'FDSE', 'FDCE', 'FDPE', 'FDRE_1', 'FDSE_1'))
    r36 = cells.get('RAMB36E1', 0)
    r18 = cells.get('RAMB18E1', 0)
    dsp = cells.get('DSP48E1', 0)
    est = dict(tool=ver, cells=cells, seconds=round(dt, 1),
               LUT=lut_logic + lutram, LUT_logic=lut_logic, LUT_as_memory=lutram, FF=ff,
               RAMB36E1=r36, RAMB18E1=r18, BRAM36_equiv=r36 + r18 / 2.0, DSP48E1=dsp,
               CARRY4=cells.get('CARRY4', 0), MUXF7=cells.get('MUXF7', 0), MUXF8=cells.get('MUXF8', 0),
               capacity=XC7_CAP)
    save('xc7.json', est)

    def pct(v, cap):
        return f'{100.0 * v / cap:.1f} %'
    L = ['# xc7z020 utilisation estimate (Yosys synth_xilinx, not Vivado)', '',
         f'Tool: {ver} (`yowasp-yosys`, `synth_xilinx -family xc7 -flatten -top {CORE_TOP}`); '
         f'run time {dt:.0f} s. Log: `reports/synth_xc7.log`.', '',
         'This is a pre-placement technology-mapping estimate from Yosys. Vivado typically '
         'packs LUTs better (LUT6_2 dual outputs, SRL inference, more aggressive DSP/BRAM inference '
         'with retiming) so treat these numbers as an upper-bound sanity check, not a sign-off figure. '
         'The real Vivado run is `scripts/vivado/impl_xc7z020.tcl` (NOT RUN in this project).', '',
         '| Resource | Used | xc7z020 capacity | Utilisation |', '|---|---:|---:|---:|',
         f'| Slice LUTs (logic + LUT-as-memory) | {lut_logic + lutram} | {XC7_CAP["LUT"]} | '
         f'{pct(lut_logic + lutram, XC7_CAP["LUT"])} |',
         f'| &nbsp;&nbsp;LUT as logic (LUT1..LUT6) | {lut_logic} | {XC7_CAP["LUT"]} | {pct(lut_logic, XC7_CAP["LUT"])} |',
         f'| &nbsp;&nbsp;LUT as memory (LUTRAM/SRL, LUT-equivalent) | {lutram} | {XC7_CAP["LUTRAM"]} | '
         f'{pct(lutram, XC7_CAP["LUTRAM"])} |',
         f'| Flip-flops (FD*) | {ff} | {XC7_CAP["FF"]} | {pct(ff, XC7_CAP["FF"])} |',
         f'| Block RAM (RAMB36E1 {r36} + RAMB18E1 {r18}) as BRAM36 | {r36 + r18 / 2.0:g} | {XC7_CAP["BRAM36"]} | '
         f'{pct(r36 + r18 / 2.0, XC7_CAP["BRAM36"])} |',
         f'| DSP48E1 | {dsp} | {XC7_CAP["DSP48E1"]} | {pct(dsp, XC7_CAP["DSP48E1"])} |',
         f'| CARRY4 | {est["CARRY4"]} | 13300 | {pct(est["CARRY4"], 13300)} |', '',
         '## All mapped cells', '', '| Cell | Count |', '|---|---:|']
    L += [f'| {c} | {n} |' for c, n in sorted(cells.items())]
    L.append('')
    with open(os.path.join(REPORTS, 'xc7z020_estimate.md'), 'w') as f:
        f.write('\n'.join(L))
    print(f'xc7: LUT={lut_logic + lutram} (logic {lut_logic}, mem {lutram}) FF={ff} '
          f'RAMB36={r36} RAMB18={r18} DSP48E1={dsp}')


# ---------------------------------------------------------------------------
def cmd_report(args):
    synth, pnr, xc7, lint = load('synth.json'), load('pnr.json'), load('xc7.json'), load('lint.json')
    if not synth:
        sys.exit('no synth results: run `python scripts/ppa.py synth` first')
    cols = ['LUT4', 'TRELLIS_FF', 'DP16KD', 'MULT18X18D', 'TRELLIS_DPR16X4', 'CCU2C', 'PFUMX', 'L6MUX21']
    j = dict(device='LFE5U-85F-6BG381 (CABGA381, speed 6)', capacity=ECP5_CAP,
             tools=dict(yosys='0.33 (apt)', nextpnr='nextpnr-ecp5 0.6 (apt)', ecppack='fpga-trellis 1.4 (apt)'),
             lint=lint, core=synth['core']['cells'], wrapper=synth['wrapper']['cells'],
             range_checks=synth.get('range_checks'), memory_mapping=synth['core']['memories'],
             synth_warnings=synth['core']['warnings'], rtl_sha256=synth.get('rtl_sha256'))
    L = ['# PPA report: jpeg_enc_top', '',
         'Generated by `python scripts/ppa.py all` (Yosys 0.33 `synth_ecp5`, nextpnr-ecp5 0.6, ecppack). '
         'Target LFE5U-85F-6BG381. The core numbers are `synth_ecp5 -top jpeg_enc_top` (no I/O); the '
         'wrapper (`rtl/pnr_wrapper.sv`: LFSR stimulus + XOR-folded outputs on 4 pins) is what is placed '
         'and routed.', '']
    if lint:
        L.append('Lint (`hierarchy -check; proc; check -assert`, no `$dlatch`, no "Latch inferred"): ' +
                 ', '.join(f'{k} {"PASS" if v["ok"] else "FAIL"}' for k, v in lint.items()
                           if k != 'wrapper_frontends') + '.')
        fe = lint.get('wrapper_frontends') or {}
        if fe:
            L.append('Wrapper also accepted by: ' + ', '.join(f'{k} {"yes" if v else "NO"}' for k, v in fe.items()) + '.')
        L.append('')
    L += ['## Synthesis utilisation (Yosys 0.33 synth_ecp5)', '',
          '| Cell | Core (jpeg_enc_top) | Wrapper (pnr_wrapper) | LFE5U-85F capacity | Core % |',
          '|---|---:|---:|---:|---:|']
    for c in cols:
        a, b = synth['core']['cells'].get(c, 0), synth['wrapper']['cells'].get(c, 0)
        cap = ECP5_CAP.get(c)
        L.append(f'| {c} | {a} | {b} | {cap if cap else "-"} | {f"{100.0 * a / cap:.1f} %" if cap else "-"} |')
    L.append('')
    if synth.get('range_checks'):
        L.append('Range gate (core): ' + ', '.join(
            f'{k} {v["value"]} in [{v["lo"]}, {v["hi"]}] {"OK" if v["ok"] else "FAIL"}'
            for k, v in synth['range_checks'].items()) + '.')
        L.append('')
    if pnr:
        runs = pnr['runs']
        gate = [r for r in runs if r['gate']]
        rep = [r for r in runs if not r['gate']]
        L += ['## Place and route (nextpnr-ecp5 0.6, `--85k --package CABGA381 --speed 6`)', '',
              '| Run | Seed | Target MHz | Exit | Post-route Fmax (MHz) | Timing | Time (s) | Log |',
              '|---|---:|---:|---:|---:|---|---:|---|']
        for r in runs:
            L.append(f'| {"gate" if r["gate"] else "report"} | {r["seed"]} | {r["freq"]:g} | {r["rc"]} | '
                     f'{r.get("fmax_mhz", "n/a")} | {r.get("timing", "n/a")} | {r["seconds"]:.0f} | `{r["log"]}` |')
        L.append('')
        L += ['Post-route critical path per run (first source -> last sink):', '']
        for r in runs:
            cp = r.get('critical_path')
            if cp:
                L.append(f'- {r["tag"]}: `{cp["start"]}` -> `{cp["end"]}`, {cp["cells"]} cells, '
                         f'{cp["logic_ns"]} ns logic + {cp["routing_ns"]} ns routing')
        L.append('')
        gpass = all(r['rc'] == 0 for r in gate)
        L.append(f'Gate at {GATE_FREQ:g} MHz (no `--timing-allow-fail`, exit code 0 on all seeds): '
                 f'**{"PASS" if gpass else "FAIL"}**.')
        fm = [r['fmax_mhz'] for r in rep if 'fmax_mhz' in r]
        summ = {}
        if fm:
            summ = dict(max=max(fm), median=statistics.median(fm), min=min(fm),
                        meets_74_25=sum(1 for f in fm if f >= REPORT_FREQ))
            L.append(f'Report runs at {REPORT_FREQ} MHz (`--timing-allow-fail`): Fmax max {summ["max"]:.2f} MHz, '
                     f'median {summ["median"]:.2f} MHz, min {summ["min"]:.2f} MHz; '
                     f'{summ["meets_74_25"]}/{len(fm)} seeds meet 74.25 MHz.')
        gfm = [r['fmax_mhz'] for r in gate if 'fmax_mhz' in r]
        if gfm:
            L.append(f'Gate-run Fmax: max {max(gfm):.2f}, median {statistics.median(gfm):.2f} MHz.')
        util = (gate[0] if gate else runs[0]).get('util', {})
        if util:
            L += ['', 'Placed utilisation (nextpnr, gate seed 1):', '', '| Resource | Used | Available | % |',
                  '|---|---:|---:|---:|']
            for k, (u, a) in sorted(util.items()):
                if u:
                    L.append(f'| {k} | {u} | {a} | {100.0 * u / a:.1f} % |')
        b = pnr.get('bitstream', {})
        L += ['', f'Bitstream: `{b.get("path")}` ({b.get("bytes")} bytes, from gate seed 1 via `ecppack`).', '']
        j.update(pnr_runs=runs, gate_freq_mhz=GATE_FREQ, gate_pass=gpass, report_freq_mhz=REPORT_FREQ,
                 report_fmax=summ, bitstream=b, placed_util=util)
    if xc7:
        L += ['## xc7z020 estimate (yowasp-yosys synth_xilinx)', '',
              f'LUT {xc7["LUT"]} / 53200 ({100.0 * xc7["LUT"] / 53200:.1f} %), FF {xc7["FF"]} / 106400, '
              f'BRAM36-equiv {xc7["BRAM36_equiv"]:g} / 140 (RAMB36E1 {xc7["RAMB36E1"]}, RAMB18E1 {xc7["RAMB18E1"]}), '
              f'DSP48E1 {xc7["DSP48E1"]} / 220. Details: `reports/xc7z020_estimate.md`.', '']
        j['xc7z020_estimate'] = {k: v for k, v in xc7.items() if k != 'cells'}
    L += ['## Memory mapping (core)', ''] + [f'- `{m}`' for m in synth['core']['memories']] + ['']
    if synth['core']['warnings']:
        L += ['## Yosys warnings (core synth)', ''] + [f'- {w}' for w in synth['core']['warnings']] + ['']
    with open(os.path.join(REPORTS, 'ppa.md'), 'w') as f:
        f.write('\n'.join(L))
    with open(os.path.join(REPORTS, 'ppa.json'), 'w') as f:
        json.dump(j, f, indent=1, sort_keys=True)
    print('wrote reports/ppa.md, reports/ppa.json')


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('step', choices=['all', 'lint', 'synth', 'pnr', 'xc7', 'report'])
    ap.add_argument('--lut4-range', help='lo:hi for core LUT4 (default %d:%d)' % DEFAULT_RANGES['LUT4'])
    ap.add_argument('--dp16kd-range', help='lo:hi for core DP16KD (default %d:%d)' % DEFAULT_RANGES['DP16KD'])
    ap.add_argument('--mult-range', help='lo:hi for core MULT18X18D (default %d:%d)' % DEFAULT_RANGES['MULT18X18D'])
    ap.add_argument('--jobs', type=int, default=4, help='parallel nextpnr runs (default 4)')
    ap.add_argument('--gate-only', action='store_true', help='skip the 74.25 MHz report runs')
    args = ap.parse_args()
    steps = ['lint', 'synth', 'pnr', 'xc7', 'report'] if args.step == 'all' else [args.step]
    fn = dict(lint=cmd_lint, synth=cmd_synth, pnr=cmd_pnr, xc7=cmd_xc7, report=cmd_report)
    deferred = None
    for s in steps:
        try:
            fn[s](args)
        except SystemExit as e:
            # a P&R gate failure still gets the xc7 estimate and the report, then fails the flow
            if s == 'pnr' and args.step == 'all' and load('pnr.json'):
                print(e, file=sys.stderr)
                deferred = e
                continue
            raise
    if deferred is not None:
        raise deferred


if __name__ == '__main__':
    main()
