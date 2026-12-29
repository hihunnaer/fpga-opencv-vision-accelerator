"""Run every model-zoo program (golden/model_zoo.py) through the Verilator harness and compare
the RTL logits DIRECTLY with TFLite BUILTIN_REF. Writes reports/model_zoo.md and
reports/model_zoo.json. Exit 1 on any mismatch or failed run."""
import json
import os
import subprocess
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VAR = os.environ.get("NPU_VARIANT", "A")
SIM = os.environ.get("NPU_SIM", os.path.join(ROOT, "build", "verilator" + ("_b" if VAR == "B" else ""), "npu_sim"))
zoo = json.load(open(os.path.join(ROOT, "build", "zoo", "zoo.json")))
rows = []
ok = True
for i, m in enumerate(zoo["models"]):
    d = os.path.join(ROOT, "build", "zoo", m["name"])
    rj = os.path.join(d, "rtl_result.json")
    r = subprocess.run([SIM, "--prog", os.path.join(d, "prog"), "--seed", str(11 + i), "--readback", "10",
                        "--result-json", rj, "--quiet"], capture_output=True, text=True)
    res = json.load(open(rj))["prog"] if os.path.exists(rj) else {}
    ref = np.load(os.path.join(d, "ref.npy"))
    out = np.fromfile(os.path.join(d, "prog_rtl_out.bin"), np.int8).reshape(ref.shape[0], -1).astype(np.int64)
    bad = int(np.count_nonzero(out[:, 1:] != ref)) + int(np.count_nonzero(out[:, 0] != ref.argmax(1)))
    row = dict(m, rtl_exit=r.returncode, rtl_vs_ref_mismatch=bad, rtl_vs_intref=res.get("logit_mismatch"),
               readback_layers=res.get("readback_layers"), readback_mismatch=res.get("readback_mismatch"),
               perf_mismatch=res.get("perf_mismatch"), cycles=res.get("perf_total"))
    good = (r.returncode == 0 and bad == 0 and res.get("perf_mismatch") == 0 and res.get("readback_mismatch") == 0
            and m["intref_vs_ref"] == 0 and m["inter_mismatch"] == 0 and m["tiled_vs_intref"] == 0)
    ok &= good
    rows.append(row)
    print(m["name"], "PASS" if good else "FAIL", m["arch"], f"rtl_vs_ref={bad}", flush=True)
json.dump(dict(variant=VAR, models=rows, refused=zoo["refused"], all_pass=ok),
          open(os.path.join(ROOT, "reports", "model_zoo.json"), "w"), indent=1)
with open(os.path.join(ROOT, "reports", "model_zoo.md"), "w") as f:
    f.write(f"# Random-architecture model zoo: RTL (array Variant {VAR}) vs TFLite BUILTIN_REF\n\n")
    f.write("Random untrained CNNs inside the frozen op set, converted with the same TFLite settings as the\n"
            "trained nets, 200 random full-range images each (golden/model_zoo.py, scripts/zoo_rtl.py).\n\n")
    f.write("| model | architecture | classes | logits | int_ref vs REF | intermediates (mismatch) | RTL vs REF | readback layers | PERF == model | rs range | max abs bias | cycles |\n")
    f.write("|---|---|---|---|---|---|---|---|---|---|---|---|\n")
    for r in rows:
        f.write(f"| {r['name']} | `{r['arch']}` | {r['classes']} | {r['logits']} | {r['intref_vs_ref']} | "
                f"{r['inter_tensors']} ({r['inter_mismatch']}) | {r['rtl_vs_ref_mismatch']} | {r['readback_layers']} "
                f"({r['readback_mismatch']} bad) | {'yes' if r['perf_mismatch'] == 0 else 'NO'} | {r['rs_range']} | "
                f"{r['max_abs_bias']:,} | {r['cycles']} |\n")
    f.write(f"\nRefused by the compiler (by design, reported not hidden): {len(zoo['refused'])}\n\n")
    for r in zoo["refused"]:
        f.write(f"* {r['name']} `{r['arch']}`: {r['reason']}\n")
print("ZOO ALL PASS" if ok else "ZOO FAIL")
sys.exit(0 if ok else 1)
