#!/usr/bin/env bash
# formal/run_formal.sh -- SymbiYosys proofs of streamdet (docs/formal.md, reports/formal.md).
#
#   formal/run_formal.sh                  all proofs + covers + mutant (sanity) runs
#   formal/run_formal.sh --quick          skip the slow tasks (marked "slow" below)
#   formal/run_formal.sh --mutants-only   only (re)write the mutant copies
#   formal/run_formal.sh --variants       v2.3: only the variant proofs (F4_320, F4_pcb, nano; "[v2.3 ...]")
#   formal/run_formal.sh --main           only the main-configuration proofs (with --quick: combinable)
#   J=<n> formal/run_formal.sh            number of tasks run in parallel (default 3)
#   ONLY=<regex> formal/run_formal.sh     run only the tasks whose <job>_<task> matches; the summary
#                                         reuses the other tasks' results of the previous run
#
# Every proof/cover task must PASS; every mut_* task must FAIL (a counterexample must be found
# on the deliberately broken RTL copy). Exit status != 0 otherwise.
# Work directories: build/formal/run/<job>_<task>/ (overwritten by sby -f; FORMAL_OUT=<dir>
# overrides); summary in build/formal/run/results.tsv (expected/actual status, seconds, first failed assertion of mutants).
set -u
cd "$(dirname "$0")"
SBY=${SBY:-sby}
MUT=../build/formal/mut          # referenced by the *.sby files
OUT=${FORMAL_OUT:-../build/formal/run}
QUICK=0; SET=all
for arg in "$@"; do
    case "$arg" in
        --quick) QUICK=1;;
        --variants) SET=variants;;   # v2.3: only the variant tasks (description "[v2.3 ...]")
        --main) SET=main;;           # only the tasks of the main configuration (pre-v2.3 list)
    esac
done
in_set() {   # desc -> 0 if the task belongs to the selected set
    case "$SET" in
        variants) [[ "$1" == "[v2.3"* || "$1" == "[v2.5"* ]];;
        main) [[ "$1" != "[v2.3"* && "$1" != "[v2.5"* ]];;
        *) true;;
    esac
}
mkdir -p "$MUT" "$OUT"

# ------------------------------------------------------------------ mutants (one-line bugs)
# mutate <src> <dst> <exact old text> <new text>; fails if the text is not found exactly once
mutate() {
    python3 - "$1" "$2" "$3" "$4" <<'EOF' || exit 2
import sys
src, dst, old, new = sys.argv[1:5]
s = open(src).read()
if s.count(old) != 1:
    sys.exit("mutate: pattern not found exactly once in %s: %r" % (src, old))
open(dst, "w").write(s.replace(old, new))
EOF
}
mutate ../rtl/sd_fifo.sv "$MUT/sd_fifo_noready.sv" \
    "assign s_ready = (cnt != CW'(MD));" "assign s_ready = 1'b1;"
mutate ../rtl/sd_fifo.sv "$MUT/sd_fifo_bypass.sv" \
    "wire byp      = push && (cnt == 0) && out_free;" "wire byp      = push && (cnt == 0);"
mutate ../rtl/sd_fifo.sv "$MUT/sd_fifo_rptr.sv" \
    "if (rd) rptr <= (rptr == AW'(MD - 1)) ? '0 : rptr + 1'b1;" "if (rd) rptr <= rptr + 1'b1;"
mutate ../rtl/sd_maxpool2.sv "$MUT/sd_maxpool2_noready.sv" \
    "assign s_ready = !produce || !m_valid || m_ready;" "assign s_ready = 1'b1;"
mutate ../rtl/sd_maxpool2.sv "$MUT/sd_maxpool2_nolb.sv" \
    "m_data  <= mx3;" "m_data  <= mx2;"
mutate ../rtl/sd_peak.sv "$MUT/sd_peak_tie_earlier.sv" \
    "wire e_m0 = !cv0 || (sm0 < sc);" "wire e_m0 = !cv0 || (sm0 <= sc);"
mutate ../rtl/sd_peak.sv "$MUT/sd_peak_tie_later.sv" \
    "wire l_m2 = !cv2 || (sm2 <= sc);" "wire l_m2 = !cv2 || (sm2 < sc);"
mutate ../rtl/sd_peak.sv "$MUT/sd_peak_no_bp.sv" \
    "S_EV: if (!is_det_r || slot_free) begin" "S_EV: begin"
mutate ../rtl/sd_peak.sv "$MUT/sd_peak_thresh_ge.sv" \
    "(sc > thr)" "(sc >= thr)"
mutate ../rtl/sd_peak.sv "$MUT/sd_peak_argmax_tie.sv" \
    'pick = ($signed(r[15:0]) > $signed(l[15:0])) ? r : l;' 'pick = ($signed(r[15:0]) >= $signed(l[15:0])) ? r : l;'
# v2.2 offset path / packet-v2 clamp
mutate ../rtl/sd_peak.sv "$MUT/sd_peak_ofs_swap.sv" \
    "n_cell <= {a_o, l4_09, a_w, a_h};" "n_cell <= {a_o[2:0], a_o[5:3], l4_09, a_w, a_h};"
mutate ../rtl/sd_peak.sv "$MUT/sd_peak_ofs_clamp.sv" \
    "else if (\$signed(v) > 16'sd3) ocode = 3'd7;" "else if (\$signed(v) > 16'sd4) ocode = 3'd7;"
mutate ../rtl/sd_peak.sv "$MUT/sd_peak_wh1023.sv" \
    "a_w <= in_r[175] ? 10'd0 : ((in_r[174:160] > WHM) ? WHM[9:0] : in_r[169:160]);" \
    "a_w <= in_r[175] ? 10'd0 : ((in_r[174:160] > 15'd1023) ? 10'd1023 : in_r[169:160]);"
