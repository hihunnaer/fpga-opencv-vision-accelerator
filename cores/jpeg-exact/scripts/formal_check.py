#!/usr/bin/env python3
"""make formal: SymbiYosys (built from the yosys-0.33 tag) on bit_packer + byte_stuffer.
  1. abc pdr  (unbounded proof) on the real RTL           -> must PASS
  2. smtbmc z3 BMC depth 8 cross-check                   -> must PASS
  3. non-vacuity: abc pdr on two mutants (no 0xFF stuffing; packer loses 8 bits) -> must FAIL
Writes reports/formal.md and reports/formal.json."""
import json, os, re, shutil, subprocess, sys, time
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SBY = os.path.join(ROOT, 'tools', 'sby', 'bin', 'sby')
WORK = os.path.join(ROOT, 'build', 'formal')

def sby(dirname, sbyfile, timeout):
    t0 = time.time()
    try:
        out = subprocess.run([SBY, '-f', sbyfile], cwd=dirname, capture_output=True, text=True,
                             timeout=timeout).stdout
    except subprocess.TimeoutExpired:
        return 'TIMEOUT', round(time.time() - t0)
    m = re.search(r'DONE \((\w+)', out)
    st = m.group(1) if m else 'UNKNOWN'
    if 'returned FAIL' in out:
        st = 'FAIL'
    return st, round(time.time() - t0)

def setup(name, mutate=None):
    d = os.path.join(WORK, name)
    shutil.rmtree(d, ignore_errors=True)
    os.makedirs(os.path.join(d, 'formal'))
    os.makedirs(os.path.join(d, 'rtl'))
    for f in ('bit_packer.sv', 'byte_stuffer.sv'):
        shutil.copy(os.path.join(ROOT, 'rtl', f), os.path.join(d, 'rtl', f))
    for f in ('fv_packer_stuffer.sv', 'packer_stuffer_abc_pdr.sby', 'packer_stuffer_smtbmc_z3.sby'):
        shutil.copy(os.path.join(ROOT, 'formal', f), os.path.join(d, 'formal', f))
    if mutate:
        f, a, b = mutate
        p = os.path.join(d, 'rtl', f)
        s = open(p).read()
        assert a in s, (f, a)
        open(p, 'w').write(s.replace(a, b, 1))
    return os.path.join(d, 'formal')

runs = []
d = setup('real')
runs.append(('abc pdr (prove)', 'real RTL', 'PASS', *sby(d, 'packer_stuffer_abc_pdr.sby', 3600)))
runs.append(('smtbmc z3 (BMC depth 8, cross-check)', 'real RTL', 'PASS', *sby(d, 'packer_stuffer_smtbmc_z3.sby', 3600)))
m1 = setup('mut_nostuff', ('byte_stuffer.sv', "zero_pend  <= 1'b1;", "zero_pend  <= 1'b0;"))
runs.append(('abc pdr (prove)', 'mutant: 0xFF not stuffed', 'FAIL', *sby(m1, 'packer_stuffer_abc_pdr.sby', 1800)))
m2 = setup('mut_dropbits', ('bit_packer.sv', "assign n_after_emit = emit ? (have_byte ? n - 7'd8 : 7'd0) : n;",
                            "assign n_after_emit = emit ? (have_byte ? n - 7'd8 : 7'd0) : (n == 7'd20 ? 7'd12 : n);"))
runs.append(('abc pdr (prove)', 'mutant: packer loses 8 bits', 'FAIL', *sby(m2, 'packer_stuffer_abc_pdr.sby', 1800)))
m3 = setup('mut_pad0', ('bit_packer.sv', "| ((64'd1 << (7'd8 - n)) - 64'd1));", "| 64'd0);"))
runs.append(('abc pdr (prove)', 'mutant: pads with 0-bits', 'FAIL', *sby(m3, 'packer_stuffer_abc_pdr.sby', 1800)))
m4 = setup('mut_flip', ('bit_packer.sv', "if (have_byte) top8 = 8'(acc >> (n - 7'd8));", "if (have_byte) top8 = 8'(acc >> (n - 7'd8)) ^ 8'h01;"))
runs.append(('abc pdr (prove)', 'mutant: flips bit 0 of every full byte', 'FAIL', *sby(m4, 'packer_stuffer_abc_pdr.sby', 1800)))
ok = all(r[3] == r[2] for r in runs)
md = ['# Formal verification: bit_packer + byte_stuffer', '',
      'Tool: SymbiYosys built from the `yosys-0.33` tag, apt Yosys 0.33 / yosys-abc / z3. Harness: `formal/fv_packer_stuffer.sv`.', '',
      'Properties (clocked immediate assertions, reset assumed in the first cycle, unconstrained legal symbol source with AXI hold, arbitrary output stalls):',
      '- P1 bits in == bits out: (bits accepted + pad bits) == 8 x bytes emitted + bits still in the accumulator (mod 256)',
      '- P2 the 64-bit accumulator never holds more than 63 bits',
      '- P3 every 0xFF produced inside the scan is followed by 0x00',
      '- P4 no loss or duplication: the de-stuffed output equals the packer byte stream, in order, including the `last` flag',
      '- P6 bit values: an arbitrary input bit (chosen at an arbitrary time, anyseq) is tracked through the accumulator and must be emitted with the same value at the right position, and is never dropped',
      '- P7 every padding bit of the final byte is 1',
      '- P5 AXI4-Stream payload stable while TVALID && !TREADY (packer and stuffer outputs)', '',
      '| engine | design | expected | result | seconds |', '|---|---|---|---|---|']
md += [f'| {e} | {dsg} | {exp} | {res} | {sec} |' for e, dsg, exp, res, sec in runs]
md += ['', f"Overall: {'PASS' if ok else 'FAIL'} (pdr is an unbounded proof; the mutants show the properties are not vacuous)."]
os.makedirs(os.path.join(ROOT, 'reports'), exist_ok=True)
open(os.path.join(ROOT, 'reports', 'formal.md'), 'w').write('\n'.join(md) + '\n')
json.dump(dict(pass_=ok, runs=[dict(engine=r[0], design=r[1], expected=r[2], result=r[3], seconds=r[4]) for r in runs]),
          open(os.path.join(ROOT, 'reports', 'formal.json'), 'w'), indent=1)
print('\n'.join(md))
sys.exit(0 if ok else 1)
