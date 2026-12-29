#!/usr/bin/env python3
"""Formal checks (Stretch 5) with Yosys `sat` (MiniSAT): bounded model checking and temporal
induction.  (SymbiYosys is not installed in this environment; `sat -tempinduct` is the same
BMC + k-induction method on the Yosys netlist.)  Writes reports/formal.md and reports/formal.json.
Each check also runs on planted mutants of the design, which must FAIL (the harness has teeth)."""
import json
import os
import re
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
B = os.path.join(ROOT, 'build', 'formal')

CHECKS = [
    # name, rtl, harness, top, sat command, what is proved
    ('ep_insert_induction', 'rtl/h264_ep_insert.sv', 'tb/formal/fv_ep_insert.sv', 'fv_ep_insert',
     'sat -tempinduct -prove-asserts -verify -set-init-zero -seq 1 -maxsteps 12',
     'UNBOUNDED (k-induction): no 00 00 00/01/02 on the output; every 00 00 03 followed by a byte <= 3; '
     'de-emulated output == input bytes (+ TLAST on the same byte); <= 2 bytes in flight'),
    ('ep_insert_bmc40', 'rtl/h264_ep_insert.sv', 'tb/formal/fv_ep_insert.sv', 'fv_ep_insert',
     'sat -seq 40 -prove-asserts -verify -set-init-zero',
     'bounded, 40 cycles from reset (same properties, any valid/ready/data/last sequence)'),
    ('bit_packer_bmc', 'rtl/h264_bit_packer.sv', 'tb/formal/fv_bit_packer.sv', 'fv_bit_packer',
     'sat -seq 10 -prove-asserts -set-assumes -verify -set-init-zero',
     'bounded, 10 cycles from reset, symbolic bit position K: every output bit == the command bit (or '
     'alignment zero) at that stream position, out_ep of the completing command, out_last on the final '
     'byte, no premature byte; any 0..32-bit commands, any valid/ready'),
    ('expgolomb_all', 'rtl/h264_expgolomb.sv', 'tb/formal/fv_expgolomb.sv', 'fv_expgolomb',
     'sat -prove-asserts -verify',
     'complete (combinational): ue(v) codeword correct for all 2^17 code_num'),
    ('cavlc_bmc', 'rtl/h264_cavlc_blk.sv', 'tb/formal/fv_cavlc.sv', 'fv_cavlc',
     'sat -seq 25 -prove-asserts -set-assumes -verify -set-init-zero',
     'bounded: every block with <= 4 nonzero coefficients (any positions, any level within the contract |level| <= 2063, incl. escapes), '
     'max_num 4/15/16, any nC: codeword lengths 1..32, terminates within 24 cycles, TotalCoeff, number of codewords == token + levels + total_zeros + run_befores'),
    # v2.0 G5: CABAC arithmetic encoder against the standard's bit-serial encoder, in two parts
    ('cabac_arith_complete', '', 'tb/formal/fv_cabac_arith.sv', 'fv_cabac_arith',
     'sat -prove-asserts -set-assumes -verify',
     'COMPLETE (combinational, every state with 256 <= codIRange <= 510, codILow + codIRange <= 1024, every '
     'context state / bin kind / value, bitsOutstanding 0..7 in, firstBitFlag): the per-bin datapath of '
     'h264_cabac_engine (S2 range/low/RenormE, S3 PutBit events; EncodeFlush in two cycles) writes the same '
     'bits as one EncodeDecision / EncodeBypass / EncodeTerminate / EncodeFlush of the standard, same '
     'bitsOutstanding / firstBitFlag / codIRange / codILow afterwards; the invariant is inductive'),
    ('cabac_out_bmc', 'rtl/h264_cabac_out.sv', 'tb/formal/fv_cabac_out.sv', 'fv_cabac_out',
     'sat -seq 9 -prove-asserts -set-assumes -verify -set-init-zero',
     'bounded, 9 cycles (7 after the preload; '
     'depth 11 did not finish in 100 min) from ANY bitsOutstanding '
     '(OSW = 10 instance) / firstBitFlag, symbolic bit position K: '
     'the command stream of h264_cabac_out (bitsOutstanding accumulation, record FIFO, expander, output '
     'register) == the PutBit expansion of its event summaries; same bit count when idle; no FIFO / counter '
     'overflow; any summaries the engine protocol allows, any back-pressure, re-initialisation'),
]
MUTANTS = [
    ('cabac_arith_complete', 'rtl/h264_cabac_arith.svh', "                else if (l[8]) l[8] = 1'b0;",
     "                else if (l[8]) l[8] = 1'b1;"),
    ('cabac_arith_complete', 'rtl/h264_cabac_arith.svh', "hp = 1'b1; b0 = bt[i]; pre = ol;", "hp = 1'b1; b0 = bt[i]; pre = 3'd0;"),
    ('cabac_out_bmc', 'rtl/h264_cabac_out.sv', "os_n  = hp4 ? OSW'(post4) : sum4[OSW-1:0];",
     "os_n  = hp4 ? OSW'(0) : sum4[OSW-1:0];"),
    ('cabac_out_bmc', 'rtl/h264_cabac_out.sv', "if (reinit) begin os <= '0; first <= 1'b1; end",
     "if (reinit) begin os <= '0; first <= 1'b0; end"),
    # bug_log #29 re-introduced: a too-long record's run chunk is always cut at 32 bits
    ('cabac_out_bmc', 'rtl/h264_cabac_out.sv',
     "                if (e_run >= OSW'(32)) begin x_len = 6'd32; x_bits = e_b0 ? 32'd0 : 32'hffff_ffff; end",
     "                if (1'b1) begin x_len = 6'd32; x_bits = e_b0 ? 32'd0 : 32'hffff_ffff; end"),
    ('ep_insert_bmc40', 'rtl/h264_ep_insert.sv', "(in_data <= 8'd3)", "(in_data <= 8'd2)"),
    ('ep_insert_bmc40', 'rtl/h264_ep_insert.sv', "zc        <= (pend_d == 8'd0) ? 2'd1 : 2'd0;", "zc        <= 2'd0;"),
    ('bit_packer_bmc', 'rtl/h264_bit_packer.sv', "if (src_align && rem_n == 6'd0) cnt_sum = (cnt_sum + 5'd7) & 5'h18;",
     "if (src_align && rem_n == 6'd0) cnt_sum = (cnt_sum + 5'd8) & 5'h18;"),
    ('expgolomb_all', 'rtl/h264_expgolomb.sv', "for (int i = 1; i < 18; i++)", "for (int i = 1; i < 17; i++)"),
]


