#!/usr/bin/env python3
"""make dec_formal (v3.0 stretch 3): SymbiYosys proof that the decoder's Huffman table builder +
parallel lookup equals an Annex C decoder, for every BITS the parser accepts and every window.

The monolithic BMC (builder + lookup vs a per-symbol decoder, formal/fv_huff_lut.sv) did not
finish within hours (abc bmc3; z3 ran out of memory), so the proof is split at the module
boundary rtl/dec/dec_huff_lut.sv -> rtl/dec/dec_huff_cmp.sv:

  A  formal/fv_huff_build.sv  (sequential, BMC depth 37): BITS written through the real port,
     h_build, 16-cycle build -> the table handed to dec_huff_cmp (maxcode, has-codes,
     valptr - mincode for all 16 lengths) equals the T.81 Annex C formulas (fv_huff_spec.svh).
  B  formal/fv_huff_cmp.sv    (combinational): dec_huff_cmp on the formula tables == the Annex C
     decoder (codes of length L are first(L) .. first(L) + BITS[L] - 1, HUFFVAL indices
     cum[L-1] ..), for every 16-bit window: found, length and HUFFVAL index.

A's conclusion is B's assumption, so together: builder + lookup == Annex C decoder.
Free inputs (anyconst): BITS[1..16] (8 bits each), table select, window. Only assumption: the
parser's contract (sum <= 256, no over-full code space, B30).

Mutants (each must FAIL, so the properties are not vacuous): two in the builder (proof A), three
in the lookup (proof B). Writes reports/dec_formal.{md,json}.
Env: DEC_FORMAL_NS (default 256), DEC_FORMAL_BW (default 8; 4 is lossless for NS <= 15).
"""
import json
import os
import re
import shutil
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SBY = os.path.join(ROOT, 'tools', 'sby', 'bin', 'sby')
NS = int(os.environ.get('DEC_FORMAL_NS', '256'))
BW = int(os.environ.get('DEC_FORMAL_BW', '8'))
WORK = os.path.join(ROOT, 'build', f'dec_formal_ns{NS}_bw{BW}')

PROOFS = {
    'A': dict(top='fv_huff_build', depth=37,
              rtl=['dec_huff_cmp.sv', 'dec_huff_lut.sv'], harness='fv_huff_build.sv'),
    'B': dict(top='fv_huff_cmp', depth=1,
              rtl=['dec_huff_cmp.sv'], harness='fv_huff_cmp.sv'),
}

SBY_FILE = """[options]
mode bmc
depth {depth}

[engines]
abc bmc3

[script]
{reads}
chparam -set NS {ns} -set BW {bw} {top}
prep -top {top}

[files]
{files}
"""


def setup(proof, name, mutate=None):
    p = PROOFS[proof]
    d = os.path.join(WORK, name)
    shutil.rmtree(d, ignore_errors=True)
    os.makedirs(d)
    for f in p['rtl']:
        shutil.copy(os.path.join(ROOT, 'rtl', 'dec', f), d)
    for f in (p['harness'], 'fv_huff_spec.svh'):
        shutil.copy(os.path.join(ROOT, 'formal', f), d)
    if mutate:
        f, a, b = mutate
        path = os.path.join(d, f)
        s = open(path).read()
        assert a in s, a
        open(path, 'w').write(s.replace(a, b, 1))
    files = p['rtl'] + [p['harness']]
    open(os.path.join(d, 'p.sby'), 'w').write(SBY_FILE.format(
        depth=p['depth'], ns=NS, bw=BW, top=p['top'],
        reads='\n'.join(f'read_verilog -sv -formal {f}' for f in files),
        files='\n'.join(files + ['fv_huff_spec.svh'])))
    return d


def sby(d, timeout):
    t0 = time.time()
    try:
        out = subprocess.run([SBY, '-f', 'p.sby'], cwd=d, capture_output=True, text=True, timeout=timeout).stdout
    except subprocess.TimeoutExpired:
        return 'TIMEOUT', round(time.time() - t0)
    m = re.search(r'DONE \((\w+)', out)
    st = m.group(1) if m else 'UNKNOWN'
    if 'returned FAIL' in out:      # abc found a counterexample (no trace: yices is not installed)
        st = 'FAIL'
    return st, round(time.time() - t0)


