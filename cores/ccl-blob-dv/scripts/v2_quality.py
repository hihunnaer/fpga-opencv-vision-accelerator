#!/usr/bin/env python3
"""v2.0 quality against the simulator's ground truth, measured on RTL output (rimg_top, Verilator).

Test scenes: seeds 500..549 (50 scenes; the ground-segmentation angle TAN_ALPHA = 12 deg was chosen on the
separate dev seeds 1000..1009, see scripts/v2_tune_ground.py). Every frame is run through the RTL with the debug
stream on; RTL clusters = provisional labels resolved with the RTL-dumped parent table, kept if the root was emitted
(count >= N_MIN). Metrics (definitions in docs/spec_v2.md 9):
  ground precision / recall  over valid pixels, predicted ground (class 1) vs gt_ground (ground or kerb hit)
  object recall@IoU>=0.5     GT objects with >= N_MIN valid returns; IoU of pixel sets (valid pixels)
  cluster precision@0.5      emitted clusters with IoU >= 0.5 to some GT object
  over-segmentation          GT objects covered by >= 2 clusters, each holding >= max(N_MIN, 10 %) of its pixels
  under-segmentation         clusters holding >= 2 GT objects, each >= max(N_MIN, 10 % of the cluster)
  per-class recall
Fixed-point vs float link test, over every neighbour pair (left, up, wrap) of the test scenes:
  fixed  min(r1,r2)*A_q > max(r1,r2)*B_q (Q2.14 register constants, exactly the RTL test)
  float  beta = atan2(d2*sin(psi), d1 - d2*cos(psi)) > theta   (Bogoslavskyi & Stachniss, d1 = max, d2 = min)
  exact  min*(sin psi + tan theta cos psi) > max*tan theta in float64 with UNROUNDED constants: must agree with
         `float` except at exact ties (checks the derivation; disagreements here would be a derivation error)
  reported for obstacle-obstacle pairs (the pairs the core uses) and for all valid-valid pairs, plus the effect of
  the flips on the final clusters (BFS on float links vs on fixed links).
Writes reports/v2/quality.json and .md.
"""
import json
import math
import os
import sys
import time

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tb", "v2"))
import rimg_io as IO  # noqa: E402
from golden import lidar_sim as L  # noqa: E402
from golden import rimg_model as M  # noqa: E402

R, C = 32, 1024
SEEDS = list(range(500, 550))
BUILD = os.path.join(ROOT, "build", "vl_rimg_sva")
WORK = os.path.join(ROOT, "build", "v2_quality")


def rtl_clusters(frames_words, cfg):
    os.makedirs(WORK, exist_ok=True)
    frames = [dict(beats=IO.beats_of(w, R, C), writes=IO.cfg_writes(cfg) if i == 0 else [], mode=1)
              for i, w in enumerate(frames_words)]
    inp, outp = os.path.join(WORK, "q.in"), os.path.join(WORK, "q.out")
    IO.write_input(inp, frames, R, C)
    rc, log = IO.run(BUILD, inp, outp, seed=3, gap=0.1, bp=0.2, extra=["--cov-file", os.path.join(WORK, "q.cov")])
    if rc != 0:
        raise SystemExit(f"harness failed rc={rc}: {log[-1000:]}")
    obj, dbg, _ = IO.read_output(outp)
    of, _ = IO.split_obj(obj)
    df, _ = IO.split_dbg(dbg)
    out = []
    core = M.Core(cfg)
    for w, o, d in zip(frames_words, of, df):
        dd = IO.decode_dbg(d, R, C)
        fe, res = M.run_frame(w, cfg, core)
        exact = IO.compare_frame(fe, res, o, d) == []
        lab = IO.resolve(dd["labels"], dd["dump"])
        recs, footer = IO.decode_obj_frame(o)
        # emitted roots: resolved components with count >= N_MIN (records carry no label: count from pixels)
        ids, cnt = np.unique(lab[lab > 0], return_counts=True)
        keep = set(ids[cnt >= cfg.n_min].tolist())
        if len(keep) != len(recs):
            raise SystemExit("emitted record count != components with count >= N_MIN")
        out.append(dict(cls=dd["cls"], lab=np.where(np.isin(lab, list(keep)), lab, 0), recs=recs, exact=exact,
                        fe=fe))
    return out


