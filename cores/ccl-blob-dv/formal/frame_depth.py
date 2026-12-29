"""Worst-case cycle length of one complete frame (pixels + stalls + last-pixel union/flush + EOF scan + marker)
for the formal build, from golden/ccl_model.py's exact cycle model, with i_valid=1 and r_ready=1.

Timeline from the reset cycle (cycle 0, rst=1):
  cycle 1                      first pixel accepted
  + (W*H - 1) + stall_cycles   last pixel accepted          (stall_cycles = spec 3.4)
  + post                       union (C_UNION) / flush (C_FLUSH) of the last pixel
  + 1                          S_SCAN (scanner start)
  + 2*n_labels + 5*blobs       scanner CHK+DEC per label, 5 EMIT beats per blob
  + 2                          M0, M1 (marker accepted on M1)
  + 2                          scanner done -> core frame_done
Every r_ready=0 cycle while r_valid adds one cycle. Usage: frame_depth.py [W] [H] [max_labels]
"""
import itertools, os, sys
import numpy as np
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from golden import ccl_model as M


def frame_cycles(m, max_labels):
    r = M.ccl_stream(m, max_labels=max_labels, min_area=0)
    H, W = m.shape
    # union / flush of the last pixel (not counted in stall_cycles): recompute from the trace
    t = M.ccl_stream(m, max_labels=max_labels, min_area=0, collect_trace=True)["trace"]
    last_union = any(e[0] == "union" and e[1] == W - 1 and e[2] == H - 1 for e in t)
    post = (M.C_UNION if last_union else 0) + (M.C_FLUSH if _run_at_end(m[H - 1]) else 0)
    nb = len(r["blobs"]) if not r["overflow"] else 0
    n = r["labels_used"]
    accept_last = 1 + (W * H - 1) + r["stall_cycles"]
    marker = accept_last + post + 1 + 2 * n + 5 * nb + 2
    return marker, marker + 2, r


def _run_at_end(row):
    # flush at the last pixel: labelled pixel at EOL, or a run ended by a background last pixel
    W = len(row)
    if row[W - 1]:
        return True
    return W >= 2 and bool(row[W - 2])


def main():
    W = int(sys.argv[1]) if len(sys.argv) > 1 else 4
    H = int(sys.argv[2]) if len(sys.argv) > 2 else 4
    ml = int(sys.argv[3]) if len(sys.argv) > 3 else 16
    best = (0, None)
    for bits in itertools.product([0, 1], repeat=W * H):
        m = np.array(bits, dtype=np.uint8).reshape(H, W)
        mk, done, r = frame_cycles(m, ml)
        if mk > best[0]:
            best = (mk, m, done, r)
    mk, m, done, r = best
    print(f"W={W} H={H} MAX_LABELS={ml}: worst-case marker accept at cycle {mk} (frame_done at {done}) "
          f"stall_cycles={r['stall_cycles']} labels={r['labels_used']} blobs={len(r['blobs'])}")
    for row in m:
        print("  " + "".join("#" if v else "." for v in row))
    print(f"BMC depth (steps) needed for one complete worst-case frame incl. marker: {mk + 1}")


if __name__ == "__main__":
    main()
