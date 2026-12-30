"""Generate photon events and verify fusion against a synthetic calibrated scene."""
from pathlib import Path
import sys

import cv2
import numpy as np

from fusion import BLEND, CONFLICT, NO_DEPTH, STEREO_ONLY, TOF_ONLY, fuse

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "cores/dtof-depth-engine/golden"))
import dtof_ref  # noqa: E402

FOCAL, BASELINE = 126, 100  # pixels, mm
BIN_MM = 40


def photon_words(z):
    """A single histogram peak per pixel. Generate wire-format SOF/EOP events."""
    h, w = z.shape
    y, x = np.indices(z.shape)
    radial = z * np.sqrt(1 + ((x - (w-1) / 2) / FOCAL)**2 + ((y - (h-1) / 2) / FOCAL)**2)
    radial[51:57, 90:100] += 1200  # inconsistent strong return
    photons = np.full(z.shape, 24)
    photons[14:20, 34:44] = 9    # valid but below the confidence gate
    photons[5:14, :7] = 0        # no depth from either sensor in the invalid margin
    photons[60:64, 95:102] = 0   # stereo-only area
    bins = np.rint(radial / BIN_MM).astype(np.uint16)
    # Each 10-bit TDC code shifts right by 2 for 256 bins. No detections
    # produce one beat without has_photon, still carrying the end-of-pixel bit.
    counts = np.maximum(photons.ravel(), 1)
    events = np.repeat(np.where(photons > 0, 0x8000 | bins << 2, 0).ravel(), counts)
    events[np.cumsum(counts)-1] |= 1 << 14
    events[0] |= 1 << 13
    settings = dict(W=w, H=h, LOG2B=8, MM_PER_BIN=BIN_MM << 8, OFFSET_MM=0)
    writes = {0: [(dtof_ref.ADDR[k], v) for k, v in settings.items()]}
    beats = dtof_ref.run(events, writes).exp.reshape(h, w)
    np.testing.assert_array_equal(beats >> 32, (x == w-1) * 2 + ((x == 0) & (y == 0)))
    words = beats.astype(np.uint32)
    # Independent prediction for a symmetric single peak with default taps.
    np.testing.assert_array_equal(words & 65535, np.where(photons, BIN_MM * bins, 0))
    np.testing.assert_array_equal((words >> 16) & 255, photons * 255 // 256)
    np.testing.assert_array_equal(words >> 31, photons * 255 > 2000)
    return words


def unit_cases():
    # On axis: d=7 gives 1800 mm. A valid 1840 mm return yields 1830 mm.
    valid = (1 << 31) | (16 << 16)
    examples = [
        (7, valid | 1840, 1830, BLEND),
        (7, valid | 3400, 0, CONFLICT),
        (7, (15 << 16) | (1 << 31) | 1840, 1800, STEREO_ONLY),
        (7, (200 << 16) | 1840, 1800, STEREO_ONLY),
        (7, valid | (1 << 30) | 1840, 1800, STEREO_ONLY),
        (7, valid | 65535, 1800, STEREO_ONLY),
        (255, valid | 1840, 1840, TOF_ONLY),
        (0, valid | 1840, 1840, TOF_ONLY),
        (1, valid | 1840, 1840, TOF_ONLY),  # stereo would be beyond 8 m
        (16, 0, 0, NO_DEPTH),
        (255, 0, 0, NO_DEPTH),
    ]
    for d, word, z, status in examples:
        depth, source = fuse(np.array([[d]], np.uint8), np.array([[word]], np.uint32),
                             FOCAL, BASELINE)
        np.testing.assert_equal((depth.item(), source.item()), (z, status))
    # Equal axial distances at center and on a 3-4-5 ray off the optical axis.
    d = np.zeros((1, 7), np.uint8)
    words = np.full(d.shape, valid | 2500, np.uint32)
    words[0, 3] = valid | 2000
    depth, _ = fuse(d, words, 4, 100)
    np.testing.assert_array_equal(depth[0, [0, 3, 6]], [2000] * 3)
    with np.testing.assert_raises(ValueError):
        fuse(d, words[:, :-1], 4, 100)
    with np.testing.assert_raises(ValueError):
        fuse(d, words, 0, 100)


def check_fusion(disparity, panels, boxes, out):
    unit_cases()
    truth = np.full(disparity.shape, 6300.0)
    for x0, y0, x1, y1, shift in panels:
        truth[y0:y1, x0:x1] = FOCAL * BASELINE / shift
    words = photon_words(truth)
    z, status = fuse(disparity, words, FOCAL, BASELINE)
    # Probe clean interiors, missing returns, weak returns and conflicts.
    for x, y, expected, target in [
        (3, 9, NO_DEPTH, 0), (10, 25, TOF_ONLY, 6300), (39, 17, STEREO_ONLY, 1260),
        (98, 62, STEREO_ONLY, 1800), (95, 54, CONFLICT, 0),
        (50, 18, BLEND, 1260), (105, 57, BLEND, 1800), (58, 81, BLEND, 1050),
    ]:
        np.testing.assert_equal(int(status[y, x]), expected)
        np.testing.assert_allclose(int(z[y, x]), target, atol=20 if target else 0)
    np.testing.assert_array_equal(z == 0, (status == NO_DEPTH) | (status == CONFLICT))
    preview(out, disparity, words, z, boxes)
    keys = ["no_depth", "stereo_only", "dtof_only", "blended", "conflict"]
    return dict(focal_px=FOCAL, baseline_mm=BASELINE, words=int(words.size),
                **{key: int((status == i).sum()) for i, key in enumerate(keys)})


def preview(out, disparity, words, z, boxes):
    """One false-color view per physical quantity. White boxes are from RTL."""
    h, w = z.shape
    scale, margin, top = 3, 18, 52
    width, height = scale * w, scale * h
    bg, ink, steel = (27, 20, 12), (253, 249, 239), (200, 185, 156)
    image = np.full((top + height + 48, width * 3 + margin * 4, 3), bg, np.uint8)

    def label(text, xy, size, color=ink, weight=1):
        cv2.putText(image, text, xy, cv2.FONT_HERSHEY_SIMPLEX, size, color, weight, cv2.LINE_AA)

    # Fixed limits let viewers compare frames without rescaling the colors.
    data = [
        ("Stereo disparity", disparity.astype(float), disparity != 255, 0, 15, "0 px", "15 px"),
        ("dToF radial range", words & 65535, words >> 31 == 1, 8000, 800, "8 m", "0.8 m"),
        ("Fused Z + RTL boxes", z, z != 0, 8000, 800, "8 m", "0.8 m"),
    ]
    for i, (name, values, valid, lo, hi, lower, upper) in enumerate(data):
        x = margin + i * (width + margin)
        label(name, (x, 33), 0.71, ink, 2)
        norm = (values.astype(float) - lo) / (hi - lo)
        colors = cv2.applyColorMap((np.clip(norm, 0, 1) * 255).astype(np.uint8), cv2.COLORMAP_VIRIDIS)
        colors[~valid] = (10, 7, 4)
        image[top:top+height, x:x+width] = cv2.resize(colors, (width, height), interpolation=cv2.INTER_NEAREST)
        y = top + height + 20
        ramp = np.tile(np.linspace(0, 255, width - 120, dtype=np.uint8), (7, 1))
        image[y:y+7, x+55:x+width-65] = cv2.applyColorMap(ramp, cv2.COLORMAP_VIRIDIS)
        label(lower, (x, y+9), 0.48, steel)
        label(upper, (x+width-54, y+9), 0.48, steel)
    for bx, by, bw, bh, *_ in boxes:
        a, b = x + bx * scale, top + by * scale
        end = (a + bw * scale - 1, b + bh * scale - 1)
        cv2.rectangle(image, (a, b), end, bg, 3)
        cv2.rectangle(image, (a, b), end, ink, 1)
        patch = z[by:by+bh, bx:bx+bw]
        value = f"{np.median(patch[patch != 0]) / 1000:.2f} m"
        cv2.rectangle(image, (a, b-20), (a+64, b-1), bg, -1)
        label(value, (a+4, b-5), 0.48)
    if not cv2.imwrite(str(out / "preview.png"), image):
        raise OSError("could not save depth preview")