def seg_metrics(lab, gt, valid, n_min, ycm=None, kerb_y=None):
    """lab, gt: (C, R) int arrays (0 = none) restricted to valid pixels."""
    lab = np.where(valid, lab, 0)
    gt = np.where(valid, gt, 0)
    gids, gcnt = np.unique(gt[gt > 0], return_counts=True)
    gsize = dict(zip(gids.tolist(), gcnt.tolist()))
    pids, pcnt = np.unique(lab[lab > 0], return_counts=True)
    psize = dict(zip(pids.tolist(), pcnt.tolist()))
    both = (lab > 0) & (gt > 0)
    pairs, pc = np.unique(np.stack([lab[both], gt[both]]), axis=1, return_counts=True)
    inter = {(int(a), int(b)): int(c) for (a, b), c in zip(pairs.T, pc)}
    gt_objs = [g for g, s in gsize.items() if s >= n_min]
    best = {g: 0.0 for g in gt_objs}
    pbest = {p: 0.0 for p in psize}
    for (p, g), n in inter.items():
        iou = n / (psize[p] + gsize[g] - n)
        if g in best:
            best[g] = max(best[g], iou)
        pbest[p] = max(pbest[p], iou)
    over = sum(1 for g in gt_objs
               if sum(1 for (p, gg), n in inter.items() if gg == g and n >= max(n_min, 0.1 * gsize[g])) >= 2)
    under = sum(1 for p in psize
                if sum(1 for (pp, g), n in inter.items() if pp == p and n >= max(n_min, 0.1 * psize[p])) >= 2)
    # unmatched clusters: what are they made of (majority ground-truth label of their pixels)?
    fp_ground = fp_frag = fp_kerb = 0
    for p, v in pbest.items():
        if v >= 0.5:
            continue
        in_obj = sum(n for (pp, g), n in inter.items() if pp == p)
        if in_obj * 2 >= psize[p]:
            fp_frag += 1
        else:
            fp_ground += 1
            if ycm is not None and abs(float(np.mean(ycm[lab == p])) / 100.0 - kerb_y) < 1.0:
                fp_kerb += 1
    return dict(gt_objects=len(gt_objs), recalled=sum(1 for v in best.values() if v >= 0.5),
                clusters=len(psize), precise=sum(1 for v in pbest.values() if v >= 0.5), over=over, under=under,
                unmatched_mostly_ground=fp_ground, unmatched_ground_at_kerb=fp_kerb, unmatched_mostly_object=fp_frag,
                best=best)


def link_pairs(r, obst):
    """Yield (direction, r1, r2, both_obstacle) arrays for left, up and wrap neighbour pairs."""
    out = {}
    out["left"] = (r[:, 1:], r[:, :-1], obst[:, 1:] & obst[:, :-1])
    out["up"] = (r[1:, :], r[:-1, :], obst[1:, :] & obst[:-1, :])
    out["wrap"] = (r[-1:, :], r[:1, :], obst[-1:, :] & obst[:1, :])
    return out