# v2.3 variant proofs (F4_320: non-power-of-two sd_peak / pool line buffer; nano: sd_nano_peak)
mutate ../rtl/sd_maxpool2.sv "$MUT/sd_maxpool2_lbd.sv" \
    "localparam int LBD = MAX_W / 2;" "localparam int LBD = MAX_W / 2 - 1;"
mutate ../rtl/sd_peak.sv "$MUT/sd_peak_md2x.sv" \
    "localparam int MD = 2 << CW;" "localparam int MD = 2 * MAX_WG;"
NP=../rtl/sd_nano_peak.sv
mutate $NP "$MUT/sd_nano_peak_wh1023.sv" \
    "localparam logic [14:0] WHM = 15'(WH_MAX);" "localparam logic [14:0] WHM = 15'd1023;"
mutate $NP "$MUT/sd_nano_peak_tie_earlier.sv" \
    "(p_early ? (nsc < csc) : (nsc <= csc))" "(p_early ? (nsc <= csc) : (nsc <= csc))"
mutate $NP "$MUT/sd_nano_peak_tie_later.sv" \
    "(p_early ? (nsc < csc) : (nsc <= csc))" "(p_early ? (nsc < csc) : (nsc < csc))"
mutate $NP "$MUT/sd_nano_peak_thresh_ge.sv" \
    "ok   <= (\$signed(q[35:20]) > thr);" "ok   <= (\$signed(q[35:20]) >= thr);"
mutate $NP "$MUT/sd_nano_peak_argmax_tie.sv" \
    "if (i == 4'd0 || lg > bsc) begin" "if (i == 4'd0 || lg >= bsc) begin"
mutate $NP "$MUT/sd_nano_peak_ofs_swap.sv" \
    "m_dx <= crec[RW-1 -: 3];" "m_dx <= crec[RW-4 -: 3];"
mutate $NP "$MUT/sd_nano_peak_ofs_clamp.sv" \
    "else if (\$signed(v) > 16'sd3) ocode = 3'd7;" "else if (\$signed(v) > 16'sd4) ocode = 3'd7;"
mutate $NP "$MUT/sd_nano_peak_no_row_end.sv" \
    "if (R != 8'd0 && last_c && ph == P_NORM) begin" "if (1'b0 && R != 8'd0 && last_c && ph == P_NORM) begin"
mutate $NP "$MUT/sd_nano_peak_no_bottom_nb.sv" \
    "wire in_r = (dr < 0) ? (R >= 8'd2) : ((dr > 0) ? (R != cfg_hg) : 1'b1);" \
    "wire in_r = (dr < 0) ? (R >= 8'd2) : ((dr > 0) ? 1'b0 : 1'b1);"
mutate $NP "$MUT/sd_nano_peak_no_bp.sv" \
    "S_EMIT: if (!ok || slot_free) begin" "S_EMIT: begin"
# v2.3 sd_in_stage (PCB: PXW 16); M5/M7/M8/M9/M18/M23 of tb/verilator/mutate.sh + one PXW-specific mutant
IS=../rtl/sd_in_stage.sv
mutate $IS "$MUT/sd_in_stage_pxw_last.sv" \
    "wire       d_last = d_beat[PXW];" "wire       d_last = d_beat[8];"
mutate $IS "$MUT/sd_in_stage_missing_eol.sv" \
    "bad_now = can_emit && (d_last != at_last_col);" "bad_now = can_emit && d_last && !at_last_col;"
mutate $IS "$MUT/sd_in_stage_fill_value.sv" \
    "                emit = can_emit;" "                emit = can_emit; emit_px = PXW'(1);"
mutate $IS "$MUT/sd_in_stage_midsof_drop.sv" \
    "mid_sof = 1'b1;" "mid_sof = 1'b1; d_take = 1'b1;"
mutate $IS "$MUT/sd_in_stage_junk_count.sv" \
    "junk_err = !dropping && !in_junk;" "junk_err = !in_junk;"
mutate $IS "$MUT/sd_in_stage_skid_overrun.sv" \
    "assign s_axis_tready = rst_n && rst_done && !sk_valid;" "assign s_axis_tready = rst_n && rst_done;"
mutate $IS "$MUT/sd_in_stage_tready_reset.sv" \
    "assign s_axis_tready = rst_n && rst_done && !sk_valid;" "assign s_axis_tready = !sk_valid;"
# v2.3 sd_nano_conv: the nano system mutants (tb/verilator/mutate_nano.py) + one CIN-specific (K = 1 path)
NC=../rtl/sd_nano_conv.sv
mutate $NC "$MUT/sd_nano_conv_no_left_pad.sv" "((cc == '0) && kx == 2'd0) || " ""
mutate $NC "$MUT/sd_nano_conv_no_bottom_pad.sv" "(lastr && ky == 2'd2) ||" ""
mutate $NC "$MUT/sd_nano_conv_row_select.sv" \
    "wire [1:0] sel0   = cslot + ky + 2'd3;" "wire [1:0] sel0   = cslot + ky + 2'd2;"
mutate $NC "$MUT/sd_nano_conv_dep_early.sv" "(lastc ? wp1 : wp2)" "(lastc ? wp1 : wp1)"
mutate $NC "$MUT/sd_nano_conv_overwrite.sv" "(dnext < lim);" "(dnext <= lim);"
mutate $NC "$MUT/sd_nano_conv_pool_stale.sv" "(pfirst || p_y > lq)" "(p_y > lq)"
mutate $NC "$MUT/sd_nano_conv_pool_rows.sv" \
    "plast  <= (&cr[PB-1:0]) && (&cc[PB-1:0]);" "plast  <= (&cc[PB-1:0]);"
mutate $NC "$MUT/sd_nano_conv_no_bias.sv" \
    "s3_first ? ACCW'(\$signed(q[63:32])) : acc" "s3_first ? ACCW'(0) : acc"
