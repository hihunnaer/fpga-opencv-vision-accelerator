"""Shared paths / loaders for the data, oracle, quality and DPC scripts."""
from __future__ import annotations

import glob
import json
import os
import re
import subprocess

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "build", "data")
EXT = os.path.join(ROOT, "data", "ext", "Infinite-ISP")
NORMAL = os.path.join(EXT, "in_frames", "normal")
REPORTS = os.path.join(ROOT, "reports")
IMG = os.path.join(ROOT, "docs", "img")

RAW_H, RAW_W, RAW_BL, RAW_BITS = 1536, 2592, 200, 12

CAPTURES = {
    "cc_clean": os.path.join(NORMAL, "ColorChecker_2592x1536_12bits_RGGB.raw"),
    "cc_100dps_iso100": os.path.join(NORMAL, "ColorCheckerRaw_100DPs_ISO100_2592x1536_12bits_RGGB.raw"),
    "cc_iso2500": os.path.join(NORMAL, "ColorCheckerRAW_ISO2500_2592x1536_12bit_RGGB.raw"),
    "indoor1": os.path.join(NORMAL, "data", "Indoor1_2592x1536_12bit_RGGB.raw"),
    "outdoor4": os.path.join(NORMAL, "data", "Outdoor4_2592x1536_12bit_RGGB.raw"),
}
CCM_YML = os.path.join(NORMAL, "data", "Indoor1_2592x1536_12bit_RGGB-configs.yml")

# Centres (full-resolution x, y) of the 24 patches of the chart in the clean
# ColorChecker capture, measured by eye from a half-resolution preview (+-6 px).
REAL_CC_CENTRES = [
    (716, 450), (920, 450), (1132, 450), (1348, 452), (1560, 454), (1766, 456),
    (700, 650), (910, 650), (1130, 652), (1350, 654), (1566, 656), (1776, 658),
    (686, 860), (900, 862), (1124, 864), (1348, 866), (1572, 868), (1784, 870),
    (676, 1074), (896, 1080), (1118, 1088), (1348, 1090), (1574, 1090), (1790, 1096),
]


def have_ext():
    return all(os.path.exists(p) for p in CAPTURES.values())


def ext_commit():
    try:
        return subprocess.check_output(["git", "-C", EXT, "rev-parse", "HEAD"], text=True).strip()
    except Exception:
        return "unknown"


def load_capture(key):
    """Full 1536x2592 uint16 RGGB 12-bit frame."""
    a = np.fromfile(CAPTURES[key], dtype="<u2")
    assert a.size == RAW_H * RAW_W, key
    return a.reshape(RAW_H, RAW_W)


def phase_for_offset(x0, y0):
    """CFA phase of a crop of an RGGB frame at (x0, y0): x odd -> GRBG, y odd -> GBRG, both -> BGGR."""
    return (x0 & 1) | ((y0 & 1) << 1)


def yml_ccm_q10(path=CCM_YML):
    """Infinite-ISP colour_correction_matrix rows (float, rows sum ~1) -> s16 Q10, rows forced to 1024."""
    txt = open(path).read()
    rows = []
    for key in ("corrected_red", "corrected_green", "corrected_blue"):
        m = re.search(key + r"\s*:\s*\[([^\]]*)\]", txt)
        rows.append([float(v) for v in m.group(1).split(",")])
    q = []
    for i, r in enumerate(rows):
        qi = [int(round(v * 1024)) for v in r]
        off = sum(qi) - qi[i]
        qi[i] = 1024 - off
        q.extend(qi)
    return q, rows


def manifest():
    p = os.path.join(DATA, "manifest.json")
    return json.load(open(p)) if os.path.exists(p) else None


def frames(prefix=""):
    return sorted(glob.glob(os.path.join(DATA, prefix + "*.json")))


def write_section(path, key, text):
    """Replace (or append) the block between <!-- BEGIN key --> and <!-- END key --> in a markdown file."""
    b, e = f"<!-- BEGIN {key} -->", f"<!-- END {key} -->"
    old = open(path).read() if os.path.exists(path) else ""
    block = f"{b}\n{text.rstrip()}\n{e}\n"
    if b in old and e in old:
        new = old[:old.index(b)] + block + old[old.index(e) + len(e) + 1:]
    else:
        new = (old.rstrip() + "\n\n" if old.strip() else "") + block
    os.makedirs(os.path.dirname(path), exist_ok=True)
    open(path, "w").write(new)


def psnr(a, b, peak=255.0):
    d = np.asarray(a, dtype=np.float64) - np.asarray(b, dtype=np.float64)
    mse = float(np.mean(d * d))
    return float("inf") if mse == 0 else 10.0 * np.log10(peak * peak / mse)
