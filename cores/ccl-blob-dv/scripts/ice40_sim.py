#!/usr/bin/env python3
"""Verilator simulation of the iCE40 VGA demo core (rtl/ice40_vga_core.sv, tb/ice40/vga_tb.cpp) + checks.

Runs (each from reset, frame periods of 800x525 pixel clocks):
  shapes   pattern 0 (moving shapes), 6 frame periods        -> must be real time: no drop, no late frame
  blocks   pattern 3 (4,800 blobs per frame), 3 periods
  lattice  pattern 1 (spacing-2 dot lattice, 76,800 blobs),  3 periods  (stress)
  stripes  pattern 2 (period-2 vertical stripes), 3 periods             (stress)
  shapes_long  pattern 0, 300 frame periods (bounce reversals of every moving shape): the real-time numbers quoted
               in the docs (line stall, steady-state FIFO peak, drops) come from this run
Checks per run:
  * every complete fed frame: record stream == golden/ccl_model_rc.py (one persistent model, MAX_LABELS=512,
    MIN_AREA=4) in exact order, and multiset == OpenCV; STALL_CYCLES == model
  * aborted frames (pixel-FIFO overflow -> framing_err marker): records streamed before the abort are genuine
    blobs (OpenCV on the pushed part of the frame, zero-padded), and the model is re-initialised (as the core)
  * overlay: red pixels of displayed frame p == union of the outlines of the boxes of fed frame p-1 (exact),
    for every p whose previous frame was complete and not late
  * display: every non-red pixel shows the binarized pattern of frame p (gray >= 8 <=> foreground)
  * real time: per frame period the max core-not-ready cycles between two EOL accepts, pixel-FIFO peak level,
    drops / skips / late overlays; model-based per-line work (640 accepts + row stall) for the same frames.
    mon_fifo_peak is latched at the pattern's frame end (h=799, v=524, two pipeline cycles after the period
    boundary), i.e. AFTER status line p is sampled: the peak of period p is read from status line p+1. Period 0
    contains the start-up transient (the core initialises its 512-entry free list for 512 cycles after reset
    while the first frame is already being pushed) and is reported separately (fifo_peak_startup); fifo_peak_max
    is the steady-state maximum over periods >= 1.
  * accounting: every fed frame has exactly one marker (len(fed) == number of marker groups, no beats after the
    last marker); a mismatch is a failure, never silently truncated by zip()
Writes reports/ice40_sim.json and docs/img/ice40_vga_frame.png. Exit 1 if a check fails or the shapes run is
not real time.
"""
import json, os, struct, subprocess, sys, time
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from golden import ccl_model as M1  # noqa: E402
from golden import ccl_model_rc as R  # noqa: E402

B = os.path.join(ROOT, "build", "vl_ice40")
EXE = os.path.join(B, "vga_tb")
RTL = ["sdp_ram.sv", "fwft_fifo.sv", "cca_core_rc.sv", "vga_pattern.sv", "vga_overlay.sv", "spram_pair.sv",
       "spram16k.sv", "ice40_vga_core.sv"]
W, H, MIN_AREA, FIFO = 640, 480, 4, 4096
LONG = int(os.environ.get("ICE40_LONG", "300"))     # frame periods of the long moving-shapes run


def build():
    srcs = [os.path.join(ROOT, "rtl", f) for f in RTL]
    newest = max(os.path.getmtime(p) for p in srcs + [os.path.join(ROOT, "tb/ice40/vga_tb.cpp")])
    if os.path.exists(EXE) and os.path.getmtime(EXE) > newest:
        return
    subprocess.check_call(["verilator", "--cc", "--exe", "--build", "-O3", "--x-assign", "fast", "--x-initial", "fast",
                           "-Wno-fatal", "-Wno-lint", "--top-module", "ice40_vga_core", "-j", "2", "--Mdir", B, *srcs,
                           os.path.join(ROOT, "tb/ice40/vga_tb.cpp"), "-o", "vga_tb"], stdout=subprocess.DEVNULL)