def main():
    t0 = time.time()
    cfg = M.Cfg()
    words, gts = [], []
    for s in SEEDS:
        sc, fr = L.scan(s)
        words.append(L.to_stream(fr["range_q"], fr["intensity"]))
        gts.append((sc, fr))
    res = rtl_clusters(words, cfg)
    # ------------------------------------------------------------------ ground + objects
    tp = fp = fn = 0
    agg = dict(gt_objects=0, recalled=0, clusters=0, precise=0, over=0, under=0, unmatched_mostly_ground=0,
               unmatched_ground_at_kerb=0, unmatched_mostly_object=0)
    per_kind = {}
    for (sc, fr), rr in zip(gts, res):
        valid = fr["range_q"].T > 0
        gg = fr["gt_ground"].T
        pg = rr["cls"] == 1
        tp += int((pg & gg & valid).sum()); fp += int((pg & ~gg & valid).sum()); fn += int((~pg & gg & valid).sum())
        m = seg_metrics(rr["lab"], fr["gt_obj"].T, valid, cfg.n_min, rr["fe"]["ycm"], sc.kerb_y)
        for k in agg:
            agg[k] += m[k]
        for g, iou in m["best"].items():
            kind = sc.objects[g]["name"]
            d = per_kind.setdefault(kind, [0, 0])
            d[0] += 1
            d[1] += int(iou >= 0.5)
    quality = dict(scenes=len(SEEDS), seeds=f"{SEEDS[0]}..{SEEDS[-1]}", rtl_exact_vs_model=sum(r["exact"] for r in res),
                   ground_precision=round(tp / max(1, tp + fp), 4), ground_recall=round(tp / max(1, tp + fn), 4),
                   object_recall_iou50=round(agg["recalled"] / max(1, agg["gt_objects"]), 4),
                   cluster_precision_iou50=round(agg["precise"] / max(1, agg["clusters"]), 4),
                   over_segmentation_rate=round(agg["over"] / max(1, agg["gt_objects"]), 4),
                   under_segmentation_rate=round(agg["under"] / max(1, agg["clusters"]), 4),
                   counts=agg, per_class_recall={k: dict(objects=v[0], recalled=v[1], recall=round(v[1] / max(1, v[0]), 3))
                                                 for k, v in sorted(per_kind.items())}, n_min=cfg.n_min)
    quality["ground_gate_pass"] = quality["ground_precision"] >= 0.95 and quality["ground_recall"] >= 0.95
    # ------------------------------------------------------------------ fixed vs float link test
    th = math.radians(cfg.theta_deg)
    # float reference = the true geometry: for up / wrap the exact angle between the two beams of the ring,
    # psi = arccos(cos^2(el) cos(d_az) + sin^2(el)) per ring (v2.1 item 3; v2.0 used the azimuth step for every ring)
    psi_ring = np.radians(M.up_psi_deg(R, C))
    psi = {"left": math.radians(40.0 / (R - 1)), "up": psi_ring, "wrap": psi_ring}
    au = M.a_up_eff(cfg)                       # per ring (CTRL.UP_RING = 1, default) or the single A_UP register
    AB = {"left": (cfg.a_left, cfg.b_left), "up": (au, cfg.b_up), "wrap": (au, cfg.b_up)}
    flips = {k: dict(obst_pairs=0, obst_flips=0, obst_fixed_only=0, obst_float_only=0, valid_pairs=0, valid_flips=0,
                     exact_vs_float=0, obst_flips_single_a_up=0, obst_changed_vs_single_a_up=0) for k in psi}
    part_diff_frames = 0
    obj_count_diff = 0
    from golden import rimg_bfs as G  # noqa: E402
    for w, rr in zip(words, res):
        fe = rr["fe"]
        r = fe["r"]
        obst = fe["obst"].astype(bool)
        valid = r > 0
        float_links = {}
        for k, (r1, r2, ob) in link_pairs(r, obst).items():
            v1, v2 = link_pairs(r, valid)[k][2], None
            a, b = AB[k]
            mn, mx = np.minimum(r1, r2).astype(np.int64), np.maximum(r1, r2).astype(np.int64)
            fx = mn * a > mx * b
            d1, d2 = mx * 0.002, mn * 0.002
            beta = np.arctan2(d2 * np.sin(psi[k]), d1 - d2 * np.cos(psi[k]))
            fl = beta > th
            ex = mn * (np.sin(psi[k]) + math.tan(th) * np.cos(psi[k])) > mx * math.tan(th)
            vv = v1
            f = flips[k]
            if k != "left":   # the v2.0 test (one A_UP for every ring) on the same pairs, for the before / after report
                fx1 = mn * int(cfg.a_up) > mx * b
                f["obst_flips_single_a_up"] += int((ob & (fx1 != fl)).sum())
                f["obst_changed_vs_single_a_up"] += int((ob & (fx1 != fx)).sum())
            f["obst_pairs"] += int(ob.sum()); f["obst_flips"] += int((ob & (fx != fl)).sum())
            f["obst_fixed_only"] += int((ob & fx & ~fl).sum()); f["obst_float_only"] += int((ob & ~fx & fl).sum())
            f["valid_pairs"] += int(vv.sum()); f["valid_flips"] += int((vv & (fx != fl)).sum())
            f["exact_vs_float"] += int((vv & (ex != fl)).sum())
            float_links[k] = fl & ob
        # partition with float links (BFS-free: union over float links via scipy-free flood fill)
        lab_fx = rr["lab"]
        n_fx = len(rr["recs"])
        n_fl = _count_objects(obst, float_links, cfg)
        if n_fl != n_fx:
            obj_count_diff += abs(n_fl - n_fx)
            part_diff_frames += 1
    fp_report = dict(flips=flips, frames_where_float_links_change_object_count=part_diff_frames,
                     object_count_difference_total=obj_count_diff,
                     constants=dict(theta_deg=cfg.theta_deg, a_left=cfg.a_left, b_left=cfg.b_left, a_up=cfg.a_up,
                                    b_up=cfg.b_up, up_ring=cfg.up_ring, a_up_per_ring=[int(v) for v in au]),
                     float_reference="atan2 test with psi_left = 40/31 deg and, for up / wrap, the exact per-ring "
                                     "inter-beam angle; obst_flips_single_a_up = flips of the v2.0 single-A_UP test")
    out = dict(quality=quality, fixed_vs_float=fp_report, wall_s=round(time.time() - t0, 1))
    os.makedirs(os.path.join(ROOT, "reports", "v2"), exist_ok=True)
    json.dump(out, open(os.path.join(ROOT, "reports", "v2", "quality.json"), "w"), indent=1)
    q = quality
    with open(os.path.join(ROOT, "reports", "v2", "quality.md"), "w") as fh:
        fh.write("# v2.0 quality vs simulator ground truth (RTL output; generated by scripts/v2_quality.py)\n\n")
        fh.write(f"{q['scenes']} test scenes (seeds {q['seeds']}), RTL == model on {q['rtl_exact_vs_model']} of them, "
                 f"N_MIN = {q['n_min']}.\n\n| metric | value |\n|---|---|\n")
        for k in ("ground_precision", "ground_recall", "object_recall_iou50", "cluster_precision_iou50",
                  "over_segmentation_rate", "under_segmentation_rate"):
            fh.write(f"| {k} | {q[k]} |\n")
        fh.write(f"\nCounts: {q['counts']}\n\nUnmatched clusters (IoU < 0.5 with every GT object): "
                 f"{q['counts']['unmatched_mostly_ground']} consist mostly of ground-truth GROUND pixels classified as "
                 f"obstacle ({q['counts']['unmatched_ground_at_kerb']} of them have their mean y within 1 m of the kerb "
                 f"line: the kerb step breaks the ground chain), {q['counts']['unmatched_mostly_object']} mostly of object pixels "
                 f"(fragments of over-segmented objects or partial views).\n\nGround sanity gate (P and R >= 0.95): {'PASS' if q['ground_gate_pass'] else 'FAIL'}\n\n")
        fh.write("## Per-class object recall (IoU >= 0.5)\n\n| class | GT objects | recalled | recall |\n|---|---|---|---|\n")
        for k, v in q["per_class_recall"].items():
            fh.write(f"| {k} | {v['objects']} | {v['recalled']} | {v['recall']} |\n")
        fh.write("\n## Fixed-point (Q2.14) link test vs float atan2 reference\n\n"
                 "| direction | obstacle pairs | flips | fixed-only links | float-only links | valid pairs | flips (valid) | "
                 "exact-constant test vs atan2 |\n|---|---|---|---|---|---|---|---|\n")
        for k, f in flips.items():
            fh.write(f"| {k} | {f['obst_pairs']} | {f['obst_flips']} | {f['obst_fixed_only']} | {f['obst_float_only']} | "
                     f"{f['valid_pairs']} | {f['valid_flips']} | {f['exact_vs_float']} |\n")
        fh.write(f"\nFrames where float links would change the object count: {part_diff_frames} "
                 f"(total |difference| {obj_count_diff} objects).\n")
    print(json.dumps(out, indent=1)[:3000])
    return 0 if q["ground_gate_pass"] and q["rtl_exact_vs_model"] == q["scenes"] else 1