mutate $NC "$MUT/sd_nano_conv_eol.sv" "peol <= lastc;" "peol <= 1'b0;"
mutate $NC "$MUT/sd_nano_conv_k1_chan.sv" \
    "s1_hb     <= (K == 1) ? s_data[ci*8 +: 8] : 8'd0;" "s1_hb     <= (K == 1) ? s_data[7:0] : 8'd0;"
# v2.5 sd_conv_requant (N2-rq): round-half-up constant dropped (truncating shift)
mutate ../rtl/sd_conv_requant.sv "$MUT/sd_conv_requant_round.sv" \
    "always @(posedge clk) v <= (u + TW'(1)) >>> 1;" "always @(posedge clk) v <= u >>> 1;"
# Regression mutant: zero-extend INT16_MIN, recreating the bad +32768 lower bound.
mutate ../rtl/sd_conv_requant.sv "$MUT/sd_conv_requant_badmin.sv" \
    "{{(TW-16){1'b1}}, 16'h8000}" "{{(TW-16){1'b0}}, 16'h8000}"

[ "${1:-}" = "--mutants-only" ] && { echo "mutants written to $MUT"; exit 0; }

# ------------------------------------------------------------------ task list
# job task expect(PASS|FAIL|REACH) slow(0|1) description
# REACH: witness search (FV_REACH), must FAIL on exactly the FV_REACH_ASSERT line = cover reached
TASKS="
fifo prove_d2 PASS 0 A1 sd_fifo W8 D2 unbounded (pdr)
fifo prove_d3 PASS 0 A1 sd_fifo W8 D3 unbounded (pdr)
fifo prove_d4 PASS 0 A1 sd_fifo W8 D4 unbounded (pdr)
fifo prove_d5 PASS 0 A1 sd_fifo W8 D5 unbounded (pdr)
fifo prove_d8 PASS 0 A1 sd_fifo W8 D8 unbounded (pdr)
fifo prove_d16 PASS 1 A1 sd_fifo W8 D16 unbounded (pdr)
fifo cover_d3 PASS 0 A1 covers: full, tagged item through full FIFO, push+pop near full
fifo mut_noready FAIL 0 mutant: s_ready stuck at 1 (overflow)
fifo mut_bypass FAIL 0 mutant: bypass ignores a stalled output stage (overwrite)
fifo mut_rptr FAIL 0 mutant: read pointer does not wrap at DEPTH-1 (D4)
pool_chain prove_w2h2 PASS 0 A2 pool->fifo W2 H2 unbounded (pdr)
pool_chain prove_w2h4 PASS 0 A2 pool->fifo W2 H4 unbounded (pdr)
pool_chain prove_w2h6 PASS 0 A2 pool->fifo W2 H6 unbounded (pdr)
pool_chain prove_w2h8 PASS 0 A2 pool->fifo W2 H8 unbounded (pdr)
pool_chain prove_w4h2 PASS 0 A2 pool->fifo W4 H2 unbounded (pdr)
pool_chain prove_w4h4 PASS 0 A2 pool->fifo W4 H4 unbounded (pdr)
pool_chain prove_w4h6 PASS 0 A2 pool->fifo W4 H6 unbounded (pdr)
pool_chain prove_w4h8 PASS 0 A2 pool->fifo W4 H8 unbounded (pdr)
pool_chain prove_db2 PASS 0 A2 pool->fifo size free, 2 data bits, unbounded (pdr)
pool_chain cover PASS 1 A2 covers: tagged output delivered, 3 owed outputs, back-to-back frames
pool_chain mut_pool_noready FAIL 0 mutant: pool s_ready ignores a stalled output (loss)
pool_chain mut_pool_nolb FAIL 0 mutant: pool output ignores the line buffer (wrong max)
peak bmc_e22 PASS 0 B peak 2x2 eager narrow, bmc depth 45
peak bmc_e32 PASS 0 B peak 3x2 eager narrow, bmc depth 55
peak bmc_e33 PASS 0 B peak 3x3 eager narrow, bmc depth 75
peak bmc_e44 PASS 1 B peak 4x4 eager narrow, bmc depth 120
peak bmc_f22 PASS 1 B peak 2x2 free valid/ready narrow 3 classes, bmc depth 40
peak bmc_w22 PASS 1 B peak 2x2 eager all 192 bits free, bmc depth 24 (grid row 0 records)
peak bmc_w22c1 PASS 1 B peak 2x2 eager 1 class full 16-bit score/w/h, bmc depth 36
peak reach_0 REACH 0 B witness: >= 2 detections in one frame (3x2, free timing, 3 classes)
peak reach_1 REACH 0 B witness: detection on a plateau (equal later neighbour) (3x2, free timing, 3 classes)
peak reach_2 REACH 0 B witness: detection with a class tie in the argmax (3x2, free timing, 3 classes)
peak reach_3 REACH 0 B witness: cell above THRESH suppressed by a neighbour (3x2, free timing, 3 classes)
peak reach_4 REACH 0 B witness: cell decided after its frame was fully received (3x2, free timing, 3 classes)
peak reach_5 REACH 0 B witness: next frame accepted while the output is stalled (3x2, free timing, 3 classes)
peak mut_tie_earlier FAIL 0 mutant: earlier neighbour < becomes <=
peak mut_tie_later FAIL 0 mutant: later neighbour <= becomes <
peak mut_thresh_ge FAIL 0 mutant: score > THRESH becomes >=
peak mut_argmax_tie FAIL 0 mutant: argmax ties -> larger class index
peak mut_no_bp FAIL 0 mutant: detection overwrites a record not yet taken (3x2, free timing)
peak bmc_v2e22 PASS 0 B v2.2 peak NCH=14 WH_MAX=511 2x2 eager narrow (+ offset codes), bmc depth 45
peak bmc_v2e32 PASS 0 B v2.2 peak NCH=14 WH_MAX=511 3x2 eager narrow (+ offset codes), bmc depth 55
peak mut_ofs_swap FAIL 0 mutant (v2.2): dx and dy swapped in the cell memory
peak mut_ofs_clamp FAIL 0 mutant (v2.2): offset clamp at +4 instead of +3
peak mut_wh1023 FAIL 0 mutant (v2.2): w clamp left at 1023 in the packet-v2 configuration
pool_chain prove_m6w6h2 PASS 0 [v2.3 F4_320] A2 pool->fifo MAX_W 6 (3-entry line buffer) W6 H2 unbounded (pdr)
pool_chain prove_m6w6h4 PASS 1 [v2.3 F4_320] A2 pool->fifo MAX_W 6 W6 H4 unbounded (pdr)
pool_chain mut_pool_lbd FAIL 0 [v2.3 F4_320] mutant: pool line buffer one entry short (MAX_W 6, W 6)
peak_npow2 bmc_m3e32 PASS 0 [v2.3 F4_320] B320 peak MAX_WG 3 grid 3x2 eager narrow v2, bmc depth 55
peak_npow2 bmc_m3e33 PASS 0 [v2.3 F4_320] B320 peak MAX_WG 3 grid 3x3 eager narrow v2, bmc depth 75
peak_npow2 bmc_m5e52 PASS 0 [v2.3 F4_320] B320 peak MAX_WG 5 grid 5x2 eager narrow v2, bmc depth 90
peak_npow2 bmc_m6e62 PASS 1 [v2.3 F4_320] B320 peak MAX_WG 6 grid 6x2 eager narrow v2, bmc depth 105
peak_npow2 bmc_m3f32 PASS 1 [v2.3 F4_320] B320 peak MAX_WG 3 grid 3x2 free valid/ready 3 classes, bmc depth 60 (v2.3: no result within 40 min)
peak_npow2 mut_md2x FAIL 0 [v2.3 F4_320] mutant: cell memory depth 2*MAX_WG (bug S5-1), MAX_WG 3
in_stage lanes PASS 0 [v2.3 F4_pcb] P2 in_stage PXW16 == two PXW8 lanes, all inputs free, unbounded (pdr)
in_stage bmc_p16 PASS 0 [v2.3 F4_pcb] P1 in_stage PXW16 vs contract 4.2 reference, free source, bmc depth 30
in_stage bmc_p8 PASS 0 [v2.3 all tops] P1 in_stage PXW8 vs contract 4.2 reference, free source, bmc depth 30
in_stage bmc_p16_w3h3 PASS 1 [v2.3 F4_pcb] P1 in_stage PXW16, 3x3 frames, bmc depth 36 (v2.3: no result within 40 min)
in_stage reach_0 REACH 0 [v2.3 F4_pcb] P1 witness: a dropped 3x2 frame closes
in_stage reach_1 REACH 0 [v2.3 F4_pcb] P1 witness: a second clean frame closes
in_stage reach_2 REACH 0 [v2.3 F4_pcb] P1 witness: SOF inside an open frame
in_stage reach_3 REACH 0 [v2.3 F4_pcb] P1 witness: counters compared after 3 errors
in_stage mut_pxw_last FAIL 0 [v2.3 F4_pcb] mutant: TLAST from bit 8 of the slice (8-bit layout), P1
in_stage mut_pxw_last_lanes FAIL 0 [v2.3 F4_pcb] mutant: TLAST from bit 8 of the slice (8-bit layout), P2
in_stage mut_missing_eol FAIL 0 [v2.3 F4_pcb] mutant: missing EOL not detected (M5)
in_stage mut_fill_value FAIL 0 [v2.3 F4_pcb] mutant: zero fill writes 1 (M7)
in_stage mut_midsof_drop FAIL 0 [v2.3 F4_pcb] mutant: mid-frame SOF beat discarded (M9)
in_stage mut_junk_count FAIL 0 [v2.3 F4_pcb] mutant: junk after an error counted (M8)
in_stage mut_skid_overrun FAIL 0 [v2.3 F4_pcb] mutant: TREADY ignores a full skid register (M18)
in_stage mut_tready_reset FAIL 0 [v2.3 F4_pcb] mutant: TREADY high during reset (M23)
nano_peak bmc_v2e22 PASS 0 [v2.3 nano] N1 nano peak NCH14 WH511 2x2 eager narrow, bmc depth 115
nano_peak bmc_v2e32 PASS 1 [v2.3 nano] N1 nano peak NCH14 WH511 3x2 eager narrow, bmc depth 165
nano_peak bmc_v1e22 PASS 0 [v2.3 nano] N1 nano peak NCH12 WH1023 (v1 defaults) 2x2 eager narrow, bmc depth 115
nano_peak bmc_v2f22 PASS 1 [v2.3 nano] N1 nano peak 2x2 free valid/ready 3 classes, bmc depth 110 (v2.3: no result within 90 min)
nano_peak reach_e22 REACH 0 [v2.3 nano] N1 witness: eager 2x2 frame decided (end-of-frame clock)
nano_peak reach_1 REACH 0 [v2.3 nano] N1 witness: detection on a plateau (2x2, free timing)
nano_peak reach_2 REACH 0 [v2.3 nano] N1 witness: detection with a class tie (2x2, free timing)
nano_peak reach_3 REACH 0 [v2.3 nano] N1 witness: cell above THRESH suppressed (2x2, free timing)
nano_peak reach_4 REACH 0 [v2.3 nano] N1 witness: cell decided after its frame was received (2x2, free timing)
nano_peak reach_5 REACH 0 [v2.3 nano] N1 witness: next frame accepted while the output is stalled (2x2, free timing)
nano_peak mut_wh1023 FAIL 0 [v2.3 nano] mutant: w/h clamp at 1023 instead of 511 (simulation survivor peak_wh511)
nano_peak mut_tie_earlier FAIL 0 [v2.3 nano] mutant: earlier neighbour < becomes <=
nano_peak mut_tie_later FAIL 0 [v2.3 nano] mutant: later neighbour <= becomes <
nano_peak mut_thresh_ge FAIL 0 [v2.3 nano] mutant: score > THRESH becomes >=
nano_peak mut_argmax_tie FAIL 0 [v2.3 nano] mutant: argmax ties -> larger class index
nano_peak mut_ofs_swap FAIL 0 [v2.3 nano] mutant: dx taken from the dy field
nano_peak mut_ofs_clamp FAIL 0 [v2.3 nano] mutant: offset clamp at +4 instead of +3
nano_peak mut_no_row_end FAIL 0 [v2.3 nano] mutant: last column of a row never decided
nano_peak mut_no_bottom_nb FAIL 0 [v2.3 nano] mutant: next-row neighbours ignored
nano_peak mut_no_bp FAIL 0 [v2.3 nano] mutant: detection overwrites a record not yet taken (3x2, valid = 1, ready free)
nano_peak bmc_v2b22 PASS 0 [v2.3 nano] N1 nano peak 2x2 valid = 1, ready free (back-pressure) 3 classes, bmc depth 110
nano_conv bmc_a22e PASS 1 [v2.3 nano] N2 nano conv 3x3 CIN1 COUT2 2x2 eager narrow, bmc depth 125 (v2.3: no result within 90 min; v2.5: proven in decomposed form, nano_conv_split acc_a22e + out_a22e + requant prove_a17s4)
nano_conv bmc_a22f PASS 1 [v2.3 nano] N2 nano conv 3x3 CIN1 COUT2 2x2 free valid/ready narrow, bmc depth 160 (v2.3: no result within 90 min)
nano_conv bmc_a32e PASS 1 [v2.3 nano] N2 nano conv 3x3 CIN1 COUT2 3x2 eager narrow, bmc depth 230 (v2.3: no result within 90 min)
nano_conv bmc_b22e PASS 0 [v2.3 nano] N2 nano conv 3x3 + fused 2x2 pool 2x2 eager narrow, bmc depth 110
nano_conv bmc_b42e PASS 1 [v2.3 nano] N2 nano conv 3x3 + fused 2x2 pool 4x2 eager narrow, bmc depth 200 (v2.3: no result within 90 min)
nano_conv bmc_c22e PASS 0 [v2.3 nano] N2 nano conv 1x1 CIN2 COUT2 2x2 eager narrow, bmc depth 65
nano_conv reach_a22e REACH 0 [v2.3 nano] N2 witness: tagged frame fully delivered (cfg a, eager)
nano_conv reach_b22e REACH 0 [v2.3 nano] N2 witness: tagged frame fully delivered (cfg b, eager)
nano_conv reach_c22e REACH 0 [v2.3 nano] N2 witness: tagged frame fully delivered (cfg c, eager)
nano_conv mut_no_left_pad FAIL 0 [v2.3 nano] mutant: no zero padding in the left column
nano_conv mut_no_bottom_pad FAIL 1 [v2.3 nano] mutant: no zero padding in the bottom row (~75 min)
nano_conv mut_row_select FAIL 0 [v2.3 nano] mutant: tap row ky reads the wrong line slot
nano_conv mut_dep_early FAIL 0 [v2.3 nano] mutant: pixel (r,c) starts before input (r+1,c+1) (free timing)
nano_conv mut_overwrite FAIL 0 [v2.3 nano] mutant: line memory row overwritten while still read (cfg b)
nano_conv mut_pool_stale FAIL 0 [v2.3 nano] mutant: fused pool maximum not restarted per block
nano_conv mut_pool_rows FAIL 0 [v2.3 nano] mutant: fused pool block = P columns only
nano_conv mut_no_bias FAIL 0 [v2.3 nano] mutant: bias not added
nano_conv mut_eol FAIL 0 [v2.3 nano] mutant: output eol stuck at 0
nano_conv mut_k1_chan FAIL 0 [v2.3 nano] mutant: 1x1 path reads input byte 0 for every channel (CIN 2)
fifo_kind inv_d2 PASS 0 [v2.5 F4_320/F4_pcb] A1-inv sd_fifo W8 D2 + helper invariants, unbounded (pdr)
fifo_kind inv_d3 PASS 0 [v2.5 F4_320/F4_pcb] A1-inv sd_fifo W8 D3 + helper invariants, unbounded (pdr)
fifo_kind inv_d4 PASS 0 [v2.5 F4_320/F4_pcb] A1-inv sd_fifo W8 D4 + helper invariants, unbounded (pdr)
fifo_kind inv_d5 PASS 0 [v2.5 F4_320/F4_pcb] A1-inv sd_fifo W8 D5 + helper invariants, unbounded (pdr)
fifo_kind inv_d6 PASS 0 [v2.5 F4_320/F4_pcb] A1-inv sd_fifo W8 D6 + helper invariants, unbounded (pdr)
fifo_kind inv_d7 PASS 0 [v2.5 F4_320/F4_pcb] A1-inv sd_fifo W8 D7 + helper invariants, unbounded (pdr)
fifo_kind inv_d8 PASS 0 [v2.5 F4_320/F4_pcb] A1-inv sd_fifo W8 D8 + helper invariants, unbounded (pdr)
fifo_kind inv_d9 PASS 0 [v2.5 F4_320/F4_pcb] A1-inv sd_fifo W8 D9 + helper invariants, unbounded (pdr)
fifo_kind inv_d10 PASS 0 [v2.5 F4_320/F4_pcb] A1-inv sd_fifo W8 D10 + helper invariants, unbounded (pdr)
fifo_kind inv_d11 PASS 0 [v2.5 F4_320/F4_pcb] A1-inv sd_fifo W8 D11 + helper invariants, unbounded (pdr)
fifo_kind inv_d12 PASS 0 [v2.5 F4_320/F4_pcb] A1-inv sd_fifo W8 D12 + helper invariants, unbounded (pdr)
fifo_kind inv_d13 PASS 0 [v2.5 F4_320/F4_pcb] A1-inv sd_fifo W8 D13 + helper invariants, unbounded (pdr)
fifo_kind inv_d14 PASS 0 [v2.5 F4_320/F4_pcb] A1-inv sd_fifo W8 D14 + helper invariants, unbounded (pdr)
fifo_kind inv_d15 PASS 0 [v2.5 F4_320/F4_pcb] A1-inv sd_fifo W8 D15 + helper invariants, unbounded (pdr)
fifo_kind inv_d16 PASS 1 [v2.5 F4_320/F4_pcb] A1-inv sd_fifo W8 D16 + helper invariants, unbounded (pdr)
fifo_kind inv_d17 PASS 1 [v2.5 F4_320/F4_pcb] A1-inv sd_fifo W8 D17 + helper invariants, unbounded (pdr)
fifo_kind inv_d24 PASS 1 [v2.5 F4_320/F4_pcb] A1-inv sd_fifo W8 D24 + helper invariants, unbounded (pdr)
fifo_kind inv_d31 PASS 1 [v2.5 F4_320/F4_pcb] A1-inv sd_fifo W8 D31 + helper invariants, unbounded (pdr)
fifo_kind inv_d32 PASS 1 [v2.5 F4_320/F4_pcb] A1-inv sd_fifo W8 D32 (detection FIFO OUT_DEPTH 32) + helper invariants, unbounded (pdr)
fifo_kind inv_d2_w1 PASS 0 [v2.5 F4_320/F4_pcb] A1-inv sd_fifo W1 D2 (data-independence reduction) + helper invariants, unbounded (pdr)
fifo_kind inv_d3_w1 PASS 0 [v2.5 F4_320/F4_pcb] A1-inv sd_fifo W1 D3 (data-independence reduction) + helper invariants, unbounded (pdr)
fifo_kind inv_d4_w1 PASS 0 [v2.5 F4_320/F4_pcb] A1-inv sd_fifo W1 D4 (data-independence reduction) + helper invariants, unbounded (pdr)
fifo_kind inv_d5_w1 PASS 0 [v2.5 F4_320/F4_pcb] A1-inv sd_fifo W1 D5 (data-independence reduction) + helper invariants, unbounded (pdr)
fifo_kind inv_d6_w1 PASS 0 [v2.5 F4_320/F4_pcb] A1-inv sd_fifo W1 D6 (data-independence reduction) + helper invariants, unbounded (pdr)
fifo_kind inv_d7_w1 PASS 0 [v2.5 F4_320/F4_pcb] A1-inv sd_fifo W1 D7 (data-independence reduction) + helper invariants, unbounded (pdr)
fifo_kind inv_d8_w1 PASS 0 [v2.5 F4_320/F4_pcb] A1-inv sd_fifo W1 D8 (data-independence reduction) + helper invariants, unbounded (pdr)
fifo_kind inv_d9_w1 PASS 0 [v2.5 F4_320/F4_pcb] A1-inv sd_fifo W1 D9 (data-independence reduction) + helper invariants, unbounded (pdr)
fifo_kind inv_d10_w1 PASS 0 [v2.5 F4_320/F4_pcb] A1-inv sd_fifo W1 D10 (data-independence reduction) + helper invariants, unbounded (pdr)
fifo_kind inv_d11_w1 PASS 0 [v2.5 F4_320/F4_pcb] A1-inv sd_fifo W1 D11 (data-independence reduction) + helper invariants, unbounded (pdr)
fifo_kind inv_d12_w1 PASS 0 [v2.5 F4_320/F4_pcb] A1-inv sd_fifo W1 D12 (data-independence reduction) + helper invariants, unbounded (pdr)
fifo_kind inv_d13_w1 PASS 0 [v2.5 F4_320/F4_pcb] A1-inv sd_fifo W1 D13 (data-independence reduction) + helper invariants, unbounded (pdr)
fifo_kind inv_d14_w1 PASS 0 [v2.5 F4_320/F4_pcb] A1-inv sd_fifo W1 D14 (data-independence reduction) + helper invariants, unbounded (pdr)
fifo_kind inv_d15_w1 PASS 0 [v2.5 F4_320/F4_pcb] A1-inv sd_fifo W1 D15 (data-independence reduction) + helper invariants, unbounded (pdr)
fifo_kind inv_d16_w1 PASS 0 [v2.5 F4_320/F4_pcb] A1-inv sd_fifo W1 D16 (data-independence reduction) + helper invariants, unbounded (pdr)
fifo_kind inv_d17_w1 PASS 0 [v2.5 F4_320/F4_pcb] A1-inv sd_fifo W1 D17 (data-independence reduction) + helper invariants, unbounded (pdr)
fifo_kind inv_d18_w1 PASS 0 [v2.5 F4_320/F4_pcb] A1-inv sd_fifo W1 D18 (data-independence reduction) + helper invariants, unbounded (pdr)
fifo_kind inv_d19_w1 PASS 0 [v2.5 F4_320/F4_pcb] A1-inv sd_fifo W1 D19 (data-independence reduction) + helper invariants, unbounded (pdr)
fifo_kind inv_d20_w1 PASS 0 [v2.5 F4_320/F4_pcb] A1-inv sd_fifo W1 D20 (data-independence reduction) + helper invariants, unbounded (pdr)
fifo_kind inv_d21_w1 PASS 0 [v2.5 F4_320/F4_pcb] A1-inv sd_fifo W1 D21 (data-independence reduction) + helper invariants, unbounded (pdr)
fifo_kind inv_d22_w1 PASS 0 [v2.5 F4_320/F4_pcb] A1-inv sd_fifo W1 D22 (data-independence reduction) + helper invariants, unbounded (pdr)
fifo_kind inv_d23_w1 PASS 0 [v2.5 F4_320/F4_pcb] A1-inv sd_fifo W1 D23 (data-independence reduction) + helper invariants, unbounded (pdr)
fifo_kind inv_d24_w1 PASS 0 [v2.5 F4_320/F4_pcb] A1-inv sd_fifo W1 D24 (data-independence reduction) + helper invariants, unbounded (pdr)
fifo_kind inv_d25_w1 PASS 0 [v2.5 F4_320/F4_pcb] A1-inv sd_fifo W1 D25 (data-independence reduction) + helper invariants, unbounded (pdr)
fifo_kind inv_d26_w1 PASS 0 [v2.5 F4_320/F4_pcb] A1-inv sd_fifo W1 D26 (data-independence reduction) + helper invariants, unbounded (pdr)
fifo_kind inv_d27_w1 PASS 0 [v2.5 F4_320/F4_pcb] A1-inv sd_fifo W1 D27 (data-independence reduction) + helper invariants, unbounded (pdr)
fifo_kind inv_d28_w1 PASS 0 [v2.5 F4_320/F4_pcb] A1-inv sd_fifo W1 D28 (data-independence reduction) + helper invariants, unbounded (pdr)
fifo_kind inv_d29_w1 PASS 0 [v2.5 F4_320/F4_pcb] A1-inv sd_fifo W1 D29 (data-independence reduction) + helper invariants, unbounded (pdr)
fifo_kind inv_d30_w1 PASS 0 [v2.5 F4_320/F4_pcb] A1-inv sd_fifo W1 D30 (data-independence reduction) + helper invariants, unbounded (pdr)
fifo_kind inv_d31_w1 PASS 0 [v2.5 F4_320/F4_pcb] A1-inv sd_fifo W1 D31 (data-independence reduction) + helper invariants, unbounded (pdr)
fifo_kind inv_d32_w1 PASS 0 [v2.5 F4_320/F4_pcb] A1-inv sd_fifo W1 D32 (data-independence reduction) + helper invariants, unbounded (pdr)
fifo_kind mut_bypass_d32 FAIL 0 [v2.5 F4_320/F4_pcb] mutant: bypass ignores a stalled output stage, D32
fifo_kind mut_noready_d32 FAIL 0 [v2.5 F4_320/F4_pcb] mutant: s_ready stuck at 1 (overflow), D32
fifo_kind mut_rptr_d4 FAIL 0 [v2.5 F4_320/F4_pcb] mutant: read pointer does not wrap, D4 (with FV_INV)
requant prove_a17s4 PASS 0 [v2.5 nano] N2-rq requant lane ACCW17 s4 (N2 cfg a/b) = contract formula, every acc and M0, unbounded (k-ind)
requant prove_c17s3 PASS 0 [v2.5 nano] N2-rq requant lane ACCW17 s3 (N2 cfg c), every acc and M0, unbounded (k-ind)
requant prove_l4 PASS 0 [v2.5 nano] N2-rq nano head int16, every acc and all 14 q-ROM multipliers
requant mut_min FAIL 0 [v2.5 nano] mutant: zero-extended int16 minimum
requant mut_round FAIL 0 [v2.5 nano] mutant: requant round-half-up constant dropped
nano_conv_split acc_a22e PASS 1 [v2.5 nano] N2-acc cfg a 2x2 eager: acc events of the tagged frame = contract sums, bmc depth 125
nano_conv_split out_a22e PASS 0 [v2.5 nano] N2-out cfg a 2x2 eager, requant output free: events, pooled outputs, sof/eol, AXI, bmc depth 125
nano_conv_split out_a22f PASS 1 [v2.5 nano] N2-out cfg a 2x2 free valid/ready, bmc depth 160
nano_conv_split out_a32e PASS 1 [v2.5 nano] N2-out cfg a 3x2 eager, bmc depth 230
nano_conv_split out_b42e PASS 0 [v2.5 nano] N2-out cfg b 4x2 eager (fused pool), bmc depth 200
nano_conv_split reach_acc_a22e REACH 0 [v2.5 nano] N2-acc witness: tagged frame's last acc event (cfg a 2x2 eager)
nano_conv_split reach_out_a22e REACH 0 [v2.5 nano] N2-out witness: first whole output frame (cfg a 2x2 eager)
nano_conv_split reach_out_a22f REACH 0 [v2.5 nano] N2-out witness: first whole output frame (cfg a 2x2 free)
nano_conv_split reach_out_a32e REACH 0 [v2.5 nano] N2-out witness: first whole output frame (cfg a 3x2 eager)
nano_conv_split reach_out_b42e REACH 0 [v2.5 nano] N2-out witness: first whole output frame (cfg b 4x2 eager)
nano_conv_split mut_no_left_pad FAIL 0 [v2.5 nano] mutant on N2-acc: no zero padding in the left column
nano_conv_split mut_no_bottom_pad FAIL 0 [v2.5 nano] mutant on N2-acc: no zero padding in the bottom row
nano_conv_split mut_row_select FAIL 0 [v2.5 nano] mutant on N2-acc: tap row ky reads the wrong line slot
nano_conv_split mut_dep_early FAIL 0 [v2.5 nano] mutant on N2-acc: pixel (r,c) starts before input (r+1,c+1) (free timing)
nano_conv_split mut_overwrite FAIL 0 [v2.5 nano] mutant on N2-acc: line memory row overwritten while still read (cfg b)
nano_conv_split mut_no_bias FAIL 0 [v2.5 nano] mutant on N2-acc: bias not added
nano_conv_split mut_k1_chan FAIL 0 [v2.5 nano] mutant on N2-acc: 1x1 path reads input byte 0 for every channel (CIN 2)
nano_conv_split mut_pool_stale FAIL 0 [v2.5 nano] mutant on N2-out: fused pool maximum not restarted per block
nano_conv_split mut_pool_rows FAIL 0 [v2.5 nano] mutant on N2-out: fused pool block = P columns only
nano_conv_split mut_eol FAIL 0 [v2.5 nano] mutant on N2-out: output eol stuck at 0
"