def read_runs(od):
    fed, fed_period = [], []
    d = open(os.path.join(od, "fed.bin"), "rb").read()
    off = 0
    while off < len(d):
        tag, k, n, per = struct.unpack_from("<4I", d, off); off += 16
        fed.append(np.frombuffer(d, np.uint8, n, off).copy()); off += n
        fed_period.append(per)
    rec = np.fromfile(os.path.join(od, "rec.bin"), dtype="<u4").reshape(-1, 3)
    groups, cur = [], []
    for data, last, cyc in rec:
        cur.append(int(data))
        if last & 1:
            groups.append(cur); cur = []
    trailing = len(cur)                     # record beats after the last marker (a frame whose marker never came)
    disp = []
    d = open(os.path.join(od, "disp.bin"), "rb").read()
    off = 0
    while off + 8 <= len(d):
        tag, k = struct.unpack_from("<2I", d, off); off += 8
        disp.append(np.frombuffer(d, "<u2", W * H, off).reshape(H, W).copy()); off += 2 * W * H
    status = []
    for ln in open(os.path.join(od, "status.txt")):
        p = ln.split()
        status.append({p[i]: int(p[i + 1]) for i in range(0, len(p), 2)})
    return fed, fed_period, groups, disp, status, trailing


def parse_group(g):
    blobs = []
    body, m0, m1 = g[:-2], g[-2], g[-1]
    for i in range(0, len(body) - 4, 5):
        b = body[i:i + 5]
        blobs.append((b[0] & 0xFFFF, b[0] >> 16, b[1] & 0xFFFF, b[1] >> 16, b[2], b[3], b[4]))
    return blobs, dict(blob_count=m0 & 0xFFFF, peak=m1 >> 16, ferr=(m1 >> 1) & 1, ovf=m1 & 1, ok_len=len(body) % 5 == 0)


def outline(blobs):
    o = np.zeros((H, W), bool)
    for x, y, w, h, *_ in blobs:
        x1, y1 = x + w - 1, y + h - 1
        o[y, x:x1 + 1] = True; o[y1, x:x1 + 1] = True
        o[y:y1 + 1, x] = True; o[y:y1 + 1, x1] = True
    return o


def model_line_work(row_stall):
    """Fluid model of the pixel FIFO: each 800-cycle line period delivers 640 pixels; the core needs one accept per
    pixel plus the row's stall cycles. Backlog (cycles of unfinished work) after line y:
    q_y = max(0, q_{y-1} + 640 + stall_y - 800). Returns (max backlog, real time = backlog stays below the FIFO)."""
    q, peak = 0, 0
    for s_ in row_stall:
        q = max(0, q + W + s_ - 800)
        peak = max(peak, q)
    return peak, peak < FIFO


def pattern_analysis():
    """Model-only analysis of full frames of the stress patterns (as generated by vga_pattern, scroll = 0)."""
    yy, xx = np.mgrid[0:H, 0:W]
    pats = {"lattice (sel 1)": ((xx % 2 == 0) & (yy % 2 == 0)), "stripes (sel 2)": (xx % 2 == 0),
            "blocks (sel 3)": ((xx % 8 < 4) & (yy % 8 < 4))}
    out = {}
    for n, m in pats.items():
        e = R.RCCore(512).frame(m.astype(np.uint8), min_area=MIN_AREA)
        rs = e["row_stall"]
        q, rt = model_line_work(rs)
        out[n] = dict(blobs=len(e["blobs"]), stall_per_line_mean=round(float(np.mean(rs)), 1),
                      stall_per_line_max=int(max(rs)), line_work_mean=round(W + float(np.mean(rs)), 1),
                      backlog_max_cycles=int(q), real_time=rt, frame_cycles=W * H + e["stall_cycles"],
                      frame_budget_cycles=800 * 525)
    return out


