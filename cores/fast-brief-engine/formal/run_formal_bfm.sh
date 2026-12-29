#!/usr/bin/env bash
# G3 (docs/spec_v3.md): formal proofs of the v3 matcher fbe_bfm (crossCheck == two-pass definition,
# ties -> smallest index). Exit 0 only if every task PASSes.
#   lemmas (unbounded, abc pdr):  merge  (t2_merge = lexicographic top-2)   formal/bfm_merge.sv
#                                 bq     (reverse-table update rule)         formal/bfm_bq.sv
#   end to end (BMC to completion, abc bmc3): q1 q2 l1 l1k3 l2 l4 l1g ovf stall symb ratio
#                                 (formal/bfm_cross_miter.sv, parameters in formal/bfm_cross.sby)
# Usage: formal/run_formal_bfm.sh [task ...]   (default: all)
# Env:   RTL_DIR (default rtl/; mutation checks point it at a scratch copy), OUT (default build/formal),
#        REPORT (default build/reports/bfm_formal.json), JOBS (parallel sby runs, default 2).
# Per task: $OUT/bfm_<task>/status (sby), $OUT/bfm_<task>.log, $OUT/bfm_<task>.time (seconds).
# Needs SymbiYosys (sby, yosys-0.33 tag) on PATH or in ~/.local/bin, Yosys 0.33 + yosys-abc.
set -u
cd "$(dirname "$0")"
FDIR=$(pwd)
ROOT=$(cd .. && pwd)
export PATH="$PATH:$HOME/.local/bin"
RTL_DIR=$(cd "${RTL_DIR:-$ROOT/rtl}" && pwd)
OUT=${OUT:-$ROOT/build/formal}
REPORT=${REPORT:-$ROOT/build/reports/bfm_formal.json}
JOBS=${JOBS:-2}
mkdir -p "$OUT" "$(dirname "$REPORT")"
OUT=$(cd "$OUT" && pwd)

LEMMAS="merge bq"
CROSS="q1 q2 l1 l1k3 l2 l4 l1g ovf stall symb ratio"
TASKS=${*:-"$LEMMAS $CROSS"}

# ---- sources: RTL + harnesses + the RTL fragments the lemmas include (extracted verbatim)
SRC=$OUT/bfm_src
mkdir -p "$SRC"
cp "$RTL_DIR"/fbe_bfm.sv "$RTL_DIR"/fbe_bfm_ram.sv "$RTL_DIR"/fbe_bfm_popcnt.sv "$SRC"/
cp "$FDIR"/bfm_*.sv "$FDIR"/bfm_*.sby "$SRC"/
awk '/^[[:space:]]*function \[37:0\] t2_merge;/{f=1} f{print} f && /^[[:space:]]*endfunction/{exit}' \
  "$SRC/fbe_bfm.sv" > "$SRC/bfm_t2_merge.vh"
grep -E '^[[:space:]]*wire[[:space:]]+\[8:0\][[:space:]]+old_d[[:space:]]*=|^[[:space:]]*wire[[:space:]]+bq_we[[:space:]]*=' \
  "$SRC/fbe_bfm.sv" > "$SRC/bfm_bq_we.vh"
if ! grep -q endfunction "$SRC/bfm_t2_merge.vh" || [ "$(wc -l < "$SRC/bfm_bq_we.vh")" -ne 2 ]; then
  echo "run_formal_bfm: could not extract t2_merge / bq_we from $RTL_DIR/fbe_bfm.sv"; exit 2
fi

run_task() {
  local t=$1 sbyf=bfm_cross.sby start st
  case " $LEMMAS " in *" $t "*) sbyf=bfm_lemmas.sby;; esac
  start=$(date +%s)
  (cd "$SRC" && sby -f -d "$OUT/bfm_$t" "$sbyf" "$t") > "$OUT/bfm_$t.log" 2>&1
  echo $(( $(date +%s) - start )) > "$OUT/bfm_$t.time"
  st=$(cat "$OUT/bfm_$t/status" 2>/dev/null || echo "ERROR")
  echo "bfm $t: $st ($(cat "$OUT/bfm_$t.time")s)"
}

for t in $TASKS; do
  while [ "$(jobs -rp | wc -l)" -ge "$JOBS" ]; do wait -n; done
  run_task "$t" &
done
wait

# ---- report: status + engine/depth/params parsed from the .sby files
python3 - "$OUT" "$SRC" "$REPORT" "$RTL_DIR" $LEMMAS $CROSS <<'EOF'
import json, os, re, sys
out, src, rep, rtl, tasks = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5:]
def sby_info(path, task):
    sec, info = None, {"engine": None, "mode": None, "depth": None, "params": {}}
    for ln in open(path):
        ln = ln.strip()
        m = re.match(r"\[(\w+)\]", ln)
        if m:
            sec = m.group(1); continue
        m = re.match(r"(\w+):\s*(.*)", ln)
        if m and " " not in m.group(1) and sec != "files":
            if m.group(1) != task: continue
            ln = m.group(2)
        if sec == "engines" and ln: info["engine"] = ln
        if sec == "options" and ln.startswith("mode"): info["mode"] = ln.split()[1]
        if sec == "options" and ln.startswith("depth"): info["depth"] = int(ln.split()[1])
        if sec == "script" and ln.startswith("chparam"):
            info["params"] = {k: int(v) for k, v in re.findall(r"-set (\w+) (\d+)", ln)}
    return info
res = {}
for t in tasks:                             # every known task: the status files of earlier runs count too
    sbyf = "bfm_lemmas.sby" if t in ("merge", "bq") else "bfm_cross.sby"
    st_f = os.path.join(out, f"bfm_{t}", "status")
    st = open(st_f).read().split()[0] if os.path.exists(st_f) else "MISSING"
    tm = os.path.join(out, f"bfm_{t}.time")
    i = sby_info(os.path.join(src, sbyf), t)
    if i["mode"] == "prove": i["depth"] = "unbounded"
    res[t] = {"status": st, "engine": i["engine"], "mode": i["mode"], "depth": i["depth"], "params": i["params"],
              "seconds": int(open(tm).read()) if os.path.exists(tm) else None}
doc = {"gate": "G3", "rtl_dir": rtl, "tasks": res, "all_pass": all(r["status"] == "PASS" for r in res.values())}
json.dump(doc, open(rep, "w"), indent=1)
print(f"report: {rep}")
EOF

rc=0
for t in $TASKS; do
  st=$(cat "$OUT/bfm_$t/status" 2>/dev/null || echo "ERROR")
  case "$st" in PASS*) ;; *) rc=1; echo "--- bfm $t: $st"; tail -15 "$OUT/bfm_$t.log";; esac
done
[ $rc -eq 0 ] && echo "FORMAL BFM PASS" || echo "FORMAL BFM FAIL"
exit $rc
