#!/usr/bin/env python3
"""CSI-2 formal checks (v2.0): G1 ECC SEC-DED, G4 async FIFO, G5 CRC equivalence + aligner.

Proofs (all must PASS):
  csi2_ecc        every 1-bit error in the 30 header bits corrected, every 2-bit error detected,
                  for every 24-bit header (abc pdr on the bit-blasted combinational model)
  csi2_ecc_vcx    v2.6 VCX mode: SEC-DED over the 32 header bits with the INFERRED (unverified)
                  D24 / D25 columns; behaviour if the real assignment is swapped
  csi2_crc_nb1/2/4 parallel CRC (8/16/32 bit per clock) == bit-serial definition, all inputs
  csi2_aligner    every bit phase 0..7, 1..3 HS-zero bytes: lock + exact byte stream (BMC 30)
  csi2_afifo_prove / _bmc  two free clocks: gray pointers change <= 1 bit per step, occupancy in
                  0..2^AW (no overflow / underflow), synchronized pointers never ahead
Mutants (each must make its proof FAIL, i.e. the proof is not vacuous): wrong ECC equation,
ECC-bit errors not treated as correctable, wrong CRC polynomial bit, CRC byte count off by one,
wrong sync byte, aligner off-by-one bit, FIFO full flag never set, binary
(non-gray) write pointer.
Gate 'csi2_formal'.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
from gate import write_gate  # noqa: E402

SBY = os.path.join(ROOT, "tools", "sby", "bin", "sby")
FD = os.path.join(ROOT, "formal")
OUT = os.path.join(ROOT, "build", "formal_csi2")
PROOFS = [("csi2_ecc", None), ("csi2_ecc_vcx", None), ("csi2_crc", "nb1"), ("csi2_crc", "nb2"), ("csi2_crc", "nb4"),
          ("csi2_aligner", None), ("csi2_afifo", "prove"), ("csi2_afifo", "bmc")]
MUTANTS = [
    ("ecc_equation", "csi2_ecc", None, "csi2_ecc.sv", "assign ecc_calc[2] = h[0]^h[2]", "assign ecc_calc[2] = h[1]^h[2]"),
    ("ecc_ecc_bit", "csi2_ecc", None, "csi2_ecc.sv", "(s == 6'd1) || ", ""),
    # v2.6 VCX mode: columns swapped in the encoder half only; the default mode reacting to vx
    ("vcx_columns", "csi2_ecc_vcx", None, "csi2_ecc.sv", "assign x24 = vcx_en & vx[0];", "assign x24 = vcx_en & vx[1];"),
    ("vcx_leak", "csi2_ecc", None, "csi2_ecc.sv", "assign x24 = vcx_en & vx[0];", "assign x24 = vx[0];"),
    ("crc_poly", "csi2_crc", "nb4", "csi2_crc.sv", "16'h8408", "16'h8409"),
    ("crc_count", "csi2_crc", "nb2", "csi2_crc.sv", "if (m < kk)", "if (m <= kk)"),
    ("aligner_sync", "csi2_aligner", None, "csi2_aligner.sv", "8'hB8", "8'hB9"),
    ("aligner_offset", "csi2_aligner", None, "csi2_aligner.sv", "dout  <= win[{1'b0, off} +: 8];",
     "dout  <= win[{1'b0, off} + 4'd1 +: 8];"),
    # (a full flag stuck at 1 would only stop the writer: a liveness bug, outside these safety
    # properties - progress is covered by the dual-clock simulations; this mutant can overflow)
    ("afifo_full_never", "csi2_afifo", "prove", "csi2_afifo.sv",
     "assign w_full = (wgray == {~wq2[AW:AW-1], wq2[AW-2:0]});", "assign w_full = 1'b0;"),
    ("afifo_binary_ptr", "csi2_afifo", "prove", "csi2_afifo.sv", "wgray <= b2g(wbin_n);", "wgray <= wbin_n;"),
]


def run_sby(sby_path, task, workdir):
    shutil.rmtree(workdir, ignore_errors=True)
    args = [SBY, "-f", "-d", workdir, sby_path] + ([task] if task else [])
    t0 = time.time()
    p = subprocess.run(args, capture_output=True, text=True, cwd=os.path.dirname(sby_path), timeout=3600)
    m = re.findall(r"DONE \((\w+)", p.stdout)
    return (m[-1] if m else "ERROR"), round(time.time() - t0, 1)


def mutant(spec):
    name, target, task, rtl, old, new = spec
    d = os.path.join(OUT, "mut", name)
    os.makedirs(d, exist_ok=True)
    src = open(os.path.join(ROOT, "rtl", rtl)).read()
    assert src.count(old) >= 1, (name, old)
    open(os.path.join(d, rtl), "w").write(src.replace(old, new, 1))
    sby = open(os.path.join(FD, target + ".sby")).read()
    sby = sby.replace(f"../rtl/{rtl}", os.path.join(d, rtl)).replace("aigsmt z3", "aigsmt none")
    for f in os.listdir(FD):
        if f.endswith("_props.sv"):
            sby = sby.replace(f"\n{f}\n", f"\n{os.path.join(FD, f)}\n")
    sp = os.path.join(d, target + ".sby")
    open(sp, "w").write(sby)
    st, sec = run_sby(sp, task, os.path.join(d, "work"))
    return name, st, sec


def main():
    os.makedirs(OUT, exist_ok=True)
    res = {}
    with ThreadPoolExecutor(2) as ex:
        futs = {ex.submit(run_sby, os.path.join(FD, t + ".sby"), task,
                          os.path.join(OUT, t + (f"_{task}" if task else ""))): (t, task) for t, task in PROOFS}
        for f, (t, task) in futs.items():
            st, sec = f.result()
            res[t + (f"_{task}" if task else "")] = dict(status=st, seconds=sec)
        muts = {}
        for name, st, sec in ex.map(mutant, MUTANTS):
            muts[name] = dict(status=st, seconds=sec, killed=(st == "FAIL"))
    proofs_ok = all(v["status"] == "PASS" for v in res.values())
    killed = sum(v["killed"] for v in muts.values())
    passed = proofs_ok and killed == len(MUTANTS)
    for k, v in {**res, **muts}.items():
        print(f"[formal] {k:<22} {v['status']:<6} {v['seconds']} s")
    write_gate("csi2_formal", passed, dict(proofs=res, mutants=muts),
               f"{sum(v['status'] == 'PASS' for v in res.values())}/{len(res)} proofs PASS (ECC SEC-DED all headers, VCX mode as built with "
               f"INFERRED D24 / D25 columns (wire format UNVERIFIED), "
               f"CRC 8/16/32-bit == serial, aligner every bit phase, async FIFO two free clocks); "
               f"{killed}/{len(MUTANTS)} mutants killed")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