def run_one(name, sel, periods, fails):
    od = os.path.join(B, f"run_{name}")
    os.makedirs(od, exist_ok=True)
    t0 = time.time()
    subprocess.check_call([EXE, od, str(periods), str(sel)], stderr=subprocess.DEVNULL)
    t_sim = time.time() - t0
    fed, fed_period, groups, disp, status, trailing = read_runs(od)
    core = R.RCCore(512)
    res = dict(sel=sel, periods=periods, fed_frames=len(fed), markers=len(groups), trailing_beats=trailing,
               sim_s=round(t_sim, 1), frames=[], overlay_checked=0, overlay_ok=0, display_checked=0, display_ok=0)
    res["counts_match"] = len(fed) == len(groups) and trailing == 0
    if not res["counts_match"]:
        fails.append(f"{name}: {len(fed)} fed frames but {len(groups)} markers ({trailing} beats after the last "
                     f"marker): frames without a marker would not be compared")
    prev_boxes = {}
    for k, (px, g) in enumerate(zip(fed, groups)):
        blobs, mk = parse_group(g)
        complete = len(px) == W * H
        fr = dict(frame=k, period=fed_period[k], pixels=int(len(px)), records=len(blobs), ferr=mk["ferr"], ovf=mk["ovf"],
                  peak=mk["peak"])
        if complete and not mk["ferr"]:
            m = px.reshape(H, W)
            e = core.frame(m, min_area=MIN_AREA)
            fr["order_ok"] = [tuple(b) for b in e["blobs"]] == blobs and mk["peak"] == e["peak_live"]
            fr["opencv_ok"] = M1.multiset_equal(blobs, M1.opencv_blobs(m, MIN_AREA))
            fr["model_stall"] = e["stall_cycles"]
            fr["model_row_stall_max"] = max(e["row_stall"])
            fr["model_row_stall_mean"] = round(float(np.mean(e["row_stall"])), 1)
            pk, rt = model_line_work(e["row_stall"])
            fr["model_backlog_max"] = int(pk)
            fr["model_real_time"] = rt
            if not (fr["order_ok"] and fr["opencv_ok"]):
                fails.append(f"{name} frame {k}: records != model/OpenCV")
            prev_boxes[fed_period[k]] = blobs          # keyed by the frame period it was fed in
        else:
            # aborted by a pixel-FIFO overflow: the pushed part, zero padded; records must be genuine blobs
            m = np.zeros(W * H, np.uint8); m[:len(px)] = px
            ref = M1.opencv_blobs(m.reshape(H, W), MIN_AREA)
            fr["pre_abort_records_genuine"] = all(b in ref for b in blobs)
            if not mk["ferr"] or not fr["pre_abort_records_genuine"]:
                fails.append(f"{name} frame {k}: aborted frame not flagged or a pre-abort record is not genuine")
            core.reinit()
        res["frames"].append(fr)
    # status line p is sampled at the end of frame period p: the frame fed in period p has finished by then
    # unless it was late (its marker is then drawn later); its monitors are read from that line
    for f in res["frames"]:
        p = f["period"]
        if p < len(status):
            st = status[p]
            f.update(line_stall_max=st["line_stall_max"], rtl_stall=st["stall"])
            # FIFO peak of period p is latched at that period's frame end, just after status line p: line p+1
            f["fifo_peak"] = status[p + 1]["fifo_peak"] if p + 1 < len(status) else None
            if "model_stall" in f and st["late"] == (status[p - 1]["late"] if p else 0) and f["rtl_stall"] != f["model_stall"]:
                fails.append(f"{name} frame {f['frame']}: STALL_CYCLES rtl {f['rtl_stall']} != model {f['model_stall']}")
    last = status[-1] if status else {}
    res.update({k: last.get(k) for k in ("drop", "skip", "late", "box_drop", "markers", "ferr")})
    # overlay + display: displayed frame p shows the pattern of period p and the boxes of fed frame p-1
    for p, img in enumerate(disp):
        r, g, b = img >> 8, (img >> 4) & 15, img & 15
        red = (r == 15) & (g == 0) & (b == 0)
        # the swap at the end of period p-1 is counted in status line p
        if p - 1 in prev_boxes and p < len(status) and status[p]["late"] == status[p - 1]["late"]:
            res["overlay_checked"] += 1
            ok = np.array_equal(red, outline(prev_boxes[p - 1]))
            res["overlay_ok"] += int(ok)
            if not ok:
                fails.append(f"{name} display {p}: overlay != outline of frame {p - 1} boxes "
                             f"({int((red != outline(prev_boxes[p - 1])).sum())} px differ)")
        kk = [k for k, per in enumerate(fed_period) if per == p]
        if kk and len(fed[kk[0]]) == W * H:
            res["display_checked"] += 1
            fgm = fed[kk[0]].reshape(H, W).astype(bool)
            ok = np.array_equal((g >= 8)[~red], fgm[~red])
            res["display_ok"] += int(ok)
            if not ok:
                fails.append(f"{name} display {p}: shown pattern != binarized frame")
    res["line_stall_max"] = max((f.get("line_stall_max", 0) for f in res["frames"]), default=0)
    res["fifo_peak_startup"] = status[1]["fifo_peak"] if len(status) > 1 else None     # period 0 (after reset)
    res["fifo_peak_max"] = max((f["fifo_peak"] for f in res["frames"]
                                if f["period"] >= 1 and f.get("fifo_peak") is not None), default=None)
    res["fifo_peak_periods"] = sum(1 for f in res["frames"] if f["period"] >= 1 and f.get("fifo_peak") is not None)
    res["real_time"] = res["drop"] == 0 and res["skip"] == 0 and res["late"] == 0
    return res, disp


