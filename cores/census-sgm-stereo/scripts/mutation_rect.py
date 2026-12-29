"""Mutation test of the rectification front end: every planted bug must fail the front-end regression.

Same rules as mutation_test.py (a mutant that does not build is an error, an unmutated control must pass).
Two mutants run at a time. Writes reports/mutation_rect.json.
"""
import json
import os
import shutil
import sys
from concurrent.futures import ThreadPoolExecutor

import numpy as np

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
import scripts.run_rect as R  # noqa: E402
import scripts.run_rtl as rr  # noqa: E402
from golden import rectify_ref as ref  # noqa: E402

C, M, L = "rect_core.sv", "rect_mapgen.sv", "rect_line_buf.sv"
MUTANTS = [
    ("weights_fx_fy_swapped", C, "fxb <= sa[2*c][4:0]; fyb <= sa[2*c+1][4:0];", "fyb <= sa[2*c][4:0]; fxb <= sa[2*c+1][4:0];"),
    ("result_truncated_not_rounded", C, "+ pvq + 20'sd512;", "+ pvq;"),
    ("border_right_off_by_one", C, "c1 = (x1 >= 0) && (x1 < Ws);", "c1 = (x1 >= 0) && (x1 <= Ws);"),
    ("border_left_not_masked", C, "wire c0 = (x0 >= 0) && (x0 < Ws)", "wire c0 = (x0 < Ws)"),
    ("border_bottom_off_by_one", C, "i1 = (y1 >= 0) && (y1 < Hs);", "i1 = (y1 >= 0) && (y1 < Hs - 1);"),
    ("window_one_row_short", C, "w1 = (y1 >= lob) && (y1 < hib);", "w1 = (y1 >= lob) && (y1 < hib - 1);"),
    ("reader_one_row_early", C, "(needc < wy)", "(needc <= wy)"),
    ("reader_waits_for_upper_row_only", C, "needc <= (i1 && w1) ? y1[11:0] : y0[11:0];", "needc <= y0[11:0];"),
    ("writer_one_row_early", C, "wire        permit  = $signed({2'b00, wy}) < wlim;", "wire        permit  = $signed({2'b00, wy}) <= wlim;"),
    ("writer_ignores_rows_up", C, "else wlim <= $signed({2'b00, y_lo}) - $signed({{(14-LOGN){1'b0}}, U}) + $signed({1'b0, N});",
     "else wlim <= $signed({2'b00, y_lo}) + $signed({1'b0, N});"),
    ("writer_limit_ignores_waiting_row", C, "wire [11:0] y_lo = vc ? yc : y_last;", "wire [11:0] y_lo = y_last;"),
    ("lanes_share_left_map", M, "sxr <= pos(acc[2])", "sxr <= pos(acc[0])"),
    ("map_half_missing", M, "vb[n], {G{1'b0}}}) + HALF;", "vb[n], {G{1'b0}}});"),
    ("map_vertical_lerp_wrong_row", M, "if (st == 3'd1) ni = base + {4'd0, gx} + {4'd0, ngx};", "if (st == 3'd1) ni = base + {4'd0, gx};"),
    ("map_row_base_not_advanced_at_cell", M, "if (&py[G-1:0]) base", "if (&py[G-1:0] && py[G]) base"),
    ("bank_even_row_not_incremented", L, "(b >= 2) ? rrow[LOGN-1:1] : rrow1[LOGN-1:1]", "(b >= 2) ? rrow[LOGN-1:1] : rrow[LOGN-1:1]"),
    ("bank_even_col_not_incremented", L, "(b % 2 == 1) ? rcol[AW-1:1] : rcol1[AW-1:1]", "rcol[AW-1:1]"),
    ("swizzle_parity_one_stage_early", L, "par_r1 <= par_r0;  par_c1 <= par_c0;", "par_r1 <= rrow[0];  par_c1 <= rcol[0];"),
    ("short_row_not_padded", C, "else if (h_eol && !w_eol) ws <= W_PADR;", "else if (h_eol && !w_eol) ws <= W_RUN;"),
    ("frame_restart_before_reader_done", C, "default: if (rd_done) begin", "default: if (1'b1) begin"),
]


