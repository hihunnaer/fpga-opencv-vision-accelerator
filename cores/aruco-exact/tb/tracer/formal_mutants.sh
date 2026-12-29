#!/bin/bash
# Formal mutation check: every mutant below must make its proof FAIL (abc pdr),
# otherwise the corresponding properties are vacuous.  Run from the repo root:
#   bash tb/tracer/formal_mutants.sh build/tracer/formal_mut
set -u
OUT=${1:-build/tracer/formal_mut}
SBY=${SBY:-sby}
ROOT=$(pwd)
mkdir -p "$OUT"
fail=0

# name | module file | sed expression
MUTANTS=(
"fbuf_swap_ignores_idle|ae_fbuf|s/wire          swap  = wdone \&\& (\&t_idle) \&\& !trace_start;/wire          swap  = wdone \&\& !trace_start;/"
"fbuf_swap_one_idle|ae_fbuf|s/wire          swap  = wdone \&\& (\&t_idle) \&\& !trace_start;/wire          swap  = wdone \&\& (|t_idle) \&\& !trace_start;/"
"fbuf_tracer_write_any_side|ae_fbuf|s/wire          we_t = !is_w \&\& is_t \&\& t_wr_en\[gp\] \&\& (tw_b == B);/wire          we_t = t_wr_en[gp] \&\& (tw_b == B);/"
"fbuf_writer_ignores_done|ae_fbuf|s/assign w_ready      = !wdone;/assign w_ready      = 1'b1;/"
"tracer_no_bottom_mask|ae_tracer|s/assign nb\[6\] = (|tS\[3:2\]) \& vs;/assign nb[6] = (|tS[3:2]);/"
)

for m in "${MUTANTS[@]}"; do
    IFS='|' read -r name mod expr <<< "$m"
    d="$OUT/$name"
    mkdir -p "$d"
    sed "$expr" "rtl/$mod.v" > "$d/$mod.v"
    if cmp -s "rtl/$mod.v" "$d/$mod.v"; then
        echo "formal-mutant $name: MUTATION DID NOT APPLY"; fail=1; continue
    fi
    sby_name=${mod#ae_}
    sed "s#\.\./rtl/$mod.v#$mod.v#" "formal/$sby_name.sby" > "$d/$sby_name.sby"
    (cd "$d" && "$SBY" -f -d run "$sby_name.sby" > sby.log 2>&1)
    st=$(cut -d' ' -f1 "$d/run/status" 2>/dev/null)
    if [ "$st" = "FAIL" ]; then
        echo "formal-mutant $name: FAIL (expected)"
    else
        echo "formal-mutant $name: ${st:-NO STATUS} -- mutant NOT detected"; fail=1
    fi
done
cd "$ROOT"
exit $fail