def _count_objects(obst, links, cfg):
    """Objects (count >= N_MIN) of the link graph given boolean link arrays (flood fill, iterative)."""
    Cn, Rn = obst.shape
    lab = np.zeros(obst.shape, np.int64)
    adj_l, adj_u, adj_w = links["left"], links["up"], links["wrap"]
    k = 0
    n = 0
    for c0 in range(Cn):
        for r0 in range(Rn):
            if not obst[c0, r0] or lab[c0, r0]:
                continue
            k += 1
            lab[c0, r0] = k
            st = [(c0, r0)]
            size = 0
            while st:
                c, r = st.pop()
                size += 1
                nb = []
                if r > 0 and adj_l[c, r - 1]:
                    nb.append((c, r - 1))
                if r < Rn - 1 and adj_l[c, r]:
                    nb.append((c, r + 1))
                if c > 0 and adj_u[c - 1, r]:
                    nb.append((c - 1, r))
                if c < Cn - 1 and adj_u[c, r]:
                    nb.append((c + 1, r))
                if cfg.wrap_en and c == Cn - 1 and adj_w[0, r]:
                    nb.append((0, r))
                if cfg.wrap_en and c == 0 and adj_w[0, r]:
                    nb.append((Cn - 1, r))
                for p in nb:
                    if not lab[p]:
                        lab[p] = k
                        st.append(p)
            n += int(size >= cfg.n_min)
    return n


if __name__ == "__main__":
    sys.exit(main())
