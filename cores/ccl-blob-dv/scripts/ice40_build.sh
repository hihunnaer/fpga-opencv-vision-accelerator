#!/usr/bin/env bash
# iCE40 UP5K (SG48, iCEBreaker pinout fpga/ice40/icebreaker.pcf) build of the VGA60 blob-overlay demo:
# yosys synth_ice40 -> nextpnr-ice40 on SEEDS (default "1 2 3 4 5") at the pixel clock 25.125 MHz WITHOUT
# --timing-allow-fail (a seed that misses timing fails the gate) -> icepack -> icetime (independent timing check).
# Writes build/ice40/*, reports/ice40/ (bitstream of the best seed, logs) and reports/ice40.json.
set -u -o pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
B="$ROOT/build/ice40"
R="$ROOT/reports/ice40"
mkdir -p "$B" "$R"
SEEDS="${SEEDS:-1 2 3 4 5}"
FREQ=25.125
SRC="sdp_ram.sv fwft_fifo.sv cca_core_rc.sv vga_pattern.sv vga_overlay.sv spram_pair.sv spram16k.sv ice40_vga_core.sv ice40_vga_top.sv"
FILES=""
for f in $SRC; do FILES="$FILES $ROOT/rtl/$f"; done
cd "$B"
yosys -l synth.log -p "read_verilog -sv $FILES; synth_ice40 -top ice40_vga_top -json top.json" > /dev/null 2>&1 \
  || { echo "yosys failed (see $B/synth.log)"; exit 1; }
res=()
for s in $SEEDS; do
  nextpnr-ice40 --up5k --package sg48 --json top.json --pcf "$ROOT/fpga/ice40/icebreaker.pcf" --freq $FREQ \
    --seed "$s" --asc "top_s$s.asc" > "pnr_s$s.log" 2>&1
  rc=$?
  fmax=$(grep -E "Max frequency for clock 'clk'" "pnr_s$s.log" | tail -1 | sed -E 's/.*: ([0-9.]+) MHz.*/\1/')
  echo "[ice40] seed $s rc=$rc fmax=${fmax:-?} MHz"
  res+=("$s:$rc:${fmax:-0}")
done
printf '%s\n' "${res[@]}" > seeds.txt
"$ROOT/.venv/bin/python" - "$B" "$R" "$FREQ" <<'EOF'
import json, os, re, shutil, subprocess, sys
B, R, FREQ = sys.argv[1], sys.argv[2], float(sys.argv[3])
seeds = [l.strip().split(":") for l in open(os.path.join(B, "seeds.txt")) if l.strip()]
syn = open(os.path.join(B, "synth.log")).read()
blk = syn[syn.rindex("=== ice40_vga_top ==="):] if "=== ice40_vga_top ===" in syn else syn
cells = {}
for k in ("SB_LUT4", "SB_CARRY", "SB_RAM40_4K", "SB_SPRAM256KA", "SB_PLL40_PAD", "SB_MAC16"):
    m = re.search(rf"^\s+{k}\s+(\d+)", blk, re.M)
    cells[k] = int(m.group(1)) if m else 0
cells["FF"] = sum(int(n) for n in re.findall(r"^\s+SB_DFF\w*\s+(\d+)", blk, re.M))
latches = len(re.findall(r"Latch inferred", syn))
runs = []
for s, rc, fmax in seeds:
    log = open(os.path.join(B, f"pnr_s{s}.log")).read()
    util = {k: (int(a), int(b)) for k, a, b in re.findall(r"^Info:\s+(ICESTORM_\w+|SB_\w+):\s+(\d+)/\s*(\d+)", log, re.M)}
    runs.append(dict(seed=int(s), rc=int(rc), fmax_mhz=float(fmax), timing_pass=int(rc) == 0 and float(fmax) >= FREQ,
                     util={k: v[0] for k, v in util.items()}, avail={k: v[1] for k, v in util.items()}))
ok = [r for r in runs if r["timing_pass"]]
best = max(runs, key=lambda r: r["fmax_mhz"]) if runs else None
out = dict(device="iCE40UP5K-SG48", clock_mhz=FREQ, clock_note="12 MHz * 67 / 32 (SB_PLL40_PAD); VGA nominal 25.175",
           synth=cells, latches=latches, runs=runs, timing_gate=bool(runs) and len(ok) == len(runs),
           fmax_min=min(r["fmax_mhz"] for r in runs) if runs else None,
           fmax_max=max(r["fmax_mhz"] for r in runs) if runs else None)
if best and best["rc"] == 0:
    asc = os.path.join(B, f"top_s{best['seed']}.asc")
    binf = os.path.join(R, "ice40_vga_top.bin")
    p = subprocess.run(["icepack", asc, binf], capture_output=True, text=True)
    out["bitstream"] = os.path.relpath(binf, os.path.dirname(R)) if p.returncode == 0 else None
    pcf = os.path.join(os.path.dirname(os.path.dirname(B)), "fpga", "ice40", "icebreaker.pcf")
    t = subprocess.run(["icetime", "-d", "up5k", "-P", "sg48", "-p", pcf, "-c", str(FREQ), "-t", asc],
                       capture_output=True, text=True)
    txt = t.stdout + t.stderr
    open(os.path.join(R, "icetime.txt"), "w").write(txt)
    m = re.search(r"Total path delay: ([0-9.]+) ns \(([0-9.]+) MHz\)", txt)
    out["icetime"] = dict(seed=best["seed"], rc=t.returncode, path_ns=float(m.group(1)) if m else None,
                          fmax_mhz=float(m.group(2)) if m else None,
                          pass_=t.returncode == 0 and m is not None and float(m.group(2)) >= FREQ)
    shutil.copy(os.path.join(B, f"pnr_s{best['seed']}.log"), os.path.join(R, "nextpnr_best.log"))
shutil.copy(os.path.join(B, "synth.log"), os.path.join(R, "yosys_synth.log"))
json.dump(out, open(os.path.join(os.path.dirname(R), "ice40.json"), "w"), indent=1)
print(json.dumps({k: v for k, v in out.items() if k != "runs"}, indent=1))
print("seeds:", [(r["seed"], r["fmax_mhz"], r["timing_pass"]) for r in runs])
sys.exit(0 if out["timing_gate"] and out.get("icetime", {}).get("pass_") and latches == 0 else 1)
EOF
