#!/usr/bin/env bash
# Harness sensitivity check (mutation testing): build deliberately broken RTL copies and check
# that the full-system harness fails on each of them. One mutant per contract rule (review
# round 1, finding 7: input-stage error handling, argmax tie direction, neighbour rule,
# threshold compare, frame_id, det_count, DROPPED flag, CSR protection, input slice ...;
# review round 2: every term of the CSR busy flag, THRESH protection, READY gating in reset).
# Writes build/mutants/summary.txt and reports/mutation.md; exit != 0 if any mutant survives or
# any step is inconclusive.
#   tb/verilator/mutate.sh [-j N] [ID-substring]   (needs build/vec/* from run_regress.py)
#
# Kill rule (review round 2, N3): a mutant counts as KILLED only if its harness run produced a
# genuine failure: report.json exists with "pass": false and a non-empty reason (mismatch,
# missing/extra beats, CSR / BRESP mismatch, watchdog, handshake during reset ...), or the
# simulator stopped on an RTL assertion (`%Error: <file>.sv:<line>` in the log, rc 1 / 134), or
# (performance mutant) a periodic run reports input stall. Anything else (missing vectors,
# unknown script command, crash without report, timeout, build failure) is ERROR, never KILLED.
# Before any mutant is built the script aborts (exit 2) if a needed vector set is missing or
# its cache key does not match the current sources (tb/verilator/run_regress.py cache_key), and
# it first builds the *unmutated* design and runs every (F, vectors, harness args) combination
# used below: all of them must PASS (and periodic runs must show zero input stall).
set -uo pipefail
cd "$(dirname "$0")/../.."
J=3; FILTER=""
while [ $# -gt 0 ]; do
  case "$1" in -j) J=$2; shift 2;; *) FILTER=$1; shift;; esac
done
OUT=build/mutants; mkdir -p $OUT
t0=$(date +%s)

build_design() {   # dir F   (dir/rtl/sd_*.sv and dir/top/streamdet_top.sv prepared by the caller)
  local d=$1 F=$2
  verilator --cc --exe --build -j 2 -O3 --assert -Wno-fatal -Wno-lint -Wno-style -Mdir $d/obj \
      --top-module streamdet_top -I$d/rtl -CFLAGS "-O2 -std=c++17" tb/verilator/public.vlt \
      $d/top/streamdet_top.sv $d/rtl/sd_*.sv "$PWD/tb/verilator/tb_top.cpp" > $d/build.log 2>&1
}

# classify one harness run: prints "FAIL <evidence>", "PASS <evidence>" or "ERROR <why>"
classify() {   # dir rc args
  local d=$1 rc=$2 args=$3
  python3 - "$d" "$rc" "$args" <<'PY'
import json, re, sys
d, rc, args = sys.argv[1], int(sys.argv[2]), sys.argv[3]
log = open(f"{d}/run.log", errors="replace").read()
try:
    r = json.load(open(f"{d}/report.json"))
except Exception:
    r = None
assert_hit = re.search(r"%Error: \S+\.sv:\d+.*", log)
if r is None:
    if assert_hit and rc in (1, 134):
        print(f"FAIL rc={rc} RTL assertion: {assert_hit.group(0)[:150]}")
    else:
        first = next((l for l in log.splitlines() if l.strip()), "")[:150]
        print(f"ERROR rc={rc} no report.json (harness did not run to the end): {first}")
    sys.exit()
ev = (f"rc={rc} out_mism={r['out_mismatch']} head_mism={r['head_mismatch']} extra={r['extra_out']} "
      f"csr_mism={r['csr_mismatch']} slverr={r.get('csr_slverr')} rst_hs={r.get('reset_handshakes')} "
      f"stall={r['in_stall_cycles']} reason={r['reason']}")
if not r["pass"]:
    if r["reason"] and rc == 1:
        print("FAIL " + ev)
    else:
        print(f"ERROR inconsistent report (pass=false, rc={rc}, reason='{r['reason']}')")
elif rc != 0:
    print(f"ERROR rc={rc} but report says pass")
elif "periodic" in args and r["in_stall_cycles"] != 0:
    print("FAIL (zero-stall gate) " + ev)
else:
    print("PASS " + ev)
PY
}

