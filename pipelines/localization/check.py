"""Generate a RAW12 scene and check the external pins of localization_top."""
import json
from pathlib import Path
import subprocess
import sys

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "cores" / path) for path in (
    "camera-isp-3a/golden", "fast-brief-engine/model", "aruco-exact/golden",
)]
import isp_ref
import bfm_golden
import fbe_golden_v3 as fbe
from aexact import driver, frontend, scenes
from preview import draw_preview

WIDTH, HEIGHT = 192, 128
THRESHOLD = 14
DX, DY = 6, 4
MARKER_ID = 23


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def stimulus(dictionary):
    """Make a translated pair with a visible marker and texture on both pyramid levels."""
    board = cv2.imread(str(ROOT / "examples/board.png"), cv2.IMREAD_GRAYSCALE)
    base = cv2.resize(board, (WIDTH, HEIGHT), interpolation=cv2.INTER_AREA).astype(np.int64)
    noise = np.random.default_rng(641).integers(-380, 381, (3, HEIGHT, WIDTH), dtype=np.int64)
    rgb = ((base - 22) * 20 + 400 + (noise + 3 * noise[1]) // 4).clip(0, 4095)
    y, x = np.indices(base.shape)
    raw = rgb[isp_ref.colour_map(HEIGHT, WIDTH, 0), y, x]
    raw[38:90, 70:122] = 3850  # bright quiet zone
    tile = cv2.aruco.generateImageMarker(dictionary, MARKER_ID, 42)
    raw[43:85, 75:117] = tile.astype(np.int64) * 14 + 200
    # An even translation on both axes preserves the RGGB phase.
    return np.array([raw, np.roll(raw, (DY, DX), (0, 1))], dtype="<u2")


def read_hex(path):
    return [int(line, 16) for line in path.read_text().splitlines()]


def check_marker(y, dictionary, index):
    """Run the companion ArUco host model and driver on the measured luma."""
    result = frontend.run_frontend(y, frontend.FrontendCfg(WIDTH, HEIGHT))
    windows = [[c.quad for c in result.cands if c.win == w] for w in range(3)]
    corners, ids, _ = driver.detect_from_candidates(y, windows, driver.DictInfo(dictionary))
    cv_corners, cv_ids, _ = cv2.aruco.ArucoDetector(dictionary).detectMarkers(y)
    np.testing.assert_array_equal(ids, [[MARKER_ID]])
    np.testing.assert_array_equal(np.asarray(cv_ids).reshape(-1), ids.ravel())
    np.testing.assert_array_equal(np.asarray(cv_corners[0]).reshape(4, 2), corners[0][0])
    expected = np.array([[75, 43], [116, 43], [116, 84], [75, 84]]) + index * np.array([DX, DY])
    np.testing.assert_array_equal(corners[0][0], expected)
    return corners[0][0].astype(int)


def check_features(words, y, train, index):
    features, matcher = fbe.split_v3(words, 2)
    # Arbitration is cycle dependent. The golden generates every record in raster
    # order for each level, then merges those records in the observed level order.
    records = fbe.records_v2(features)
    sequence = [rec[0] for rec in records]
    require(set(sequence) == {0, 1}, "both pyramid levels must produce features")
    ref = fbe.expected_frame_v3(y, dict(t=THRESHOLD, mode=2), train, level_seq=sequence)
    require(len(words) == len(ref["beats"]), f"frame {index} has wrong beat count")
    for i, (got, want, mask) in enumerate(zip(words, ref["beats"], ref["mask"])):
        require(((got ^ want) & mask) == 0,
                f"frame {index} beat {i} got {got:016x}, expected {want:016x} mask {mask:016x}")

    fast = cv2.FastFeatureDetector_create(THRESHOLD, True)
    for level, image in enumerate((y, cv2.pyrDown(y))):
        detected = sorted((int(k.pt[0]), int(k.pt[1]), int(k.response)) for k in fast.detect(image))
        observed = sorted(rec[1:4] for rec in records if rec[0] == level)
        require(observed == detected, f"frame {index} level {level} differs from OpenCV FAST")

    footer = bfm_golden.decode_ftr(matcher[-1])
    require(not any(footer[k] for k in ("t_ovf", "q_ovf", "fmt")), "matcher error")
    desc, keypoints = fbe.valid_desc(features)
    match_records = [bfm_golden.decode_rec(word) for word in matcher[:-1]]
    returned = [(r["i"], r["j1"], r["d1"]) for r in match_records]
    expected = []
    if index:
        crosscheck = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True)
        expected = [(m.queryIdx, m.trainIdx, int(m.distance)) for m in crosscheck.match(desc, train)]
    require(returned == expected, f"frame {index} differs from OpenCV Hamming cross-check")
    # Map level-local coordinates back to the input pixel grid.
    points = keypoints[:, 1:] * (1 << keypoints[:, :1])
    return desc, points, returned, len(sequence)


