"""Demo image of the 320x240 shapes top, drawn from what the RTL actually emitted (stretch 5).

  python3 scripts/make_shapes_demo.py [--frames 44,45,46,47] [--scale 2]

1. Builds the capture driver scripts/demo_capture.cpp around rtl/generated/F4_320/streamdet_top.sv
   (build/demo_shapes/obj/, rebuilt only when sources change).
2. Streams held-out 320x240 shape scenes (build/data/shapes_hw.npz) back-to-back into s_axis (one pixel
   every F = 4 clocks, m_axis_tready = 1, THRESH from model/shapes_int.json) and records every
   m_axis_det handshake.
3. Asserts that the recorded beats equal golden.expected_output for the same input stream.
4. Draws the RTL detections (box = cell centre ± w/2, h/2 from the packet, class name), green = matched
   to a GT shape at IoU >= 0.5 with the same class (metrics.coco_match), red = otherwise; thin grey = GT.
   Writes docs/img/demo_shapes.png and build/demo_shapes/stats.json.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python"))
sys.path.insert(0, str(ROOT / "scripts"))
from streamdet import golden, metrics  # noqa: E402
from streamdet.shapes import CLASS_NAMES  # noqa: E402
from make_demo import GREEN, GREY, RED, font, img_beats  # noqa: E402

GEN = "rtl/generated/F4_320"
F = 4


def build() -> Path:
    obj = ROOT / "build" / "demo_shapes" / "obj"
    exe = obj / "Vstreamdet_top"
    srcs = [ROOT / f"{GEN}/streamdet_top.sv", ROOT / "scripts/demo_capture.cpp", *sorted((ROOT / "rtl").glob("sd_*.sv"))]
    if exe.exists() and exe.stat().st_mtime > max(s.stat().st_mtime for s in srcs):
        return exe
    obj.mkdir(parents=True, exist_ok=True)
    cmd = ["verilator", "--cc", "--exe", "--build", "-j", "2", "-O3", "-Wno-fatal", "-Wno-lint", "-Wno-style",
           "-Mdir", str(obj), "--top-module", "streamdet_top", "-Irtl", "-CFLAGS", "-O2 -std=c++17",
           f"{GEN}/streamdet_top.sv", *[f"rtl/{s.name}" for s in srcs[2:]], str(ROOT / "scripts/demo_capture.cpp")]
    with open(obj.parent / "build.log", "w") as fh:
        r = subprocess.run(cmd, cwd=ROOT, stdout=fh, stderr=subprocess.STDOUT)
    if r.returncode:
        sys.exit("verilator build failed, see build/demo_shapes/build.log")
    return exe


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--frames", default="44,45,46,47")
    ap.add_argument("--scale", type=int, default=2)
    a = ap.parse_args()
    ks = [int(x) for x in a.frames.split(",")]
    d = np.load(ROOT / "build/data/shapes_hw.npz")
    data = {k: d[k] for k in d.files}
    model = golden.load_model(str(ROOT / "model/shapes_int.npz"))
    th = int(json.loads((ROOT / "model/shapes_int.json").read_text())["thresh"])
    imgs = [data["images"][k] for k in ks]
    H, W = imgs[0].shape
    beats = sum((img_beats(im) for im in imgs), [])
    exe = build()
    dd = ROOT / "build" / "demo_shapes"
    np.array([p | (s << 8) | (e << 9) for p, s, e in beats], np.uint16).tofile(dd / "beats.bin")
    r = subprocess.run([str(exe), "--beats", str(dd / "beats.bin"), "--out", str(dd / "rtl_out.bin"), "--F", str(F),
                        "--w", str(W), "--h", str(H), "--thresh", str(th), "--in", "periodic"],
                       cwd=ROOT, capture_output=True, text=True)
    if r.returncode:
        sys.exit(f"RTL run failed:\n{r.stdout}\n{r.stderr}")
    info = json.loads(r.stdout.strip().splitlines()[-1])
    raw = np.fromfile(dd / "rtl_out.bin", np.uint64).reshape(-1, 3)
    rtl = [(int(t), int(l)) for t, l, _c in raw]
    pkt = json.loads((ROOT / "rtl/generated/F4_320/params.json").read_text()).get("pkt", 1)   # packet version of the top
    exp, _heads, _ = golden.expected_output(beats, model, W, H, th, pkt=pkt)
    assert rtl == [(int(t), int(l)) for t, l in exp], "RTL m_axis beats differ from golden.expected_output"
    per = [[] for _ in ks]
    for b in golden.decode_beats([t for t, _l in rtl]):   # dets get the frame_id of their footer
        if b["type"] == "det":
            per[b["frame_id"]].append(b)
    S = a.scale
    tiles, stats = [], []
    for i, (k, im) in enumerate(zip(ks, imgs)):
        gts = metrics.gt_list(data, k)
        kept, tp = metrics.coco_match(per[i], gts, ious=np.array([0.5]))
        ok = {kk: bool(tp[r, 0]) for r, kk in enumerate(kept)}
        canvas = Image.fromarray(im).resize((W * S, H * S), Image.NEAREST).convert("RGB")
        dr = ImageDraw.Draw(canvas)
        for g in gts:
            x0, y0, x1, y1 = g["box"]
            dr.rectangle([x0 * S, y0 * S, x1 * S - 1, y1 * S - 1], outline=GREY, width=1)
        fl = font(12)
        for j, det in enumerate(per[i]):
            col = GREEN if ok.get(j) else RED
            x0, y0, x1, y1 = (v * S for v in metrics.det_box(det))
            dr.rectangle([x0, y0, x1, y1], outline=col, width=2)
            lab = CLASS_NAMES[det["cls"]]
            tw = dr.textlength(lab, font=fl)
            ly = y0 - 15 if y0 >= 15 else y1 + 1
            dr.rectangle([x0, ly, x0 + tw + 6, ly + 14], fill=col)
            dr.text((x0 + 3, ly), lab, fill=(0, 0, 0), font=fl)
        ntp = sum(ok.values())
        stats.append(dict(frame=k, dets=len(per[i]), tp_iou50=ntp, gt=len(gts)))
        tiles.append(canvas)
    bar = 44
    out = Image.new("RGB", (2 * W * S + 6, 2 * H * S + 6 + bar), (16, 18, 22))
    for i, t in enumerate(tiles[:4]):
        out.paste(t, ((i % 2) * (W * S + 6), (i // 2) * (H * S + 6)))
    dr = ImageDraw.Draw(out)
    fs = font(14, bold=False)
    y = 2 * H * S + 10
    dr.text((8, y), f"320x240 shapes: boxes drawn from RTL m_axis_det packets (Verilator, rtl/generated/F4_320, F={F}, "
                    f"THRESH={th}); identical to golden.expected_output", fill=(230, 230, 230), font=fs)
    x = 8
    tot = (f"   {sum(s['dets'] for s in stats)} detections, {sum(s['tp_iou50'] for s in stats)} TP at IoU>=0.5, "
           f"{sum(s['gt'] for s in stats)} GT")
    for txt, col in (("TP (IoU>=0.5, same class)  ", GREEN), ("FP  ", RED), ("GT", GREY), (tot, (170, 170, 170))):
        dr.text((x, y + 18), txt, fill=col, font=fs)
        x += dr.textlength(txt, font=fs)
    (ROOT / "docs/img").mkdir(parents=True, exist_ok=True)
    out.save(ROOT / "docs/img/demo_shapes.png", optimize=True)
    (dd / "stats.json").write_text(json.dumps(dict(frames=stats, rtl=info, beats_equal_golden=True), indent=1))
    print(json.dumps(dict(frames=stats, rtl=info)))


if __name__ == "__main__":
    main()