run_design() {   # dir F vec args tag
  local d=$1 F=$2 vec=$3 args=$4 tag=$5
  rm -f $d/report.json
  timeout 1800 $d/obj/Vstreamdet_top --dir build/vec/$vec --F $F --report $d/report.json $args > $d/run.log 2>&1
  local rc=$?
  classify $d $rc "$args"
}

run_mutant() {   # id file expr F vec args
  local id=$1 file=$2 expr=$3 F=$4 vec=$5 args=$6
  local d=$OUT/$id
  rm -rf $d; mkdir -p $d/rtl $d/top
  cp rtl/sd_*.sv $d/rtl/
  cp rtl/generated/F$F/streamdet_top.sv $d/top/
  local src=rtl/$file tgt=$d/rtl/$file
  if [ "$file" = streamdet_top.sv ]; then src=rtl/generated/F$F/streamdet_top.sv; tgt=$d/top/streamdet_top.sv; fi
  sed -i "$expr" $tgt
  if cmp -s $src $tgt; then echo "ERROR sed did not change $file" > $d/result.txt; return; fi
  diff -u $src $tgt > $d/mutation.diff
  if ! build_design $d $F; then echo "ERROR build failed" > $d/result.txt; return; fi
  local res; res=$(run_design $d $F $vec "$args" $id)
  case "$res" in
    FAIL*)  echo "KILLED ${res#FAIL }" > $d/result.txt;;
    PASS*)  echo "SURVIVED ${res#PASS }" > $d/result.txt;;
    *)      echo "$res" > $d/result.txt;;
  esac
}

