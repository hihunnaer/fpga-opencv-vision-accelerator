#!/usr/bin/env python3
"""Sanity mutants of the hist_unit4 conservation proof (task kind4): each hazard mutant of rtl/hist_unit4.sv
(H1 / H2 forwarding off, bank id dropped from the H1 / H2 compare, H5 drain check off) must be refuted: a BMC
of the same properties + invariants (task bmc4 at depth 16) must FAIL with a counterexample, so the kind4 proof
is not vacuous (k-induction alone only reports UNKNOWN for a broken design: its base case is 2 steps). Merges key "hist_unit4_mutants" into reports/json/formal.json (part of
`make formal_hist`)."""
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SBY = ROOT / "tools" / "sby" / "bin" / "sby"
MUTS = {
    "h1_off": ("assign h1     = w1_v && (w1_bk == s2_bk) && (w1_bin == s2_bin);", "assign h1     = 1'b0;"),
    "h2_off": ("assign h2     = w2_v && (w2_bk == s2_bk) && (w2_bin == s2_bin);", "assign h2     = 1'b0;"),
    "h1_no_bank": ("assign h1     = w1_v && (w1_bk == s2_bk) && (w1_bin == s2_bin);",
                   "assign h1     = w1_v && (w1_bin == s2_bin);"),
    "h2_no_bank": ("assign h2     = w2_v && (w2_bk == s2_bk) && (w2_bin == s2_bin);",
                   "assign h2     = w2_v && (w2_bin == s2_bin);"),
    "no_drain": ("assign drain_ok = !(s1_v && (s1_bk != act)) && !(s2_v && (s2_bk != act));", "assign drain_ok = 1'b1;"),
}


def main():
    env = dict(os.environ)
    env["PATH"] = os.pathsep.join(x for x in env["PATH"].split(os.pathsep) if ".venv" not in x)
    res = {}
    for n, (a, b) in MUTS.items():
        d = ROOT / "build" / "hist4_mut" / n
        shutil.rmtree(d, ignore_errors=True)
        (d / "rtl").mkdir(parents=True)
        (d / "formal").mkdir()
        src = (ROOT / "rtl" / "hist_unit4.sv").read_text()
        assert src.count(a) == 1, n
        (d / "rtl" / "hist_unit4.sv").write_text(src.replace(a, b))
        shutil.copy(ROOT / "rtl" / "hist_unit.sv", d / "rtl" / "hist_unit.sv")
        for f in ("hist_conservation_fv.sv", "hist_unit_fv.svh", "hist_unit4_fv.svh"):
            shutil.copy(HERE / f, d / "formal" / f)
        (d / "formal" / "hist_conservation.sby").write_text(
            (HERE / "hist_conservation.sby").read_text().replace("bmc4: depth 30", "bmc4: depth 16"))
        t0 = time.time()
        p = subprocess.run([str(SBY), "-f", "hist_conservation.sby", "bmc4"], cwd=d / "formal", env=env,
                           capture_output=True, text=True, timeout=900)
        m = re.search(r"DONE \((\w+)", p.stdout)
        st = m.group(1) if m else "ERROR"
        res[n] = dict(status=st, killed=st == "FAIL", wall_s=round(time.time() - t0, 1))
        print(f"hist_unit4 mutant {n}: bmc4 (depth 16) {st}", flush=True)
    ok = all(v["killed"] for v in res.values())
    jf = ROOT / "reports" / "json" / "formal.json"
    data = json.loads(jf.read_text()) if jf.exists() else {}
    data["hist_unit4_mutants"] = dict(mutants=res, killed=sum(v["killed"] for v in res.values()), total=len(res),
                                      required_ok=ok, generated_unix=time.time())
    jf.write_text(json.dumps(data, indent=1) + "\n")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
