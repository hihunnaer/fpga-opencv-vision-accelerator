"""Extract all seed results from the two open-source implementation workflows."""
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "build"


def load(path):
    return json.loads((BUILD / path).read_text())


def collect():
    ecp = []
    for seed in (1, 2, 3):
        rep = load(f"ecp5/seed-{seed}.json")
        clock, = rep["fmax"].values()
        if clock["constraint"] != 50 or clock["achieved"] < 50:
            raise ValueError(f"ECP5 timing failed for seed {seed}")
        parts = ["TRELLIS_COMB", "TRELLIS_FF", "DP16KD", "MULT18X18D"]
        ecp.append(dict(seed=seed, fmax_mhz=round(clock["achieved"], 2),
                        cells={k: rep["utilization"][k]["used"] for k in parts}))
    ice = load("icebreaker/build/reports/ice40.json")
    vga = load("icebreaker/sim/reports/ice40_sim.json")
    runs = ice["runs"]
    if ([r["seed"] for r in runs] != [1, 2, 3, 4, 5] or not all(r["timing_pass"] for r in runs)
            or not ice["icetime"]["pass_"] or ice["clock_mhz"] != 25.125 or vga["fails"]
            or vga["runs"]["shapes_long"]["periods"] != 300):
        raise ValueError("incomplete or failed iCEBreaker run")
    image = BUILD / "icebreaker/build/reports" / ice["bitstream"]
    return dict(ecp5=dict(top="inspection_top", clock_mhz=50, device="LFE5U-85F-6 CABGA381",
                          fixed_pins=False, runs=ecp),
                ice40=dict(top="ice40_vga_top", device=ice["device"], clock_mhz=ice["clock_mhz"],
                           fmax_mhz=[x["fmax_mhz"] for x in runs], cells=ice["synth"],
                           icetime=ice["icetime"], bitstream_sha256=hashlib.sha256(image.read_bytes()).hexdigest(),
                           vga={k: {key: v[key] for key in ("periods","drop","late","overlay_ok","real_time")}
                                for k,v in vga["runs"].items()}),
                physical_measurements=False)


if __name__ == "__main__":
    target = BUILD / "benchmarks/hardware.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(collect(), indent=2) + "\n")
    print(target)
