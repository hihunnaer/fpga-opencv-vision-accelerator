"""Generate known answers from both integer reference models, then check RTL files."""
import argparse
import json
from pathlib import Path
import sys

import cv2
import numpy as np

import h264_bridge

CORES = Path(__file__).resolve().parents[2] / "cores"
sys.path.insert(0, str(CORES / "camera-isp-3a" / "golden"))
sys.path.insert(0, str(CORES / "jpeg-exact" / "golden"))
import isp_ref
import jpeg_ref

# Odd sizes exercise CFA phase, line ends, and partial right/bottom JPEG blocks.
WIDTH, HEIGHT = 161, 97
QUALITY = 82
FILES = ("image.jpg", "texture.jpg")
VECTORS = Path("vectors")


def inputs():
    """An asymmetric color chart followed by a higher entropy frame, RGGB RAW12."""
    y, x = np.indices((HEIGHT, WIDTH))
    site = isp_ref.colour_map(HEIGHT, WIDTH, 0)
    bars = np.array([
        [3800, 3800, 3800], [3800, 3450, 96], [24, 3200, 3450], [40, 2800, 128],
        [3100, 36, 2650], [3500, 24, 75], [64, 168, 3650], [48, 48, 48],
    ])
    chart = bars[8 * x // WIDTH, site]
    ramp = 4095 * x // (WIDTH - 1)
    checker = np.where((x // 6 + y // 6) % 2, 3500, 50)
    chart = np.where(y < 59, chart, np.where(y < 79, ramp, checker))
    texture = np.random.default_rng(2026).integers(0, 4096, size=chart.shape)
    return chart, texture


def save_hex(name, array):
    np.savetxt(VECTORS / name, np.asarray(array).reshape(-1), fmt="%x")


def generate():
    VECTORS.mkdir(exist_ok=True)
    cfg = isp_ref.default_cfg(WIDTH, HEIGHT)
    cfg["CSC_MODE"] = 1
    tables = [jpeg_ref.quality_table(QUALITY, chroma=c) for c in (False, True)]
    save_hex("gamma.hex", cfg["GAMMA"][0])
    save_hex("qtables.hex", tables)

    frames = inputs()
    save_hex("raw.hex", frames)
    packed, packets, rgb24 = [], [], []
    for raw, name in zip(frames, FILES):
        taps = isp_ref.run_chain(raw, cfg)
        packed.append(taps["tdata"])
        # The JPEG model takes ordinary RGB triples, independent of AXIS packing.
        rgb = np.moveaxis(taps["csc"], 0, -1).astype(np.uint8)
        rgb24.append(rgb.tobytes())
        packet = jpeg_ref.encode_bytes(rgb, tables)
        (VECTORS / name).write_bytes(packet)
        packets.append(packet)
    (VECTORS / "isp.rgb").write_bytes(b"".join(rgb24))
    save_hex("rgb.hex", packed)
    stream = b"".join(packets)
    save_hex("jpeg.hex", np.frombuffer(stream, dtype=np.uint8))
    (VECTORS / "sizes.svh").write_text(
        f"localparam int W = {WIDTH}, H = {HEIGHT};\n"
        f"localparam int FIRST_BYTES = {len(packets[0])}, TOTAL_BYTES = {len(stream)};\n"
    )


def check():
    sizes = {}
    for name in FILES:
        data = Path(name).read_bytes()
        if data != (VECTORS / name).read_bytes():
            raise ValueError(f"{name} differs from the reference JPEG")
        image = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_UNCHANGED)
        if image is None or image.shape != (HEIGHT, WIDTH, 3):
            raise ValueError(f"invalid decoded image for {name}")
        sizes[name] = len(data)
    metrics = json.loads(Path("counters.json").read_text())
    metrics.update(width=WIDTH, height=HEIGHT, frames=len(FILES), quality=QUALITY,
                   bytes=sum(sizes.values()), file_bytes=sizes, rgb_pixels=WIDTH * HEIGHT * len(FILES))
    rgb = Path("isp.rgb").read_bytes()
    if rgb != (VECTORS / "isp.rgb").read_bytes():
        raise ValueError("RTL RGB24 capture differs from reference")
    frames = np.frombuffer(rgb, dtype=np.uint8).reshape(len(FILES), HEIGHT, WIDTH, 3)
    metrics["h264"] = h264_bridge.verify(frames)
    Path("metrics.json").write_text(json.dumps(metrics, indent=2) + "\n")
    print("ISP → JPEG RTL + H.264 software PASS", json.dumps(metrics))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("action", choices=("generate", "check"))
    args = cli.parse_args()
    if args.action == "generate":
        generate()
    else:
        check()
