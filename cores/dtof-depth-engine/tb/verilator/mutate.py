#!/usr/bin/env python3
"""Mutation check of the Verilator regression: each mutant is a one-line RTL change (a plausible bug);
the directed set (seeds 0,1,2) is run on a private copy and must FAIL (mismatch or checker violation).
Writes reports/json/mutation_top.json. Not part of `make verilator` (about 10 min); `make verilator_mutation`.
Mutants marked EQUIV are provably unobservable (see comment) and are expected to survive.
usage: tb/verilator/mutate.py [mutant ...]
"""
import os, shutil, subprocess, sys, json
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
W = os.path.join(ROOT, "build", "mutation")
# EQUIV: shift_logical (P = (k*256+frac)*MM is never negative: k=0 forces ym1=0 -> frac >= 0),
#        dbg_cur (raster index >= 2^24 not reachable).
# taps_from_F was listed here as equivalent ("F changes only after the last product of the previous
# pixel"); directed `sof_onebeat` disproves it: an L=4 pixel (16-bin scan) followed at once by a
# one-beat SOF pixel with different taps changes F while the previous pixel's tail h3 products are
# still being formed (1 depth LSB differs). The y_taps capture in peak_unit is required.
EQUIV = {"shift_logical", "dbg_cur"}
MUTS = {
 "sumh_9bit": ("peak_unit.sv", "{({2'b0, f_taps[15:8]} + {2'b0, f_taps[23:16]} + {2'b0, f_taps[31:24]}), 1'b0}", "{2'b0, ({1'b0, f_taps[15:8]} + {1'b0, f_taps[23:16]} + {1'b0, f_taps[31:24]}), 1'b0}"),
 "rd_hold": ("axil_regs.sv", "end else if (s_axil_rready) begin", "end else begin"),
 "argmax_ge": ("peak_unit.sv", "(y4 > ymax)", "(y4 >= ymax)"),
 "ym1_no_zero": ("peak_unit.sv", "ym1_q <= (idx4 == '0) ? 27'd0 : yprev;", "ym1_q <= yprev;"),
 "flush_data": ("peak_unit.sv", "(flush ? 16'd0 : sc_data)", "sc_data"),
 "clamp127": ("frac_div.sv", "(big ? 8'd128 :", "(big ? 8'd127 :"),
 "sign_fix": ("peak_unit.sv", "c_neg   <= (b_sd[27] != b_ds[28]) && (b_sd != 28'sd0);", "c_neg   <= b_sd[27];"),
 "shift_logical": ("peak_unit.sv", "$signed({g_p[35], g_p[35:16]})", "$signed({1'b0, g_p[35:16]})"),
 "load_any_sof": ("dtof_top.sv", "assign load    = acc && first_q && s_axis_evt_tuser;", "assign load    = acc && s_axis_evt_tuser;"),
 "fifo_rd_wp": ("dtof_fifo.sv", "assign out_data  = mem[rp];", "assign out_data  = mem[wp];"),
 "hist_noready": ("peak_unit.sv", "(!sc_dbg || hf_in_ready)", "1'b1"),
 "col_no_reset": ("dtof_top.sv", "(s_axis_evt_tuser ? 12'd0 : col_nxt_q)", "col_nxt_q"),
 "no_credit": ("peak_unit.sv", "&& (used_q != (OFIFO_LOG2+1)'(OD))", ""),
 "short_flag": ("dtof_top.sv", "assign ev_err[0] = load && nonempty_q && !full_q;", "assign ev_err[0] = load && !full_q;"),
 "taps_from_F": ("peak_unit.sv", "m3   <= y_taps[31:24] * s3;", "m3   <= f_taps[31:24] * s3;"),
 "conf_sat": ("peak_unit.sv", "(diff_sh[26:8] != 19'd0) ? 8'd255", "(diff_sh[26:9] != 18'd0) ? 8'd255"),
 "bg_shift": ("peak_unit.sv", "assign pcs_full = f_pc >> f_l;", "assign pcs_full = f_pc >> 4;"),
 "valid_ge": ("peak_unit.sv", "({5'd0, b_diff[26:0]} > b_tdet)", "({5'd0, b_diff[26:0]} >= b_tdet)"),
 "dbg_cur": ("dtof_top.sv", "assign dbg_hit    = (cur_ras == {1'b0, cur_dbg});", "assign dbg_hit    = (cur_ras[23:0] == cur_dbg);"),
 "stall_cnt": ("dtof_top.sv", ".ev_stall(s_axis_evt_tvalid && !hu_in_ready)", ".ev_stall(!hu_in_ready)"),
 # one-beat SOF pixel must use the staging values (directed `sof_onebeat`)
 "cur_w_act": ("axil_regs.sv", "assign cur_wm1  = sel_stg ? dec_wm1  : act_wm1;", "assign cur_wm1  = act_wm1;"),
 "cur_h_act": ("axil_regs.sv", "assign cur_hm1  = sel_stg ? dec_hm1  : act_hm1;", "assign cur_hm1  = act_hm1;"),
 "cur_l_act": ("axil_regs.sv", "assign cur_l    = sel_stg ? dec_l    : act_l;", "assign cur_l    = act_l;"),
 "cur_taps_act": ("axil_regs.sv", "assign cur_taps = sel_stg ? stg_taps : act_taps;", "assign cur_taps = act_taps;"),
 "cur_tdet_act": ("axil_regs.sv", "assign cur_tdet = sel_stg ? stg_tdet : act_tdet;", "assign cur_tdet = act_tdet;"),
 "cur_mm_act": ("axil_regs.sv", "assign cur_mm   = sel_stg ? stg_mm   : act_mm;", "assign cur_mm   = act_mm;"),
 "cur_off_act": ("axil_regs.sv", "assign cur_off  = sel_stg ? stg_off  : act_off;", "assign cur_off  = act_off;"),
 "cur_cs_act": ("axil_regs.sv", "assign cur_cs   = sel_stg ? stg_cs   : act_cs;", "assign cur_cs   = act_cs;"),
 "cur_dbg_act": ("axil_regs.sv", "assign cur_dbg  = sel_stg ? stg_dbg  : act_dbg;", "assign cur_dbg  = act_dbg;"),
 # T_DET compare above bit 26 (directed `tdet_high`)
 "tdet_27bit": ("peak_unit.sv", "({5'd0, b_diff[26:0]} > b_tdet)", "(b_diff[26:0] > b_tdet[26:0])"),
 # byte strobes (harness seeds >= 1: split writes with complementary WSTRB, phantom CNT_CLR)
 "wstrb_ignored_w": ("axil_regs.sv", "assign w_new = 12'(merge({20'd0, stg_w}, wd_q, wmask));", "assign w_new = wd_q[11:0];"),
 "wstrb_ignored_clr": ("axil_regs.sv", "(wa == AW'(8'h54)) && ws_q[0] && wd_q[0]", "(wa == AW'(8'h54)) && wd_q[0]"),
 # word addressing (directed `unaligned_addr`)
 # in_ready dropped inside a pixel (outputs unchanged; caught only by the harness's mid-pixel stall check)
 "ready_midpixel": ("hist_unit.sv", "assign in_ready  = !init_q && !pend;", "assign in_ready  = !init_q && !pend && !(in_photon && in_bin[2:0] == 3'd5 && s1_v);"),
 "addr_unaligned": ("axil_regs.sv", "assign wa             = {aw_q[AW-1:2], 2'b00};", "assign wa             = aw_q;"),
 # ---- Coates correction (coates_unit / coates_ln_rom / CTRL+SHOTS), directed coates_* cases
 "c_d_nosat": ("coates_unit.sv", "dn_q <= dsub[16] ? 16'd0 : dsub[15:0];", "dn_q <= dsub[15:0];"),
 "c_d0_prev": ("coates_unit.sv", "assign x_e      = (in_valid && in_first && !slot_pend) ? in_n : dn_q;", "assign x_e      = dn_q;"),
 "c_round": ("coates_unit.sv", "+ 37'd32768;", "+ 37'd0;"),
 "c_csat": ("coates_unit.sv", "(sum_c[36:32] != 5'd0) ? 16'hFFFF", "(sum_c[36:33] != 4'd0) ? 16'hFFFF"),
 "c_ln0": ("coates_unit.sv", "s5_ln <= s4b_z ? 20'd0 :", "s5_ln <="),
 "c_interp_rnd": ("coates_unit.sv", "(s3r_r[6] ? (16'(s3r_dt) << 6) : 16'd0) + 16'd64;", "(s3r_r[6] ? (16'(s3r_dt) << 6) : 16'd0) + 16'd0;"),
 "c_interp_row": ("coates_unit.sv", "q_c[63:48] = (s3r_r[6] ? (16'(s3r_dt) << 6) : 16'd0)", "q_c[63:48] = (16'd0)"),
 "c_phi_3": ("coates_unit.sv", "+ (s6_lam[19] ? (20'(n_m) << 3) : 20'd0));", ");"),
 "c_lprev_first": ("coates_unit.sv", "if (s5_v) lprev <= s5_ln;", "if (s5_v && s5_p) lprev <= s5_ln;"),
 "c_n_early": ("coates_unit.sv", "s7_plo <= n_m * s6_lam[15:0];", "s7_plo <= n_in_q * s6_lam[15:0];"),
 "c_md_early": ("coates_unit.sv", "s7_md  <= md_m;", "s7_md  <= en_in_q;"),
 "c_slot_last": ("coates_unit.sv", "s1_l <= slot;", "s1_l <= acc && in_last;"),
 "c_rom_word": ("coates_ln_rom.sv", "rom[100] = 25'h0b8546b;", "rom[100] = 25'h0b8547b;"),
 "c_etab": ("coates_ln_rom.sv", "4'd7: e_tab = 20'd363409;", "4'd7: e_tab = 20'd363473;"),
 "c_dbg_hold": ("dtof_top.sv", "assign pk_cfg = {pk_first ? sc_cfg[CFG_P-1] : dbg_q, sc_cfg[CFG_P-2:0]};", "assign pk_cfg = sc_cfg[CFG_P-1:0];"),
 "c_ctrl_act": ("axil_regs.sv", "assign cur_coates = sel_stg ? stg_coates : act_coates;", "assign cur_coates = act_coates;"),
 "c_shots_act": ("axil_regs.sv", "assign cur_shots  = sel_stg ? stg_shots  : act_shots;", "assign cur_shots  = act_shots;"),
 "c_ctrl_wstrb": ("axil_regs.sv", "(ws_q[0] ? wd_q[0] : stg_coates)", "wd_q[0]"),
}
names = sys.argv[1:] or list(MUTS)
res = {}
for n in names:
    f, a, b = MUTS[n]
    d = f"{W}/{n}"; shutil.rmtree(d, ignore_errors=True); os.makedirs(d+"/rtl")
    for x in os.listdir(ROOT+"/rtl"):
        if x.endswith(".sv"): shutil.copy(f"{ROOT}/rtl/{x}", f"{d}/rtl/{x}")
    s = open(f"{d}/rtl/{f}").read()
    if s.count(a) != 1:
        sys.exit(f"mutant {n}: pattern found {s.count(a)} times in {f} (must be exactly 1)")
    open(f"{d}/rtl/{f}","w").write(s.replace(a,b))
    srcs = [f"{d}/rtl/{x}" for x in ["dtof_top.sv","axil_regs.sv","hist_unit.sv","peak_unit.sv","frac_div.sv","dtof_fifo.sv","coates_unit.sv","coates_ln_rom.sv","fourier_unit.sv","fourier_rom.sv","fourier_drom.sv"]] + [f"{ROOT}/tb/verilator/dtof_chk.sv", f"{ROOT}/tb/verilator/harness.cpp"]
    r = subprocess.run(["verilator","--cc","--exe","--build","-j","4","-O1","--x-assign","fast","--x-initial","fast","-Wno-fatal","-Wno-lint","-Wno-style","--top-module","dtof_top","-DSIM_ASSERT","--assert","-Mdir",f"{d}/obj","-o","harness"]+srcs, capture_output=True, text=True)
    if r.returncode: res[n]="BUILD FAIL"; print(n, "build fail", r.stderr[-500:]); continue
    # directed only, into a private copy
    shutil.copytree(f"{ROOT}/build/directed", f"{d}/directed", ignore=shutil.ignore_patterns("*.s[0-9].*"))
    p = subprocess.run([sys.executable, f"{ROOT}/tb/verilator/run_regress.py","--harness",f"{d}/obj/harness","--data",f"{ROOT}/build/data","--directed",f"{d}/directed","--only-set","directed","--report",f"{d}/r.md","--json",f"{d}/r.json"], capture_output=True, text=True)
    j = json.load(open(f"{d}/r.json"))
    res[n] = dict(file=f, equivalent=n in EQUIV, detected=not j["pass"], mismatches=j["mismatches"], violations=j["violations"], harness_failures=j["harness_failures"])
    print(n, res[n], flush=True)
os.makedirs(os.path.join(ROOT, "reports", "json"), exist_ok=True)
out = os.path.join(ROOT, "reports", "json", "mutation_top.json")
json.dump(dict(mutants=res, killed=sum(1 for v in res.values() if isinstance(v, dict) and v["detected"]),
               total=len(res), equivalent=sorted(EQUIV & set(res))), open(out, "w"), indent=1)
bad = [n for n, v in res.items() if not isinstance(v, dict) or (not v["detected"] and n not in EQUIV)]
print("mutation: survivors (non-equivalent):", bad or "none")
sys.exit(1 if bad else 0)
