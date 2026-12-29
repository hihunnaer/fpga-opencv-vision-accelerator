#!/usr/bin/env bash
# ULX3S builds (stretch goals): synth + P&R + ecppack.  The bitstreams are
# generated only; they have NEVER been tested on hardware.
#   ulx3s_dvi.bit       DVI demo: test pattern -> ISP -> DVI            (gate ulx3s_bitstream)
#   ulx3s_csi2_dvi.bit  CSI-2 self-test: test pattern -> on-chip CSI-2 TX (1 lane, RAW8) -> csi2_rx
#                       -> ISP -> DVI                                     (gate ulx3s_csi2_bitstream)
# Pins: rtl/board/ulx3s.lpf, checked against the official ULX3S constraint file (see its header).
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"
OUT=build/ulx3s
mkdir -p "$OUT"
cp rtl/board/gamma_srgb.hex "$OUT/"
SRCS="$(ls rtl/*.sv | grep -v -E 'pnr_wrapper2?\.sv$|isp2_top\.sv$|pnr_csi2\.sv$' | tr '\n' ' ') rtl/board/tmds_enc.sv rtl/board/vtg.sv rtl/board/tpg_bayer.sv rtl/board/csi2_tx_lite.sv rtl/board/dvi_core.sv rtl/board/pll_dvi.v rtl/board/ulx3s_top.sv"
fail=0
for V in dvi csi2_dvi; do
    P=""; [ "$V" = csi2_dvi ] && P="chparam -set CSI2 1 ulx3s_top; "
    ( cd "$OUT" && nice -n 10 yosys -q -l synth_$V.log -p "read_verilog -sv -I$ROOT/rtl $(for f in $SRCS; do printf '%s ' "$ROOT/$f"; done); ${P}synth_ecp5 -top ulx3s_top -json ulx3s_$V.json; tee -o stat_$V.txt stat" ) || { fail=1; continue; }
    nice -n 10 nextpnr-ecp5 --85k --package CABGA381 --speed 6 --json "$OUT/ulx3s_$V.json" --lpf rtl/board/ulx3s.lpf \
        --textcfg "$OUT/ulx3s_$V.config" --seed 1 --log "$OUT/pnr_$V.log" -q > "$OUT/pnr_$V.stdout" 2>&1
    rc=$?
    if [ $rc -eq 0 ]; then
        nice -n 10 ecppack --compress "$OUT/ulx3s_$V.config" "$OUT/ulx3s_$V.bit" || rc=1
    fi
    "$ROOT/.venv/bin/python" - "$OUT" "$rc" "$V" <<'PY'
import os, re, sys, hashlib
sys.path.insert(0, os.path.join(os.getcwd(), "scripts"))
from gate import write_gate
out, rc, v = sys.argv[1], int(sys.argv[2]), sys.argv[3]
logf = os.path.join(out, f"pnr_{v}.log")
log = open(logf).read() if os.path.exists(logf) else ""
fm = {m[0]: float(m[1]) for m in re.findall(r"Max frequency for clock '([^']+)': ([0-9.]+) MHz", log)}
warn = len(re.findall(r"^Warning", log, re.M))
bit = os.path.join(out, f"ulx3s_{v}.bit")
ok = rc == 0 and os.path.exists(bit)
sha = hashlib.sha256(open(bit, "rb").read()).hexdigest() if os.path.exists(bit) else None
name = "ulx3s_bitstream" if v == "dvi" else "ulx3s_csi2_bitstream"
what = "DVI demo" if v == "dvi" else "CSI-2 self-test (tpg -> CSI-2 TX -> csi2_rx -> ISP -> DVI)"
write_gate(name, ok, dict(fmax_per_clock=fm, bitstream_sha256=sha, nextpnr_warnings=warn,
           bitstream_bytes=os.path.getsize(bit) if os.path.exists(bit) else 0, hardware_tested=False),
           f"ULX3S {what} P&R {'met' if rc == 0 else 'FAILED'} (pixel 25 MHz, shift 125 MHz, "
           f"Fmax {', '.join(f'{v_:.1f}' for v_ in fm.values())} MHz, {warn} nextpnr warnings); bitstream "
           f"{'generated' if ok else 'missing'} - NOT tested on hardware")
PY
    [ $rc -eq 0 ] || fail=1
done
exit $fail
