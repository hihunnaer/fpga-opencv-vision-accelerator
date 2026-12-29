#!/usr/bin/env bash
# Run every formal harness under formal/ and write reports/formal.json.
#
#   ./formal/run_formal.sh               all entries (required + bonus + info) -> reports/formal.json
#   ./formal/run_formal.sh --required    required entries only      -> reports/formal_partial.json
#   FORMAL_FILTER=wta ./formal/run_formal.sh   names containing "wta" -> reports/formal_partial.json
#
# Only a complete, unfiltered run writes the canonical reports/formal.json; it fails
# if any required entry is missing or does not have its expected status.
# Exit status is non-zero unless every *required* entry has its expected status
# (PASS for proofs, FAIL for the sanity mutations that show the harness is not vacuous).
# Bonus entries (D=64 instances, functional equivalence, axis k-induction) and the
# informational axis_tuser_strict check are reported but never fail the run.
#
# Engines: only `abc pdr` and `smtbmc z3`, via tools/sby/bin/sby (SymbiYosys built from
# the yosys-0.33 tag). Proofs run one at a time: the machine is shared with P&R.
set -u -o pipefail

FORMAL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$FORMAL_DIR/.." && pwd)"
SBY="$ROOT/tools/sby/bin/sby"
REPORT="$ROOT/reports/formal.json"
RESULTS="$(mktemp)"
trap 'rm -f "$RESULTS"' EXIT

ONLY_REQUIRED=0
[ "${1:-}" = "--required" ] && ONLY_REQUIRED=1
FILTER="${FORMAL_FILTER:-}"
PARTIAL=0
{ [ $ONLY_REQUIRED -eq 1 ] || [ -n "$FILTER" ]; } && PARTIAL=1
[ $PARTIAL -eq 1 ] && REPORT="$ROOT/reports/formal_partial.json"

[ -x "$SBY" ] || { echo "run_formal: $SBY not found" >&2; exit 2; }
command -v yosys >/dev/null && command -v yosys-abc >/dev/null && command -v z3 >/dev/null \
    || { echo "run_formal: yosys / yosys-abc / z3 missing" >&2; exit 2; }

mkdir -p "$ROOT/reports"
cd "$FORMAL_DIR"
# negative control for the AXIS scoreboard: second skid entry never written
mkdir -p gen
sed 's/else e1 <= push_d;/else e1 <= e1;/' "$ROOT/rtl/sgm_top.sv" > gen/sgm_top_negskid.sv
cmp -s gen/sgm_top_negskid.sv "$ROOT/rtl/sgm_top.sv" && { echo "run_formal: negskid mutation did not apply" >&2; exit 2; }

