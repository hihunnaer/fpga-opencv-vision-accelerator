#!/usr/bin/env python3
"""Summarise the formal runs made by `make formal` (proofs must PASS, mutants must FAIL)."""
import glob, json, os, sys
b, out = sys.argv[1], sys.argv[2]


def st(d):
    try:
        return open(os.path.join(d, "status")).read().split()[0]
    except OSError:
        return "NO STATUS"


rep = {"proofs": {
    "candmux (m_axis_cand AXI4-Stream stability)": st(os.path.join(b, "formal", "candmux")),
    "fbuf (ping-pong side safety)": st(os.path.join(b, "tracer", "formal", "fbuf")),
    "tracer (address range, fbuf assumptions)": st(os.path.join(b, "tracer", "formal", "tracer")),
}, "mutants_must_fail": {}}
for d in sorted(glob.glob(os.path.join(b, "tracer", "formal_mut", "*", "run"))):
    rep["mutants_must_fail"][os.path.basename(os.path.dirname(d))] = st(d)
rep["pass"] = all(v == "PASS" for v in rep["proofs"].values()) and \
    len(rep["mutants_must_fail"]) > 0 and all(v == "FAIL" for v in rep["mutants_must_fail"].values())
json.dump(rep, open(out, "w"), indent=1)
print(json.dumps(rep, indent=1))
sys.exit(0 if rep["pass"] else 1)