J=${J:-3}
RES=$OUT/results.tsv
mkdir -p "$OUT/res"
run_task() {   # job task expect -> $OUT/res/<job>_<task>.tsv
    local job=$1 task=$2 expect=$3 t0 t1 st loc
    t0=$(date +%s)
    # time limits: sby option `timeout 2400` in every .sby (solver limit) + this outer limit (TERM)
    tl=${FORMAL_TLIM:-3000}; case "$job" in nano_*) tl=${FORMAL_TLIM:-6000};; esac   # nano .sby: timeout 5400
    [ "$job" = fifo_kind ] && tl=${FORMAL_TLIM:-7500}                                # fifo_kind.sby: up to 7200
    case "$task" in bmc_p16_w3h3|bmc_v2f22|bmc_m3f32) tl=${FORMAL_TLIM:-11400};; esac  # v2.5: tag `long`, 10800
    timeout "$tl" "$SBY" -f --prefix "$OUT/$job" "$job.sby" "$task" > "$OUT/${job}_${task}.out" 2>&1
    t1=$(date +%s)
    st=$(cut -d' ' -f1 "$OUT/${job}_${task}/status" 2>/dev/null)
    [ -z "$st" ] && st=ERROR
    # first failed assertion as file:line (end line of the yosys src range "f.sv:L1.C1-L2.C2")
    loc=$(grep -m1 -oE "Assert failed in [a-z_]+: [a-z_]+\.sv:[0-9.]+-[0-9]+" "$OUT/${job}_${task}/logfile.txt" 2>/dev/null \
          | sed -E 's/.*: ([a-z_]+\.sv):[0-9.]+-([0-9]+)$/\1:\2/')
    if [ "$expect" = "REACH" ]; then
        case "$job" in
        in_stage)   # aigsmt none (no z3 replay, see in_stage.sby): with FV_REACH the cover assertion is the
                    # only assertion of the harness, so any counterexample is the witness
            if [ "$st" = "FAIL" ] && grep -q "FV_REACH_ASSERT" fv_in_stage.sv; then st=REACH; loc="(witness)"; fi;;
        *)
            hf=fv_peak.sv; [ "$job" = nano_conv ] && hf=fv_nano_conv.sv
            [ "$job" = nano_conv_split ] && hf=fv_nano_conv_split.sv
            # the witness assertion is any line marked FV_REACH_ASSERT (fv_nano_conv_split.sv has one per mode)
            if [ "$st" = "FAIL" ] && [ "${loc%%:*}" = "$hf" ] && \
               grep -n "// FV_REACH_ASSERT" $hf | cut -d: -f1 | grep -qx "${loc##*:}"; then st=REACH; fi;;
        esac
    fi
    printf "%s\t%s\t%s\t%s\t%s\t%s\n" "$job" "$task" "$expect" "$st" "$((t1 - t0))" "${loc:--}" > "$OUT/res/${job}_${task}.tsv"
    printf "%-11s %-18s expected %-4s got %-6s %5ss %s\n" "$job" "$task" "$expect" "$st" "$((t1 - t0))" "$loc"
}

