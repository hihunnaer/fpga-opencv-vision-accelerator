#!/usr/bin/env bash
# ECP5 synthesis + place & route of the generated top for one folding factor.
#   syn/synth_ecp5.sh <F> [seeds...]        (default seeds: 1 2 3; stops at the first that meets timing)
# Yosys 0.33 synth_ecp5 (wrapper syn/streamdet_syn_top.sv) -> nextpnr-ecp5 --85k --package CABGA381
# --freq $FREQ (default 50 MHz) WITHOUT --timing-allow-fail (nextpnr exits 1 when timing fails).
# Output: build/syn/F<F>/ {yosys.log, stat.txt, syn.json, pnr_s<seed>.log, result.json}
# SD_GEN=<generated dir> SD_SYN_OUT=<out dir> select another generated top (e.g. the 320x240 shapes
# top: SD_GEN=rtl/generated/F4_320 SD_SYN_OUT=build/syn/F4_320, docs/shapes.md).
# SD_WRAP=<wrapper .sv> selects another pin wrapper (default syn/streamdet_syn_top.sv; the PCB top with
# its 16-bit s_axis_tdata uses syn/streamdet_pcb_syn_top.sv, docs/pcb.md).
set -uo pipefail
cd "$(dirname "$0")/.."
F=$1; shift
SEEDS=${*:-1 2 3}
FREQ=${FREQ:-50}
OUT=${SD_SYN_OUT:-build/syn/F$F}
GEN=${SD_GEN:-rtl/generated/F$F}
WRAP=${SD_WRAP:-syn/streamdet_syn_top.sv}
mkdir -p "$OUT"
SRCS="$(ls rtl/sd_*.sv | tr '\n' ' ') $GEN/streamdet_top.sv $WRAP"
cat > "$OUT/syn.ys" <<YS
read_verilog -sv $SRCS
hierarchy -check -top streamdet_syn_top
proc
check -assert
synth_ecp5 -top streamdet_syn_top -json $OUT/syn.json
tee -o $OUT/stat.txt stat
YS
t0=$(date +%s)
if ! yosys -q -l "$OUT/yosys.log" -s "$OUT/syn.ys" > /dev/null 2>&1; then
  echo "F=$F yosys FAILED (see $OUT/yosys.log)"; tail -20 "$OUT/yosys.log"; exit 1
fi
t1=$(date +%s)
echo "F=$F yosys done in $((t1 - t0)) s"
ok=0; used=""
for s in $SEEDS; do
  nextpnr-ecp5 --85k --package CABGA381 --json "$OUT/syn.json" --freq "$FREQ" --seed "$s" \
      --report "$OUT/pnr_s$s.report.json" --log "$OUT/pnr_s$s.log" -q > /dev/null 2>&1
  rc=$?
  fmax=$(grep "Max frequency" "$OUT/pnr_s$s.log" | tail -1 | sed -E 's/.*: ([0-9.]+) MHz.*/\1/')
  echo "F=$F seed $s: nextpnr rc=$rc, Fmax=${fmax:-?} MHz (target $FREQ)"
  if [ $rc -eq 0 ]; then ok=1; used=$s; break; fi
done
t2=$(date +%s)
python3 - "$OUT" "$F" "${used:-}" "$ok" "$FREQ" "$((t1 - t0))" "$((t2 - t1))" <<'PY'
import json, re, sys
out, F, seed, ok, freq, ty, tp = sys.argv[1], int(sys.argv[2]), sys.argv[3], sys.argv[4] == "1", float(sys.argv[5]), int(sys.argv[6]), int(sys.argv[7])
stat = open(f"{out}/stat.txt").read()
cells = {}
for m in re.finditer(r"^\s+(\S+)\s+(\d+)\s*$", stat, re.M):
    cells[m.group(1)] = int(m.group(2))
res = dict(F=F, ok=ok, seed=seed, target_mhz=freq, yosys_s=ty, pnr_s=tp, yosys_cells=cells)
import glob
logs = [f"{out}/pnr_s{seed}.log"] if seed else sorted(glob.glob(f"{out}/pnr_s*.log"))
if logs:
    log = open(logs[-1]).read()
    fm = re.findall(r"Max frequency for clock[^:]*:\s*([0-9.]+) MHz", log)
    res["fmax_mhz"] = float(fm[-1]) if fm else None
    util = {}
    for m in re.finditer(r"Info:\s+(\w+):\s+(\d+)/\s*(\d+)\s+(\d+)%", log):
        util[m.group(1)] = [int(m.group(2)), int(m.group(3))]
    res["pnr_util"] = util
    res["pnr_log"] = logs[-1]
json.dump(res, open(f"{out}/result.json", "w"), indent=1)
print(json.dumps({k: res.get(k) for k in ("F", "ok", "seed", "fmax_mhz")}))
PY
[ $ok -eq 1 ]