def run(out):
    cv2.setNumThreads(1)
    dictionary = scenes.get_dict("4x4_50")
    frames = stimulus(dictionary)
    frames.tofile(out / "frames.raw")
    subprocess.run([out / "obj/Vlocalization_top", str(WIDTH), str(HEIGHT), str(THRESHOLD)],
                   cwd=out, check=True)

    cfg = isp_ref.default_cfg(WIDTH, HEIGHT)
    cfg["BYPASS"]["gamma"] = 1
    train = np.empty((0, 32), np.uint8)
    images, corners, coords, counts = [], [], [], []
    for i, raw in enumerate(frames):
        measured = np.array(read_hex(out / f"ycc{i}.hex")).reshape(raw.shape)
        golden = isp_ref.run_chain(raw, cfg)["tdata"]
        np.testing.assert_array_equal(measured, golden, err_msg=f"ISP frame {i}")
        images.append((measured & 255).astype(np.uint8))
        corners.append(check_marker(images[-1], dictionary, i))
        words = read_hex(out / f"features{i}.hex")
        train, points, matches, total = check_features(words, (golden & 255).astype(np.uint8), train, i)
        coords.append(points)
        counts.append(total)

    require(len(matches) >= 500, "insufficient cross-checked matches")
    q, t, distance = np.asarray(matches).T
    start, end = coords[0][t], coords[1][q]
    shift = end - start
    estimated = np.median(shift, axis=0)
    np.testing.assert_array_equal(estimated, [DX, DY])
    inliers = np.all(shift == estimated, axis=1)
    require(inliers.mean() >= 0.95, "fewer than 95% exact translations")
    np.savetxt(out / "matches.csv", np.column_stack((start, end, distance)), fmt="%d", delimiter=",",
               header="x0,y0,x1,y1,hamming", comments="")
    draw_preview(out / "preview.png", images, corners, MARKER_ID, start[inliers], end[inliers], estimated)

    timing = np.loadtxt(out / "timing.txt", dtype=int)
    cycles, gaps, raw_stalls, link_stalls, result_stalls = timing.T
    metrics = dict(width=WIDTH, height=HEIGHT, frames=len(frames), cycles=int(cycles.sum()),
                   frame_cycles=cycles.tolist(), raw_gaps=int(gaps.sum()), raw_stalls=int(raw_stalls.sum()),
                   isp_to_fbe_stalls=int(link_stalls.sum()), result_stalls=int(result_stalls.sum()),
                   keypoints=counts, descriptors=[len(p) for p in coords], matches=len(matches),
                   exact_shift_matches=int(inliers.sum()), translation_px=estimated.astype(int).tolist(),
                   host_aruco_id=MARKER_ID, host_aruco_corners=np.array(corners).tolist())
    (out / "metrics.json").write_text(json.dumps(metrics, indent=2) + "\n")
    print(f"PASS localization: {metrics['cycles']} cycles, {len(matches)} matches, "
          f"{inliers.sum()} at (+{DX}, +{DY}) px, host ArUco ID {MARKER_ID} in both frames")


if __name__ == "__main__":
    run(Path(sys.argv[1]).resolve())
