"""Design trade-off measurements (feeds docs/design-decisions.md).

Every number in docs/design-decisions.md comes from reports/tradeoffs.json
(written here) or from another file in reports/.  Deterministic (fixed seeds,
fixed frame lists, yosys is deterministic); ~1-2 min, one process, niced.

  T1  reflect-101 vs replicate border (twin variant + CFA-parity count + mux width)
  T2  line-buffer EBR vs MAX_W (yosys synth_ecp5 of rtl/win5.sv, chparam MAXW)
  T3  CCM fraction bits vs CIEDE2000 (sensor CCM and Infinite-ISP CCM)
  T4  gamma LUT (synth of rtl/gamma.sv) vs piecewise-linear (error + synth of a generated PWL)
  T5  global ce vs elastic pipeline (ce fan-out in the synthesized pnr_wrapper netlist)
  T6  SOF-when-empty shadow registers: throughput cost (reports/throughput.csv)
  T7  hardware statistics vs firmware 3A split (bytes, bit widths, thresholds)
  T8  gray world on a ColorChecker-only scene (+ white-patch / gray-pixel alternatives)
  T9  DPC before WB; 4- vs 5-comparator middle pair
  T10 MHC vs bilinear noise gain

Writes reports/tradeoffs.md and reports/tradeoffs.json; scratch in build/tradeoffs/.
Usage: python scripts/tradeoffs.py [--no-synth]   (--no-synth reuses build/tradeoffs/*.json)
"""
from __future__ import annotations

import csv
import glob
import json
import os
import re
import subprocess
import sys
import time

import numpy as np

import awb_fw
import isp_ref as R
import raw_synth as S
from data_common import DATA, REPORTS, ROOT, have_ext, psnr, yml_ccm_q10
from quality import de2000, patch_means

BUILD = os.path.join(ROOT, "build", "tradeoffs")
YOSYS = os.environ.get("YOSYS", "yosys")
F_CLK_MHZ = 50.0          # project timing target (docs/notes_window.md, P&R)
MAX_PIX = 640 * 480       # frames used for twin experiments (keeps the run < 3 min)
GRAY = list(range(18, 24))


def r(x, n=3):
    return None if x is None else float(round(float(x), n))


# ==========================================================================
# helpers
# ==========================================================================
def syn_frames(max_pix=MAX_PIX, need_patches=False, noisy_only=False):
    out = []
    for j in sorted(glob.glob(os.path.join(DATA, "*.json"))):
        if j.endswith("manifest.json"):
            continue
        rec = json.load(open(j))
        if rec.get("kind") != "synthetic" or rec["W"] * rec["H"] > max_pix:
            continue
        if need_patches and "patches" not in rec:
            continue
        if noisy_only and rec.get("clean"):
            continue
        out.append(j)
    return out


def real_frames(size="640x480"):
    return sorted(glob.glob(os.path.join(DATA, f"real_*_{size}_*.json")))


def yosys(script, log):
    os.makedirs(BUILD, exist_ok=True)
    cmd = ["nice", "-n", "10", YOSYS, "-q", "-l", log, "-p", script]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, cwd=ROOT)


def stat_cells(path, top):
    d = json.load(open(path))
    mods = d["modules"]
    m = mods.get("\\" + top) or mods.get(top) or next(iter(mods.values()))
    return {k: int(v) for k, v in m["num_cells_by_type"].items()}


def dist_to_border(h, w):
    y = np.arange(h)[:, None]
    x = np.arange(w)[None, :]
    return np.minimum(np.minimum(y, h - 1 - y), np.minimum(x, w - 1 - x))


# ==========================================================================
# T1 border handling
# ==========================================================================
class Win5Replicate(R.Win5):
    def __init__(self, img):
        R._chk(img, "window input")
        self.h, self.w = img.shape
        self.p = np.pad(img, 2, mode="edge")


def mirror_src(n, d):
    """'mirror about the centre': an out-of-frame tap c+d is replaced by c-d (the opposite tap);
    if that is out of frame too (N < 5), fall back to reflect-101."""
    c = np.arange(n)
    s = c + d
    bad = (s < 0) | (s >= n)
    s[bad] = c[bad] - d
    bad = (s < 0) | (s >= n)
    s[bad] = np.array([R.reflect101_index(int(v), n) for v in (c + d)[bad]], dtype=s.dtype)
    return s


class Win5Mirror(R.Win5):
    def __init__(self, img):
        R._chk(img, "window input")
        self.h, self.w = img.shape
        self.img = img

    def __call__(self, dy, dx):
        return self.img[mirror_src(self.h, dy)[:, None], mirror_src(self.w, dx)[None, :]]


BORDER_MODES = {"reflect": R.Win5, "replicate": Win5Replicate, "mirror": Win5Mirror}


def chain_variant(raw, cfg, mode):
    old = R.Win5
    try:
        R.Win5 = BORDER_MODES[mode]
        return R.run_chain(raw, cfg)
    finally:
        R.Win5 = old


def src_table(n, mode):
    """src[c, d + 2] = source index of tap d at centre c."""
    if mode == "mirror":
        return np.stack([mirror_src(n, d) for d in range(-2, 3)], 1)
    idx = np.pad(np.arange(n), 2, mode={"reflect": "reflect", "replicate": "edge"}[mode])
    return np.stack([idx[np.arange(n) + 2 + d] for d in range(-2, 3)], 1)


TAPSETS = {
    "all25": [(dy, dx) for dy in range(-2, 3) for dx in range(-2, 3)],
    "dpc8": R.SAME_COLOUR_8,
    "mhc13": [(0, 0), (-1, 0), (1, 0), (0, -1), (0, 1), (-2, 0), (2, 0), (0, -2), (0, 2),
              (-1, -1), (-1, 1), (1, -1), (1, 1)],
    "bilinear9": [(dy, dx) for dy in (-1, 0, 1) for dx in (-1, 0, 1)],
}


def parity_violations(h, w, mode):
    """Count (pixel, tap) pairs whose source pixel has a different CFA colour
    site than the kernel assumes ((src - c - d) odd on either axis), and taps
    with d != 0 that read the centre pixel itself."""
    sy, sx = src_table(h, mode), src_table(w, mode)
    cy, cx = np.arange(h), np.arange(w)
    res = {}
    for name, taps in TAPSETS.items():
        viol = selfref = 0
        for dy, dx in taps:
            vy = ((sy[:, dy + 2] - cy - dy) & 1).astype(bool)
            vx = ((sx[:, dx + 2] - cx - dx) & 1).astype(bool)
            viol += int((vy[:, None] | vx[None, :]).sum())
            if (dy, dx) != (0, 0):
                ey = sy[:, dy + 2] == cy
                ex = sx[:, dx + 2] == cx
                selfref += int((ey[:, None] & ex[None, :]).sum())
        res[name] = dict(taps=len(taps) * h * w, violations=viol, self_reads=selfref)
    return res


def mux_inputs(mode, nmax=12):
    """Distinct source positions (0 = newest row/column) each tap selects, over
    frame sizes N = 2..nmax and all centres; = mux width in win5."""
    out = {}
    for d in (-2, -1, 1, 2):
        pos = set()
        pos_n_ge5 = set()
        for n in range(2, nmax + 1):
            st = src_table(n, mode)
            for c in range(n):
                p = c + 2 - int(st[c, d + 2])
                pos.add(p)
                if n >= 5:
                    pos_n_ge5.add(p)
        assert all(0 <= p <= 4 for p in pos)
        out[str(d)] = dict(inputs_all_N=len(pos), inputs_N_ge_5=len(pos_n_ge5),
                           positions=sorted(pos))
    return out