T0=$(date +%s)
running=0
while read -r job task expect slow desc; do
    [ -z "$job" ] && continue
    in_set "$desc" || continue
    if [ -n "${ONLY:-}" ] && ! printf "%s_%s" "$job" "$task" | grep -qE "$ONLY"; then
        continue        # ONLY=<regex on job_task>: run a subset, keep the other tasks' last results
    fi
    if [ "$QUICK" = 1 ] && [ "$slow" = 1 ]; then
        printf "%s\t%s\t%s\t%s\t%s\t%s\n" "$job" "$task" "$expect" "SKIPPED" "-" "-" > "$OUT/res/${job}_${task}.tsv"
        continue
    fi
    if [ "$running" -ge "$J" ]; then wait -n; running=$((running - 1)); fi
    run_task "$job" "$task" "$expect" &
    running=$((running + 1))
done <<< "$TASKS"
wait
T1=$(date +%s)

# ------------------------------------------------------------------ summary (in task-list order)
printf "job\ttask\texpected\tresult\tseconds\tfirst_failed_assert\tdescription\n" > "$RES"
rc=0
while read -r job task expect slow desc; do
    [ -z "$job" ] && continue
    in_set "$desc" || continue
    line=$(cat "$OUT/res/${job}_${task}.tsv" 2>/dev/null || printf "%s\t%s\t%s\tERROR\t-\t-" "$job" "$task" "$expect")
    printf "%s\t%s\n" "$line" "$desc" >> "$RES"
    st=$(printf "%s" "$line" | cut -f4)
    [ "$st" = "SKIPPED" ] && continue
    [ "$st" != "$expect" ] && { echo "UNEXPECTED: $job $task expected $expect got $st"; rc=1; }
done <<< "$TASKS"
echo "wall time $((T1 - T0)) s, -j $J"
if [ "$rc" = 0 ]; then echo "formal: all tasks as expected ($RES)"; else echo "formal: FAILED ($RES)"; fi
exit $rc
