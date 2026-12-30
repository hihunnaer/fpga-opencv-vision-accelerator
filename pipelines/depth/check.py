"""Compare raw-pair RTL against OpenCV remap + NumPy SGM + OpenCV components."""
import json
from pathlib import Path
import subprocess
import sys

import cv2
import numpy as np

from check_fusion import check_fusion

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "cores/census-sgm-stereo/golden"))
from sgm_ref import sgm  # noqa: E402

W, H, D = 128, 96, 16
THRESHOLD, MIN_AREA = 4, 32
PROFILES = ("ready", "sink_stalls", "gaps_and_stalls")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def scenes():
    """Build deterministic textured planes with known left-minus-right shifts."""
    rng = np.random.default_rng(42)
    left = rng.integers(0, 256, (H, W), dtype=np.uint8)
    for name, shift in (("far", 0), ("boundary", 4), ("near", 9)):
        right = np.zeros_like(left)
        right[:, :W-shift] = left[:, shift:]
        yield name, left, right, 0, [(D, 0, W, H, shift)]

    # Three foreground panels over a coplanar background. The raw right camera
    # also sees everything one row lower. RTL must undo this via the node map.
    panels = [(28, 9, 58, 26, 10), (82, 45, 114, 67, 7), (49, 71, 68, 90, 12)]
    right = np.zeros_like(left)
    right[:, :-2] = left[:, 2:]  # background is at 6.30 m with the demo calibration
    left = left.copy()
    for x0, y0, x1, y1, shift in panels:
        left[y0:y1, x0:x1] = rng.integers(0, 256, (y1-y0, x1-x0), dtype=np.uint8)
        right[y0:y1, x0-shift:x1-shift] = left[y0:y1, x0:x1]
    raw = np.zeros_like(right)
    raw[1:] = right[:-1]
    yield "panels", left, raw, 1, panels


def reference(left, right, dy, regions):
    yy, xx = np.indices(left.shape, dtype=np.float32)
    rect = cv2.remap(right, xx, yy + dy, cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT)
    disparity = sgm(left, rect, D=D, median=True)
    require(np.all(disparity[:, :D] == 255), "missing invalid margin")
    for x0, y0, x1, y1, shift in regions:
        interior = disparity[y0+4:y1-4, x0+4:x1-4]
        require(np.mean(interior == shift) > 0.95, f"expected shift {shift} inside region")
    mask = ((disparity > THRESHOLD) & (disparity < D)).astype(np.uint8)
    n, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    sums_x = np.bincount(labels.ravel(), weights=xx.ravel())
    sums_y = np.bincount(labels.ravel(), weights=yy.ravel())
    boxes = [list(map(int, (*stats[i], sums_x[i], sums_y[i])))
             for i in range(1, n) if stats[i, cv2.CC_STAT_AREA] >= MIN_AREA]
    return disparity, mask, sorted(boxes)


def decode(words, index):
    require(len(words) >= 2 and len(words) % 5 == 2, "bad record size")
    footer, flags = words[-2:]
    require(footer == (0xef000000 | (index & 255) << 16 | (len(words) - 2) // 5),
            "bad CCL footer")
    require((flags & 65535) == 0, "overflow or framing error")
    boxes = []
    for i in range(0, len(words) - 2, 5):
        xy, wh, area, sx, sy = words[i:i+5]
        boxes.append([xy & 65535, xy >> 16, wh & 65535, wh >> 16, area, sx, sy])
    return sorted(boxes)


def main(exe, out):
    if not hasattr(np, "bitwise_count"):
        raise SystemExit("The SGM reference requires NumPy 2 or later.")
    jobs, stimulus = [], []
    for name, left, right, dy, regions in scenes():
        if name == "panels":
            panels = regions
        disp, mask, boxes = reference(left, right, dy, regions)
        expected = {"far": 0, "boundary": 0, "near": 1, "panels": 3}
        require(len(boxes) == expected[name], f"unexpected components in {name}: {boxes}")
        pair = (right.astype(np.uint16) << 8) | left
        payload = " ".join(map(str, pair.ravel().tolist()))
        for i, profile in enumerate(PROFILES):
            stimulus.append(f"{W} {H} {dy} {MIN_AREA} {i}\n{payload}\n")
            jobs.append((name, profile, disp, mask, boxes))

    run = subprocess.run([exe], input="".join(stimulus), stdout=subprocess.PIPE,
                         text=True, check=True, timeout=120)
    lines = run.stdout.splitlines()
    require(len(lines) == len(jobs), "missing or extra frame")
    cases = []
    for i, (name, profile, disp, mask, boxes) in enumerate(jobs):
        item = json.loads(lines[i])
        key = f"{name}/{profile}"
        tap = np.asarray(item.pop("tap"), dtype=np.uint16).reshape(H, W)
        np.testing.assert_array_equal(tap & 255, disp, err_msg=f"{key} disparity")
        np.testing.assert_array_equal(tap >> 8, mask, err_msg=f"{key} mask")
        actual = decode(item.pop("records"), i)
        require(actual == boxes, f"{key} got {actual}, expected {boxes}")
        require(item["output_stalls"] >= 8192 if profile != "ready" else item["output_stalls"] == 0,
                f"{key} sink stall coverage")
        require((item["input_gaps"] > 0) == (profile == "gaps_and_stalls"), f"{key} input gaps")
        if name == "panels" and profile == "gaps_and_stalls":
            fusion = check_fusion(tap.astype(np.uint8), panels, actual, out)
        cases.append(dict(scene=name, profile=profile, pixels=disp.size,
                          invalid_pixels=int((disp == 255).sum()), blobs=len(actual),
                          boxes=actual, **item))
        print(f'{key}: {item["cycles"]} cycles, {len(actual)} blobs')

    # A five-word early record fills the four-word FIFO. With identical source
    # traffic, downstream stalls must reach both handshakes inside this frame.
    ready, blocked = [case for case in cases if case["scene"] == "panels"][:2]
    for signal in ("disparity_stalls", "input_stalls"):
        require(blocked[signal] > ready[signal], f"back-pressure did not increase {signal}")
    keys = ("cycles", "pixels", "blobs", "invalid_pixels", "input_stalls",
            "input_gaps", "disparity_stalls", "output_stalls")
    totals = {k: sum(case[k] for case in cases) for k in keys}
    result = dict(width=W, height=H, frames=len(cases), threshold=THRESHOLD,
                  min_area=MIN_AREA, disparities=D, **totals, fusion=fusion, cases=cases)
    (out / "metrics.json").write_text(json.dumps(result, indent=2) + "\n")
    print(f'PASS: {len(cases)} frames, {totals["pixels"]} disparity/mask pairs, {totals["blobs"]} blobs')


if __name__ == "__main__":
    main(sys.argv[1], Path(sys.argv[2]))
