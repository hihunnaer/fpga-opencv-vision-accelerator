#!/usr/bin/env bash
# Unit tests of the top-level owner: Icarus 12 (iverilog -g2012) simulation of
# isp_top on two back-to-back frames (bit-exact vs golden, registers), and a
# randomized skid_buffer scoreboard test.  Gate: reports/gates/unit_top.json.
set -uo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"
PY="${PY:-$ROOT/.venv/bin/python}"
B="$ROOT/build/unit_top"
mkdir -p "$B"
ok_top=0; ok_skid=0
"$PY" tb/unit/gen_top_vectors.py "$B" 11 &&
iverilog -g2012 -Irtl -o "$B/tb_top.vvp" -s tb_isp_top_icarus tb/unit/tb_isp_top_icarus.sv rtl/*.sv 2> "$B/iverilog_top.log" &&
vvp -n "$B/tb_top.vvp" +dir="$B" | tee "$B/top.log" | grep -E "UNIT_TOP|got|TIMEOUT|reg" ; grep -q "UNIT_TOP PASS" "$B/top.log" && ok_top=1
grep -q "^ERROR" "$B/top.log" && { echo "assertion failures in Icarus:"; grep -m5 "^ERROR" "$B/top.log"; ok_top=0; }
iverilog -g2012 -o "$B/tb_skid.vvp" -s tb_skid_icarus tb/unit/tb_skid_icarus.sv rtl/skid_buffer.sv 2> "$B/iverilog_skid.log" &&
vvp -n "$B/tb_skid.vvp" | tee "$B/skid.log" | grep UNIT_SKID; grep -q "UNIT_SKID PASS" "$B/skid.log" && ok_skid=1
grep -q "^ERROR" "$B/skid.log" && { grep -m5 "^ERROR" "$B/skid.log"; ok_skid=0; }
"$PY" - "$ok_top" "$ok_skid" <<PYEOF
import sys
sys.path.insert(0, "$ROOT/scripts")
from gate import write_gate
t, s = int(sys.argv[1]), int(sys.argv[2])
write_gate("unit_top", t and s, dict(icarus_isp_top_bitexact=t, icarus_skid_scoreboard=s),
           "Icarus 12: isp_top 2 frames bit-exact + regs; skid_buffer scoreboard")
sys.exit(0 if t and s else 1)
PYEOF
