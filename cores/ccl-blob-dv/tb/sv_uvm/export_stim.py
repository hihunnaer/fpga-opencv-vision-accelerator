"""Export the stimulus / expected files read by the SV-UVM replay environment (runs in the cloud; the xsim
side is NOT RUN). stim.txt: 'W H MIN_AREA' then W*H pixel values (MASK_MODE=1); expect.txt: per frame
'nblobs labels_used overflow' then nblobs lines of 7 ints, from golden/ccl_model.py (MAX_LABELS=256)."""
import os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
from golden import ccl_model as M, stimgen as G
import numpy as np
out = os.path.join(ROOT, "build", "sv_uvm"); os.makedirs(out, exist_ok=True)
rng = np.random.default_rng(42); names = list(G.SHAPES)
with open(os.path.join(out, "stim.txt"), "w") as fs, open(os.path.join(out, "expect.txt"), "w") as fe:
    for i in range(200):
        h, w = int(rng.integers(1, 33)), int(rng.integers(1, 33))
        m = G.shape(names[i % len(names)], h, w, 4242 + i); ma = int(i % 4 == 0)
        fs.write(f"{w} {h} {ma}\n" + " ".join(map(str, m.ravel().tolist())) + "\n")
        r = M.ccl_stream(m, max_labels=256, min_area=ma)
        fe.write(f"{len(r['blobs'])} {r['labels_used']} {int(r['overflow'])}\n")
        for b in r["blobs"]:
            fe.write(" ".join(map(str, b)) + "\n")
print("wrote", out)
