"""Unit regression of cca_core alone vs golden/ccl_model.py: exact blob order, labels_used, overflow,
STALL_CYCLES. Usage: run_core.py [nframes] [seed] [max_labels]"""
import os, subprocess, sys
import numpy as np
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
from golden import ccl_model as M, stimgen as G

def build(max_labels, max_w):
    md = f"{ROOT}/build/core_{max_labels}_{max_w}"
    if not os.path.exists(f"{md}/Vcca_core"):
        subprocess.check_call(["verilator", "--cc", "--exe", "--build", "-O3", "--x-assign", "fast", "-Wno-fatal",
            "-Wno-lint", "--Mdir", md, "--top-module", "cca_core", f"-GMAX_LABELS={max_labels}", f"-GMAX_W={max_w}",
            f"{ROOT}/rtl/sdp_ram.sv", f"{ROOT}/rtl/eof_scanner.sv", f"{ROOT}/rtl/cca_core.sv",
            f"{ROOT}/tb/core/core_tb.cpp", "-o", "Vcca_core"], stdout=subprocess.DEVNULL)
    return f"{md}/Vcca_core"

def main():
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 300
    seed = int(sys.argv[2]) if len(sys.argv) > 2 else 1
    ml = int(sys.argv[3]) if len(sys.argv) > 3 else 256
    exe = build(ml, 64)
    rng = np.random.default_rng(seed)
    frames = []
    names = list(G.SHAPES)
    for i in range(n):
        h, w = int(rng.integers(1, 65)), int(rng.integers(1, 65))
        if i % 7 == 0: h, w = int(rng.integers(1, 5)), int(rng.integers(1, 5))
        m = G.shape(names[i % len(names)], h, w, seed * 100000 + i)
        ma = int(rng.integers(0, 6)) if i % 3 == 0 else 0
        frames.append((m, ma))
    inp = f"{ROOT}/build/core_in_{seed}.txt"; out = f"{ROOT}/build/core_out_{seed}.txt"
    with open(inp, "w") as f:
        for m, ma in frames:
            h, w = m.shape
            f.write(f"{w} {h} {ma} -1\n" + "".join(map(str, m.ravel().tolist())) + "\n")
    subprocess.check_call([exe, inp, out, str(seed)])
    res = []; cur = None
    for line in open(out):
        p = line.split()
        if p[0] == "F":
            cur = {"fid": int(p[1]), "bc": int(p[2]), "lu": int(p[3]), "ovf": int(p[4]), "ab": int(p[5]), "stall": int(p[6]), "blobs": []}
            res.append(cur)
        else:
            cur["blobs"].append(tuple(int(v) for v in p[1:]))
    bad = 0; stall_bad = 0
    for i, ((m, ma), r) in enumerate(zip(frames, res)):
        e = M.ccl_stream(m, max_labels=ml, min_area=ma)
        ok = (r["blobs"] == [tuple(b) for b in e["blobs"]] and r["lu"] == e["labels_used"] and r["ovf"] == int(e["overflow"])
              and r["bc"] == len(e["blobs"]) and r["fid"] == i % 256)
        if not ok:
            bad += 1
            if bad < 4: print("MISMATCH frame", i, m.shape, r, {k: e[k] for k in ("labels_used", "overflow")}, e["blobs"][:5])
        if r["stall"] != e["stall_cycles"]:
            stall_bad += 1
            if stall_bad < 4: print("STALL MISMATCH frame", i, m.shape, r["stall"], e["stall_cycles"])
    print(f"core unit: frames={len(res)} mismatches={bad} stall_mismatches={stall_bad}")
    return 1 if (bad or stall_bad or len(res) != n) else 0

if __name__ == "__main__":
    sys.exit(main())