# id # file # sed expression # F # vector # harness args # contract rule / what is broken
MUTANTS=$(cat <<'EOF2'
M1_peak_tie_later#sd_peak.sv#s/(sb1 <= sc)/(sb1 < sc)/#4#lowthr#--in always --out one#§3 later neighbour `<=` -> `<` (equal later neighbour suppresses)
M2_requant_round#sd_conv_requant.sv#s/v <= (u + TW'(1)) >>> 1;/v <= u >>> 1;/#4#stream#--in always --out one#§2 round-half-up `+1` removed (floor)
M3_fmt_ignore_full#sd_det_fmt.sv#s/assign s_ready  = f_ready \&\& /assign s_ready  = 1'b1 \&\& /#4#bp_s3#--in always --out burst --out-p 0.5 --burst-p 0.00002 --burst-min 20000 --burst-max 300000 --seed 3#§4.4 output FIFO full ignored (beats lost under back-pressure)
M4_linebuf_half#sd_conv3x3.sv#s/assign s_ready = (dcnt < (wd << 1));/assign s_ready = (dcnt < wd + 2);/#16#stream#--in periodic --out one#§5 line-buffer write-ahead capped at W'+2 (performance only: zero-stall gate)
M5_in_missing_eol#sd_in_stage.sv#s/bad_now = can_emit \&\& (d_last != at_last_col);/bad_now = can_emit \&\& d_last \&\& !at_last_col;/#4#errors#--in always --out one#§4.2 missing EOL not detected
M6_in_fill_early#sd_in_stage.sv#/d_take = can_emit;/{n;n;s/emit_px = d_data;/emit_px = (d_last != at_last_col) ? 8'd0 : d_data;/}#4#errors#--in always --out one#§4.2 zero fill off by one (offending EOL pixel not stored)
M7_in_fill_value#sd_in_stage.sv#s/                emit = can_emit;/                emit = can_emit; emit_px = 8'd1;/#16#errors#--in always --out one#§4.2 fill value 1 instead of 0
M8_in_junk_count#sd_in_stage.sv#s/junk_err = !dropping \&\& !in_junk;/junk_err = !in_junk;/#4#errors#--in random --in-p 0.6 --out random --out-p 0.6 --seed 12#§4.2 junk after a protocol error counted (ERR_CNT)
M9_in_midsof_drop#sd_in_stage.sv#s/mid_sof = 1'b1;/mid_sof = 1'b1; d_take = 1'b1;/#4#fuzz_s1#--in random --in-p 0.7 --out random --out-p 0.6 --seed 41#§4.2 mid-frame SOF beat discarded instead of starting the next frame
M10_peak_argmax_tie#sd_peak.sv#s/\]) > \$signed(l/]) >= $signed(l/#4#lowthr#--in always --out one#§3 argmax ties -> largest class instead of smallest
M11_peak_tie_earlier#sd_peak.sv#s/(sm0 < sc)/(sm0 <= sc)/#16#lowthr#--in always --out one#§3 earlier neighbour `<` -> `<=` (equal left neighbour no longer suppresses)
M12_peak_thresh_ge#sd_peak.sv#s/(sc > thr)/(sc >= thr)/#4#threq#--in always --out one#§3 `score > THRESH` -> `>=`
M13_fmt_frame_id_9bit#sd_det_fmt.sv#s/frame_id  <= frame_id + 10'd1;/frame_id  <= {1'b0, frame_id[8:0] + 9'd1};/#4#wrap#--in always --out one#§4.2/4.4 frame_id wraps at 512 instead of 1024
M14_fmt_det_count#sd_det_fmt.sv#s/det_count <= '0;/det_count <= det_count;/#4#lowthr#--in always --out one#§4.4 footer det_count not cleared per frame
M15_fmt_dropped_flag#sd_det_fmt.sv#s/3'b000, fi_dropped, /3'b000, 1'b0, /#16#errors#--in always --out one#§4.4 footer DROPPED flag stuck at 0
M16_csr_busy_ignored#sd_axil_csr.sv#s/wire        w_ok   = !busy \&\& /wire        w_ok   = /#4#csr#--in random --in-p 0.7 --out random --out-p 0.6 --seed 47#§6 IMG_W write accepted while busy (mid-frame)
M17_csr_no_max_h#sd_axil_csr.sv#s/(v <= vmax)/1'b1/#16#csr#--in random --in-p 0.7 --out random --out-p 0.6 --seed 47#§4.1/§6 IMG_W > MAX_W / IMG_H > 512 accepted
M18_in_skid_overrun#sd_in_stage.sv#s/assign s_axis_tready = rst_n \&\& rst_done \&\& !sk_valid;/assign s_axis_tready = rst_n \&\& rst_done;/#4#lowthr#--in always --out one#input slice: TREADY ignores a full skid register (beats lost)
M19_top_busy_no_cnt#streamdet_top.sv#s/wire        busy = in_busy || (frame_cnt != footer_cnt);/wire        busy = in_busy;/#4#csr#--in random --in-p 0.7 --out random --out-p 0.6 --seed 47#§6 busy without the FRAME_CNT != FOOTER_CNT term (size write accepted while the pipeline drains)
M20_in_busy_no_slice#sd_in_stage.sv#s/assign in_busy = (state != S_IDLE) || d_valid || sk_valid;/assign in_busy = (state != S_IDLE);/#4#csrrace#--in periodic --out one --seed 49#§6 busy without the input-slice term (write accepted while the SOF beat waits in the slice)
M21_in_busy_no_state#sd_in_stage.sv#s/assign in_busy = (state != S_IDLE) || d_valid || sk_valid;/assign in_busy = d_valid || sk_valid;/#16#csrrace#--in periodic --out one --seed 49#§6 busy without the frame-open term (write accepted right after the frame started)
M22_csr_thresh_unprot#sd_axil_csr.sv#s/wire        t_ok   = !busy;/wire        t_ok   = 1'b1;/#4#csr#--in random --in-p 0.7 --out random --out-p 0.6 --seed 47#§6 THRESH write accepted while busy (mid-frame / draining)
M23_in_tready_in_reset#sd_in_stage.sv#s/assign s_axis_tready = rst_n \&\& rst_done \&\& !sk_valid;/assign s_axis_tready = !sk_valid;/#4#rsthold#--in always --out random --out-p 0.6 --seed 50#§4.1 TREADY high during reset (beat of a source that is not reset is lost)
M24_in_tready_flag_only#sd_in_stage.sv#s/assign s_axis_tready = rst_n \&\& rst_done \&\& !sk_valid;/assign s_axis_tready = rst_done \&\& !sk_valid;/#16#rsthold#--in always --out random --out-p 0.6 --seed 50#§4.1 TREADY gated by the registered flag only (handshake at the first reset edge)
M25_in_tready_no_flag#sd_in_stage.sv#s/assign s_axis_tready = rst_n \&\& rst_done \&\& !sk_valid;/assign s_axis_tready = rst_n \&\& !sk_valid;/#4#rsthold#--in always --out random --out-p 0.6 --seed 50#§4.1 TREADY high in the first clock after reset
M26_csr_ready_in_reset#sd_axil_csr.sv#s/rst_n \&\& rst_done \&\& //g#16#rsthold#--in always --out random --out-p 0.6 --seed 50#§6 AWREADY/WREADY/ARREADY high during reset (request held through reset is lost)
M27_peak_ofs_swap#sd_peak.sv#s/n_cell <= {a_o, l4_09/n_cell <= {a_o[2:0], a_o[5:3], l4_09/#4#lowthr#--in always --out one#§3 v2.2 offset codes dx/dy swapped in the cell memory
M28_peak_ofs_clamp_hi#sd_peak.sv#s/(\$signed(v) > 16'sd3) ocode = 3'd7/($signed(v) > 16'sd4) ocode = 3'd7/#16#lowthr#--in always --out one#§3 v2.2 offset clamp at +4 instead of +3 (offset 4 wraps to code 0)
M29_peak_ofs_clamp_lo#sd_peak.sv#s/(\$signed(v) < -16'sd4)     ocode = 3'd0/($signed(v) < -16'sd5)     ocode = 3'd0/#4#lowthr#--in always --out one#§3 v2.2 offset clamp at -5 instead of -4 (offset -5 wraps to code 7)
M30_peak_ofs_dropped#sd_peak.sv#s/m_dx    <= mid1\[29:27\];/m_dx    <= 3'd4;/#16#real200#--in always --out one#§3 v2.2 x offset not forwarded (cell centre sent)
M31_fmt_dx_dy_order#sd_det_fmt.sv#s/s_dx, s_dy, s_w\[8:0\]/s_dy, s_dx, s_w[8:0]/#4#real200#--in always --out one#§4.4 v2 dx/dy fields swapped in the detection beat
M32_fmt_det_version#sd_det_fmt.sv#s/{2'b11, 2'd2, /{2'b11, 2'd1, /#16#lowthr#--in always --out one#§4.4 v2 detection beat with version 1 in the version field
M33_fmt_footer_version#sd_det_fmt.sv#s/fi_dropped, 4'd2, 28'd0/fi_dropped, 4'd0, 28'd0/#4#lowthr#--in always --out one#§4.4 v2 footer without its version field (reads as a v1 footer)
M34_fmt_frame_tag#sd_det_fmt.sv#s/2'd2, frame_id\[3:0\]/2'd2, frame_id[4:1]/#16#lowthr#--in always --out one#§4.4 v2 frame tag = wrong frame_id bits
EOF2
)
# Not a mutant: dropping only `sk_valid` from in_busy is equivalent (sk_valid = 1 implies
# d_valid = 1: the skid register only fills while the head register is full).

