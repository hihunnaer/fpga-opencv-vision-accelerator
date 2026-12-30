"""Compare StreamDet's PCB detector RTL with its independent integer model."""
from pathlib import Path
import argparse
import json
import subprocess
import sys

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
SD = ROOT / "cores/streamdet"
OUT = ROOT / "build/detection"
GEN = SD / "rtl/generated/F4_pcb"
sys.path.insert(0, str(SD / "python"))
from streamdet import golden, metrics, pcb  # noqa: E402


def compile_detector():
    obj = OUT / "obj"
    obj.mkdir(parents=True, exist_ok=True)
    cmd = ["verilator", "--cc", "--exe", "--build", "-j", "2", "-O3", "-Wno-fatal",
           "-Mdir", str(obj), "--top-module", "streamdet_top", "-Irtl", "-CFLAGS",
           "-O2 -std=c++17 -DSD_PCB", GEN / "streamdet_top.sv", *sorted((SD / "rtl").glob("sd_*.sv")),
           SD / "scripts/demo_capture.cpp"]
    with (OUT / "build.log").open("w") as log:
        ret = subprocess.run(cmd, cwd=SD, stdout=log, stderr=subprocess.STDOUT)
    if ret.returncode:
        raise RuntimeError((OUT / "build.log").read_text()[-2400:])
    return obj / "Vstreamdet_top"


def detect(images):
    params = json.loads((GEN / "params.json").read_text())
    threshold = json.loads((SD / "model/pcb_int.json").read_text())["thresh"]
    model = golden.load_model(SD / params["source"])
    h, w = images.shape[1:]
    packed = golden.pack_px16(*images)
    beats = [(int(p), int(i == 0), int(i % w == w - 1)) for i, p in enumerate(packed.flat)]
    exe = compile_detector()
    np.array([p | (s << 16) | (e << 17) for p, s, e in beats], dtype=np.uint32).tofile(OUT / "in.bin")
    res = subprocess.run([exe, "--beats", OUT / "in.bin", "--out", OUT / "out.bin", "--F",
                          str(params["F"]), "--w", str(w), "--h", str(h), "--thresh", str(threshold),
                          "--in", "periodic"], cwd=SD, check=True, capture_output=True, text=True, timeout=150)
    stats = json.loads(res.stdout.splitlines()[-1])
    trace = np.fromfile(OUT / "out.bin", dtype=np.uint64).reshape(-1, 3)
    packets = [(int(data), int(last)) for data, last, _ in trace]
    expected, _, _ = golden.expected_output(beats, model, w, h, threshold, pxbits=16, pkt=params["pkt"])
    if packets != [(int(d), int(last)) for d, last in expected]:
        raise RuntimeError("StreamDet output differs from integer reference")
    frames = golden.decode_stream(packets, pkt=params["pkt"])
    if len(frames) != 1 or frames[0]["dropped"] or stats["in_beats"] != h*w or stats["footers"] != 1:
        raise RuntimeError("incomplete frame")
    dets = frames[0]["dets"]
    stats.update(width=w, height=h, frames=1, detections=len(dets), threshold=threshold)
    return dets, stats


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--pair", nargs=2, type=Path, metavar=("REFERENCE", "TEST"))
    args = cli.parse_args()
    if args.pair:
        pair = [cv2.imread(str(p), cv2.IMREAD_GRAYSCALE) for p in args.pair]
        if any(p is None or p.shape != (256, 256) for p in pair):
            cli.error("provide two registered 256 by 256 images")
        images = np.stack(pair)
    else:
        sample = pcb.gen_set([524], 256, 256, 4, 4)
        images = sample["images"][0]
    dets, stats = detect(images)
    if not args.pair:
        gt = metrics.gt_list(sample, 0)
        stats.update(objects=len(gt), centre_matches=sum(map(int, metrics.match_centre(dets, gt))))
        if not stats["centre_matches"]:
            raise RuntimeError("no synthetic defect matched")
    overlay = cv2.cvtColor(images[1], cv2.COLOR_GRAY2BGR)
    records = []
    for d in dets:
        x0, y0, x1, y1 = map(int, metrics.det_box(d))
        label = pcb.CLASS_NAMES[d["cls"]] if d["cls"] < len(pcb.CLASS_NAMES) else "unknown"
        records.append(dict(label=label, box=[x0, y0, x1, y1], score=int(d["score"])))
        cv2.rectangle(overlay, (x0, y0), (x1-1, y1-1), (99, 255, 77), 1)
        cv2.putText(overlay, label, (max(0, min(x0, 165)), max(y0-5, 12)), cv2.FONT_HERSHEY_SIMPLEX,
                    0.36, (0, 245, 255), 1, cv2.LINE_AA)
    for f, data in zip(("reference", "test", "detections"), (*images, overlay)):
        if not cv2.imwrite(str(OUT / (f + ".png")), data):
            raise OSError(f)
    (OUT / "detections.json").write_text(json.dumps(records, indent=2) + "\n")
    (OUT / "metrics.json").write_text(json.dumps(stats, indent=2) + "\n")
    print("StreamDet packets match the integer model", stats)


if __name__ == "__main__":
    main()
