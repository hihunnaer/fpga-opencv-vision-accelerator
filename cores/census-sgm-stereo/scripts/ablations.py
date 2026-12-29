"""Model-only ablations for docs/design-decisions.md (NumPy, same integer semantics as the golden).

* 8-path SGM (adds right->left and the three bottom paths; needs a second, reverse pass)
* census 7x7 (48-bit codes) vs 5x5
* D = 32 vs 64, PATHS 3 vs 4
Writes reports/ablations.json.
"""
import json
import os
import sys

import numpy as np

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
from golden.sgm_ref import census5, cost_volume, path_cost, load_motorcycle, sgm  # noqa: E402


def census7(img):
    im = np.asarray(img).astype(np.int64)
    h, w = im.shape
    p = np.pad(im, 3, mode="edge")
    code = np.zeros((h, w), dtype=np.uint64)
    for dy in range(-3, 4):
        for dx in range(-3, 4):
            if dy == 0 and dx == 0:
                continue
            nb = p[3 + dy:3 + dy + h, 3 + dx:3 + dx + w]
            code = (code << np.uint64(1)) | (nb < im).astype(np.uint64)
    return code


def cost7(cl, cr, D):
    h, w = cl.shape
    C = np.full((h, w, D), 48, dtype=np.int64)
    for d in range(D):
        x = np.bitwise_xor(cl[:, d:], cr[:, :w - d])
        C[:, d:, d] = np.bitwise_count(x).astype(np.int64)
    return C


def flip_paths(C, P1, P2):
    """Reverse-direction paths via flips: R (right->left), B, BL, BR."""
    out = {}
    Cf = C[:, ::-1]                              # right->left == H on the mirrored image
    out["R"] = path_cost(Cf, P1, P2, "H")[:, ::-1]
    Cv = C[::-1]                                 # bottom->top == T on the vertically flipped image
    out["B"] = path_cost(Cv, P1, P2, "T")[::-1]
    out["BL"] = path_cost(Cv, P1, P2, "TL")[::-1]   # q = (x-1, y+1)
    out["BR"] = path_cost(Cv, P1, P2, "TR")[::-1]   # q = (x+1, y+1)
    return out


def bad2(d, gt, D=64):
    H, W = gt.shape
    X = np.arange(W)[None, :].repeat(H, 0)
    mask = np.isfinite(gt) & (X >= 64)
    d = d.astype(np.float64)
    d[:, :D] = 255
    return round(100 * ((np.abs(d - gt) > 2) | (d == 255))[mask].mean(), 2)


def main():
    gl, gr, gt, _, _ = load_motorcycle()
    D, P1, P2 = 64, 4, 24
    res = {}
    C = cost_volume(census5(gl), census5(gr), D)
    L4 = {n: path_cost(C, P1, P2, n) for n in ("H", "TL", "T", "TR")}
    S4 = sum(L4.values())
    res["census5_4path"] = bad2(np.argmin(S4, -1), gt)
    S8 = S4 + sum(flip_paths(C, P1, P2).values())
    res["census5_8path"] = bad2(np.argmin(S8, -1), gt)
    res["census5_8path_maxS"] = int(S8.max())
    c7l, c7r = census7(gl), census7(gr)
    C7 = cost7(c7l, c7r, D)
    for (p1, p2) in [(4, 24), (8, 48)]:
        S7 = sum(path_cost(C7, p1, p2, n) for n in ("H", "TL", "T", "TR"))
        res[f"census7_4path_P{p1}_{p2}"] = bad2(np.argmin(S7, -1), gt)
        res[f"census7_4path_P{p1}_{p2}_maxL_bits"] = int(np.ceil(np.log2(48 + p2 + 1)))
    res["census7_cost_note"] = "48-bit codes: 2x census registers/line-buffer compare logic, 48-input popcount per d (vs 24), 6->7 bit L"
    res["d32_4path"] = bad2(sgm(gl, gr, D=32, P1=P1, P2=P2, paths=4, invalidate_left=False), gt, D=32)
    res["d32_4path_note"] = "GT reaches 59.9 px, so D=32 cannot represent the near disparities"
    res["d64_3path"] = bad2(sgm(gl, gr, D=64, P1=P1, P2=P2, paths=3, invalidate_left=False), gt)
    res["memory_8path_bits_741x500"] = int(741 * 500 * 64 * 8)
    json.dump(res, open(os.path.join(ROOT, "reports", "ablations.json"), "w"), indent=1)
    print(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()