sel=()
while IFS='#' read -r id file expr F vec args desc; do
  [ -z "$id" ] && continue
  [ -n "$FILTER" ] && [[ "$id" != *"$FILTER"* ]] && continue
  sel+=("$id#$file#$expr#$F#$vec#$args")
done <<< "$MUTANTS"
[ ${#sel[@]} -eq 0 ] && { echo "mutate.sh: no mutant matches '$FILTER'"; exit 2; }

# ---- 1. vectors must exist and be current (same cache key as run_regress.py)
vecs=$(for s in "${sel[@]}"; do echo "$s" | cut -d'#' -f5; done | sort -u)
if ! python3 - $vecs <<'PY'
import json, sys
sys.path.insert(0, "tb/verilator")
import run_regress as rr
bad = []
for v in sys.argv[1:]:
    d = rr.VEC / v
    try:
        meta = json.loads((d / "meta.json").read_text())
    except Exception:
        bad.append(f"{v}: missing"); continue
    if meta.get("cache_key") != rr.cache_key(v):
        bad.append(f"{v}: stale (cache key differs from the current sources)")
    elif not all((d / f).exists() for f in ("beats.bin", "exp_out.bin", "exp_head.bin", "script.txt")):
        bad.append(f"{v}: incomplete")
if bad:
    print("mutate.sh: vector sets not usable -> run tb/verilator/run_regress.sh first:\n  " + "\n  ".join(bad))
    sys.exit(1)
print("vectors ok: " + " ".join(sys.argv[1:]))
PY
then exit 2; fi

# ---- 2. sanity: the unmutated design must pass every (F, vectors, args) combination used
combos=$(for s in "${sel[@]}"; do echo "$s" | cut -d'#' -f4-6; done | sort -u)
for F in $(echo "$combos" | cut -d'#' -f1 | sort -u); do
  d=$OUT/M0_unmutated_F$F; rm -rf $d; mkdir -p $d/rtl $d/top
  cp rtl/sd_*.sv $d/rtl/; cp rtl/generated/F$F/streamdet_top.sv $d/top/
  build_design $d $F || { echo "mutate.sh: unmutated F=$F build failed ($d/build.log)"; exit 2; }
done
sane=0; k=0
while IFS='#' read -r F vec args; do
  k=$((k + 1)); d=$OUT/M0_unmutated_F$F/run$k; mkdir -p $d
  ln -sfn ../obj $d/obj
  ( res=$(run_design $d $F $vec "$args" M0); echo "$res" > $d/result.txt ) &
  while [ "$(jobs -rp | wc -l)" -ge "$J" ]; do wait -n; done
done <<< "$combos"
wait
k=0
: > $OUT/sanity.txt
while IFS='#' read -r F vec args; do
  k=$((k + 1)); res=$(cat $OUT/M0_unmutated_F$F/run$k/result.txt 2>/dev/null || echo "ERROR no result")
  echo "unmutated F=$F $vec [$args]: $res" | tee -a $OUT/sanity.txt
  case "$res" in PASS*) ;; *) sane=1;; esac