# name | sby file | task | engine | mode | depth | class | expect | timeout [s]
#   class: required | bonus | info
ENTRIES=$(cat <<EOF
bound_h_d8|bound_h.sby|d8|abc pdr|prove|-|required|PASS|1200
bound_h_d4|bound_h.sby|d4|abc pdr|prove|-|required|PASS|600
bound_h_d4_eq|bound_h.sby|d4_eq|abc pdr|prove|-|required|PASS|600
bound_h_d8_eq_kind|bound_h.sby|d8_eq_kind|smtbmc z3|prove|2|required|PASS|900
bound_h_neg|bound_h.sby|neg|smtbmc z3|bmc|8|required|FAIL|600
bound_h_d4_equiv|bound_h.sby|d4_equiv|abc pdr|prove|-|bonus|PASS|600
bound_diag_d4_t|bound_diag.sby|d4_t|abc pdr|prove|-|required|PASS|600
bound_diag_d8_t|bound_diag.sby|d8_t|abc pdr|prove|-|required|PASS|600
bound_diag_d8_tl|bound_diag.sby|d8_tl|abc pdr|prove|-|required|PASS|600
bound_diag_d8_tr|bound_diag.sby|d8_tr|abc pdr|prove|-|required|PASS|600
bound_diag_neg|bound_diag.sby|neg|smtbmc z3|bmc|1|required|FAIL|600
bound_diag_d64_t|bound_diag.sby|d64_t|abc pdr|prove|-|bonus|PASS|600
bound_s|bound_s.sby|ok|smtbmc z3|prove|2|required|PASS|600
bound_s_pdr|bound_s.sby|ok_pdr|abc pdr|prove|-|required|PASS|600
bound_s_neg|bound_s.sby|neg|smtbmc z3|bmc|2|required|FAIL|600
wta_miter_re2_bmc|wta_miter.sby|re2_bmc|smtbmc z3|bmc|12|required|PASS|900
wta_miter_re0_bmc|wta_miter.sby|re0_bmc|smtbmc z3|bmc|12|required|PASS|600
wta_miter_re2_prove|wta_miter.sby|re2_prove|smtbmc z3|prove|4|required|PASS|900
wta_miter_re0_prove|wta_miter.sby|re0_prove|smtbmc z3|prove|4|required|PASS|600
wta_miter_neg|wta_miter.sby|neg|smtbmc z3|bmc|12|required|FAIL|600
axis_tready_comb|axis_tready_comb.ys|-|yosys select (structural)|struct|-|required|PASS|600
axis_props_cover_abs|axis_props.sby|cover_abs|smtbmc z3|cover|16|required|PASS|600
axis_props_bmc_abs|axis_props.sby|bmc_abs|smtbmc z3|bmc|64|required|PASS|1200
axis_props_prove|axis_props.sby|prove|smtbmc z3|prove|4|required|PASS|1800
axis_props_bmc_full|axis_props.sby|bmc|smtbmc z3|bmc|8|bonus|PASS|1200
axis_props_neg_skid|axis_props.sby|neg_skid|smtbmc z3|bmc|12|required|FAIL|1200
axis_tuser_strict|axis_props.sby|tuser_strict|smtbmc z3|bmc|6|info|FAIL|900
EOF
)

run_entry() {
    local name="$1" file="$2" task="$3" engine="$4" mode="$5" depth="$6" class="$7" expect="$8" tmo="$9"
    local status t0 t1 secs log
    t0=$(date +%s.%N)
    if [ "$mode" = "struct" ]; then
        mkdir -p "$FORMAL_DIR/$name"; log="$FORMAL_DIR/$name/yosys.log"
        if timeout "$tmo" yosys -q -l "$log" "$file" >/dev/null 2>&1; then status=PASS
        elif [ $? -eq 124 ]; then status=UNKNOWN
        else status=FAIL; fi
    else
        local base="${file%.sby}"
        log="$FORMAL_DIR/${base}_${task}/logfile.txt"
        timeout --kill-after=30 "$tmo" "$SBY" -f "$file" "$task" > "$FORMAL_DIR/${base}_${task}.out" 2>&1
        local rc=$?
        if [ $rc -eq 124 ] || [ $rc -eq 137 ]; then
            status=UNKNOWN
            pkill -f "$FORMAL_DIR/${base}_${task}" 2>/dev/null   # only this checkout's run
        elif grep -q "DONE (PASS" "$FORMAL_DIR/${base}_${task}.out"; then status=PASS
        elif grep -q "DONE (FAIL" "$FORMAL_DIR/${base}_${task}.out"; then status=FAIL
        elif grep -q "DONE (UNKNOWN" "$FORMAL_DIR/${base}_${task}.out"; then status=UNKNOWN
        else status=ERROR; fi
        rm -f "$FORMAL_DIR/${base}_${task}.out"
    fi
    t1=$(date +%s.%N)
    secs=$(python3 -c "print(round($t1 - $t0, 1))")
    printf '%-22s %-26s %-6s %-8s (expected %s, %ss)\n' "$name" "$engine" "$mode" "$status" "$expect" "$secs"
    printf '%s|%s|%s|%s|%s|%s|%s|%s|%s|%s|%s|%s\n' "$name" "$file" "$task" "$engine" "$mode" "$depth" \
        "$class" "$expect" "$status" "$secs" "$tmo" "$log" >> "$RESULTS"
}