MUTANTS = [
    ('A', 'builder: valptr - mincode off by one',
     ('dec_huff_lut.sv', "voff_f[8*e +: 8]   <= 8'(bk[7:0] - bcode[7:0]);",
      "voff_f[8*e +: 8]   <= 8'(bk[7:0] - bcode[7:0] + 8'd1);")),
    ('A', 'builder: maxcode one too large',
     ('dec_huff_lut.sv', "maxc_f[16*e +: 16] <= 16'(bcode + {9'd0, bcnt} - 17'd1);",
      "maxc_f[16*e +: 16] <= 16'(bcode + {9'd0, bcnt});")),
    ('B', 'lookup: longest instead of shortest match',
     ('dec_huff_cmp.sv', "      for (int j = 1; j < L; j++) if (hit[j]) first[L] = 1'b0;",
      "      for (int j = L + 1; j <= 16; j++) if (hit[j]) first[L] = 1'b0;")),
    ('B', 'lookup: prefix < maxcode instead of <=',
     ('dec_huff_cmp.sv', " <= {16'd0, t_maxc", " < {16'd0, t_maxc")),
    ('B', 'lookup: HUFFVAL index off by one',
     ('dec_huff_cmp.sv', "+ {24'd0, t_voff[8*(L - 1) +: 8]});", "+ {24'd0, t_voff[8*(L - 1) +: 8]} + 32'd1);")),
]


def main():
    runs = []
    for proof in ('A', 'B'):
        st, sec = sby(setup(proof, f'{proof}_real'), 7200)
        runs.append(dict(proof=proof, design='real RTL', expect='PASS', result=st, seconds=sec))
        print(runs[-1], flush=True)
    for proof, name, mut in MUTANTS:
        st, sec = sby(setup(proof, f'{proof}_' + re.sub(r'\W+', '_', name), mut), 3600)
        runs.append(dict(proof=proof, design='mutant: ' + name, expect='FAIL', result=st, seconds=sec))
        print(runs[-1], flush=True)
    ok = all(r['result'] == r['expect'] for r in runs)
    res = dict(ns=NS, bits_width=BW, engine='abc bmc3', depth=dict(A=37, B=1), runs=runs, pass_=ok)
    json.dump(res, open(os.path.join(ROOT, 'reports', 'dec_formal.json'), 'w'), indent=1)
    md = ['# Formal: Huffman table builder + lookup == Annex C decoder', '',
          f'SymbiYosys (`abc bmc3`), tables of up to {NS} symbols ({BW}-bit BITS counts; any lengths 1..16, '
          'any distribution the parser accepts), every 16-bit window, every table select.', '',
          '* **A** `formal/fv_huff_build.sv` (BMC depth 37: 16 BITS writes, h_build, 16-cycle build): the table '
          '`rtl/dec/dec_huff_lut.sv` hands to the lookup == the Annex C formulas (`formal/fv_huff_spec.svh`).',
          '* **B** `formal/fv_huff_cmp.sv` (combinational): `rtl/dec/dec_huff_cmp.sv` on those tables == the '
          'Annex C decoder (codes of length L are first(L) .. first(L)+BITS[L]-1 with HUFFVAL indices cum[L-1] ..): '
          'same found / length / index, and at most one length matches.', '',
          "A's conclusion is B's assumption, so builder + lookup == Annex C decoder. The one-piece BMC "
          '(`formal/fv_huff_lut.sv`, per-symbol reference) did not finish in hours; that harness is kept as a '
          'Verilator simulation cross-check (`-DSIM`, random tables x windows).', '',
          '| proof | design | expected | result | seconds |', '|---|---|---|---|---|']
    md += [f"| {r['proof']} | {r['design']} | {r['expect']} | {r['result']} | {r['seconds']} |" for r in runs]
    md += ['', f"Overall: **{'PASS' if ok else 'FAIL'}**. Inputs are constants and BMC covers the whole "
           'write + build sequence, so the check is exhaustive within the stated contract.']
    open(os.path.join(ROOT, 'reports', 'dec_formal.md'), 'w').write('\n'.join(md) + '\n')
    print('\n'.join(md))
    sys.exit(0 if ok else 1)


if __name__ == '__main__':
    main()