def t1_border():
    frames = syn_frames()
    modes = list(BORDER_MODES)
    rows = []
    interior_identical = True
    delta = {m: dict(ring01=[], ring23=[]) for m in modes[1:]}
    dpc = {m: dict(defects_d0=0, defects_d1=0, detected_d0=0, detected_d1=0, false_fires=0) for m in modes}
    ring_px = 0
    for j in frames:
        raw, cfg, rec, gt = S.load_frame(j)
        h, w = raw.shape
        dmap = gt["defect_map"]
        g = gt["srgb"]
        dist = dist_to_border(h, w)
        m01, m23, mi = dist < 2, (dist >= 2) & (dist < 4), dist >= 4
        ring_px += int(m01.sum())
        row = dict(frame=rec["name"])
        ref = None
        for m in modes:
            t = chain_variant(raw, cfg, m)
            o8 = t["gamma"].transpose(1, 2, 0)
            if ref is None:
                ref = o8
            elif not np.array_equal(ref[mi], o8[mi]):
                interior_identical = False
            row[f"psnr_ring01_{m}"] = r(psnr(o8[m01], g[m01]), 2)
            row[f"psnr_ring23_{m}"] = r(psnr(o8[m23], g[m23]), 2)
            f = t["dpc_fire"]
            for dd in (0, 1):
                md = (dist == dd) & (dmap > 0)
                dpc[m][f"defects_d{dd}"] += int(md.sum())
                dpc[m][f"detected_d{dd}"] += int((md & f).sum())
            dpc[m]["false_fires"] += int((m01 & (dmap == 0) & f).sum())
        for m in modes[1:]:
            delta[m]["ring01"].append(row[f"psnr_ring01_{m}"] - row["psnr_ring01_reflect"])
            delta[m]["ring23"].append(row[f"psnr_ring23_{m}"] - row["psnr_ring23_reflect"])
        rows.append(row)
    summ = {}
    for m, d in delta.items():
        summ[m] = dict(mean_delta_ring01_db=r(np.mean(d["ring01"]), 2), min_delta_ring01_db=r(np.min(d["ring01"]), 2),
                       max_delta_ring01_db=r(np.max(d["ring01"]), 2), mean_delta_ring23_db=r(np.mean(d["ring23"]), 2),
                       frames_worse_ring01=int(sum(x < 0 for x in d["ring01"])))
    return dict(frames=rows, n_frames=len(rows), modes=modes, vs_reflect=summ,
                interior_identical=interior_identical, ring01_pixels=ring_px, dpc_ring01=dpc,
                parity_640x480={m: parity_violations(480, 640, m) for m in modes},
                mux={m: mux_inputs(m) for m in modes})


