#!/usr/bin/env python3
"""Collect build/reports/*.json into build/reports/summary.md (numbers quoted in README/STATUS)."""
import glob, json, os, sys
R = sys.argv[1] if len(sys.argv) > 1 else "build/reports"
L = ["# aruco-exact report summary", ""]


def j(name):
    p = os.path.join(R, name)
    return json.load(open(p)) if os.path.exists(p) else None


g1 = j("g1.json")
if g1:
    L += ["## G1 golden vs OpenCV 5.1.0",
          "- athresh: %(images)d images, %(pixels_compared)d pixels, mismatches %(mismatches)d" % g1["athresh"],
          "- findContours: %(images)d images, %(contours)d contours, %(points)d points, mismatching images %(mismatching_images)d" % g1["contours"],
          "- approxPolyDP: %(contours)d calls, mismatches %(mismatches)d" % g1["approx"],
          "- fp64: %(operations)d ops, mismatches %(mismatches)d" % g1["fp64"],
          "- end-to-end: %(scenes)d scenes, detected %(detected)d, rejected %(rejected)d, mismatches %(mismatches)d" % g1["e2e"], ""]
for tag in ("g2", "g3", "g3ovf"):
    rs = sorted(glob.glob(os.path.join(R, tag + "_seed*.json")))
    if rs:
        L.append("## %s (RTL + driver)" % tag.upper())
        for p in rs:
            r = json.load(open(p))
            L.append("- %s: frames %d/%d, beat-mismatch frames %d, candidates %d, E2E checked %d mismatches %d, pass %s" % (
                os.path.basename(p), r["frames_received"], r["frames_expected"], r["beat_mismatch_frames"], r["cands"],
                r["e2e_checked"], r["e2e_mismatch"], r["pass"]))
        L.append("")
for name in ("coverage.json", "formal.json", "synth.json", "pnr.json", "ccl_baseline.json", "perf.json"):
    v = j(name)
    if v is not None:
        if name == "synth.json":
            v = {k: x for k, x in v.items() if k != "all_cells"}
        L += ["## " + name, "```", json.dumps(v, indent=1)[:3000], "```", ""]
open(os.path.join(R, "summary.md"), "w").write("\n".join(L) + "\n")
print("\n".join(L))