def save_png(img, path):
    """Pixel-exact RGB444 -> RGB888 PNG, 2x nearest-neighbour upscale (no resampling of the 1-px box outlines)."""
    import imageio.v2 as imageio
    rgb = (np.stack([(img >> 8) & 15, (img >> 4) & 15, img & 15], -1) * 17).astype(np.uint8)
    imageio.imwrite(path, rgb.repeat(2, axis=0).repeat(2, axis=1))


def main():
    build()
    fails = []
    out = dict(runs={})
    shots = {}
    for name, sel, n in (("shapes", 0, 6), ("blocks", 3, 3), ("lattice", 1, 3), ("stripes", 2, 3),
                         ("shapes_long", 0, LONG)):
        r, disp = run_one(name, sel, n, fails)
        out["runs"][name] = r
        shots[name] = disp
        print(f"{name}: fed {r['fed_frames']} markers {r['markers']} drop {r['drop']} skip {r['skip']} late {r['late']} "
              f"line_stall_max {r['line_stall_max']} fifo_peak {r['fifo_peak_max']} (startup {r['fifo_peak_startup']}) overlay {r['overlay_ok']}/"
              f"{r['overlay_checked']} display {r['display_ok']}/{r['display_checked']} sim {r['sim_s']} s")
    out["pattern_analysis"] = pattern_analysis()
    for n, a in out["pattern_analysis"].items():
        print(f"model {n}: {a['blobs']} blobs, stall/line mean {a['stall_per_line_mean']} max {a['stall_per_line_max']}, "
              f"line work {a['line_work_mean']} of 800, real time {a['real_time']}")
    for nm in ("shapes", "shapes_long"):
        r = out["runs"][nm]
        if not r["real_time"]:
            fails.append(f"moving-shapes pattern is not real time ({nm})")
        if r["fifo_peak_max"] is None or r["fifo_peak_max"] >= FIFO:
            fails.append(f"{nm}: steady-state pixel-FIFO peak {r['fifo_peak_max']} not below the FIFO depth {FIFO}")
    if out["runs"]["shapes"]["overlay_checked"] < 2:
        fails.append("fewer than 2 overlay frames checked for the shapes pattern")
    os.makedirs(os.path.join(ROOT, "docs", "img"), exist_ok=True)
    if len(shots["shapes"]) > 3:
        save_png(shots["shapes"][3], os.path.join(ROOT, "docs", "img", "ice40_vga_frame.png"))
        out["png"] = "docs/img/ice40_vga_frame.png (displayed frame 3 of the shapes run)"
    out["fails"] = fails
    json.dump(out, open(os.path.join(ROOT, "reports", "ice40_sim.json"), "w"), indent=1)
    for f in fails[:20]:
        print("FAIL:", f)
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
