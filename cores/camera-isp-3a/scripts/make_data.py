"""Regenerate every test frame into build/data/ from fixed seeds.

Synthetic frames (golden/raw_synth.py) and real-capture crops (Infinite-ISP,
12-bit RGGB, BL 200).  Each frame = <name>.npy (uint16 HxW) + <name>.json
(W, H, phase, raw_bits, cfg compatible with isp_ref.default_cfg keys, ground
truth refs) [+ <name>_gt.npz for synthetic frames].  Writes manifest.json.
If data/ext is missing the run FAILS unless SYNTHETIC_ONLY=1 is given (then synthetic only +
build/data/SYNTHETIC_ONLY flag, surfaced in reports/summary.json).
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import time

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "golden"))
import awb_fw  # noqa: E402
import isp_ref as R  # noqa: E402
import raw_synth as S  # noqa: E402
from data_common import (CAPTURES, DATA, RAW_BITS, RAW_BL, ext_commit, have_ext, load_capture,  # noqa: E402
                         phase_for_offset, yml_ccm_q10)

PH = {"RGGB": 0, "GRBG": 1, "GBRG": 2, "BGGR": 3}

# (name, source, W, H, phase, raw_bits, illuminant, options)
SYNTH = []
for p in "RGGB GRBG GBRG BGGR".split():
    SYNTH.append(("astronaut", 64, 48, p, 10, "6500K", {}))
SYNTH += [
    ("astronaut", 640, 480, "RGGB", 10, "6500K", {}),
    ("astronaut", 640, 480, "RGGB", 10, "6500K", dict(clean=True)),
    ("coffee", 320, 240, "GRBG", 10, "2856K", {}),
    ("coffee", 1920, 1080, "RGGB", 12, "2856K", {}),
    ("chelsea", 128, 96, "GBRG", 10, "4000K", {}),
    ("chelsea", 640, 480, "BGGR", 12, "4000K", {}),
    ("rocket", 1280, 720, "GRBG", 10, "6500K", {}),
    ("china", 640, 480, "GBRG", 10, "4000K", {}),
    ("china", 1920, 1080, "BGGR", 10, "6500K", {}),
    ("flower", 320, 240, "BGGR", 12, "2856K", {}),
    ("flower", 160, 120, "RGGB", 10, "4000K", dict(tag="icarus")),
    ("colorchecker", 640, 480, "RGGB", 10, "6500K", {}),
    ("colorchecker", 640, 480, "GRBG", 10, "2856K", {}),
    ("colorchecker", 640, 480, "GBRG", 10, "4000K", {}),
    ("colorchecker", 640, 480, "BGGR", 12, "6500K", {}),
    ("colorchecker", 640, 480, "RGGB", 10, "6500K", dict(clean=True)),
    ("colorchecker", 1920, 1080, "RGGB", 12, "6500K", {}),
    ("cconly", 160, 120, "RGGB", 10, "6500K", dict(tag="icarus")),
    ("cconly", 640, 480, "RGGB", 10, "6500K", {}),
    ("cconly", 640, 480, "GRBG", 10, "2856K", {}),
    ("cconly", 640, 480, "BGGR", 10, "4000K", {}),
    ("zoneplate", 640, 480, "RGGB", 10, "6500K", {}),
    ("zoneplate", 640, 480, "RGGB", 10, "6500K", dict(clean=True)),
    ("zoneplate", 1920, 1080, "GBRG", 12, "6500K", {}),
    ("slantededge", 320, 240, "GRBG", 10, "6500K", {}),
    ("ramps", 640, 480, "RGGB", 12, "4000K", {}),
]

# real crops: (capture, W, H, base x0, base y0); four phases via +0/+1 offsets
REAL = [
    ("cc_clean", 1920, 1080, 336, 228), ("cc_clean", 640, 480, 560, 760),
    ("indoor1", 1920, 1080, 336, 454), ("indoor1", 640, 480, 530, 1054),
    ("outdoor4", 1920, 1080, 336, 300), ("outdoor4", 640, 480, 480, 880),
]
ICARUS_REAL = [(620, 1150, "RGGB"), (621, 1150, "GRBG"), (620, 1151, "GBRG"), (621, 1151, "BGGR"),
               (1700, 1000, "RGGB"), (1800, 300, "RGGB")]


def scene(src, w, h):
    extra = {}
    if src == "colorchecker":
        img, patches = S.colorchecker(w, h)
        extra["patches"] = patches
        extra["source"] = "procedural 24-patch ColorChecker (published sRGB values) on grey 0.20"
    elif src == "cconly":
        img, patches = S.colorchecker(w, h, gap_frac=0.0)
        extra["patches"] = patches
        extra["source"] = "procedural ColorChecker-only scene (patches tile the frame)"
    elif src == "zoneplate":
        img = S.zone_plate(w, h)
        extra["source"] = "procedural circular zone plate, 0.5 cy/px at r = max(W,H)/2"
    elif src == "slantededge":
        img = S.slanted_edge(w, h)
        extra["source"] = "procedural 5 deg slanted edge, sRGB 0.2/0.8"
    elif src == "ramps":
        img = S.ramps(w, h)
        extra["source"] = "procedural ramps grey,R,G,B,C,M,Y"
    else:
        img = S.fit_image(S.load_source(src), w, h)
        extra["source"], extra["attribution"] = S.NATURAL_SOURCES[src]
    return img, extra


def real_cfg(raw, w, h, phase, ccm_q10):
    cfg = R.default_cfg(w, h)
    cfg.update(RAW_BITS=RAW_BITS, CFA_PHASE=phase, BL=[RAW_BL] * 4)
    # WB = gray-world firmware fixed point on this crop's own statistics (post BLC+DPC)
    st = R.stage_awb_stats(R.stage_dpc(R.stage_blc(raw.astype(np.int64), cfg), cfg), cfg)
    fp = awb_fw.fixed_point(st)
    if fp is not None:
        cfg["WB_GAIN"] = fp
    cfg["CCM"] = list(ccm_q10)
    return cfg


def main():
    t0 = time.time()
    if os.path.isdir(DATA):
        shutil.rmtree(DATA)
    os.makedirs(DATA)
    man = dict(generated=time.strftime("%Y-%m-%dT%H:%M:%S"), frames=[])
    for i, (src, w, h, ph, rb, ill, opt) in enumerate(SYNTH):
        clean = opt.get("clean", False)
        name = f"{opt.get('tag', 'syn')}_{src}_{w}x{h}_{ph}_r{rb}_{ill}" + ("_clean" if clean else "")
        img, extra = scene(src, w, h)
        raw, gt, cfg = S.synthesize(img, phase=PH[ph], raw_bits=rb, illum=ill, seed=1000 + i,
                                    noise=not clean, defects=not clean)
        extra.update(kind="synthetic", clean=clean)
        rec = S.save_frame(DATA, name, raw, cfg, gt, extra)
        man["frames"].append(dict(name=name, kind="synthetic", W=w, H=h, phase=PH[ph], raw_bits=rb))
        print(f"  {name}  defects={rec['gt']['n_defects']}")

    if have_ext():
        commit = ext_commit()
        ccm_q10, ccm_f = yml_ccm_q10()
        man["infinite_isp_commit"] = commit
        caps = {}
        jobs = []
        for cap, w, h, bx, by in REAL:
            for dx, dy in ((0, 0), (1, 0), (0, 1), (1, 1)):
                jobs.append((cap, w, h, bx + dx, by + dy, ""))
        for x0, y0, _ in ICARUS_REAL:
            jobs.append(("indoor1", 160, 120, x0, y0, "icarus_"))
        for cap, w, h, x0, y0, tag in jobs:
            if cap not in caps:
                caps[cap] = load_capture(cap)
            ph = phase_for_offset(x0, y0)
            crop = caps[cap][y0:y0 + h, x0:x0 + w]
            assert crop.shape == (h, w)
            cfg = real_cfg(crop, w, h, ph, ccm_q10)
            name = f"{tag}real_{cap}_{w}x{h}_{S.PHASE_NAMES[ph]}_x{x0}_y{y0}"
            S.save_frame(DATA, name, crop, cfg, None, dict(
                kind="real", capture=os.path.basename(CAPTURES[cap]), offset=[x0, y0],
                infinite_isp_commit=commit, black_level=RAW_BL,
                cfg_note=("BL 200 x4, RAW_BITS 12, CFA_PHASE from crop offset; WB_GAIN = gray-world "
                          "firmware fixed point of this crop; CCM = Infinite-ISP Indoor1 config "
                          f"{ccm_f} in Q10 (rows forced to 1024); GAMMA default")))
            man["frames"].append(dict(name=name, kind="real", W=w, H=h, phase=ph, raw_bits=12))
            print(f"  {name}  WB={cfg['WB_GAIN']}")
    else:
        if os.environ.get("SYNTHETIC_ONLY", "") not in ("1", "yes", "true"):
            print("*** data/ext/Infinite-ISP is missing. Fetch it with scripts/setup.sh, or opt in to a\n"
                  "*** synthetic-only run explicitly: `make data SYNTHETIC_ONLY=1` (review round 2, N3).")
            sys.exit(1)
        open(os.path.join(DATA, "SYNTHETIC_ONLY"), "w").write(
            "data/ext/Infinite-ISP missing: real-capture crops were NOT generated\n")
        man["synthetic_only"] = True
        print("*** data/ext/Infinite-ISP missing: SYNTHETIC ONLY (flag build/data/SYNTHETIC_ONLY)")
    man["runtime_s"] = round(time.time() - t0, 1)
    json.dump(man, open(os.path.join(DATA, "manifest.json"), "w"), indent=1)
    n_s = sum(f["kind"] == "synthetic" for f in man["frames"])
    n_r = sum(f["kind"] == "real" for f in man["frames"])
    print(f"make_data: {n_s} synthetic + {n_r} real frames in {man['runtime_s']} s -> {DATA}")


if __name__ == "__main__":
    main()