def job():
    rng = np.random.default_rng(42)
    j = R.RJob(6, rr.PROFILES[5])
    for i, (kind, h, w) in enumerate((("camera", 70, 90), ("noise", 45, 64), ("tight", 75, 50), ("tight", 80, 33), ("far", 20, 40))):
        nodes = R.random_nodes(rng, h, w, 4, 32, kind)
        j.frame(R.raw_images(rng, h, w), nodes, i)
        j.frame(R.raw_images(rng, h, w), nodes, i)           # back to back
    # reader far behind the writer: slow output, all pixels pulled from the top of the window
    h, w = 60, 40
    d, f = rr.frame_beats(*R.raw_images(rng, h, w))
    d, f = list(d.ravel()), list(f.ravel())
    del d[5 * w + 5:5 * w + w - 1], f[5 * w + 5:5 * w + w - 1]
    nodes = [np.zeros((*ref.grid_shape(h, w), 2), np.int32)] * 2
    j.load_map(nodes, "id")
    j.config(w, h, 0)
    j.beats(d, f)
    j.expect.append((w, h, j.expected(R.repaired(list(zip(d, f)), w, h))))
    return j


def one(m):
    name, fn, a, b = m
    mdir = os.path.join(ROOT, "build", "mut_rect", name)
    shutil.rmtree(mdir, ignore_errors=True)
    shutil.copytree(os.path.join(ROOT, "rtl"), os.path.join(mdir, "rtl"))
    p = os.path.join(mdir, "rtl", fn)
    s = open(p).read()
    assert s.count(a) == 1 or not a, (name, s.count(a))
    if a:
        open(p, "w").write(s.replace(a, b))
    exe = R.build(True, rtl=os.path.join(mdir, "rtl"), bd=os.path.join(mdir, "obj"), opt="-O1")
    j = job()
    # second job: input at full rate, bursty slow output, maps that use the whole line window
    rng = np.random.default_rng(43)
    slow = R.RJob(7, rr.PROFILES[4])
    full = 0
    for i, (h, w) in enumerate(((90, 64), (90, 40), (110, 70))):
        U, Dn = slow.frame(R.raw_images(rng, h, w), R.random_nodes(rng, h, w, 4, 32, "tight"), i)
        full += U + Dn + 1 == 32
    assert full >= 2
    jobs = [j, slow]
    res = [rr.run_job(exe, x, f"mutr_{name}")[0] for x in jobs]
    shutil.rmtree(os.path.join(mdir, "obj"), ignore_errors=True)
    d = {k: sum(r[k] for r in res) for k in ("pixel_mismatches", "framing_errors", "shadow_violations", "rc")}
    caught = not all(r["pass"] for r in res)
    print(name, "CAUGHT" if caught else "MISSED", d, flush=True)
    return dict(mutant=name, file=fn, caught=caught, detail=d)


def main():
    for name, fn, a, _ in MUTANTS:                          # stale targets fail before anything is built
        assert open(os.path.join(ROOT, "rtl", fn)).read().count(a) == 1, (name, "target text not found exactly once")
    out = os.path.join(ROOT, "reports", "mutation_rect.json")
    if os.path.exists(out):
        os.remove(out)
    os.environ.setdefault("TB_MAX_CYCLES", "1500000")        # a mutant that hangs is caught quickly
    with ThreadPoolExecutor(2) as ex:
        results = list(ex.map(one, [("control_unmutated", C, "", "")] + MUTANTS))
    muts = results[1:]
    from scripts.rtl_hash import rtl_sha256
    rep = dict(rtl_sha256=rtl_sha256(), control_passes=not results[0]["caught"], mutants=len(muts), caught=sum(r["caught"] for r in muts), results=results)
    with open(out, "w") as f:
        json.dump(rep, f, indent=1)
    print({k: v for k, v in rep.items() if k != "results"})
    return 0 if rep["control_passes"] and rep["caught"] == rep["mutants"] else 1


if __name__ == "__main__":
    sys.exit(main())
