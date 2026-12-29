"""Demo GIF drawn from what the RTL actually emitted.

  python3 scripts/make_demo.py [--F 4] [--frames 64] [--scale 3]

1. Builds a small Verilator capture driver (scripts/demo_capture.cpp) around the generated
   rtl/generated/F<F>/streamdet_top.sv (build/demo/obj_F<F>/, rebuilt only when sources change).
2. Streams the 64-frame moving-digit video build/data/video64.npz back-to-back into s_axis
   (one pixel every F clocks, m_axis_tready = 1, THRESH from model/streamdet_int.json) and
   records every m_axis_det handshake (tdata, tlast, clock).
3. Asserts that the recorded beat sequence is identical to golden.expected_output for the same
   input stream (sequence equality: no loss / duplication / reordering, every bit equal).
4. Decodes the RTL beats (golden.decode_beats) and draws them: box centre (8*cell_x+dx, 8*cell_y+dy),
   w/h from the packet, class label; green = matched to a GT digit (same class, centre <= 8 px,
   metrics.match_centre), red = false positive, thin grey = GT box.
   Writes docs/img/demo_rtl.gif and docs/img/demo_frame.png, and build/demo/demo_stats.json.

This is a demo, not a verification gate: the regression is tb/verilator/run_regress.py.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python"))
from streamdet import golden, metrics  # noqa: E402

FONT_DIRS = ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
             "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"]
GREEN = (40, 220, 90)
RED = (255, 60, 60)
GREY = (150, 150, 150)
CAPTION = "boxes drawn from RTL m_axis_det packets (Verilator, F={F})"


def font(size, bold=True):
    for p in (FONT_DIRS if bold else FONT_DIRS[::-1]):
        try:
            return ImageFont.truetype(p, size)
        except OSError:
            pass
    return ImageFont.load_default()


# ----------------------------------------------------------------------------- RTL run
def build(F: int) -> Path:
    obj = ROOT / "build" / "demo" / f"obj_F{F}"
    exe = obj / "Vstreamdet_top"
    srcs = [ROOT / f"rtl/generated/F{F}/streamdet_top.sv", ROOT / "scripts/demo_capture.cpp",
            *sorted((ROOT / "rtl").glob("sd_*.sv"))]
    if exe.exists() and exe.stat().st_mtime > max(s.stat().st_mtime for s in srcs):
        return exe
    obj.mkdir(parents=True, exist_ok=True)
    cmd = ["verilator", "--cc", "--exe", "--build", "-j", "4", "-O3", "-Wno-fatal", "-Wno-lint", "-Wno-style",
           "-Mdir", str(obj), "--top-module", "streamdet_top", "-Irtl", "-CFLAGS", "-O2 -std=c++17",
           f"rtl/generated/F{F}/streamdet_top.sv", *[f"rtl/{s.name}" for s in srcs[2:]],
           str(ROOT / "scripts/demo_capture.cpp")]
    log = obj.parent / f"build_F{F}.log"
    with open(log, "w") as fh:
        r = subprocess.run(cmd, cwd=ROOT, stdout=fh, stderr=subprocess.STDOUT)
    if r.returncode:
        sys.exit(f"verilator build failed, see {log}")
    return exe


def img_beats(img):
    H, W = img.shape
    return [(int(img[r, c]), int(r == 0 and c == 0), int(c == W - 1)) for r in range(H) for c in range(W)]


def run_rtl(exe: Path, beats, F, W, H, thresh):
    d = ROOT / "build" / "demo"
    bb = np.array([p | (s << 8) | (e << 9) for p, s, e in beats], np.uint16)
    bb.tofile(d / "beats.bin")
    cmd = [str(exe), "--beats", str(d / "beats.bin"), "--out", str(d / "rtl_out.bin"), "--F", str(F),
           "--w", str(W), "--h", str(H), "--thresh", str(thresh), "--in", "periodic"]
    r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
    if r.returncode:
        sys.exit(f"RTL run failed:\n{r.stdout}\n{r.stderr}")
    info = json.loads(r.stdout.strip().splitlines()[-1])
    raw = np.fromfile(d / "rtl_out.bin", np.uint64).reshape(-1, 3)
    return [(int(t), int(l), int(c)) for t, l, c in raw], info


# ----------------------------------------------------------------------------- drawing
def draw_frame(img, dets, tps, gts, k, n, scale, F, stats_line):
    H, W = img.shape
    S = scale
    bar = 62
    canvas = Image.new("RGB", (W * S, H * S + bar), (16, 18, 22))
    base = Image.fromarray(img).resize((W * S, H * S), Image.NEAREST).convert("RGB")
    canvas.paste(base, (0, 0))
    dr = ImageDraw.Draw(canvas)
    for g in gts:
        x0, y0, x1, y1 = g["box"]
        dr.rectangle([x0 * S, y0 * S, x1 * S - 1, y1 * S - 1], outline=GREY, width=1)
    f_lab = font(15)
    for d, tp in zip(dets, tps):
        col = GREEN if tp else RED
        cx, cy = golden.det_centre(d)          # packet v2: 8c + dx, 8r + dy
        x0, y0 = (cx - d["w"] / 2) * S, (cy - d["h"] / 2) * S
        x1, y1 = (cx + d["w"] / 2) * S, (cy + d["h"] / 2) * S
        dr.rectangle([x0, y0, x1, y1], outline=col, width=3)
        dr.ellipse([cx * S - 3, cy * S - 3, cx * S + 3, cy * S + 3], fill=col)
        lab = f"{d['cls']}"
        tw = dr.textlength(lab, font=f_lab)
        ly = y0 - 19 if y0 >= 19 else y1 + 1
        dr.rectangle([x0, ly, x0 + tw + 8, ly + 18], fill=col)
        dr.text((x0 + 4, ly), lab, fill=(0, 0, 0), font=f_lab)
    f_small = font(12, bold=False)
    dr.text((6, H * S + 4), CAPTION.format(F=F), fill=(230, 230, 230), font=f_small)
    y2 = H * S + 22
    x = 6
    for txt, col in ((f"frame {k:2d}/{n}   ", (230, 230, 230)), ("TP ", GREEN), ("FP ", RED), ("GT", GREY)):
        dr.text((x, y2), txt, fill=col, font=f_small)
        x += dr.textlength(txt, font=f_small)
    ntp = sum(tps)
    ftxt = f"this frame: {len(dets)} det, {ntp} TP / {len(dets) - ntp} FP"
    dr.text((W * S - dr.textlength(ftxt, font=f_small) - 6, y2), ftxt, fill=(170, 170, 170), font=f_small)
    sz = 12
    while sz > 8 and dr.textlength(stats_line, font=font(sz, bold=False)) > W * S - 12:
        sz -= 1
    dr.text((6, H * S + 41), stats_line, fill=(150, 150, 150), font=font(sz, bold=False))
    return canvas


def to_gif(frames, path, ms=110):
    # One shared adaptive palette (64 colours) keeps the file small and avoids palette flicker.
    strip = Image.new("RGB", (frames[0].width, frames[0].height * 4))
    for i, k in enumerate(np.linspace(0, len(frames) - 1, 4).astype(int)):
        strip.paste(frames[k], (0, frames[0].height * i))
    pal = strip.quantize(colors=64, method=Image.MEDIANCUT, dither=Image.Dither.NONE)
    q = [f.quantize(palette=pal, dither=Image.Dither.NONE) for f in frames]
    q[0].save(path, save_all=True, append_images=q[1:], duration=ms, loop=0, optimize=True, disposal=1)


# ----------------------------------------------------------------------------- main
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--F", type=int, default=4)
    ap.add_argument("--frames", type=int, default=64)
    ap.add_argument("--scale", type=int, default=3)
    ap.add_argument("--model", default=str(ROOT / "model" / "streamdet_int.npz"))
    ap.add_argument("--video", default=str(ROOT / "build" / "data" / "video64.npz"))
    ap.add_argument("--outdir", default=str(ROOT / "docs" / "img"))
    a = ap.parse_args(argv)
    t0 = time.time()
    if not Path(a.video).exists():
        sys.exit(f"{a.video} missing: run `make data` first")
    model = golden.load_model(a.model)
    thresh = int(json.loads(Path(a.model).with_suffix(".json").read_text())["thresh"])
    z = np.load(a.video)
    data = {k: z[k] for k in z.files}
    imgs = data["images"][: a.frames]
    N, H, W = imgs.shape
    beats = [b for im in imgs for b in img_beats(im)]

    exe = build(a.F)
    t1 = time.time()
    got, info = run_rtl(exe, beats, a.F, W, H, thresh)
    t_sim = time.time() - t1

    # --- RTL vs golden: exact beat-sequence equality
    exp, _, n_err = golden.expected_output(beats, model, W, H, thresh)
    got_pairs = [(t, l) for t, l, _ in got]
    mism = sum(1 for g, e in zip(got_pairs, exp) if g != e) + abs(len(got_pairs) - len(exp))
    assert n_err == 0
    assert mism == 0 and len(got_pairs) == len(exp), f"RTL != golden: {mism} mismatching beats " \
                                                     f"({len(got_pairs)} RTL vs {len(exp)} golden)"
    assert info["in_stall"] == 0 and info["in_stall_csr"] == 0, f"input stalled: {info}"

    # --- decode RTL beats per frame
    per_frame = [[] for _ in range(N)]
    footers = 0
    for d in golden.decode_beats([t for t, l, _ in got]):    # dets get the frame_id of their footer
        if d["type"] == "det":
            per_frame[d["frame_id"]].append(d)
        elif d["type"] == "footer":
            assert not d["dropped"] and d["det_count"] == len(per_frame[d["frame_id"]])
            footers += 1
    assert footers == N
    n_det = sum(len(p) for p in per_frame)

    tp_all = fp_all = ngt = 0
    frames = []
    tps_per = []
    for k in range(N):
        gts = metrics.gt_list(data, k)
        tps = metrics.match_centre(per_frame[k], gts)
        tps_per.append((tps, gts))
        tp_all += sum(tps); fp_all += len(tps) - sum(tps); ngt += len(gts)
    stats_line = f"clip: {n_det} det, {tp_all} TP / {fp_all} FP / {ngt - tp_all} FN  |  " \
                 f"RTL == golden {len(got)}/{len(exp)} beats"
    for k in range(N):
        tps, gts = tps_per[k]
        frames.append(draw_frame(imgs[k], per_frame[k], tps, gts, k, N, a.scale, a.F, stats_line))

    out = Path(a.outdir)
    out.mkdir(parents=True, exist_ok=True)
    gif = out / "demo_rtl.gif"
    to_gif(frames, gif)
    # static frame: the frame with the most detections, all of them true positives (earliest on ties)
    best = max(range(N), key=lambda k: (len(per_frame[k]) if all(tps_per[k][0]) else -1, -k))
    frames[best].save(out / "demo_frame.png", optimize=True)

    p = tp_all / max(1, tp_all + fp_all); r = tp_all / max(1, ngt)
    stats = dict(F=a.F, frames=N, thresh=thresh, input_beats=len(beats), rtl_m_axis_beats=len(got),
                 golden_beats=len(exp), mismatching_beats=mism, detections=n_det, footers=footers,
                 tp=tp_all, fp=fp_all, fn=ngt - tp_all, n_gt=ngt, precision=round(p, 4), recall=round(r, 4),
                 f1=round(2 * p * r / max(1e-12, p + r), 4), sim_cycles=info["cycles"],
                 in_stall=info["in_stall"], in_stall_csr=info["in_stall_csr"],
                 csr_frame_cnt=info["frame_cnt"], csr_det_cnt=info["det_cnt"],
                 static_frame=best, gif_bytes=gif.stat().st_size, sim_s=round(t_sim, 1),
                 total_s=round(time.time() - t0, 1))
    (ROOT / "build" / "demo" / "demo_stats.json").write_text(json.dumps(stats, indent=1))
    md = ["# RTL demo (docs/img/demo_rtl.gif)", "",
          f"Generated by `scripts/make_demo.py` (`make demo`). The generated F={a.F} top "
          "(`rtl/generated/F%d/streamdet_top.sv`) runs in Verilator with the capture driver" % a.F,
          "`scripts/demo_capture.cpp` on the 64-frame moving-digit video `build/data/video64.npz`, back-to-back,",
          f"one pixel every F clocks, `m_axis_tready = 1`, THRESH = {thresh} (`model/streamdet_int.json`).",
          "Boxes in the GIF are decoded from the m_axis_det beats the RTL emitted (not from the golden model).", "",
          "| item | value |", "|---|---|",
          f"| frames / input beats | {N} / {len(beats)} |",
          f"| simulated clocks | {info['cycles']} |",
          f"| m_axis beats RTL / golden.expected_output | {len(got)} / {len(exp)} |",
          f"| mismatching beats (sequence equality) | {mism} |",
          f"| detections drawn / footers | {n_det} / {footers} |",
          f"| CSR FRAME_CNT / DET_CNT | {info['frame_cnt']} / {info['det_cnt']} |",
          f"| input stall clocks (driver / CSR IN_STALL_CNT) | {info['in_stall']} / {info['in_stall_csr']} |",
          f"| TP / FP / FN (centre <= 8 px, same class) | {tp_all} / {fp_all} / {ngt - tp_all} |",
          f"| precision / recall / F1 | {p:.4f} / {r:.4f} / {stats['f1']:.4f} |", "",
          "Not a verification gate (the regression is `reports/regression.md`); the script fails if the",
          "RTL beats differ from the golden expectation or the input ever stalls.", ""]
    (ROOT / "reports" / "demo.md").write_text("\n".join(md))
    print(f"demo: F={a.F}, {N} frames, {len(beats)} input beats, {info['cycles']} clocks ({t_sim:.1f} s sim), "
          f"input stall {info['in_stall']}")
    print(f"demo: RTL m_axis beats {len(got)} == golden {len(exp)} (0 mismatches); {n_det} detections drawn, "
          f"TP {tp_all} / FP {fp_all} / FN {ngt - tp_all} -> P {p:.4f} R {r:.4f}")
    print(f"demo: wrote {gif} ({gif.stat().st_size / 1e6:.2f} MB), {out / 'demo_frame.png'} (frame {best}); "
          f"{time.time() - t0:.0f} s total")


if __name__ == "__main__":
    main()
