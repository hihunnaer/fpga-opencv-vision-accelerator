#!/usr/bin/env python3
"""G4 performance from the G2 seed-0 run (no back-pressure, frames fed back-to-back, 320x240).

frame period = SOF(i+1) - SOF(i): the input is only stalled when the back end still owns
the other ping-pong side, so this is the sustained cycles/frame.  latency = SOF -> footer.
fps uses the worst P&R seed fmax (build/reports/pnr.json)."""
import json, statistics as S, sys
R = sys.argv[1] if len(sys.argv) > 1 else "build/reports"
d = json.load(open("build/sys/g2/stats_0.json"))
sof, fo = d["sof_cycle"], d["footer_cycle"]
per = [sof[i + 1] - sof[i] for i in range(len(sof) - 1)]
lat = [fo[i] - sof[i] for i in range(min(len(sof), len(fo)))]
W, H, K = 320, 240, 23
R_ = (K - 1) // 2
athresh = R_ * W + H * (W + R_) + 10           # input-stage cycles (docs/architecture.md)
pnr = json.load(open(R + "/pnr.json"))
fmax = min(float(v["fmax"]) for v in pnr["gate"].values())
rep = dict(source="G2 seed 0, 119 frame periods, 320x240 natural/marker scenes",
           period_cycles=dict(median=S.median(per), p90=sorted(per)[int(0.9 * len(per))], max=max(per), min=min(per)),
           latency_cycles=dict(median=S.median(lat), max=max(lat)),
           input_stage_cycles_320x240=athresh,
           fmax_worst_seed_mhz=fmax,
           fps_320x240_median=round(fmax * 1e6 / S.median(per), 1),
           fps_320x240_worst=round(fmax * 1e6 / max(per), 1),
           fps_640x480_estimate=round(fmax * 1e6 / (4 * S.median(per)), 1),
           note_640x480="estimate x4 cycles; needs MAX_W/MAX_H=640/480 (~3.7 Mbit state), does not fit ECP5-85F EBR")
json.dump(rep, open(R + "/perf.json", "w"), indent=1)
print(json.dumps(rep, indent=1))