# ==========================================================================
# T2 line buffers vs MAX_W
# ==========================================================================
def dp16kd_configs(depth, width):
    """Blocks per (depth x width) memory for each DP16KD aspect ratio."""
    cfgs = {"1024x18": (1024, 18), "2048x9": (2048, 9), "4096x4": (4096, 4), "8192x2": (8192, 2),
            "16384x1": (16384, 1)}
    return {k: -(-depth // d) * -(-width // wd) for k, (d, wd) in cfgs.items()}


def t2_linebuf(synth):
    out = []
    for mw in (512, 1024, 2048, 4096):
        base = os.path.join(BUILD, f"win5_maxw{mw}")
        if synth or not os.path.exists(base + ".net.json"):
            yosys(f"read_verilog -sv -Irtl rtl/win5.sv; chparam -set MAXW {mw} win5; "
                  f"synth_ecp5 -top win5 -json {base}.net.json; tee -q -o {base}.stat.json stat -json",
                  base + ".log")
        cells = stat_cells(base + ".stat.json", "win5")
        net = json.load(open(base + ".net.json"))["modules"]["win5"]["cells"]
        per_mem = {}
        for n, c in net.items():
            if c["type"] == "DP16KD":
                mem = n.split(".")[0].lstrip("\\")
                wd = int(c["parameters"]["DATA_WIDTH_B"], 2)
                e = per_mem.setdefault(mem, dict(blocks=0, port_width=wd))
                e["blocks"] += 1
        out.append(dict(MAXW=mw, DP16KD=cells.get("DP16KD", 0), LUT4=cells.get("LUT4", 0),
                        TRELLIS_FF=cells.get("TRELLIS_FF", 0), DPR16X4=cells.get("TRELLIS_DPR16X4", 0),
                        per_memory=per_mem, bits_per_buffer=mw * 13,
                        ideal_blocks_by_capacity=-(-mw * 13 // 18432),
                        configs_13b=dp16kd_configs(mw, 13), configs_12b=dp16kd_configs(mw, 12)))
    return dict(win5=out, note="per window generator (isp_top has 2); WIDTH register is 12 bits (max 4095), "
                               "so MAXW=4096 also needs a 13-bit WIDTH")


# ==========================================================================
# T3 CCM fraction bits
# ==========================================================================
def cc_frame(Mf, w=360, h=240):
    img, patches = S.colorchecker(w, h, gap_frac=0.0)
    old = S.ccm_matrix
    try:
        S.ccm_matrix = lambda q=None: np.asarray(Mf, np.float64)
        raw, gt, cfg = S.synthesize(img, phase=0, raw_bits=12, illum="6500K", seed=7, noise=False,
                                    defects=False, ccm_q10=[1024, 0, 0, 0, 1024, 0, 0, 0, 1024])
    finally:
        S.ccm_matrix = old
    cfg = dict(cfg)
    cfg["GAMMA"] = [R.srgb_gamma_lut()] * 3
    return raw.astype(np.int64), cfg, patches, gt


def quantize(Mf, f, rowsum):
    q = np.round(np.asarray(Mf) * (1 << f)).astype(np.int64)
    if rowsum:
        for i in range(3):
            target = int(round(float(np.sum(Mf[i])) * (1 << f)))
            q[i, i] += target - q[i].sum()
    return q


def ccm_q(rgb, q, f):
    out = np.einsum("ij,jhw->ihw", q, rgb)
    return np.clip((out + (1 << (f - 1))) >> f, 0, 4095).astype(np.int64)


def ccm_float(rgb, Mf):
    out = np.einsum("ij,jhw->ihw", np.asarray(Mf, np.float64), rgb.astype(np.float64))
    return np.clip(np.floor(out + 0.5), 0, 4095).astype(np.int64)


def t3_ccm():
    mats = {"sensor (synthetic, defined in Q10)": np.asarray(S.SENSOR_CCM_Q10, np.float64).reshape(3, 3) / 1024}
    if have_ext():
        _, rows = yml_ccm_q10()
        mats["Infinite-ISP Indoor1 (float from configs.yml)"] = np.asarray(rows, np.float64)
    else:
        mats["Infinite-ISP Indoor1 (Q10 fallback, data/ext missing)"] = np.asarray(
            [2256, -1116, -116, -300, 1340, -16, 60, -908, 1872], np.float64).reshape(3, 3) / 1024
    # a matrix that is on no binary grid: sensor CCM + uniform(-0.02, 0.02) off-diagonal, rows sum to 1
    rng = np.random.default_rng(3)
    P = mats["sensor (synthetic, defined in Q10)"].copy()
    for i in range(3):
        for k in range(3):
            if i != k:
                P[i, k] += rng.uniform(-0.02, 0.02)
        P[i, i] = 1.0 - (P[i].sum() - P[i, i])
    mats["off-grid (sensor + U(+-0.02) off-diagonal, seed 3)"] = P
    res = {}
    for name, Mf in mats.items():
        raw, cfg, patches, gt = cc_frame(Mf)
        x = R.stage_wb(R.stage_dpc(R.stage_blc(raw, cfg), cfg), cfg)
        rgb = R.stage_demosaic(x, cfg)
        lut = cfg["GAMMA"][0]
        gtm = patch_means(gt["srgb"], patches)

        def to8(lin):
            return np.stack([lut[lin[i]] for i in range(3)]).transpose(1, 2, 0)

        ref8 = to8(ccm_float(rgb, Mf))
        refm = patch_means(ref8, patches)
        de_ref = de2000(refm, gtm)
        rows = [dict(variant="float CCM", frac_bits=None, max_coef_err=0.0, de_mean_vs_gt=r(de_ref.mean()),
                     de_max_vs_gt=r(de_ref.max()), de_gray_vs_gt=r(de_ref[GRAY].mean()),
                     de_mean_vs_float=0.0, de_max_vs_float=0.0)]
        for f in (6, 8, 10, 12):
            for rowsum in (False, True):
                q = quantize(Mf, f, rowsum)
                assert np.all(np.abs(q) < 32768)
                o8 = to8(ccm_q(rgb, q, f))
                om = patch_means(o8, patches)
                d = de2000(om, gtm)
                dfl = de2000(om, refm)
                rows.append(dict(variant=f"Q{f} {'row-sum kept' if rowsum else 'plain round'}", frac_bits=f,
                                 rowsum=rowsum, coef=q.reshape(-1).tolist(),
                                 max_coef_err=r(np.abs(q / (1 << f) - Mf).max(), 5),
                                 out_err_bound_lsb12=r(np.abs(q / (1 << f) - Mf).sum(1).max() * 4095, 2),
                                 range_s16=f"+-{2 ** (15 - f)}",
                                 de_mean_vs_gt=r(d.mean()), de_max_vs_gt=r(d.max()),
                                 de_gray_vs_gt=r(d[GRAY].mean()),
                                 de_mean_vs_float=r(dfl.mean()), de_max_vs_float=r(dfl.max())))
        res[name] = dict(max_abs_coef=r(np.abs(Mf).max(), 4), row_sums=[r(v, 5) for v in Mf.sum(1)],
                         rows=rows)
    return dict(frame="noise-free, defect-free ColorChecker-only 360x240 RAW12 6500K RGGB (raw_synth with the "
                      "matrix as the sensor CCM)", matrices=res)


# ==========================================================================
# T4 gamma LUT vs PWL
# ==========================================================================
def pwl_segments(scheme, k):
    """Returns (idx(x), dx(x), knots list) for x = 0..4095.
    uniform: 2^k equal segments.  octave: [0,32) + 7 octaves [2^e, 2^(e+1)), e=5..11, each split in 2^k."""
    x = np.arange(4096)
    if scheme == "uniform":
        sh = 12 - k
        idx, dx = x >> sh, x & ((1 << sh) - 1)
        knots = [i << sh for i in range(1 << k)] + [4096]
        return idx, dx, knots
    idx = np.zeros(4096, np.int64)
    dx = np.zeros(4096, np.int64)
    knots = []
    for reg in range(8):
        base = 0 if reg == 0 else 1 << (4 + reg)
        wlog = 5 if reg == 0 else 4 + reg
        sh = wlog - k
        sel = (x >= base) & (x < base + (1 << wlog)) if reg else (x < 32)
        xr = x[sel] - base
        idx[sel] = (reg << k) | (xr >> sh)
        dx[sel] = xr & ((1 << sh) - 1)
        knots += [base + (i << sh) for i in range(1 << k)]
    return idx, dx, knots + [4096]


def pwl_table(knots):
    f = lambda v: 255.0 * R.srgb_oetf(np.asarray(v, np.float64) / 4095.0)  # noqa: E731
    Y, Sl = [], []
    for a, b in zip(knots[:-1], knots[1:]):
        s = int(round((f(b) - f(a)) / (b - a) * 65536))
        xs = np.arange(a, b)
        dev = f(xs) - (f(a) + s / 65536.0 * (xs - a))
        y0 = float(f(a)) + (dev.max() + dev.min()) / 2
        Y.append(int(min(65535, max(0, round(y0 * 256)))))
        Sl.append(s)
    assert max(Sl) < 65536 and min(Sl) >= 0
    return np.array(Y, np.int64), np.array(Sl, np.int64)


def pwl_eval(scheme, k):
    idx, dx, knots = pwl_segments(scheme, k)
    Y, Sl = pwl_table(knots)
    out = np.clip((Y[idx] * 256 + Sl[idx] * dx + 32768) >> 16, 0, 255)
    lut = R.srgb_gamma_lut()
    e = np.abs(out - lut)
    flt = 255.0 * R.srgb_oetf(np.arange(4096) / 4095.0)
    return dict(scheme=scheme, segments=len(knots) - 1, dx_bits=int(dx.max()).bit_length(),
                max_err_codes=int(e.max()), mean_err_codes=r(e.mean(), 4),
                codes_differing=int((e > 0).sum()), pct_differing=r(100 * (e > 0).mean(), 2),
                max_err_vs_float=r(np.abs(out - flt).max(), 3),
                monotonic=bool(np.all(np.diff(out) >= 0)), worst_input=int(np.argmax(e)))


def pwl_sv(scheme, k, name):
    """Programmable 3-channel PWL gamma: per channel a table {Y u8.8, slope u0.16/LSB} written by an
    AXI-like port, one multiply-add, 2-cycle latency."""
    idx, dx, knots = pwl_segments(scheme, k)
    n = len(knots) - 1
    iw = (n - 1).bit_length()
    dxw = max(1, int(dx.max()).bit_length())
    L = [f"module {name} (", "  input  logic clk, input logic ce,",
         "  input  logic [35:0] in_rgb, output logic [23:0] out_rgb,",
         f"  input  logic [1:0] tsel, input logic [{iw - 1}:0] taddr, input logic twe, input logic [31:0] twdata);",
         "  genvar c;", "  generate for (c = 0; c < 3; c = c + 1) begin : g_ch",
         f"    logic [31:0] tab [0:{n - 1}];",
         "    always_ff @(posedge clk) if (twe && tsel == c) tab[taddr] <= twdata;",
         "    logic [11:0] x;", "    assign x = in_rgb[(2-c)*12 +: 12];",
         f"    logic [{iw - 1}:0] idx; logic [{dxw - 1}:0] dx;", "    always_comb begin"]
    if scheme == "uniform":
        sh = 12 - k
        L += [f"      idx = x[11:{sh}];", f"      dx = x[{sh - 1}:0];"]
    else:
        L += ["      casez (x[11:5])"]
        for reg in range(7, -1, -1):
            wlog = 5 if reg == 0 else 4 + reg
            sh = wlog - k
            pat = "0" * (7 - reg) + ("1" + "?" * (reg - 1) if reg else "")
            pat = pat if reg else "0000000"
            sub = f"x[{wlog - 1}:{sh}]" if k else ""
            idxe = f"{{3'd{reg}, {sub}}}" if k else f"3'd{reg}"
            L += [f"        7'b{pat}: begin idx = {idxe}; dx = {dxw}'(x[{sh - 1}:0]); end"]
        L += ["        default: begin idx = '0; dx = '0; end", "      endcase"]
    L += ["    end",
          f"    logic [31:0] t_q; logic [{dxw - 1}:0] dx_q;",
          "    always_ff @(posedge clk) if (ce) begin t_q <= tab[idx]; dx_q <= dx; end",
          "    logic [33:0] prod, acc; logic [7:0] o;",
          "    assign prod = t_q[15:0] * dx_q;                       // slope u0.16 x dx",
          "    assign acc = {10'b0, t_q[31:16], 8'b0} + prod + 34'd32768;  // Y u8.8 << 8",
          "    always_ff @(posedge clk) if (ce) o <= (acc[33:24] != 0) ? 8'hFF : acc[23:16];",
          "    assign out_rgb[(2-c)*8 +: 8] = o;",
          "  end endgenerate", "endmodule", ""]
    return "\n".join(L)


def pwl_sim(scheme, k, nm, sv_path):
    """Icarus check: generated PWL RTL == Python model for all 4096 inputs on all 3 channels.
    Returns the mismatch count, or None if iverilog is not available."""
    from shutil import which
    if not which("iverilog"):
        return None
    idx, dx, knots = pwl_segments(scheme, k)
    Y, Sl = pwl_table(knots)
    n = len(knots) - 1
    exp = np.clip((Y[idx] * 256 + Sl[idx] * dx + 32768) >> 16, 0, 255)
    ef = os.path.join(BUILD, nm + "_exp.txt")
    open(ef, "w").write("\n".join(str(int(v)) for v in exp) + "\n")
    tb = [f"module tb_{nm};", "logic clk = 0; logic [35:0] in_rgb; logic [23:0] out_rgb; logic [1:0] tsel;",
          f"logic [{(n - 1).bit_length() - 1}:0] taddr; logic twe; logic [31:0] twdata; logic [11:0] xx;",
          "integer i, c, f, err = 0; integer ex [0:4095];",
          f"{nm} dut(.clk(clk), .ce(1'b1), .in_rgb(in_rgb), .out_rgb(out_rgb), .tsel(tsel), .taddr(taddr), "
          ".twe(twe), .twdata(twdata));",
          "initial begin",
          f'  f = $fopen("{ef}", "r"); for (i = 0; i < 4096; i = i + 1) c = $fscanf(f, "%d", ex[i]);',
          "  twe = 1; in_rgb = 0;"]
    for ch in range(3):
        for i in range(n):
            tb.append(f"  tsel = {ch}; taddr = {i}; twdata = {{16'd{Y[i]}, 16'd{Sl[i]}}}; #1 clk = 1; #1 clk = 0;")
    tb += ["  twe = 0;",
           "  for (i = 0; i <= 4096; i = i + 1) begin",
           "    xx = i; in_rgb = {xx, xx, xx}; #1 clk = 1; #1 clk = 0;",
           "    if (i >= 1 && (out_rgb[7:0] !== ex[i-1] || out_rgb[15:8] !== ex[i-1] || out_rgb[23:16] !== ex[i-1]))",
           "      err = err + 1;",
           "  end",
           '  $display("MISMATCHES %0d", err); $finish;', "end", "endmodule", ""]
    tbp = os.path.join(BUILD, f"tb_{nm}.sv")
    open(tbp, "w").write("\n".join(tb))
    vvp = os.path.join(BUILD, nm + ".vvp")
    subprocess.run(["iverilog", "-g2012", "-o", vvp, tbp, sv_path], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    out = subprocess.run(["vvp", "-n", vvp], check=True, capture_output=True, text=True).stdout
    return int(re.search(r"MISMATCHES (\d+)", out).group(1))


def t4_gamma(synth):
    base = os.path.join(BUILD, "gamma")
    if synth or not os.path.exists(base + ".stat.json"):
        yosys(f"read_verilog -sv -Irtl rtl/gamma.sv; synth_ecp5 -top gamma; tee -q -o {base}.stat.json stat -json",
              base + ".log")
    g = stat_cells(base + ".stat.json", "gamma")
    pw = []
    for scheme, ks in (("uniform", (4, 5, 6)), ("octave", (1, 2, 3))):
        for k in ks:
            e = pwl_eval(scheme, k)
            nm = f"pwl_{scheme}_{e['segments']}"
            b = os.path.join(BUILD, nm)
            if synth or not os.path.exists(b + ".stat.json"):
                open(b + ".sv", "w").write(pwl_sv(scheme, k, nm))
                yosys(f"read_verilog -sv {b}.sv; synth_ecp5 -top {nm}; tee -q -o {b}.stat.json stat -json",
                      b + ".log")
            e["rtl_vs_model_mismatches"] = pwl_sim(scheme, k, nm, b + ".sv")
            c = stat_cells(b + ".stat.json", nm)
            e["synth"] = dict(DP16KD=c.get("DP16KD", 0), MULT18X18D=c.get("MULT18X18D", 0),
                              LUT4=c.get("LUT4", 0), TRELLIS_FF=c.get("TRELLIS_FF", 0),
                              DPR16X4=c.get("TRELLIS_DPR16X4", 0), CCU2C=c.get("CCU2C", 0))
            pw.append(e)
    # self-check: the PWL RTL formula == the Python model (acc = Y<<8 + S*dx + 2^15, >> 16)
    return dict(lut=dict(DP16KD=g.get("DP16KD", 0), LUT4=g.get("LUT4", 0), TRELLIS_FF=g.get("TRELLIS_FF", 0),
                         MULT18X18D=g.get("MULT18X18D", 0), bits=3 * 4096 * 8,
                         configs_4096x8=dp16kd_configs(4096, 8)),
                pwl=pw, pwl_format="table word {Y u8.8, slope u0.16 codes/LSB}; out = clamp((Y<<8 + slope*dx + 2^15)>>16)")


# ==========================================================================
# T5 global ce vs elastic
# ==========================================================================
# stage boundaries of isp_top (data + sideband bits carried, without valid); from rtl/isp_top.sv
BOUNDARIES = [
    ("frame_guard -> blc", 15, "o_data 12 + drop + xodd + yodd"),
    ("blc -> win5#1", 13, "12 + drop"),
    ("win5#1 -> dpc", 326, "300-bit window + sb + x/y 22 + sof/eol/eof"),
    ("dpc -> wb/awb_stats", 18, "12 + sb + x/y parity 2 + sof/eol/eof"),
    ("wb -> win5#2", 13, "12 + sb"),
    ("win5#2 -> demosaic", 326, "300-bit window + sb + x/y 22 + sof/eol/eof"),
    ("demosaic -> ccm", 40, "36 + sb 4"),
    ("ccm -> gamma", 40, "36 + sb 4"),
    ("gamma -> csc", 28, "24 + sb 4"),
]


def t5_ce(synth):
    base = os.path.join(BUILD, "pnr_wrapper")
    if synth or not os.path.exists(base + ".json"):
        src = " ".join(sorted(glob.glob(os.path.join("rtl", "*.sv"))))
        yosys(f"read_verilog -sv -Irtl {src}; synth_ecp5 -top pnr_wrapper -json {base}.json; "
              f"tee -q -o {base}.stat.json stat -json", base + ".log")
    m = json.load(open(base + ".json"))["modules"]["pnr_wrapper"]
    cells = m["cells"]
    ce = m["netnames"]["u_isp.ce"]["bits"][0]
    drv = {}
    for n, c in cells.items():
        for p, bits in c["connections"].items():
            if c["port_directions"].get(p) == "output":
                for b in bits:
                    drv[b] = n
    memo = {}

    def in_cone(b, depth=0):           # is ce in the combinational fan-in of bit b?
        if b == ce:
            return True
        if isinstance(b, str) or depth > 8:
            return False
        if b in memo:
            return memo[b]
        c = cells.get(drv.get(b))
        res = False
        if c is not None and c["type"] in ("LUT4", "PFUMX", "L6MUX21", "CCU2C"):
            res = any(in_cone(x, depth + 1) for p, bs in c["connections"].items()
                      if c["port_directions"][p] == "input" for x in bs)
        memo[b] = res
        return res

    direct_sinks = 0
    for c in cells.values():
        for p, bits in c["connections"].items():
            if c["port_directions"].get(p) == "input":
                direct_sinks += bits.count(ce)
    ffs = [c for c in cells.values() if c["type"] == "TRELLIS_FF"]
    ff_en = [c for c in ffs if "CE" in c["connections"]]
    n_direct = sum(1 for c in ff_en if c["connections"]["CE"][0] == ce)
    n_cone = sum(1 for c in ff_en if c["connections"]["CE"][0] != ce and in_cone(c["connections"]["CE"][0]))
    en_nets = len({c["connections"]["CE"][0] for c in ff_en})
    hard = {}
    for t in ("DP16KD", "MULT18X18D"):
        tot = pins = gated = 0
        for c in cells.values():
            if c["type"] != t:
                continue
            tot += 1
            g = False
            for p, bits in c["connections"].items():
                if re.fullmatch(r"O?CE[AB0-9]*", p) and bits and bits[0] not in ("0", "1", "x"):
                    pins += 1
                    if in_cone(bits[0]):
                        g = True
            gated += g
        hard[t] = dict(total=tot, with_ce_in_cone=gated)
    sk_naive = sum(2 * w for _, w, _ in BOUNDARIES)
    sk_stream = sum(2 * w for n, w, _ in BOUNDARIES if "win5#" not in n.split("->")[0])
    ppa = None
    pp = os.path.join(REPORTS, "ppa.md")
    if os.path.exists(pp):
        sec = re.search(r"^## Place & route.*?$(.*?)(?=^## )", open(pp).read(), re.M | re.S)
        body = [ln.strip() for ln in (sec.group(1) if sec else "").splitlines() if ln.strip()]
        hits = [ln for ln in body if re.search(r"MHz|critical", ln, re.I)]
        ppa = hits[:12] if hits else None
    return dict(ff_total=len(ffs), ff_with_enable=len(ff_en), ff_enable_is_ce=n_direct,
                ff_enable_derived_from_ce=n_cone, ff_gated_by_ce=n_direct + n_cone,
                ce_direct_sink_pins=direct_sinks, distinct_ff_enable_nets=en_nets, hard_blocks=hard,
                boundaries=[dict(boundary=n, width=w, what=d) for n, w, d in BOUNDARIES],
                skid_ff_all_boundaries=sk_naive, skid_ff_stream_boundaries_only=sk_stream,
                ppa_md_lines=ppa)


# ==========================================================================
# T6 throughput
# ==========================================================================
def shadow_bits():
    txt = open(os.path.join(ROOT, "docs", "regmap.md")).read()
    bits = 0
    for m in re.finditer(r"^\| 0x[0-9A-F]+ \| (\w+) \| RW \| (\d+) \|", txt, re.M):
        name, w = m.group(1), int(m.group(2))
        bits += 7 if name == "CTRL" else w      # CTRL: only the 7 bypass bits are shadowed
    return bits


def t6_throughput():
    rows = []
    for d in csv.DictReader(open(os.path.join(REPORTS, "throughput.csv"))):
        W, H, cyc = int(d["W"]), int(d["H"]), int(d["cycles_per_frame"])
        formula = W * H + 4 * W + 40      # +30 in v1.0; LSC (8 stages) and AF taps added 10
        rows.append(dict(W=W, H=H, pixels=W * H, cycles=cyc, formula=formula, formula_matches=cyc == formula,
                         overhead=cyc - W * H, overhead_pct=r(100 * (cyc - W * H) / (W * H), 3),
                         overhead_lines=r((cyc - W * H) / W, 2),
                         frame_ms_at_fclk=r(cyc / (F_CLK_MHZ * 1e3), 3),
                         fps_at_fclk=r(F_CLK_MHZ * 1e6 / cyc, 2)))
    sb = shadow_bits()
    # CEA-861 vertical blanking (total - active lines): 1080p 1125-1080, 480p 525-480
    cea = {"1920x1080": 1125 - 1080, "640x480": 525 - 480}
    for x in rows:
        vb = cea.get(f"{x['W']}x{x['H']}")
        x["cea861_vblank_lines"] = vb
        x["hidden_by_cea_vblank"] = None if vb is None else bool(x["overhead"] <= vb * x["W"])
    return dict(rows=rows, f_clk_mhz=F_CLK_MHZ, shadow_bits=sb,
                per_stage_pipelining_extra_ff=sb,
                note="alternative = second (pending) copy of the shadow set per stage group "
                     "+ continuous-frame win5 (drain overlapped with next frame)")


# ==========================================================================
# T7 statistics split
# ==========================================================================
def stats_with(img, cfg, dark, sat):
    c = dict(cfg)
    c["AWB_DARK_THR"], c["AWB_SAT_THR"] = dark, sat
    return R.stage_awb_stats(img, c)


def t7_stats():
    txt = open(os.path.join(ROOT, "docs", "regmap.md")).read()
    awb_regs = re.findall(r"\| (AWB_(?:SUM|CNT)_\w+) \| RO \|", txt)
    nbytes = 4 * len(awb_regs)
    alt = []
    for W, H in ((640, 480), (1920, 1080), (2048, 2048)):
        alt.append(dict(W=W, H=H, hw_stats_bytes=nbytes,
                        thumb_1_8_rgb888_bytes=(W // 8) * (H // 8) * 3,
                        thumb_1_16_rgb888_bytes=(W // 16) * (H // 16) * 3,
                        zones_32x32_3x32b_bytes=32 * 32 * 3 * 4,
                        raw_frame_bytes_16b=W * H * 2))
    # bit widths at MAX_W x MAX_H = 2048 x 2048, value < AWB_SAT_THR max 4095
    npx = 2048 * 2048
    n_g, n_rb = npx // 2, npx // 4
    sum_g = n_g * 4094
    prod = (sum_g * n_rb) << 8
    widths = dict(max_count_G=n_g, count_bits_needed=n_g.bit_length(), max_sum_G=sum_g,
                  sum_bits_needed=sum_g.bit_length(), fw_numerator_bits=prod.bit_length(),
                  fw_denominator_bits=(sum_g * n_g).bit_length())
    # thresholds: gray-world fixed point with (64, 4000) vs no thresholds (-1, 4096)
    thr = []
    for j in syn_frames(noisy_only=True) + real_frames():
        raw, cfg, rec, gt = S.load_frame(j)
        img = R.stage_dpc(R.stage_blc(raw, cfg), cfg)
        blc = R.stage_blc(raw, cfg)
        a = stats_with(img, cfg, cfg["AWB_DARK_THR"], cfg["AWB_SAT_THR"])
        b = stats_with(img, cfg, -1, 4096)
        p = stats_with(blc, cfg, cfg["AWB_DARK_THR"], cfg["AWB_SAT_THR"])   # pre-DPC statistics
        fa, fb, fp = awb_fw.fixed_point(a), awb_fw.fixed_point(b), awb_fw.fixed_point(p)
        if fa is None or fb is None:
            continue
        excl = 1 - sum(a["CNT"]) / img.size
        thr.append(dict(frame=rec["name"], excluded_pct=r(100 * excl, 2), fp_thr=fa, fp_nothr=fb,
                        dR_pct=r(100 * (fb[0] - fa[0]) / fa[0], 2), dB_pct=r(100 * (fb[2] - fa[2]) / fa[2], 2),
                        pre_dpc_fp=fp, pre_dpc_dR_lsb=fp[0] - fa[0], pre_dpc_dB_lsb=fp[2] - fa[2]))
    worst = max(thr, key=lambda t: max(abs(t["dR_pct"]), abs(t["dB_pct"])))
    return dict(awb_registers=awb_regs, bytes_per_frame=nbytes, divisions_per_frame=2, alternatives=alt,
                bit_widths_2048x2048=widths, thresholds=thr, n_threshold_frames=len(thr),
                mean_abs_gain_change_pct=r(np.mean([max(abs(t["dR_pct"]), abs(t["dB_pct"])) for t in thr]), 2),
                worst_threshold_frame=worst,
                max_pre_dpc_change_lsb=int(max(max(abs(t["pre_dpc_dR_lsb"]), abs(t["pre_dpc_dB_lsb"])) for t in thr)),
                max_pre_dpc_frame=max(thr, key=lambda t: max(abs(t["pre_dpc_dR_lsb"]),
                                                              abs(t["pre_dpc_dB_lsb"])))["frame"])


# ==========================================================================
# T8 gray world on ColorChecker-only
# ==========================================================================
def quads(img, cfg):
    """Per 2x2 Bayer quad (R, (Gr+Gb)/2, B) of an even-sized frame."""
    col = R.colour_map(*img.shape, cfg["CFA_PHASE"])
    h, w = img.shape
    q = lambda a: a[:h // 2 * 2, :w // 2 * 2].reshape(h // 2, 2, w // 2, 2).transpose(0, 2, 1, 3).reshape(-1, 4)  # noqa
    v, c = q(img).astype(np.float64), q(col)
    R_ = (v * (c == 0)).sum(1)
    G_ = (v * (c == 1)).sum(1) / 2
    B_ = (v * (c == 2)).sum(1)
    return R_, G_, B_


def gains_from(sr, sg, sb):
    return [int(min(4095, max(256, round(256 * sg / sr)))), 256, int(min(4095, max(256, round(256 * sg / sb))))]


def patch_de(raw, cfg, rec, gt, gains):
    """dE00 of all 24 patches with the given WB gains."""
    c2 = dict(cfg)
    c2["WB_GAIN"] = list(gains)
    t = R.run_chain(raw, c2)
    ps = rec["patches"]
    return de2000(patch_means(t["gamma"].transpose(1, 2, 0), ps), patch_means(gt["srgb"], ps))


def t8_grayworld():
    cc = np.array([c for _, c in S.COLORCHECKER_SRGB8]) / 255.0
    lin = R.srgb_eotf_inv(cc)
    m = lin.mean(0)
    cam = lin @ np.linalg.inv(S.ccm_matrix()).T
    mc = cam.mean(0)
    rows = []
    for j in sorted(glob.glob(os.path.join(DATA, "*cconly_*.json"))):
        raw, cfg, rec, gt = S.load_frame(j)
        img = R.stage_dpc(R.stage_blc(raw, cfg), cfg)
        st = R.stage_awb_stats(img, cfg)
        ideal = list(cfg["WB_GAIN"])
        variants = {"ideal (illuminant inverse)": ideal, "gray world (firmware fixed point)": awb_fw.fixed_point(st)}
        Rq, Gq, Bq = quads(img, cfg)
        ok = (np.minimum(np.minimum(Rq, Gq), Bq) > cfg["AWB_DARK_THR"]) & \
             (np.maximum(np.maximum(Rq, Gq), Bq) < cfg["AWB_SAT_THR"])
        # white patch: mean of the brightest 2 % of valid quads (by G)
        thr = np.quantile(Gq[ok], 0.98)
        sel = ok & (Gq >= thr)
        variants["white patch (top 2 % quads)"] = gains_from(Rq[sel].sum(), Gq[sel].sum(), Bq[sel].sum())
        # gray-pixel (blind): start from gray world, keep near-neutral quads, 4 iterations
        g = variants["gray world (firmware fixed point)"]
        for _ in range(4):
            rr = Rq * g[0] / 256
            bb = Bq * g[2] / 256
            with np.errstate(divide="ignore", invalid="ignore"):
                keep = ok & (np.abs(np.log(rr / Gq)) < 0.10) & (np.abs(np.log(bb / Gq)) < 0.10)
            if keep.sum() < 16:
                break
            g = gains_from(Rq[keep].sum(), Gq[keep].sum(), Bq[keep].sum())
        variants["gray pixel (blind, |log chroma| < 0.10, 4 iter)"] = g
        variants["gray-patch mask (oracle: patches 19-23)"] = None
        mask = np.zeros(img.shape, bool)
        for i in range(18, 23):
            x0, y0, x1, y1 = rec["patches"][i]["box"]
            mask[y0:y1, x0:x1] = True
        col = R.colour_map(*img.shape, cfg["CFA_PHASE"])
        s = [img[mask & (col == c)].astype(np.float64).mean() for c in range(3)]
        variants["gray-patch mask (oracle: patches 19-23)"] = gains_from(s[0], s[1], s[2])
        vr = []
        for nm, gg in variants.items():
            de24 = patch_de(raw, cfg, rec, gt, gg)
            de = de24[GRAY]
            vr.append(dict(method=nm, gains=list(gg), ratio_R=r(gg[0] / ideal[0]), ratio_B=r(gg[2] / ideal[2]),
                           gray_de_mean=r(de.mean(), 2), gray_de_max=r(de.max(), 2), all24_de_mean=r(de24.mean(), 2)))
        rows.append(dict(frame=rec["name"], ideal=ideal, methods=vr))
    return dict(linear_srgb_RG=r(m[0] / m[1], 4), linear_srgb_BG=r(m[2] / m[1], 4),
                camera_RG=r(mc[0] / mc[1], 4), camera_BG=r(mc[2] / mc[1], 4),
                predicted_ratio_R=r(mc[1] / mc[0], 4), predicted_ratio_B=r(mc[1] / mc[2], 4), frames=rows)


# ==========================================================================
# T9 DPC placement + comparator network
# ==========================================================================
def t9_dpc():
    acc = {k: dict(hot=0, hot_det=0, dead=0, dead_det=0, false=0, pixels=0, false_by_colour=[0, 0, 0])
           for k in ("before_wb", "after_wb")}
    for j in syn_frames(noisy_only=True):
        raw, cfg, rec, gt = S.load_frame(j)
        dmap = gt["defect_map"]
        col = R.colour_map(*raw.shape, cfg["CFA_PHASE"])
        blc = R.stage_blc(raw, cfg)
        _, fa = R.stage_dpc(blc, cfg, return_fire=True)
        _, fb = R.stage_dpc(R.stage_wb(blc, cfg), cfg, return_fire=True)
        for k, f in (("before_wb", fa), ("after_wb", fb)):
            a = acc[k]
            a["hot"] += int((dmap == 1).sum())
            a["dead"] += int((dmap == 2).sum())
            a["hot_det"] += int((f & (dmap == 1)).sum())
            a["dead_det"] += int((f & (dmap == 2)).sum())
            a["false"] += int((f & (dmap == 0)).sum())
            a["pixels"] += int(raw.size)
            for c in range(3):
                a["false_by_colour"][c] += int((f & (dmap == 0) & (col == c)).sum())
    for a in acc.values():
        a["hot_recall_pct"] = r(100 * a["hot_det"] / a["hot"], 1)
        a["dead_recall_pct"] = r(100 * a["dead_det"] / a["dead"], 1)
        a["false_rate_pct"] = r(100 * a["false"] / a["pixels"], 3)
    # 4-comparator middle-pair sum == 5-comparator sorting network sum
    rng = np.random.default_rng(1234)
    v = np.arange(16)
    ex = np.stack(np.meshgrid(v, v, v, v, indexing="ij"), -1).reshape(-1, 4)
    rnd = rng.integers(0, 4096, size=(500_000, 4))
    mism = 0
    for x in (ex, rnd):
        a, b, c, d = x.T
        four = np.maximum(np.minimum(a, b), np.minimum(c, d)) + np.minimum(np.maximum(a, b), np.maximum(c, d))
        s = np.sort(x, 1)
        mism += int((four != s[:, 1] + s[:, 2]).sum())
    return dict(placement=acc, comparator=dict(exhaustive_4bit_cases=int(len(ex)), random_12bit_cases=int(len(rnd)),
                                               mismatches=mism, comparators_5net=5, comparators_rtl=4,
                                               shared_with_max8_min8=2))


# ==========================================================================
# T10 MHC vs bilinear noise gain
# ==========================================================================
def t10_noise():
    rng = np.random.default_rng(42)
    h, w, sigma = 256, 256, 16.0
    flat = np.clip(np.round(1024 + rng.normal(0, sigma, (h, w))), 0, 4095).astype(np.int64)
    cfg = R.default_cfg(w, h)
    res = {}
    for mode, nm in ((0, "MHC"), (1, "bilinear")):
        c = dict(cfg)
        c["DEMOSAIC_MODE"] = mode
        rgb = R.stage_demosaic(flat, c)[:, 4:-4, 4:-4].astype(np.float64)
        site = R.site_map(h, w, 0)[4:-4, 4:-4]
        interp = []   # std of interpolated (non-native) samples only
        for ch, native in ((0, 0), (1, None), (2, 3)):
            m = (site != native) if native is not None else ((site == 0) | (site == 3))
            interp.append(rgb[ch][m].std() / sigma)
        res[nm] = dict(noise_gain_interpolated_RGB=[r(x, 3) for x in interp],
                       noise_gain_mean=r(np.mean(interp), 3))
    qtxt = open(os.path.join(REPORTS, "quality.md")).read()
    mm = re.search(r"Mean over (\d+) frames: MHC ([\d.]+) dB, bilinear ([\d.]+) dB", qtxt)
    return dict(sigma_in=sigma, gains=res,
                quality_md_mean=dict(frames=int(mm.group(1)), mhc=float(mm.group(2)), bilinear=float(mm.group(3)))
                if mm else None)


# ==========================================================================
# report
# ==========================================================================
def md(res, runtime):
    L = ["# Design trade-off measurements", "",
         "Generated by `scripts/tradeoffs.py` (`make -f mk/tradeoffs.mk tradeoffs`). Raw numbers: "
         "`reports/tradeoffs.json`. Interpretation: `docs/design-decisions.md`.", ""]
    t = res["T1_border"]
    ms = t["modes"]
    L += ["## T1 Border handling: reflect-101 (RTL) vs replicate vs mirror-about-centre", "",
          "Twin with the DPC and demosaic windows built by `np.pad(mode='reflect')` (RTL), `np.pad(mode='edge')` "
          "(replicate) or 'mirror about the centre' (an out-of-frame tap c+d is replaced by c-d), "
          f"{t['n_frames']} synthetic frames (<= 640x480), output sRGB vs ground truth. Ring 0-1 = pixels at "
          "distance 0..1 from the border, ring 2-3 = distance 2..3 (demosaic of DPC-changed pixels). Interior "
          f"(>= 4 px) identical in all variants: {t['interior_identical']}.", "",
          "| frame | " + " | ".join(f"ring 0-1 {m}" for m in ms) + " | " + " | ".join(f"ring 2-3 {m}" for m in ms) + " |",
          "|---" * (1 + 2 * len(ms)) + "|"]
    for f in t["frames"]:
        L.append(f"| {f['frame']} | " + " | ".join(str(f[f'psnr_ring01_{m}']) for m in ms) + " | "
                 + " | ".join(str(f[f'psnr_ring23_{m}']) for m in ms) + " |")
    L += ["", "| variant - reflect | mean dB ring 0-1 | min | max | frames worse | mean dB ring 2-3 |", "|---|---|---|---|---|---|"]
    for m, s in t["vs_reflect"].items():
        L.append(f"| {m} | {s['mean_delta_ring01_db']} | {s['min_delta_ring01_db']} | {s['max_delta_ring01_db']} | "
                 f"{s['frames_worse_ring01']}/{t['n_frames']} | {s['mean_delta_ring23_db']} |")
    L += ["", f"DPC on injected defects in ring 0-1 ({t['ring01_pixels']} px over all frames):", "",
          "| variant | defects at d=0 | detected | defects at d=1 | detected | false fires ring 0-1 |", "|---|---|---|---|---|---|"]
    for m, d in t["dpc_ring01"].items():
        L.append(f"| {m} | {d['defects_d0']} | {d['detected_d0']} | {d['defects_d1']} | {d['detected_d1']} | {d['false_fires']} |")
    L += ["", "CFA-parity violations / self-reads per 640x480 frame ((pixel, tap) pairs whose source pixel has the wrong "
              "CFA colour / is the centre pixel itself although d != 0):", "",
          "| tap set | taps | " + " | ".join(f"{m} viol. | {m} self" for m in ms) + " |", "|---" * (2 + 2 * len(ms)) + "|"]
    for k in TAPSETS:
        L.append(f"| {k} | {t['parity_640x480'][ms[0]][k]['taps']} | " + " | ".join(
            f"{t['parity_640x480'][m][k]['violations']} | {t['parity_640x480'][m][k]['self_reads']}" for m in ms) + " |")
    L += ["", "Mux inputs per tap in win5 (distinct source positions, 0 = newest row/column, over N = 2..12; "
              "N >= 5 in brackets):", "", "| tap | " + " | ".join(ms) + " |", "|---" * (1 + len(ms)) + "|"]
    for k in ("-2", "-1", "1", "2"):
        L.append(f"| {k} | " + " | ".join(
            f"{t['mux'][m][k]['inputs_all_N']} ({t['mux'][m][k]['inputs_N_ge_5']}) {t['mux'][m][k]['positions']}"
            for m in ms) + " |")

    t = res["T2_linebuf"]
    L += ["", "## T2 Line-buffer EBR vs MAX_W (one win5, yosys synth_ecp5)", "",
          "| MAXW | DP16KD | LUT4 | FF | per buffer (blocks @ port width) | best config 13 b / 12 b |",
          "|---|---|---|---|---|---|"]
    for w in t["win5"]:
        pm = ", ".join(f"{k}: {v['blocks']}@x{v['port_width']}" for k, v in sorted(w["per_memory"].items()))
        b13 = min(w["configs_13b"].values())
        b12 = min(w["configs_12b"].values())
        L.append(f"| {w['MAXW']} | {w['DP16KD']} | {w['LUT4']} | {w['TRELLIS_FF']} | {pm} | {b13} / {b12} |")
    L += ["", t["note"] + "."]

    t = res["T3_ccm"]
    L += ["", "## T3 CCM fraction bits vs CIEDE2000", "", t["frame"] + ".", ""]
    for nm, m in t["matrices"].items():
        L += [f"**{nm}** (max |c| {m['max_abs_coef']}, row sums {m['row_sums']})", "",
              "| variant | s16 range | max abs coef err | worst-case output err (u12 LSB) | dE00 mean vs GT | max | gray | "
              "dE00 mean vs float CCM | max |",
              "|---|---|---|---|---|---|---|---|---|"]
        for x in m["rows"]:
            L.append(f"| {x['variant']} | {x.get('range_s16', '-')} | {x['max_coef_err']} | "
                     f"{x.get('out_err_bound_lsb12', 0)} | {x['de_mean_vs_gt']} | "
                     f"{x['de_max_vs_gt']} | {x['de_gray_vs_gt']} | {x['de_mean_vs_float']} | {x['de_max_vs_float']} |")
        L.append("")

    t = res["T4_gamma"]
    g = t["lut"]
    L += ["## T4 Gamma LUT vs piecewise-linear", "",
          f"`rtl/gamma.sv` (3 x 4096x8, AXI-writable): DP16KD {g['DP16KD']}, LUT4 {g['LUT4']}, FF {g['TRELLIS_FF']}, "
          f"MULT18X18D {g['MULT18X18D']}. DP16KD configs for one 4096x8 table: {g['configs_4096x8']}.", "",
          f"PWL ({t['pwl_format']}), error vs the LUT in 8-bit codes, and synthesis of a programmable 3-channel PWL:", "",
          "| scheme | segments | dx bits | max err | mean err | codes differing | max err vs float | monotonic | "
          "DP16KD | MULT18X18D | LUT4 | FF | DPR16X4 | RTL vs model (Icarus, 4096 x 3) |",
          "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for p in t["pwl"]:
        s = p["synth"]
        sim = p["rtl_vs_model_mismatches"]
        L.append(f"| {p['scheme']} | {p['segments']} | {p['dx_bits']} | {p['max_err_codes']} | {p['mean_err_codes']} | "
                 f"{p['codes_differing']} ({p['pct_differing']} %) | {p['max_err_vs_float']} | {p['monotonic']} | "
                 f"{s['DP16KD']} | {s['MULT18X18D']} | {s['LUT4']} | {s['TRELLIS_FF']} | {s['DPR16X4']} | "
                 f"{'not run' if sim is None else f'{sim} mismatches'} |")

    t = res["T5_ce"]
    L += ["", "## T5 Global ce vs elastic pipeline", "",
          f"Synthesized `pnr_wrapper` (yosys synth_ecp5): {t['ff_total']} FFs, {t['ff_with_enable']} with a clock "
          f"enable; enable = `ce` directly: {t['ff_enable_is_ce']}, enable logic derived from `ce`: "
          f"{t['ff_enable_derived_from_ce']} (total gated by ce: {t['ff_gated_by_ce']}); `ce` net direct sink pins: "
          f"{t['ce_direct_sink_pins']}; distinct FF enable nets: {t['distinct_ff_enable_nets']}. Hard blocks with ce "
          f"in an enable cone: {t['hard_blocks']}.", "",
          "Elastic alternative: one 2-entry skid buffer (2 x width FFs) per stage boundary:", "",
          "| boundary | width | content |", "|---|---|---|"]
    for b in t["boundaries"]:
        L.append(f"| {b['boundary']} | {b['width']} | {b['what']} |")
    L += ["", f"Skid FFs at all boundaries: {t['skid_ff_all_boundaries']}; pixel-stream boundaries only (window "
              f"generator fused with its consumer): {t['skid_ff_stream_boundaries_only']}.", ""]
    L += (["P&R (reports/ppa.md):", ""] + [f"    {x}" for x in t["ppa_md_lines"]]) if t["ppa_md_lines"] else \
        ["P&R critical path: see reports/ppa.md (not present when this report was generated)."]

    t = res["T6_throughput"]
    L += ["", "## T6 SOF accepted only into an empty pipeline", "",
          f"From `reports/throughput.csv` (back-to-back frames, TVALID = TREADY = 1); frame time at {t['f_clk_mhz']} MHz.", "",
          "| W x H | cycles/frame | W*H+4W+30 | overhead | overhead % | = lines | ms @ fclk | fps @ fclk | "
          "CEA-861 vblank lines | hidden by vblank |",
          "|---|---|---|---|---|---|---|---|---|---|"]
    for x in t["rows"]:
        L.append(f"| {x['W']}x{x['H']} | {x['cycles']} | {x['formula']} ({'match' if x['formula_matches'] else 'MISMATCH'}) | "
                 f"{x['overhead']} | {x['overhead_pct']} | {x['overhead_lines']} | {x['frame_ms_at_fclk']} | {x['fps_at_fclk']} | "
                 f"{x['cea861_vblank_lines'] if x['cea861_vblank_lines'] is not None else '-'} | "
                 f"{x['hidden_by_cea_vblank'] if x['hidden_by_cea_vblank'] is not None else '-'} |")
    L += ["", f"Shadowed configuration: {t['shadow_bits']} bits (docs/regmap.md RW registers, CTRL = 7 bypass bits)."]

    t = res["T7_stats"]
    L += ["", "## T7 Hardware statistics vs firmware", "",
          f"Firmware reads {len(t['awb_registers'])} registers = {t['bytes_per_frame']} bytes/frame, "
          f"{t['divisions_per_frame']} integer divisions/frame.", "",
          "| frame | HW stats | 1/8 thumbnail RGB888 | 1/16 thumbnail | 32x32 zones x 3 x 32 b | RAW frame (16 b) |",
          "|---|---|---|---|---|---|"]
    for a in t["alternatives"]:
        L.append(f"| {a['W']}x{a['H']} | {a['hw_stats_bytes']} | {a['thumb_1_8_rgb888_bytes']} | "
                 f"{a['thumb_1_16_rgb888_bytes']} | {a['zones_32x32_3x32b_bytes']} | {a['raw_frame_bytes_16b']} |")
    w = t["bit_widths_2048x2048"]
    L += ["", f"Bit widths at 2048x2048: G count {w['max_count_G']} needs {w['count_bits_needed']} b (register 22), "
              f"G sum needs {w['sum_bits_needed']} b (register 36); firmware numerator (SumG*N_c)<<8 needs "
              f"{w['fw_numerator_bits']} b, denominator {w['fw_denominator_bits']} b (fits u64).", "",
          f"Thresholds DARK=64 / SAT=4000 vs none, gray-world fixed point, {t['n_threshold_frames']} frames "
          f"(synthetic noisy <= 640x480 + real 640x480): mean |gain change| {t['mean_abs_gain_change_pct']} %; "
          f"worst: {t['worst_threshold_frame']['frame']} ({t['worst_threshold_frame']['excluded_pct']} % px excluded, "
          f"R {t['worst_threshold_frame']['dR_pct']} %, B {t['worst_threshold_frame']['dB_pct']} %). "
          f"Statistics pre-DPC instead of post-DPC: max change {t['max_pre_dpc_change_lsb']} LSB "
          f"({t['max_pre_dpc_frame']}).", "",
          "| frame | px excluded % | gains thr | gains no thr | dR % | dB % |", "|---|---|---|---|---|---|"]
    for x in t["thresholds"]:
        L.append(f"| {x['frame']} | {x['excluded_pct']} | {x['fp_thr']} | {x['fp_nothr']} | {x['dR_pct']} | {x['dB_pct']} |")

    t = res["T8_grayworld"]
    L += ["", "## T8 Gray world on a ColorChecker-only scene", "",
          f"Linear sRGB mean of the 24 patches: R/G {t['linear_srgb_RG']}, B/G {t['linear_srgb_BG']}; in WB-balanced "
          f"camera space: R/G {t['camera_RG']}, B/G {t['camera_BG']} -> predicted gray-world gain ratio R "
          f"{t['predicted_ratio_R']}, B {t['predicted_ratio_B']}.", "",
          "| frame | method | gains | ratio R, B to ideal | gray dE00 mean | max | all-24 dE00 mean |", "|---|---|---|---|---|---|---|"]
    for f in t["frames"]:
        for x in f["methods"]:
            L.append(f"| {f['frame']} | {x['method']} | {x['gains']} | {x['ratio_R']}, {x['ratio_B']} | "
                     f"{x['gray_de_mean']} | {x['gray_de_max']} | {x['all24_de_mean']} |")

    t = res["T9_dpc"]
    L += ["", "## T9 DPC before WB; middle-pair network", "",
          "| DPC position | hot recall % | dead recall % | false fires | false rate % | false R / G / B |",
          "|---|---|---|---|---|---|"]
    for k, a in t["placement"].items():
        L.append(f"| {k} | {a['hot_recall_pct']} | {a['dead_recall_pct']} | {a['false']} | {a['false_rate_pct']} | "
                 f"{' / '.join(map(str, a['false_by_colour']))} |")
    c = t["comparator"]
    L += ["", f"4-comparator `max(min(a,b),min(c,d)) + min(max(a,b),max(c,d))` vs sorted m1+m2: "
              f"{c['exhaustive_4bit_cases']} exhaustive 4-bit + {c['random_12bit_cases']} random 12-bit cases, "
              f"{c['mismatches']} mismatches."]

    t = res["T10_noise"]
    L += ["", "## T10 MHC vs bilinear noise gain", "",
          f"Flat 256x256 field, value 1024, Gaussian sigma {t['sigma_in']} DN (seed 42); std of interpolated "
          "samples / sigma, interior.", "", "| mode | R | G | B | mean |", "|---|---|---|---|---|"]
    for k, v in t["gains"].items():
        a = v["noise_gain_interpolated_RGB"]
        L.append(f"| {k} | {a[0]} | {a[1]} | {a[2]} | {v['noise_gain_mean']} |")
    if t["quality_md_mean"]:
        q = t["quality_md_mean"]
        L += ["", f"reports/quality.md: mean PSNR over {q['frames']} frames MHC {q['mhc']} dB, bilinear {q['bilinear']} dB."]
    L += ["", f"_Runtime: {runtime:.1f} s_", ""]
    return "\n".join(L)


def main():
    try:
        os.nice(10)
    except OSError:
        pass
    synth = "--no-synth" not in sys.argv
    t0 = time.time()
    os.makedirs(BUILD, exist_ok=True)
    res = {}
    steps = [("T1_border", t1_border), ("T2_linebuf", lambda: t2_linebuf(synth)), ("T3_ccm", t3_ccm),
             ("T4_gamma", lambda: t4_gamma(synth)), ("T5_ce", lambda: t5_ce(synth)),
             ("T6_throughput", t6_throughput), ("T7_stats", t7_stats), ("T8_grayworld", t8_grayworld),
             ("T9_dpc", t9_dpc), ("T10_noise", t10_noise)]
    for k, fn in steps:
        t1 = time.time()
        res[k] = fn()
        print(f"[tradeoffs] {k}: {time.time() - t1:.1f} s", flush=True)
    rt = time.time() - t0
    with open(os.path.join(REPORTS, "tradeoffs.json"), "w") as f:
        json.dump(res, f, indent=1, sort_keys=False, default=int)
    with open(os.path.join(REPORTS, "tradeoffs.md"), "w") as f:
        f.write(md(res, rt))
    print(f"[tradeoffs] wrote reports/tradeoffs.md, reports/tradeoffs.json in {rt:.1f} s")


if __name__ == "__main__":
    main()
