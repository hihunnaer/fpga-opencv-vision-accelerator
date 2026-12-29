"""Demo image of the PCB defect-inspection top, drawn from what the RTL actually emitted (stretch 6).

  python3 scripts/make_pcb_demo.py [--frames 0,1,2] [--scale 2]

1. Builds the capture driver scripts/demo_capture.cpp (-DSD_PCB: 16-bit s_axis_tdata = {test, ref})
   around rtl/generated/F4_pcb/streamdet_top.sv (build/demo_pcb/obj/, rebuilt only when sources change).
2. Streams held-out 256x256 reference/test pairs (build/data/pcb_hw.npz) back-to-back into s_axis (one
   pixel pair every F = 4 clocks, m_axis_tready = 1, THRESH from model/pcb_int.json) and records every
   m_axis_det handshake.
3. Asserts that the recorded beats equal golden.expected_output for the same input stream.
4. Draws one row per pair: reference | test | test with the RTL detections (box = cell centre ± w/2, h/2
   from the packet, class name); green = matched to a GT defect of the same class with centre distance
   <= 8 px (metrics.match_centre, the primary metric of reports/pcb_quality.md: with 8-20 px defect boxes
   the cell-centre box format often stays below IoU 0.5, see the oracle bound), red = otherwise; thin
   grey = GT boxes. The caption also counts the IoU >= 0.5 matches (metrics.coco_match).
   Writes docs/img/demo_pcb.png and build/demo_pcb/stats.json.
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
from streamdet.pcb import CLASS_NAMES  # noqa: E402
from make_demo import GREEN, GREY, RED, font, img_beats  # noqa: E402

GEN = "rtl/generated/F4_pcb"
F = 4


def build() -> Path:
    obj = ROOT / "build" / "demo_pcb" / "obj"
    exe = obj / "Vstreamdet_top"
    srcs = [ROOT / f"{GEN}/streamdet_top.sv", ROOT / "scripts/demo_capture.cpp", *sorted((ROOT / "rtl").glob("sd_*.sv"))]
    if exe.exists() and exe.stat().st_mtime > max(s.stat().st_mtime for s in srcs):
        return exe
    obj.mkdir(parents=True, exist_ok=True)
    cmd = ["verilator", "--cc", "--exe", "--build", "-j", "2", "-O3", "-Wno-fatal", "-Wno-lint", "-Wno-style",
           "-Mdir", str(obj), "--top-module", "streamdet_top", "-Irtl", "-CFLAGS", "-O2 -std=c++17 -DSD_PCB",
           f"{GEN}/streamdet_top.sv", *[f"rtl/{s.name}" for s in srcs[2:]], str(ROOT / "scripts/demo_capture.cpp")]
    with open(obj.parent / "build.log", "w") as fh:
        r = subprocess.run(cmd, cwd=ROOT, stdout=fh, stderr=subprocess.STDOUT)
    if r.returncode:
        sys.exit("verilator build failed, see build/demo_pcb/build.log")
    return exe


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--frames", default="0,1,2")   # the first three held-out pairs (not hand-picked)
    ap.add_argument("--scale", type=int, default=2)
    a = ap.parse_args()
    ks = [int(x) for x in a.frames.split(",")]
    d = np.load(ROOT / "build/data/pcb_hw.npz")
    data = {k: d[k] for k in d.files}
    model = golden.load_model(str(ROOT / "model/pcb_int.npz"))
    th = int(json.loads((ROOT / "model/pcb_int.json").read_text())["thresh"])
    pairs = [data["images"][k] for k in ks]
    H, W = pairs[0].shape[1:]
    beats = sum((img_beats(golden.pack_px16(p[0], p[1])) for p in pairs), [])
    exe = build()
    dd = ROOT / "build" / "demo_pcb"
    np.array([p | (s << 16) | (e << 17) for p, s, e in beats], np.uint32).tofile(dd / "beats.bin")
    r = subprocess.run([str(exe), "--beats", str(dd / "beats.bin"), "--out", str(dd / "rtl_out.bin"), "--F", str(F),
                        "--w", str(W), "--h", str(H), "--thresh", str(th), "--in", "periodic"],
                       cwd=ROOT, capture_output=True, text=True)
    if r.returncode:
        sys.exit(f"RTL run failed:\n{r.stdout}\n{r.stderr}")
    info = json.loads(r.stdout.strip().splitlines()[-1])
    raw = np.fromfile(dd / "rtl_out.bin", np.uint64).reshape(-1, 3)
    rtl = [(int(t), int(l)) for t, l, _c in raw]
    pkt = json.loads((ROOT / "rtl/generated/F4_pcb/params.json").read_text()).get("pkt", 1)   # packet version of the top
    exp, _heads, _ = golden.expected_output(beats, model, W, H, th, pxbits=16, pkt=pkt)
    assert rtl == [(int(t), int(l)) for t, l in exp], "RTL m_axis beats differ from golden.expected_output"
    per = [[] for _ in ks]
    for b in golden.decode_beats([t for t, _l in rtl]):   # dets get the frame_id of their footer
        if b["type"] == "det":
            per[b["frame_id"]].append(b)
    S = a.scale
    gap = 6
    head_h = 22
    rows, stats = [], []
    for i, (k, p) in enumerate(zip(ks, pairs)):
        gts = metrics.gt_list(data, k)
        kept, tp = metrics.coco_match(per[i], gts, ious=np.array([0.5]))
        n_iou = int(tp[:, 0].sum()) if len(kept) else 0
        ok = dict(enumerate(metrics.match_centre(per[i], gts)))
        tiles = []
        for ch in (0, 1, 1):
            tiles.append(Image.fromarray(p[ch]).resize((W * S, H * S), Image.NEAREST).convert("RGB"))
        dr = ImageDraw.Draw(tiles[2])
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
            lx = min(x0, W * S - tw - 7)
            dr.rectangle([lx, ly, lx + tw + 6, ly + 14], fill=col)
            dr.text((lx + 3, ly), lab, fill=(0, 0, 0), font=fl)
        ntp = sum(ok.values())
        stats.append(dict(pair=k, dets=len(per[i]), tp_centre=ntp, tp_iou50=n_iou, gt=len(gts)))
        rows.append(tiles)
    bar = 44
    tw_, th_ = W * S, H * S
    out = Image.new("RGB", (3 * tw_ + 2 * gap, head_h + len(rows) * (th_ + gap) + bar), (16, 18, 22))
    dr = ImageDraw.Draw(out)
    fh = font(15)
    for c, txt in enumerate(("reference (golden board)", "test (misregistered, other lighting)", "RTL detections on test")):
        dr.text((c * (tw_ + gap) + 6, 3), txt, fill=(230, 230, 230), font=fh)
    for r_, tiles in enumerate(rows):
        for c, t in enumerate(tiles):
            out.paste(t, (c * (tw_ + gap), head_h + r_ * (th_ + gap)))
    fs = font(14, bold=False)
    y = head_h + len(rows) * (th_ + gap) + 4
    dr.text((8, y), f"PCB inspection {W}x{H}: boxes drawn from RTL m_axis_det packets (Verilator, {GEN}, F={F}, "
                    f"16-bit TDATA = {{test, ref}}, THRESH={th}); identical to golden.expected_output",
            fill=(230, 230, 230), font=fs)
    x = 8
    tot = (f"   {sum(s['dets'] for s in stats)} detections: {sum(s['tp_centre'] for s in stats)} TP by centre, "
           f"{sum(s['tp_iou50'] for s in stats)} of them also IoU>=0.5; {sum(s['gt'] for s in stats)} GT defects")
    for txt, col in (("TP (same class, centre <= 8 px)  ", GREEN), ("FP  ", RED), ("GT", GREY), (tot, (170, 170, 170))):
        dr.text((x, y + 18), txt, fill=col, font=fs)
        x += dr.textlength(txt, font=fs)
    (ROOT / "docs/img").mkdir(parents=True, exist_ok=True)
    out.save(ROOT / "docs/img/demo_pcb.png", optimize=True)
    (dd / "stats.json").write_text(json.dumps(dict(pairs=stats, rtl=info, beats_equal_golden=True), indent=1))
    print(json.dumps(dict(pairs=stats, rtl=info)))


if __name__ == "__main__":
    main()