def run(name, rtl, harness, top, cmd, tag, inc=None):
    """rtl: design file ('' = the harness only includes .svh files); inc: include directory searched
    before rtl/ (a mutated .svh)."""
    os.makedirs(B, exist_ok=True)
    log = os.path.join(B, f'{name}{tag}.log')
    incs = (f'-I{inc} ' if inc else '') + f'-I{ROOT}/rtl'
    script = f'read_verilog -formal -sv {incs} {rtl} {os.path.join(ROOT, harness)}; prep -top {top}; flatten; memory_map; opt -fast; {cmd}'
    t = time.time()
    p = subprocess.run(['yosys', '-p', script], cwd=ROOT, capture_output=True, text=True)
    open(log, 'w').write(p.stdout + p.stderr)
    ok = p.returncode == 0 and 'SUCCESS' in p.stdout
    return ok, time.time() - t, log


def main():
    only = sys.argv[1] if len(sys.argv) > 1 else None
    res = []
    for (name, rtl, harness, top, cmd, what) in CHECKS:
        if only and only not in name:
            continue
        ok, dt, log = run(name, os.path.join(ROOT, rtl) if rtl else '', harness, top, cmd, '')
        print(f'{name:24s} {"PROVED" if ok else "FAILED"}  {dt:6.0f} s', flush=True)
        res.append({'check': name, 'ok': ok, 'seconds': round(dt), 'what': what, 'command': cmd})
    muts = []
    for (name, rtl, old, new) in MUTANTS:
        if only and only not in name:
            continue
        c = next(c for c in CHECKS if c[0] == name)
        src = open(os.path.join(ROOT, rtl)).read()
        assert src.count(old) == 1, (rtl, old)
        if rtl.endswith('.svh'):            # included file: the mutated copy goes first on the include path
            inc = os.path.join(B, 'mutinc')
            os.makedirs(inc, exist_ok=True)
            open(os.path.join(inc, os.path.basename(rtl)), 'w').write(src.replace(old, new))
            design = os.path.join(ROOT, c[1]) if c[1] else ''
            ok, dt, log = run(name, design, c[2], c[3], c[4].replace('-verify', ''), '_mut', inc)
        else:
            mp = os.path.join(B, 'mut_' + os.path.basename(rtl))
            os.makedirs(B, exist_ok=True)
            open(mp, 'w').write(src.replace(old, new))
            ok, dt, log = run(name, mp, c[2], c[3], c[4].replace('-verify', ''), '_mut')
        print(f'  mutant of {rtl}: {"caught" if not ok else "NOT CAUGHT"}  ({old!r} -> {new!r})', flush=True)
        muts.append({'check': name, 'rtl': rtl, 'mutation': f'{old} -> {new}', 'caught': not ok})
    json.dump({'checks': res, 'mutants': muts}, open(os.path.join(ROOT, 'reports', 'formal.json'), 'w'), indent=1)
    L = ['# Formal verification (Stretch 5 + v2.0 CABAC G5)', '',
         'The CABAC arithmetic encoder is checked in two parts whose interface is the per-cycle event summary: '
         '`cabac_arith_complete` proves (without depth bound) that the per-bin datapath writes the bits of the '
         "standard's bit-serial encoder and that every summary satisfies tail < 2^tl; `cabac_out_bmc` proves "
         '(bounded) that h264_cabac_out turns any summaries obeying that contract into exactly those bits. '
         'The context RAM forwarding between them is covered by the unit / system simulations. '
         'A whole-engine harness (`tb/formal/fv_cabac_engine.sv`) found bug_log #29 but does not prove in useful time.', '',
         'Yosys 0.33 `sat` (MiniSAT) on the flattened netlist: bounded model checking and temporal (k-)induction. '
         'SymbiYosys is not installed here; `sat -tempinduct` is the same method. Harnesses: `tb/formal/`. '
         'Run: `make formal`.', '', '| check | result | time | what is proved |', '|---|---|---|---|']
    for r in res:
        L.append(f"| `{r['check']}` | {'**PROVED**' if r['ok'] else '**FAILED**'} | {r['seconds']} s | {r['what']} |")
    L += ['', 'Planted mutants (each must make its check fail):', '', '| check | mutation | caught |', '|---|---|---|']
    for m in muts:
        L.append(f"| `{m['check']}` | `{m['mutation']}` | {'yes' if m['caught'] else '**NO**'} |")
    open(os.path.join(ROOT, 'reports', 'formal.md'), 'w').write('\n'.join(L) + '\n')
    sys.exit(0 if all(r['ok'] for r in res) and all(m['caught'] for m in muts) else 1)


if __name__ == '__main__':
    main()
