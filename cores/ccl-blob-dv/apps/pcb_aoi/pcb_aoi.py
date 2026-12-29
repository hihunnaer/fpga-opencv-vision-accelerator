"""PCB AOI hardware back end demo (stretch item).

Story: a classical reference-comparison PCB inspection flow (the author's separate pcb-aoi project uses OpenCV for
this; no code from it is used here, everything below is a small clean re-implementation on synthetic boards).

    reference board image ─┐
                           ├─ |test - ref| ──► ccl_top (THRESH -> 3x3 opening -> union-find CCL -> MIN_AREA)
    test board image ──────┘                         │  AXI4-Stream blob records (bbox, area, sum_x, sum_y)
                                                     ▼
                                     software: classify each box into 7 defect types

Claims checked by this script (exit status nonzero if any fails):
  1. RTL blob list (Verilator product build, SVA on, random TVALID gaps / TREADY back-pressure) equals the
     Python/OpenCV flow (cv2.threshold -> cv2.morphologyEx(MORPH_OPEN) -> cv2.connectedComponentsWithStats
     -> area filter) exactly: every box, area and centroid sum, on every board.
  2. Every injected defect is found by exactly one RTL box, no box is a false alarm, and the software
     classifier on the RTL boxes names the injected type (7 types).
The image registration step of a real AOI flow is out of scope: reference and test are pixel-aligned, but each has
its own sensor noise and blur so the difference image is not trivially binary.

Outputs: reports/pcb_aoi.json, docs/img/pcb_aoi.png, docs/img/pcb_aoi.gif
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time

import cv2
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tb", "verilator"))
from golden import ccl_model as M  # noqa: E402
import vlio  # noqa: E402

HARNESS = os.path.join(ROOT, "build", "vl_product_sva", "harness")
TYPES = ["missing_hole", "mouse_bite", "open_circuit", "short", "spur", "spurious_copper", "pinhole"]
CFG = dict(thresh=70, polarity=0, mask_mode=0, morph_en=1, min_area=8)   # register values written to ccl_top
SUBSTRATE, COPPER, HOLE = 45, 190, 12

# ----------------------------------------------------------------------------------------------------------------
# synthetic board


def make_board(seed, h=480, w=640):
    """Returns dict(copper, hole) boolean masks of the golden board plus the geometry used for defect placement."""
    r = np.random.default_rng(seed)
    cu = np.zeros((h, w), bool)
    hole = np.zeros((h, w), bool)
    htr, vtr, pads = [], [], []
    # copper pour (ground plane) in one corner region
    py0, px0 = int(r.integers(h - 150, h - 110)), int(r.integers(w - 230, w - 170))
    pour = (py0, px0, h - 20, w - 20)
    cu[py0:h - 20, px0:w - 20] = True
    # horizontal traces in rows, vertical traces in columns, avoiding the pour
    y = 30
    while y < py0 - 30:
        tw = int(r.integers(6, 9))
        x0 = int(r.integers(20, 120)); x1 = int(r.integers(w - 140, w - 30))
        cu[y:y + tw, x0:x1] = True
        htr.append((y, x0, x1, tw))
        pads += [(y + tw // 2, x0), (y + tw // 2, x1)]
        y += int(r.integers(34, 46))
    x = 40
    while x < px0 - 40:
        tw = int(r.integers(6, 9))
        y0 = py0 - 10 + int(r.integers(-4, 4)); y1 = h - 25
        cu[y0:y1, x:x + tw] = True
        vtr.append((x, y0, y1, tw))
        pads.append((y1, x + tw // 2))
        x += int(r.integers(60, 90))
    yy, xx = np.mgrid[0:h, 0:w]
    for (cy, cx) in pads:
        rad = int(r.integers(8, 11))
        cu |= (yy - cy) ** 2 + (xx - cx) ** 2 <= rad * rad
        hole |= (yy - cy) ** 2 + (xx - cx) ** 2 <= 3 * 3 + 2
    return dict(copper=cu, hole=hole, htr=htr, vtr=vtr, pads=pads, pour=pour, h=h, w=w)


def bright(b):
    return b["copper"] & ~b["hole"]


def render(copper, hole, rng):
    img = np.full(copper.shape, SUBSTRATE, np.float32)
    img[copper] = COPPER
    img[hole] = HOLE
    img = cv2.GaussianBlur(img, (3, 3), 0.8)
    img += rng.normal(0, 5.0, img.shape)
    img += np.linspace(-6, 6, img.shape[1])[None, :]           # mild illumination gradient
    return np.clip(np.rint(img), 0, 255).astype(np.uint8)


def disk(h, w, cy, cx, rad):
    yy, xx = np.mgrid[0:h, 0:w]
    return (yy - cy) ** 2 + (xx - cx) ** 2 <= rad * rad


def inject(board, types, seed):
    """Applies one defect per entry of `types` to a copy of the board; returns (test board, ground truth list).
    Defects are kept >= 30 px apart so each one is a separate inspection region."""
    r = np.random.default_rng(seed)
    h, w = board["h"], board["w"]
    cu = board["copper"].copy(); ho = board["hole"].copy()
    used = []
    gt = []

    def free(cy, cx):
        return all(abs(cy - y) > 34 or abs(cx - x) > 34 for (y, x) in used) and 14 < cy < h - 14 and 14 < cx < w - 14

    def subst_clear(cy, cx, rad):
        y0, y1, x0, x1 = max(0, cy - rad), min(h, cy + rad + 1), max(0, cx - rad), min(w, cx + rad + 1)
        return not board["copper"][y0:y1, x0:x1].any()

    for t in types:
        for _attempt in range(500):
            before_b = cu & ~ho
            before_cu, before_ho = cu.copy(), ho.copy()
            if t == "missing_hole":
                cy, cx = board["pads"][int(r.integers(len(board["pads"])))]
                if not free(cy, cx) or not ho[cy, cx]:
                    continue
                ho &= ~disk(h, w, cy, cx, 4)
            elif t in ("mouse_bite", "open_circuit", "spur", "short"):
                if t == "short":
                    if len(board["htr"]) < 2:
                        break
                    i = int(r.integers(len(board["htr"]) - 1))
                    (ya, xa0, xa1, twa), (yb, xb0, xb1, twb) = board["htr"][i], board["htr"][i + 1]
                    lo, hi = max(xa0, xb0) + 25, min(xa1, xb1) - 25
                    if hi <= lo:
                        continue
                    cx = int(r.integers(lo, hi)); cy = (ya + twa + yb) // 2
                    if not free(cy, cx):
                        continue
                    bw = int(r.integers(4, 7))
                    cu[ya + twa:yb, cx:cx + bw] = True
                else:
                    y, x0, x1, tw = board["htr"][int(r.integers(len(board["htr"])))]
                    cx = int(r.integers(x0 + 30, x1 - 30))
                    up = bool(r.integers(2))
                    edge = y if up else y + tw - 1
                    cy = edge
                    if not free(cy, cx):
                        continue
                    if t == "mouse_bite":       # notch depth <= trace width - 3, so the trace stays connected
                        cu &= ~disk(h, w, edge, cx, min(int(r.integers(4, 6)), tw - 3))
                    elif t == "open_circuit":
                        cu[y:y + tw, cx:cx + int(r.integers(5, 8))] = False
                    else:  # spur: protrusion width 4-5, length 8-14 into the substrate
                        L = int(r.integers(8, 15)); sw = int(r.integers(4, 6))
                        ys = slice(y - L, y) if up else slice(y + tw, y + tw + L)
                        if (cu[ys, cx - 3:cx + sw + 3]).any():
                            continue
                        cu[ys, cx:cx + sw] = True
                        cy = y - L // 2 if up else y + tw + L // 2
            elif t == "spurious_copper":
                cy, cx = int(r.integers(20, h - 20)), int(r.integers(20, w - 20))
                rad = int(r.integers(3, 6))
                if not free(cy, cx) or not subst_clear(cy, cx, rad + 8):
                    continue
                cu |= disk(h, w, cy, cx, rad)
            elif t == "pinhole":
                py0, px0, py1, px1 = board["pour"]
                cy, cx = int(r.integers(py0 + 12, py1 - 12)), int(r.integers(px0 + 12, px1 - 12))
                if not free(cy, cx):
                    continue
                cu &= ~disk(h, w, cy, cx, int(r.integers(2, 4)))
            ch = (cu & ~ho) ^ before_b
            if not ch.any():
                continue
            if t in ("mouse_bite", "open_circuit"):
                # ground truth must be what the name says: a mouse bite keeps the trace connected, an open splits it
                y0c, y1c, x0c, x1c = max(0, cy - 20), min(h, cy + 21), max(0, cx - 20), min(w, cx + 21)
                nb = cv2.connectedComponents(before_b[y0c:y1c, x0c:x1c].astype(np.uint8), connectivity=8)[0]
                na = cv2.connectedComponents((cu & ~ho)[y0c:y1c, x0c:x1c].astype(np.uint8), connectivity=8)[0]
                if (na > nb) != (t == "open_circuit"):
                    cu = before_cu; ho = before_ho
                    continue
            ys, xs = np.nonzero(ch)
            gt.append(dict(type=t, bbox=(int(xs.min()), int(ys.min()), int(xs.max() - xs.min() + 1),
                                         int(ys.max() - ys.min() + 1))))
            used.append((cy, cx))
            break
        else:
            raise RuntimeError(f"could not place {t}")
    return dict(board, copper=cu, hole=ho), gt


# ----------------------------------------------------------------------------------------------------------------
# software flow (independent of the RTL and of golden/ccl_model.py)


def python_flow(diff):
    _, m = cv2.threshold(diff, CFG["thresh"], 1, cv2.THRESH_BINARY)          # pixel > thresh
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    return m, M.opencv_blobs(m, CFG["min_area"])


def classify(box, ref_b, test_b, ref_hole, test_hole):
    """Defect type from the reference/test copper inside an RTL box (software post-processing)."""
    x, y, w, h = box[:4]
    H, W = ref_b.shape
    m = 6
    y0, y1, x0, x1 = max(0, y - m), min(H, y + h + m), max(0, x - m), min(W, x + w + m)
    rb, tb = ref_b[y0:y1, x0:x1], test_b[y0:y1, x0:x1]
    added, removed = tb & ~rb, rb & ~tb
    if added.sum() >= removed.sum():
        if (ref_hole[y0:y1, x0:x1] & ~test_hole[y0:y1, x0:x1]).sum() >= added.sum() // 2:
            return "missing_hole"
        n, lab = cv2.connectedComponents(rb.astype(np.uint8), connectivity=8)
        touch = cv2.dilate(added.astype(np.uint8), np.ones((3, 3), np.uint8)).astype(bool)
        k = len(set(np.unique(lab[touch & rb])) - {0})
        return ["spurious_copper", "spur"][k] if k < 2 else "short"
    ring = cv2.dilate(removed.astype(np.uint8), np.ones((3, 3), np.uint8)).astype(bool) & ~removed
    if not (ring & ~rb).any():
        return "pinhole"
    nr = cv2.connectedComponents(rb.astype(np.uint8), connectivity=8)[0]
    nt = cv2.connectedComponents(tb.astype(np.uint8), connectivity=8)[0]
    return "open_circuit" if nt > nr else "mouse_bite"


def overlaps(a, b):
    ax, ay, aw, ah = a[:4]; bx, by, bw, bh = b[:4]
    return ax < bx + bw and bx < ax + aw and ay < by + bh and by < ay + ah


# ----------------------------------------------------------------------------------------------------------------


def build_set(n_boards, seed0):
    boards = []
    for i in range(n_boards):
        seed = seed0 + i
        r = np.random.default_rng(10_000 + seed)
        k = int(r.integers(4, 8))
        types = [TYPES[(i + j) % 7] for j in range(k)]        # every type appears, rotating
        ref = make_board(seed)
        test, gt = inject(ref, types, 20_000 + seed)
        ref_img = render(ref["copper"], ref["hole"], np.random.default_rng(30_000 + seed))
        test_img = render(test["copper"], test["hole"], np.random.default_rng(40_000 + seed))
        diff = cv2.absdiff(test_img, ref_img)
        boards.append(dict(seed=seed, ref=ref, test=test, gt=gt, ref_img=ref_img, test_img=test_img, diff=diff))
    return boards


def color(img_board):
    """Pseudo-colour rendering for the figure only (green solder mask, gold copper, dark holes)."""
    cu, ho = img_board["copper"], img_board["hole"]
    rgb = np.zeros(cu.shape + (3,), np.uint8)
    rgb[:] = (18, 92, 40)
    rgb[cu] = (214, 168, 70)
    rgb[ho] = (20, 20, 20)
    return rgb


def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--boards", type=int, default=100)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--no-fig", action="store_true")
    a = ap.parse_args()
    t0 = time.time()
    boards = build_set(a.boards, a.seed)
    os.makedirs(os.path.join(ROOT, "build"), exist_ok=True)
    fin = os.path.join(ROOT, "build", "pcb_aoi_in.bin"); fout = os.path.join(ROOT, "build", "pcb_aoi_out.bin")
    vlio.write_frames(fin, [dict(img=b["diff"], **CFG) for b in boards])
    subprocess.check_call([HARNESS, "--file", fin, "--out", fout, "--seed", str(a.seed), "--gap", "0.2", "--bp", "0.3",
                           "--quiet"])
    res = vlio.read_results(fout)
    assert len(res) == len(boards), (len(res), len(boards))

    per_type = {t: dict(injected=0, detected=0, classified_ok=0) for t in TYPES}
    rows, fails = [], []
    tot_rtl_boxes = 0
    for b, r in zip(boards, res):
        mask, py = python_flow(b["diff"])
        model = M.ccl_stream(M.morph_open3(M.binarize(b["diff"], CFG["thresh"])), max_labels=4096,
                             min_area=CFG["min_area"])["blobs"]
        rtl = r["blobs"]
        tot_rtl_boxes += len(rtl)
        eq_py = M.multiset_equal(rtl, py)
        eq_model = list(map(tuple, rtl)) == list(map(tuple, model))      # same order too (exact emission order)
        flags_ok = r["overflow"] == 0 and r["framing_err"] == 0
        rb, tb = bright(b["ref"]), bright(b["test"])
        labels = [classify(bx, rb, tb, b["ref"]["hole"], b["test"]["hole"]) for bx in rtl]
        false_alarm = [i for i, bx in enumerate(rtl) if not any(overlaps(bx, g["bbox"]) for g in b["gt"])]
        board_fail = []
        for g in b["gt"]:
            per_type[g["type"]]["injected"] += 1
            hit = [i for i, bx in enumerate(rtl) if overlaps(bx, g["bbox"])]
            if len(hit) == 1:
                per_type[g["type"]]["detected"] += 1
                if labels[hit[0]] == g["type"]:
                    per_type[g["type"]]["classified_ok"] += 1
                else:
                    board_fail.append(f"{g['type']} classified as {labels[hit[0]]}")
            else:
                board_fail.append(f"{g['type']} at {g['bbox']} hit by {len(hit)} boxes")
        if not eq_py:
            board_fail.append("RTL boxes != Python/OpenCV flow")
        if not eq_model:
            board_fail.append("RTL emission != model")
        if false_alarm:
            board_fail.append(f"{len(false_alarm)} false alarm boxes")
        if not flags_ok:
            board_fail.append("overflow/framing flag")
        if board_fail:
            fails.append(dict(seed=b["seed"], problems=board_fail))
        rows.append(dict(seed=b["seed"], defects=len(b["gt"]), rtl_boxes=len(rtl), equal_python_flow=eq_py,
                         equal_model_order=eq_model, false_alarms=len(false_alarm), cycles=r["cycles"],
                         stall_cycles=r["reg_stall_cycles"], labels=labels))
        b["rtl"], b["labels"], b["mask"] = rtl, labels, mask
    summary = dict(boards=len(boards), size="640x480", config=CFG, rtl_boxes=tot_rtl_boxes,
                   injected=sum(v["injected"] for v in per_type.values()),
                   detected=sum(v["detected"] for v in per_type.values()),
                   classified_ok=sum(v["classified_ok"] for v in per_type.values()),
                   boards_equal_python_flow=sum(r["equal_python_flow"] for r in rows),
                   boards_equal_model_order=sum(r["equal_model_order"] for r in rows),
                   false_alarms=sum(r["false_alarms"] for r in rows), per_type=per_type,
                   harness="Verilator product build (MAX_W=1024, MAX_LABELS=4096), SVA on, gap 0.2, back-pressure 0.3",
                   fails=fails, wall_s=round(time.time() - t0, 1), boards_detail=rows)
    os.makedirs(os.path.join(ROOT, "reports"), exist_ok=True)
    json.dump(summary, open(os.path.join(ROOT, "reports", "pcb_aoi.json"), "w"), indent=1)
    print(json.dumps({k: v for k, v in summary.items() if k not in ("boards_detail",)}, indent=1))
    if not a.no_fig:
        figures(boards)
    return 1 if fails else 0


def figures(boards):
    import imageio.v2 as imageio
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    col = dict(zip(TYPES, ["#ff4d4d", "#ffd11a", "#ff8c1a", "#ff33cc", "#33ccff", "#b3ff66", "#ffffff"]))
    out = os.path.join(ROOT, "docs", "img"); os.makedirs(out, exist_ok=True)

    def draw(ax, b, title=True):
        ax.imshow(color(b["test"]))
        for bx, lab in zip(b["rtl"], b["labels"]):
            x, y, w, h = bx[:4]
            ax.add_patch(plt.Rectangle((x - 4.5, y - 4.5), w + 8, h + 8, fill=False, ec=col[lab], lw=1.6))
            ax.text(x - 4, y - 7, lab.replace("_", " "), color=col[lab], fontsize=7, weight="bold",
                    bbox=dict(fc="black", alpha=0.55, pad=0.6, lw=0))
        if title:
            ax.set_title(f"board seed {b['seed']}: {len(b['rtl'])} RTL boxes, {len(b['gt'])} injected", fontsize=9)
        ax.set_xticks([]); ax.set_yticks([])

    b0 = boards[0]
    fig, axs = plt.subplots(2, 2, figsize=(13, 10))
    axs[0, 0].imshow(b0["ref_img"], cmap="gray", vmin=0, vmax=255); axs[0, 0].set_title("reference image (gray)", fontsize=9)
    axs[0, 1].imshow(b0["test_img"], cmap="gray", vmin=0, vmax=255); axs[0, 1].set_title("test image (gray)", fontsize=9)
    axs[1, 0].imshow(b0["diff"], cmap="magma"); axs[1, 0].set_title(
        f"|test - ref| -> AXI4-Stream into ccl_top (THRESH={CFG['thresh']}, opening on, MIN_AREA={CFG['min_area']})", fontsize=9)
    draw(axs[1, 1], b0)
    for ax in axs.ravel()[:3]:
        ax.set_xticks([]); ax.set_yticks([])
    fig.tight_layout(); fig.savefig(os.path.join(out, "pcb_aoi.png"), dpi=100); plt.close(fig)

    frames = []
    for b in boards[:12]:
        fig, ax = plt.subplots(figsize=(6.4, 4.9), dpi=80)
        draw(ax, b)
        fig.tight_layout(); fig.canvas.draw()
        frames.append(np.asarray(fig.canvas.buffer_rgba())[..., :3].copy()); plt.close(fig)
    imageio.mimsave(os.path.join(out, "pcb_aoi.gif"), frames, duration=1.2, loop=0)
    print("figures: docs/img/pcb_aoi.png, docs/img/pcb_aoi.gif")


if __name__ == "__main__":
    sys.exit(main())