while IFS='|' read -r name file task engine mode depth class expect tmo; do
    [ -z "$name" ] && continue
    [ -n "$FILTER" ] && [[ "$name" != *"$FILTER"* ]] && continue
    [ $ONLY_REQUIRED -eq 1 ] && [ "$class" != "required" ] && continue
    run_entry "$name" "$file" "$task" "$engine" "$mode" "$depth" "$class" "$expect" "$tmo"
done <<< "$ENTRIES"

python3 - "$RESULTS" "$REPORT" "$ROOT" "$PARTIAL" "$ENTRIES" <<'PY'
import hashlib, json, subprocess, sys, datetime, glob, os, re
res_file, report, root, partial, entries = sys.argv[1:6]
partial = partial == "1"
rows = []
for line in open(res_file):
    name, file, task, engine, mode, depth, cls, expect, status, secs, tmo, log = line.rstrip("\n").split("|")
    text = open(log, errors="replace").read() if os.path.exists(log) else ""
    reached = None
    if mode == "bmc":
        # number of BMC steps whose assertions were fully checked (useful on a timeout)
        steps = [int(m.group(1)) for m in re.finditer(r"Checking assumptions in step (\d+)", text)]
        reached = int(depth) if status == "PASS" else (max(steps) if steps else 0)
    covers = None
    if mode == "cover":
        covers = sorted({(m.group(1), int(m.group(2))) for m in
                         re.finditer(r"Reached cover statement at (\S+) .* in step (\d+)", text)})
        covers = [{"cover": c, "first_reached_step": k} for c, k in covers]
    row = {
        "name": name,
        "harness": f"formal/{file}" + (f" [{task}]" if task != "-" else ""),
        "engine": engine,
        "mode": mode,
        "depth": int(depth) if depth.isdigit() else None,
        "status": status,
        "expect": expect,
        "required": cls == "required",
        "class": cls,
        "ok": status == expect,
        "seconds": float(secs),
        "timeout_s": int(tmo),
    }
    if reached is not None:
        row["bmc_steps_completed"] = reached
    if covers is not None:
        row["covers"] = covers
    rows.append(row)
def ver(cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=30).stdout.strip().splitlines()[0]
    except Exception as e:
        return f"unavailable ({e})"
files = sorted(glob.glob(os.path.join(root, "rtl", "*.sv")) + glob.glob(os.path.join(root, "rtl", "*.svh")))
per_file = {os.path.basename(p): hashlib.sha256(open(p, "rb").read()).hexdigest() for p in files}
h = hashlib.sha256()
for p in files:                      # sha256 over the sorted rtl/*.sv + rtl/*.svh contents
    h.update(os.path.basename(p).encode() + b"\0" + open(p, "rb").read())
required_names = [l.split("|")[0] for l in entries.splitlines() if l.strip() and l.split("|")[6] == "required"]
ran = {r["name"] for r in rows}
missing = [n for n in required_names if n not in ran]
req = [r for r in rows if r["required"]]
all_ok = bool(req) and all(r["ok"] for r in req) and (partial or not missing)
out = {
    "generated": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
    "partial_run": partial,
    "tools": {"yosys": ver(["yosys", "-V"]), "z3": ver(["z3", "--version"]),
              "sby": "tools/sby/bin/sby (SymbiYosys, yosys-0.33 tag)"},
    "rtl_sha256": h.hexdigest(),
    "rtl_files_sha256": per_file,
    "formal_files_sha256": {os.path.basename(p): hashlib.sha256(open(p, "rb").read()).hexdigest()
                            for p in sorted(glob.glob(os.path.join(root, "formal", "*.sv"))
                                            + glob.glob(os.path.join(root, "formal", "*.sby"))
                                            + glob.glob(os.path.join(root, "formal", "*.ys"))
                                            + [os.path.join(root, "formal", "run_formal.sh")])},
    "all_required_ok": all_ok,
    "missing_required": [] if partial else missing,
    "total_seconds": round(sum(r["seconds"] for r in rows), 1),
    "proofs": rows,
}
json.dump(out, open(report, "w"), indent=2)
print(f"wrote {report}: {sum(r['ok'] for r in req)}/{len(req)} required ok"
      + ("" if partial or not missing else f", MISSING: {missing}"))
sys.exit(0 if all_ok else 1)
PY
