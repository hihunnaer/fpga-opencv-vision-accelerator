#!/bin/bash
# Mutation check of the hist_unit cocotb suite: each mutant of rtl/hist_unit.sv must be killed
# (at least one failing test) by the b6_c4 configuration. Exits non-zero if a mutant survives or
# a run produced no summary line (ERROR: compile failure / runner crash).
set -u
cd "$(dirname "$0")/../../.."
M=build/hist_mutants; mkdir -p $M
PY=.venv/bin/python
declare -A muts=(
 [no_h1_forward]='s/assign h1     = w1_v/assign h1     = 1'"'"'b0 \&\& w1_v/'
 [no_h2_forward]='s/assign h2     = w2_v/assign h2     = 1'"'"'b0 \&\& w2_v/'
 [no_bank_in_compare]='s/(w1_bk == s2_bk)/1'"'"'b1/; s/(w2_bk == s2_bk)/1'"'"'b1/'
 [oldest_wins]='s/assign base   = h1 ? w1_val : (h2 ? w2_val : s2_ram);/assign base   = h2 ? w2_val : (h1 ? w1_val : s2_ram);/'
 [no_h5_drain]='s/assign drain_ok = !(s1_v/assign drain_ok = 1'"'"'b1 || !(s1_v/'
 [no_h7_swap_wait]='s/assign idle_free = !scan_busy/assign idle_free = 1'"'"'b1 || !scan_busy/'
 [no_saturation]='s/assign s2_new = s2_sat ? CMAX : base + 1'"'"'b1;/assign s2_new = base + 1'"'"'b1;/'
 [no_clear]='s/assign clr0 = rd_v \&\&  act;/assign clr0 = 1'"'"'b0;/'
)
surv=0
for m in $(echo "${!muts[@]}" | tr ' ' '\n' | sort); do
  sed "${muts[$m]}" rtl/hist_unit.sv > $M/$m.sv
  if cmp -s rtl/hist_unit.sv $M/$m.sv; then echo "$m: sed did not apply"; surv=1; continue; fi
  r=$(HIST_RTL=$M/$m.sv HIST_NO_REPORT=1 $PY tb/cocotb/hist/run_hist.py b6_c4 2>&1 | grep "^hist_unit cocotb")
  # a missing summary line (compile failure, runner crash) or one without a failure count is an
  # ERROR, not a kill: a mutant only counts as killed when the suite ran and reported failures
  case "$r" in
    "")                  echo "ERROR    $m: no 'hist_unit cocotb' summary line (compile/runner failure)"; surv=1;;
    *" 0 failed"*)       echo "SURVIVED $m: $r"; surv=1;;
    *" failed"*)         echo "killed   $m: $r";;
    *)                   echo "ERROR    $m: unrecognised summary: $r"; surv=1;;
  esac
done
exit $surv
