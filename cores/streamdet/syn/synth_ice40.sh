#!/usr/bin/env bash
# iCE40 UP5K synthesis + place & route + bitstream of the nano variant (docs/nano.md, reports/nano.md).
#   syn/synth_ice40.sh [gen_dir] [seeds...]     (default gen_dir rtl/generated/nano, seeds 1 2 3)
# Yosys 0.33 `synth_ice40 $SYNTH_OPTS` (default -dsp -abc9 -dff: DSP multipliers, timing-driven ABC9
# mapping, flip-flop optimisation; packs ~13 % fewer logic cells than plain -dsp) of syn/nano_ice40_top.sv (pin wrapper around the generated
# streamdet_top) -> nextpnr-ice40 --up5k --package sg48 --freq $FREQ (default 24 MHz) WITHOUT
# --timing-allow-fail (nextpnr exits != 0 when timing fails; stops at the first seed that meets it)
# -> icepack -> build/syn_nano/nano.bin (not tracked).
# No pin constraint file: IO placement is left to nextpnr (--pcf-allow-unconstrained), as for the
# ECP5 runs. Output: build/syn_nano/ {yosys.log, stat.txt, syn.json, pnr_s<seed>.log, nano.asc,
# nano.bin, result.json}
set -uo pipefail
cd "$(dirname "$0")/.."
GEN=${1:-rtl/generated/nano}; shift || true
SEEDS=${*:-1 2 3}
FREQ=${FREQ:-24}
SYNTH_OPTS=${SYNTH_OPTS:--dsp -abc9 -dff}
OUT=${OUT:-build/syn_nano}
mkdir -p "$OUT"
SRCS="$(ls rtl/sd_*.sv | grep -v overlay | grep -v ovl_progress | tr '\n' ' ') $GEN/streamdet_top.sv syn/nano_ice40_top.sv"
cat > "$OUT/syn.ys" <<YS
read_verilog -sv $SRCS
hierarchy -check -top nano_ice40_top
proc
check -assert
synth_ice40 -top nano_ice40_top $SYNTH_OPTS -json $OUT/syn.json
tee -o $OUT/stat.txt stat
YS
t0=$(date +%s)
if ! yosys -q -l "$OUT/yosys.log" -s "$OUT/syn.ys" > /dev/null 2>&1; then
  echo "nano yosys FAILED (see $OUT/yosys.log)"; tail -20 "$OUT/yosys.log"; exit 1
fi
t1=$(date +%s)
echo "nano yosys done in $((t1 - t0)) s"
ok=0; used=""
for s in $SEEDS; do
  nextpnr-ice40 --up5k --package sg48 --json "$OUT/syn.json" --pcf-allow-unconstrained \
      --freq "$FREQ" --seed "$s" --asc "$OUT/nano.asc" \
      --report "$OUT/pnr_s$s.report.json" --log "$OUT/pnr_s$s.log" -q > /dev/null 2>&1
  rc=$?
  fmax=$(grep "Max frequency" "$OUT/pnr_s$s.log" | tail -1 | sed -E 's/.*: ([0-9.]+) MHz.*/\1/')
  echo "nano seed $s: nextpnr rc=$rc, Fmax=${fmax:-?} MHz (target $FREQ)"
  if [ $rc -eq 0 ]; then ok=1; used=$s; break; fi
done
t2=$(date +%s)
if [ $ok -eq 1 ]; then
  icepack "$OUT/nano.asc" "$OUT/nano.bin" && echo "icepack: $OUT/nano.bin ($(stat -c %s "$OUT/nano.bin") bytes)"
fi
python3 - "$OUT" "${used:-}" "$ok" "$FREQ" "$((t1 - t0))" "$((t2 - t1))" <<'PY'
import glob, json, os, re, sys
out, seed, ok, freq, ty, tp = sys.argv[1], sys.argv[2], sys.argv[3] == "1", float(sys.argv[4]), int(sys.argv[5]), int(sys.argv[6])
stat = open(f"{out}/stat.txt").read()
cells = {}
for m in re.finditer(r"^\s+(\S+)\s+(\d+)\s*$", stat, re.M):
    cells[m.group(1)] = int(m.group(2))
res = dict(ok=ok, seed=seed, target_mhz=freq, yosys_s=ty, pnr_s=tp, yosys_cells=cells)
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
if os.path.exists(f"{out}/nano.bin") and ok:
    res["bin_bytes"] = os.path.getsize(f"{out}/nano.bin")
json.dump(res, open(f"{out}/result.json", "w"), indent=1)
print(json.dumps({k: res.get(k) for k in ("ok", "seed", "fmax_mhz", "pnr_util", "bin_bytes")}))
PY
[ $ok -eq 1 ]
