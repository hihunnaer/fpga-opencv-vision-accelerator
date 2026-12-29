"""Overlay demo GIF made only from the RTL's annotated video output (STRETCH 1, docs/overlay.md).

  python3 scripts/make_overlay_demo.py [--F 4] [--frames 64] [--scale 3]

1. Builds the overlay harness (tb/verilator/build.sh <F> ovl -> build/verilator/F<F>_ovl, only if a
   source is newer than the binary) around rtl/generated/F<F>_ovl/streamdet_top.sv.
2. Streams build/data/video64.npz back-to-back into s_axis (1 px every F clocks, m_axis_tready =
   m_axis_vid_tready = 1, THRESH from model/streamdet_int.json); the harness checks every
   m_axis_det beat and every m_axis_vid beat against the golden model and dumps every m_axis_vid
   beat it received (build/ovl_demo/vid.bin).
3. Re-checks here, independently, that the dumped RTL frames are pixel-identical to
   golden.overlay_frame(frame, golden.peaks(head)) and that the input never stalled.
4. Writes docs/img/demo_overlay.gif from the RTL frames (RGB decoded from TDATA: [23:16]=R,
   [15:8]=B, [7:0]=G), nearest-neighbour upscaled, with a caption bar. Nothing is drawn in Python
   except the caption.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python"))
sys.path.insert(0, str(ROOT / "tb" / "verilator"))
sys.path.insert(0, str(ROOT / "scripts"))
from streamdet import golden  # noqa: E402
import make_vectors  # noqa: E402
from make_demo import font, img_beats  # noqa: E402


BG, FG, FG2 = (16, 18, 22), (230, 230, 230), (150, 150, 150)


def to_gif_exact(frames, path, ms=110):
    """GIF with a fixed palette: the 10 class colours, white, the caption colours and 241 grey levels,
    so the box colours of the RTL frames are reproduced exactly (an adaptive palette would shift them)."""
    cols = list(golden.PALETTE) + [(255, 255, 255), BG, FG, FG2]
    greys = np.unique(np.linspace(0, 255, 256 - len(cols)).round().astype(int))
    cols += [(int(g), int(g), int(g)) for g in greys]
    flat = [v for c in cols for v in c]
    flat += [0] * (768 - len(flat))
    pal = Image.new("P", (1, 1))
    pal.putpalette(flat)
    q = [f.quantize(palette=pal, dither=Image.Dither.NONE) for f in frames]
    q[0].save(path, save_all=True, append_images=q[1:], duration=ms, loop=0, optimize=False, disposal=1)


def build(F: int) -> Path:
    exe = ROOT / "build" / "verilator" / f"F{F}_ovl" / "Vstreamdet_top"
    srcs = [ROOT / f"rtl/generated/F{F}_ovl/streamdet_top.sv", ROOT / "tb/verilator/tb_top.cpp",
            *sorted((ROOT / "rtl").glob("sd_*.sv"))]
    if exe.exists() and exe.stat().st_mtime > max(s.stat().st_mtime for s in srcs):
        return exe
    r = subprocess.run(["tb/verilator/build.sh", str(F), "ovl"], cwd=ROOT)
    if r.returncode:
        sys.exit("overlay harness build failed")
    return exe


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--F", type=int, default=4)
    ap.add_argument("--frames", type=int, default=64)
    ap.add_argument("--scale", type=int, default=3)
    ap.add_argument("--model", default=str(ROOT / "model" / "streamdet_int.npz"))
    ap.add_argument("--video", default=str(ROOT / "build" / "data" / "video64.npz"))
    ap.add_argument("--out", default=str(ROOT / "docs" / "img" / "demo_overlay.gif"))
    a = ap.parse_args(argv)
    t0 = time.time()
    if not Path(a.video).exists():
        sys.exit(f"{a.video} missing: run `PYTHONPATH=python python3 -m streamdet.data` first")
    params = json.loads((ROOT / f"rtl/generated/F{a.F}_ovl/params.json").read_text())
    hmax = params["overlay"]["hmax_half"]
    model = golden.load_model(a.model)
    thresh = int(json.loads(Path(a.model).with_suffix(".json").read_text())["thresh"])
    imgs = np.load(a.video)["images"][: a.frames]
    N, H, W = imgs.shape
    beats = [b for im in imgs for b in img_beats(im)]

    work = ROOT / "build" / "ovl_demo"
    vec = work / "vec"
    make_vectors.write(vec, [dict(W=W, H=H, thresh=thresh, beats=beats)], model, overlay_hmax=hmax)
    exe = build(a.F)
    t1 = time.time()
    r = subprocess.run([str(exe), "--dir", str(vec), "--F", str(a.F), "--in", "periodic", "--out", "one",
                        "--vout", "one", "--vid-dump", str(work / "vid.bin"), "--report", str(work / "result.json")],
                       cwd=ROOT, capture_output=True, text=True)
    t_sim = time.time() - t1
    if r.returncode:
        sys.exit(f"RTL run failed:\n{r.stdout[-2000:]}\n{r.stderr[-2000:]}")
    info = json.loads((work / "result.json").read_text())
    assert info["pass"] and info["vid_mismatch"] == 0 and info["out_mismatch"] == 0, info
    assert info["in_stall_cycles"] == 0 and info["in_stall_csr"] == 0, f"input stalled: {info}"

    # independent re-check of the dumped RTL frames against the golden overlay
    vid = np.fromfile(work / "vid.bin", np.uint32)
    assert len(vid) == N * H * W, f"{len(vid)} video beats, expected {N * H * W}"
    vid = vid.reshape(N, H, W)
    rtl_rgb = np.stack([(vid >> 16) & 255, vid & 255, (vid >> 8) & 255], axis=-1).astype(np.uint8)
    n_det = 0
    mism = 0
    for k in range(N):
        dets = golden.peaks(golden.run_network(imgs[k], model), thresh)
        n_det += len(dets)
        mism += int(np.any(rtl_rgb[k] != golden.overlay_frame(imgs[k], dets, hmax), axis=-1).sum())
    assert mism == 0, f"{mism} RTL video pixels differ from golden.overlay_frame"
    sof = (vid >> 24) & 1
    eol = (vid >> 25) & 1
    assert sof[:, 0, 0].all() and sof.sum() == N and eol[:, :, W - 1].all() and eol.sum() == N * H

    S, bar = a.scale, 40
    frames = []
    f_small = font(12, bold=False)
    for k in range(N):
        canvas = Image.new("RGB", (W * S, H * S + bar), BG)
        canvas.paste(Image.fromarray(rtl_rgb[k]).resize((W * S, H * S), Image.NEAREST), (0, 0))
        dr = ImageDraw.Draw(canvas)
        dr.text((6, H * S + 4), f"RTL m_axis_vid (Verilator F={a.F}): boxes drawn in HW",
                fill=FG, font=f_small)
        dr.text((6, H * S + 21), f"frame {k:2d}/{N}  |  == golden, 0 px mismatch",
                fill=FG2, font=f_small)
        frames.append(canvas)
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    to_gif_exact(frames, out)
    stats = dict(F=a.F, frames=N, pixels=N * H * W, detections=n_det, video_mismatch=mism,
                 det_beats=info["out_beats"], det_mismatch=info["out_mismatch"], in_stall=info["in_stall_cycles"],
                 in_stall_csr=info["in_stall_csr"], max_delay_line_level=info["max_ovl_dl_level"],
                 delay_line_depth=params["overlay"]["dl_depth"], max_ring_level=info["max_ovl_ring_level"],
                 sim_cycles=info["cycles"], gif_bytes=out.stat().st_size, sim_s=round(t_sim, 1),
                 total_s=round(time.time() - t0, 1))
    (work / "stats.json").write_text(json.dumps(stats, indent=1))
    print(f"overlay demo: {N} frames, {N * H * W} RTL video pixels == golden.overlay_frame (0 mismatches), "
          f"{n_det} boxes, input stall {info['in_stall_cycles']}, max delay-line level "
          f"{info['max_ovl_dl_level']}/{params['overlay']['dl_depth']}; wrote {out} "
          f"({out.stat().st_size / 1e6:.2f} MB), {time.time() - t0:.0f} s")


if __name__ == "__main__":
    main()