done <<< "$combos"
[ $sane -ne 0 ] && { echo "mutate.sh: the unmutated design does not pass -> no mutant verdict is meaningful"; exit 2; }

# ---- 3. mutants
ids=()
for s in "${sel[@]}"; do
  IFS='#' read -r id file expr F vec args <<< "$s"
  ids+=("$id")
  while [ "$(jobs -rp | wc -l)" -ge "$J" ]; do wait -n; done
  run_mutant "$id" "$file" "$expr" "$F" "$vec" "$args" &
done
wait

: > $OUT/summary.txt
surv=0
nsane=$(wc -l < $OUT/sanity.txt)
{
echo "# Mutation testing (harness sensitivity)"
echo
echo "Generated by \`tb/verilator/mutate.sh\`."
echo "Each mutant is a one-line change of one contract rule applied to a copy of \`rtl/\` (or of the"
echo "generated top), built with the same Verilator flags as the regression and run with one regression"
echo "vector set. A mutant is **KILLED** only if the harness ran to its end and reported a genuine"
echo "failure (report.json with \`pass: false\` and a reason: m_axis / head mismatch, missing or extra"
echo "beats, CSR counter / read-back / BRESP mismatch, deadlock watchdog, handshake during reset), or the"
echo "simulator stopped on an RTL assertion, or for the performance mutant M4 if the zero-stall gate sees"
echo "an input stall in a periodic run. Missing / stale vectors, a crash without report or a timeout are"
echo "**ERROR** (review round 2, N3). Before the mutants, the vector sets are checked against the"
echo "regression cache key and the unmutated design is run on all $nsane (F, vectors, mode) combinations"
echo "used below: all PASS."
echo
echo "| mutant | file | contract rule / what is broken | F | vectors | harness mode | result | evidence |"
echo "|---|---|---|---|---|---|---|---|"
while IFS='#' read -r id file expr F vec args desc; do
  [ -z "$id" ] && continue
  [[ " ${ids[*]} " != *" $id "* ]] && continue
  res=$(cat $OUT/$id/result.txt 2>/dev/null || echo "ERROR no result")
  echo "$id: $res" >> $OUT/summary.txt
  verdict=${res%% *}
  [ "$verdict" != KILLED ] && surv=1
  ev=${res#* }
  mode=$(echo "$args" | sed 's/--seed [0-9]*//; s/--burst-[a-z]* [0-9.]*//g; s/  */ /g')
  echo "| $id | \`$file\` | $desc | $F | $vec | \`$mode\` | **$verdict** | ${ev//|//} |"
done <<< "$MUTANTS"
n=${#ids[@]}; k=$(grep -c ": KILLED" $OUT/summary.txt)
echo
echo "**$k / $n mutants killed.** Diffs and logs: \`build/mutants/<id>/{mutation.diff,run.log,report.json}\`."
echo
echo "Not listed as a mutant: removing only \`sk_valid\` from \`in_busy\` is an equivalent change"
echo "(\`sk_valid = 1\` implies \`d_valid = 1\`: the skid register only fills while the head register is full)."
} > $OUT/mutation.md
[ -z "$FILTER" ] && cp $OUT/mutation.md reports/mutation.md
cat $OUT/summary.txt
exit $surv
