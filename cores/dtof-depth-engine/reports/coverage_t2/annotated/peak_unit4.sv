//      // verilator_coverage annotation
        // peak_unit4 — 4-lane peak extraction (BPC_P = 4) with the optional top-2 peak search (TOP2_P = 1).
        // Implements docs/spec.md §4 steps 3-10 and §4.T bit-identically to peak_unit, on a scan stream of
        // one group of 4 bins per beat (lane l of beat g = bin 4g + l, lane l in sc_data[16*l +: 16]).
        //
        // Front end (FE): accepts groups 0 .. B/4-1, keeps a 3-group window {A, Bq, C} (zero padded at the
        //   start) and shifts in 2 zero groups after the last one (flush, sc_ready = 0): the first flush
        //   computes the last real group, the second a "pad" group (all y forced to 0 = y[B..B+3]). A scan is
        //   started only with credit for its depth words (1, or 2 with top-2 enabled for the pixel) in the
        //   output FIFO, so nothing behind the FE ever stalls.
        // FIR (5 register stages, 4 lanes): window -> pre-add (12 adders) -> 16 multipliers -> 8 adds -> 4 y.
        //   Lane l of group g needs bins 4g+l-3 .. 4g+l+3: the window spans the previous and next group.
        // Group stages A / T1 (when group g+1 arrives, group g is processed with its neighbours y[4g-1] and
        //   y[4g+4]): stage A registers the 6 lane compares y[j] > y[i] (i < j) and the 2 edge tests; T1 is index
        //   logic + muxes only: first maximum of the 4 lanes (ties -> lower lane) with its neighbours; top-2:
        //   local-peak flags c[l] = y > y[-1] && y >= y[+1], their in-group prefix and suffix first maxima.
        // Group stage T2 (state, one group per clock): primary peak k1 (new maximum iff group 0 or strictly
        //   greater than the running maximum = first maximum overall); top-2: running prefix maximum PM[l]
        //   of the local peaks up to bin 4(g-1)+l, `left` = PM[l1] of the previous group when a new maximum
        //   is found at lane l1 (bins <= k1-4), `right` = first maximum of the local peaks at bins >= k1+4
        //   (lanes >= l1 of the next group, then all lanes). Second peak = better(left, right).
        // Back end (BE): fully pipelined (frac_divp), one item per clock: the primary peak at `done`, the second
        //   peak one clock later (TOP2 pixels only). Second word: {valid2, 1, found2, 5'b0, conf2, depth2}.
        //   TUSER on the primary word, TLAST on the pixel's last word (the second word with top-2).
        // Debug histogram: the groups of a pixel whose cfg dbg bit is set are serialised (one bin per beat)
        //   to m_axis_hist; a group is accepted only while the serialiser is empty (lossless; that pixel's
        //   scan runs at 4 bins per 5 clk).
        module peak_unit4 #(
          parameter int LOG2B_P    = 10,
          parameter int CFG_W      = 105,          // peak_unit cfg (104 bit) + bit 104 = top-2 enable
          parameter int OFIFO_LOG2 = 3,
          parameter int TOP2_P     = 0
        ) (
 34771492   input  logic             clk,
 000162   input  logic             rst,
          // scan stream (4 bins per beat)
 5378990   input  logic             sc_valid,
 172951   output logic             sc_ready,
 000012   input  logic [63:0]      sc_data,
 059892   input  logic             sc_first,
 059811   input  logic             sc_last,
 000004   input  logic [19:0]      sc_pc,
 000008   input  logic [CFG_W-1:0] sc_cfg,
 000132   input  logic [3:0]       sc_l,
          // depth output
 012635   output logic [31:0]      m_depth_tdata,
 001416   output logic             m_depth_tuser,
 002252   output logic             m_depth_tlast,
 056242   output logic             m_depth_tvalid,
 021328   output logic             m_depth_tsecond,   // the beat is a second (top-2) word
 2337485   input  logic             m_depth_tready,
          // debug histogram output
 000072   output logic [15:0]      m_hist_tdata,
 001166   output logic             m_hist_tlast,
 114144   output logic             m_hist_tvalid,
 2244813   input  logic             m_hist_tready
        );
          localparam int AW = LOG2B_P;        // bin index width
          localparam int GW = LOG2B_P - 2;    // group index width
          localparam int JW = GW + 1;         // groups shifted in (0 .. B/4+1)
          // output FIFO: 2^OFIFO_LOG2 words, doubled with TOP2_P (two words per pixel: at L = 4 the ~30 clk from
          // scan start to the FIFO span 5 pixels of B/4 + 2 = 6 clk, i.e. 10 words in flight)
          localparam int OL = OFIFO_LOG2 + ((TOP2_P != 0) ? 1 : 0);
          localparam int OD = 1 << OL;
          localparam int C_TAPS = 0, C_TDET = 32, C_MM = 64, C_OFF = 80, C_CS = 96;
          localparam int C_SOF = 101, C_EOL = 102, C_DBG = 103, C_T2 = 104;
          // peak record {v, y, ym1, yp1, idx}
          localparam int RW = 1 + 3 * 27 + AW;
          localparam int R_IDX = 0, R_YP1 = AW, R_YM1 = AW + 27, R_Y = AW + 54, R_V = AW + 81;
        
 31032747   function automatic logic [RW-1:0] better(input logic [RW-1:0] a, input logic [RW-1:0] b);
            // a holds lower bin indices: b wins only if it is a peak and strictly greater (first maximum)
 31032747     better = (b[R_V] && (!a[R_V] || (b[R_Y +: 27] > a[R_Y +: 27]))) ? b : a;
          endfunction
        
          // ================================================================ front end
 059892   logic          fe_busy;
 059892   logic [1:0]    fl_cnt;
 020605   logic [JW-1:0] j_q, j_new;
%000000   logic [OL:0]   used_q, used_n, need;
 000147   logic          cr1_q, cr2_q;          // registered credit: >= 1 / >= 2 free output words
 000053   logic          hs_ready, sc_dbg, t2_in, can_start, sc_fire, first_fire, flush, shift, pop_depth;
 000012   logic [191:0]  x_q;   // A (oldest group) = [63:0], Bq = [127:64], C (newest) = [191:128]
        
          assign sc_dbg     = sc_cfg[C_DBG];
          assign t2_in      = (TOP2_P != 0) && sc_cfg[C_T2];
          assign need       = t2_in ? (OL+1)'(2) : (OL+1)'(1);
          assign can_start  = !fe_busy && (fl_cnt == 2'd0) && (t2_in ? cr2_q : cr1_q);
          assign sc_ready   = (fe_busy || can_start) && (!sc_dbg || hs_ready);
          assign sc_fire    = sc_valid && sc_ready;
          assign first_fire = sc_fire && !fe_busy;
          assign flush      = (fl_cnt != 2'd0);
          assign shift      = sc_fire || flush;
          assign j_new      = first_fire ? '0 : j_q + 1'b1;
          assign used_n     = used_q + (first_fire ? need : '0) - (OL+1)'(pop_depth);
        
 000008   logic [31:0] f_taps, f_tdet;
 000060   logic [15:0] f_mm, f_off;
 000034   logic [4:0]  f_cs;
 000053   logic        f_sof, f_eol, f_t2;
 000004   logic [19:0] f_pc;
 000132   logic [3:0]  f_l;
        
 17385746   always_ff @(posedge clk) begin
 000405     if (rst) begin
 000405       fe_busy <= 1'b0;
 000405       fl_cnt  <= 2'd0;
 000405       j_q     <= '0;
 000405       used_q  <= '0;
 000405       cr1_q   <= 1'b1;
 000405       cr2_q   <= 1'b1;
 17385341     end else begin
 029946       if (first_fire) fe_busy <= 1'b1;
 029946       if (sc_fire && sc_last) begin
 029946         fe_busy <= 1'b0;
 029946         fl_cnt  <= 2'd2;
 059892       end else if (flush) begin
 059892         fl_cnt  <= fl_cnt - 2'd1;
              end
 2804804       if (shift) j_q <= j_new;
 17385341       used_q <= used_n;
 17385341       cr1_q  <= used_n <= (OL+1)'(OD - 1);
 17385341       cr2_q  <= used_n <= (OL+1)'(OD - 2);
            end
          end
        
 17385746   always_ff @(posedge clk) begin
 2804804     if (shift) x_q <= first_fire ? {sc_data, 128'd0} : {(flush ? 64'd0 : sc_data), x_q[191:64]};
 029946     if (first_fire) begin
 029946       f_taps <= sc_cfg[C_TAPS +: 32];
 029946       f_tdet <= sc_cfg[C_TDET +: 32];
 029946       f_mm   <= sc_cfg[C_MM +: 16];
 029946       f_off  <= sc_cfg[C_OFF +: 16];
 029946       f_cs   <= sc_cfg[C_CS +: 5];
 029946       f_sof  <= sc_cfg[C_SOF];
 029946       f_eol  <= sc_cfg[C_EOL];
 029946       f_t2   <= t2_in;
 029946       f_pc   <= sc_pc;
 029946       f_l    <= sc_l;
            end
          end
        
          // ================================================================ FIR
          // stage 0: group position; per-pixel side band copied with group 0 (p_*)
 059892   logic          v0, first0, pad0;
 080524   logic [GW-1:0] idx0;
 059915   logic [JW-1:0] jm1;
          assign jm1 = j_new - JW'(1);
 17385746   always_ff @(posedge clk) begin
 000405     if (rst) begin
 000405       v0 <= 1'b0;
 17385341     end else begin
 17385341       v0 <= shift && (j_new != '0);
            end
 17385746     first0 <= (j_new == JW'(1));
 17385746     pad0   <= flush && (fl_cnt == 2'd1);
 17385746     idx0   <= jm1[GW-1:0];
          end
        
 000008   logic [31:0] p_taps, p_tdet;
 000060   logic [15:0] p_mm, p_off;
 000034   logic [4:0]  p_cs;
 000053   logic        p_sof, p_eol, p_t2;
 000004   logic [19:0] p_pc;
 000132   logic [3:0]  p_l;
 17385746   always_ff @(posedge clk) begin
 029946     if (v0 && first0) begin
 029946       p_taps <= f_taps; p_tdet <= f_tdet; p_mm <= f_mm; p_off <= f_off; p_cs <= f_cs;
 029946       p_sof  <= f_sof;  p_eol  <= f_eol;  p_t2 <= f_t2; p_pc <= f_pc;   p_l  <= f_l;
            end
          end
        
          // background bg = (PC >> L) * (h0 + 2*(h1+h2+h3)) from p_* (valid 2 clk after p_* is loaded)
 000016   logic [19:0] pcs_full;
 000004   logic [15:0] pcs_q;
 000058   logic [10:0] sumh_q;
 000208   logic [26:0] bg_q;
          assign pcs_full = p_pc >> p_l;
 17385746   always_ff @(posedge clk) begin
 17385746     pcs_q  <= pcs_full[15:0];      // L >= 4 so bits 19:16 are zero
 17385746     sumh_q <= {3'b0, p_taps[7:0]}
 17385746               + {({2'b0, p_taps[15:8]} + {2'b0, p_taps[23:16]} + {2'b0, p_taps[31:24]}), 1'b0};
 17385746     bg_q   <= pcs_q * sumh_q;
          end
        
          // window bins w[0..9] = bins 4g-3 .. 4g+6 of the group g = Bq
 000012   logic [15:0] w [0:9];
 000081   always_comb begin
 000081     for (int i = 0; i < 3; i++) w[i] = x_q[16*(i+1) +: 16];       // A lanes 1..3
 000081     for (int i = 0; i < 4; i++) w[3+i] = x_q[64 + 16*i +: 16];    // Bq lanes 0..3
 000081     for (int i = 0; i < 3; i++) w[7+i] = x_q[128 + 16*i +: 16];   // C lanes 0..2
          end
        
          // stage 1: pre-add (pad group: zeros)
 059892   logic          v1, first1, pad1;
 080524   logic [GW-1:0] idx1;
 000012   logic [15:0]   c1 [0:3];
 000004   logic [16:0]   s1 [0:3];
 000004   logic [16:0]   s2 [0:3];
 000004   logic [16:0]   s3 [0:3];
 000050   logic [31:0]   y_taps;
 17385746   always_ff @(posedge clk) begin
 000405     if (rst) v1 <= 1'b0;
 17385341     else     v1 <= v0;
 17385746     first1 <= first0; pad1 <= pad0; idx1 <= idx0;
 17385746     for (int l = 0; l < 4; l++) begin
 69542984       c1[l] <= pad0 ? 16'd0 : w[l+3];
 69542984       s1[l] <= pad0 ? 17'd0 : {1'b0, w[l+2]} + {1'b0, w[l+4]};
 69542984       s2[l] <= pad0 ? 17'd0 : {1'b0, w[l+1]} + {1'b0, w[l+5]};
 69542984       s3[l] <= pad0 ? 17'd0 : {1'b0, w[l]}   + {1'b0, w[l+6]};
            end
 029946     if (v0 && first0) y_taps <= f_taps;
          end
        
          // stage 2: 16 multipliers
 059892   logic          v2, first2, pad2;
 080524   logic [GW-1:0] idx2;
 000012   logic [23:0]   m0 [0:3];
 000004   logic [24:0]   m1 [0:3];
 007594   logic [24:0]   m2 [0:3];
 004072   logic [24:0]   m3 [0:3];
 17385746   always_ff @(posedge clk) begin
 000405     if (rst) v2 <= 1'b0;
 17385341     else     v2 <= v1;
 17385746     first2 <= first1; pad2 <= pad1; idx2 <= idx1;
 17385746     for (int l = 0; l < 4; l++) begin
 69542984       m0[l] <= y_taps[7:0]   * c1[l];
 69542984       m1[l] <= y_taps[15:8]  * s1[l];
 69542984       m2[l] <= y_taps[23:16] * s2[l];
 69542984       m3[l] <= y_taps[31:24] * s3[l];
            end
          end
        
          // stage 3/4: adder trees
 059892   logic          v3, first3, pad3, v4, first4, pad4;
 080524   logic [GW-1:0] idx3, idx4;
 000004   logic [25:0]   a01 [0:3];
 010222   logic [25:0]   a23 [0:3];
 000004   logic [26:0]   y4  [0:3];
 17385746   always_ff @(posedge clk) begin
 000405     if (rst) begin
 000405       v3 <= 1'b0; v4 <= 1'b0;
 17385341     end else begin
 17385341       v3 <= v2; v4 <= v3;
            end
 17385746     first3 <= first2; pad3 <= pad2; idx3 <= idx2;
 17385746     first4 <= first3; pad4 <= pad3; idx4 <= idx3;
 17385746     for (int l = 0; l < 4; l++) begin
 69542984       a01[l] <= {2'b0, m0[l]} + {1'b0, m1[l]};
 69542984       a23[l] <= {1'b0, m2[l]} + {1'b0, m3[l]};
 69542984       y4[l]  <= {1'b0, a01[l]} + {1'b0, a23[l]};
            end
          end
        
          // ================================================================ group stage T1
          // Yp = group h waiting for its right neighbour; yprev3 = y[4h-1] (0 for h = 0)
 000004   logic [26:0]   yp_q [0:3];
 000008   logic [26:0]   yprev3;
 020732   logic [GW-1:0] yp_idx;
 5370040   logic          proc;                    // group h is processed in this cycle (group h+1 / pad arrives)
          assign proc = v4 && !first4;
        
          // per-pixel side band of the back end
 000208   logic [26:0] a_bg;
 000008   logic [31:0] a_tdet;
 000060   logic [15:0] a_mm, a_off;
 000034   logic [4:0]  a_cs;
 000053   logic        a_sof, a_eol, a_t2;
 000208   logic [26:0] t_bg;
 000008   logic [31:0] t_tdet;
 000060   logic [15:0] t_mm, t_off;
 000034   logic [4:0]  t_cs;
 000053   logic        t_sof, t_eol, t_t2;
        
          // ---- stage A (`proc`: group h+1 or the pad arrives): group h, its neighbours and the 8 compares
          //      (all comparisons the later stages need are "later lane strictly greater than earlier lane", plus the
          //      two edge tests of the local-peak rule), so stage B is index logic and muxes only (timing)
 059811   logic          sa_v, sa_first, sa_last;
 020605   logic [GW-1:0] sa_idx;
 000004   logic [26:0]   sa_y [0:3];
 021970   logic [26:0]   sa_ym0, sa_yp3;         // y[4h-1], y[4h+4]
%000000   logic [15:0]   sa_gt, gt_n;            // sa_gt[4*i+j] = y[4h+j] > y[4h+i] for i < j
 359317   logic          sa_lft0, sa_rgt3;       // y[4h] > y[4h-1], y[4h+3] >= y[4h+4]
 000081   always_comb begin
 000081     gt_n = '0;
 000081     for (int i = 0; i < 4; i++)
 000324       for (int j = i + 1; j < 4; j++) gt_n[4*i+j] = yp_q[j] > yp_q[i];
          end
 469417329   function automatic logic gtf(input logic [15:0] g, input logic [1:0] i, input logic [1:0] j);
 469417329     gtf = g[{i, j}];                     // y[j] > y[i], i < j
          endfunction
        
          // ---- stage B (T1): first maximum of the group and (top-2) local peaks with prefix / suffix first maxima
 000004   logic [26:0]   gym [0:3];
 021970   logic [26:0]   gyp [0:3];
 000081   logic [1:0]    m01, m23, gml;
 000081   logic [AW-1:0] gidx [0:3];
 000081   always_comb begin
 000081     for (int l = 0; l < 4; l++) gidx[l] = {sa_idx, 2'(l)};
 000081     gym[0] = sa_ym0;
 000081     for (int l = 1; l < 4; l++) gym[l] = sa_y[l-1];
 000081     for (int l = 0; l < 3; l++) gyp[l] = sa_y[l+1];
 000081     gyp[3] = sa_yp3;                     // pad group: 0
 000081     m01 = gtf(sa_gt, 2'd0, 2'd1) ? 2'd1 : 2'd0;
 000081     m23 = gtf(sa_gt, 2'd2, 2'd3) ? 2'd3 : 2'd2;
 000081     gml = gtf(sa_gt, m01, m23) ? m23 : m01;
          end
        
 059811   logic          t1_v, t1_first, t1_last;
 000008   logic [26:0]   t1_gy, t1_gym, t1_gyp;
 020605   logic [AW-1:0] t1_gidx;
 356884   logic [1:0]    t1_gml;
        
 17385746   always_ff @(posedge clk) begin
 000405     if (rst) begin
 000405       sa_v <= 1'b0;
 000405       t1_v <= 1'b0;
 17385341     end else begin
 17385341       sa_v <= proc;
 17385341       t1_v <= sa_v;
            end
 2774858     if (v4) begin
 029946       if (first4) begin
 029946         yprev3 <= 27'd0;
 029946         a_bg <= bg_q; a_tdet <= p_tdet; a_mm <= p_mm; a_off <= p_off; a_cs <= p_cs;
 029946         a_sof <= p_sof; a_eol <= p_eol; a_t2 <= p_t2;
 2744912       end else begin
 2744912         yprev3 <= yp_q[3];
              end
 2774858       for (int l = 0; l < 4; l++) yp_q[l] <= y4[l];
 2774858       yp_idx <= idx4;
            end
 2744912     if (proc) begin
 2744912       sa_first <= (yp_idx == '0);
 2744912       sa_last  <= pad4;
 2744912       sa_idx   <= yp_idx;
 2744912       for (int l = 0; l < 4; l++) sa_y[l] <= yp_q[l];
 2744912       sa_ym0   <= yprev3;
 2744912       sa_yp3   <= y4[0];
 2744912       sa_gt    <= gt_n;
 2744912       sa_lft0  <= yp_q[0] > yprev3;
 2744912       sa_rgt3  <= yp_q[3] >= y4[0];
            end
 2744912     if (sa_v) begin
 2744912       t1_first <= sa_first;
 2744912       t1_last  <= sa_last;
 2744912       t1_gml   <= gml;
 2744912       t1_gy    <= sa_y[gml];
 2744912       t1_gym   <= gym[gml];
 2744912       t1_gyp   <= gyp[gml];
 2744912       t1_gidx  <= gidx[gml];
            end
 029946     if (proc && pad4) begin
 029946       t_bg <= a_bg; t_tdet <= a_tdet; t_mm <= a_mm; t_off <= a_off; t_cs <= a_cs;
 029946       t_sof <= a_sof; t_eol <= a_eol; t_t2 <= a_t2;
            end
          end
        
          // ================================================================ group stage T2 (primary)
 000008   logic [26:0]   y1, k1_ym1, k1_yp1;
 003794   logic [AW-1:0] k1;
 059892   logic          newmax, done;
          assign newmax = t1_first || (t1_gy > y1);
 17385746   always_ff @(posedge clk) begin
 000405     if (rst) done <= 1'b0;
 17385341     else     done <= t1_v && t1_last;
 077559     if (t1_v && newmax) begin
 077559       y1     <= t1_gy;
 077559       k1     <= t1_gidx;
 077559       k1_ym1 <= t1_gym;
 077559       k1_yp1 <= t1_gyp;
            end
          end
        
          // ================================================================ top-2 (spec §4.T)
 004957   logic [RW-1:0] best2;                   // second peak record (registered; valid in the cycle after `done`)
          generate
            if (TOP2_P != 0) begin : g_top2
              logic [RW-1:0] c   [0:3];           // lane records {local peak, y, ym1, yp1, bin}
              logic [RW-1:0] cp  [0:3];           // first maximum of the local peaks of lanes 0..l
              logic [RW-1:0] sfx [0:3];           // first maximum of the local peaks of lanes l..3
              logic [3:0]    cv, vw, vs;
              logic [1:0]    pw [0:3];
              logic [1:0]    sx [0:3];
              logic [RW-1:0] t1_cp  [0:3];
              logic [RW-1:0] t1_sfx0, t1_sfxg;   // suffix maxima of lanes 0..3 / of lanes >= the lane of the
                                                 // previous group's maximum (t1_gml: that group is in T2 now)
              logic [RW-1:0] pm [0:3];
              logic [RW-1:0] left, right, pm_base, rsel, best2_q;
              logic          nf;
 000081       always_comb begin
                // local peak: y > y[-1] and y >= y[+1] (the in-group neighbours are lane compares)
 000081         cv[0] = sa_lft0 && !gtf(sa_gt, 2'd0, 2'd1);
 000081         cv[1] = gtf(sa_gt, 2'd0, 2'd1) && !gtf(sa_gt, 2'd1, 2'd2);
 000081         cv[2] = gtf(sa_gt, 2'd1, 2'd2) && !gtf(sa_gt, 2'd2, 2'd3);
 000081         cv[3] = gtf(sa_gt, 2'd2, 2'd3) && sa_rgt3;
 000081         for (int l = 0; l < 4; l++) c[l] = {cv[l], sa_y[l], gym[l], gyp[l], gidx[l]};
                // any local peak in lanes 0..l (vw) / l..3 (vs)
 000081         vw = {|cv[3:0], |cv[2:0], |cv[1:0], cv[0]};
 000081         vs = {cv[3], |cv[3:2], |cv[3:1], |cv[3:0]};
                // prefix first maximum (a later lane wins only if strictly greater): winner lane pw
 000081         pw[0] = 2'd0;
 000081         for (int l = 1; l < 4; l++) begin
 1300182           if (cv[l] && (!vw[l-1] || gtf(sa_gt, pw[l-1], 2'(l)))) pw[l] = 2'(l);
 50857299           else                                                   pw[l] = pw[l-1];
                end
                // suffix first maximum (the lower lane r wins ties): winner lane sx
 000081         sx[3] = 2'd3;
 000081         for (int r = 2; r >= 0; r--) begin
 2797625           if (vs[r+1] && (!cv[r] || gtf(sa_gt, 2'(r), sx[r+1]))) sx[r] = sx[r+1];
 49359856           else                                                  sx[r] = 2'(r);
                end
 000081         for (int l = 0; l < 4; l++) begin
 000324           cp[l]  = {vw[l], c[pw[l]][RW-2:0]};
 000324           sfx[l] = {vs[l], c[sx[l]][RW-2:0]};
                end
 000081         pm_base = t1_first ? '0 : pm[3];
 000081         rsel    = nf ? t1_sfxg : t1_sfx0;      // nf: the previous group set a new primary at lane t1_gml
              end
 17385746       always_ff @(posedge clk) begin
 2744912         if (sa_v) begin
 2744912           for (int l = 0; l < 4; l++) t1_cp[l] <= cp[l];
 2744912           t1_sfx0 <= sfx[0];
 2744912           t1_sfxg <= sfx[t1_gml];
                end
 2744912         if (t1_v) begin
 2744912           for (int l = 0; l < 4; l++) pm[l] <= better(pm_base, t1_cp[l]);
 077559           if (newmax) begin
 077559             left  <= t1_first ? '0 : pm[t1_gml];
 077559             right <= '0;
 077559             nf    <= 1'b1;
 2667353           end else begin
 2667353             right <= better(right, rsel);
 2667353             nf    <= 1'b0;
                  end
                end
 17385746         best2_q <= better(left, right);
              end
              assign best2 = best2_q;
            end else begin : g_no_top2
              assign best2 = '0;
            end
          endgenerate
        
          // ================================================================ back end (pipelined)
          // item issue: primary at `done`, second (top-2 pixels) one clock later
 021172   logic          done_d;
 001707   logic          i_v, i_sec, i_found;
 000008   logic [26:0]   i_y0, i_ym1, i_yp1;
 008038   logic [AW-1:0] i_k;
 17385746   always_ff @(posedge clk) begin
 000405     if (rst) done_d <= 1'b0;
 17385341     else     done_d <= done && t_t2;
          end
          assign i_v     = done || done_d;
          assign i_sec   = done_d;
          assign i_found = done_d ? best2[R_V] : 1'b1;
          assign i_y0    = done_d ? best2[R_Y +: 27]   : y1;
          assign i_ym1   = done_d ? best2[R_YM1 +: 27] : k1_ym1;
          assign i_yp1   = done_d ? best2[R_YP1 +: 27] : k1_yp1;
          assign i_k     = done_d ? best2[R_IDX +: AW] : k1;
        
          // BE1: differences
 000053   logic                b1, b_sec, b_found, b_t2, b_sof, b_eol;
 008038   logic [AW-1:0]       b_k;
 015386   logic signed [27:0]  b_sd;     // ym1 - yp1
 016677   logic signed [28:0]  b_ds;     // ym1 + yp1 - 2*y0   (den = 2*b_ds)
 001764   logic signed [27:0]  b_diff;   // y0 - bg
 000008   logic [31:0]         b_tdet;
 000060   logic [15:0]         b_mm, b_off;
 000034   logic [4:0]          b_cs;
 17385746   always_ff @(posedge clk) begin
 000405     if (rst) b1 <= 1'b0;
 17385341     else     b1 <= i_v;
 17385746     b_k     <= i_k;
 17385746     b_sec   <= i_sec;
 17385746     b_found <= i_found;
 17385746     b_sd    <= $signed({1'b0, i_ym1}) - $signed({1'b0, i_yp1});
 17385746     b_ds    <= $signed({2'b0, i_ym1}) + $signed({2'b0, i_yp1}) - $signed({1'b0, i_y0, 1'b0});
 17385746     b_diff  <= $signed({1'b0, i_y0}) - $signed({1'b0, t_bg});
 17385746     b_tdet  <= t_tdet;
 17385746     b_mm    <= t_mm;
 17385746     b_off   <= t_off;
 17385746     b_cs    <= t_cs;
 17385746     b_sof   <= t_sof;
 17385746     b_eol   <= t_eol;
 17385746     b_t2    <= t_t2;
          end
        
          // BE2: magnitudes, signs, detect, confidence
 059892   logic        b2;
 012547   logic [26:0] c_a;
 022709   logic [29:0] c_d;
 022998   logic        c_neg, c_valid;
 007169   logic [7:0]  c_conf;
 012547   logic [27:0] sd_abs;
 016380   logic [28:0] ds_abs;
 000576   logic [26:0] diff_sh;
          // side info carried with the item (k, flags, mm, off)
          localparam int SW = AW + 5 + 32;
 000053   logic [SW-1:0] c_side;
          assign sd_abs  = b_sd[27] ? 28'(-b_sd) : 28'(b_sd);
          assign ds_abs  = b_ds[28] ? 29'(-b_ds) : 29'(b_ds);
          assign diff_sh = b_diff[26:0] >> b_cs;
 17385746   always_ff @(posedge clk) begin
 000405     if (rst) b2 <= 1'b0;
 17385341     else     b2 <= b1;
 17385746     c_a     <= sd_abs[26:0];
 17385746     c_d     <= {ds_abs[28:0], 1'b0};
 17385746     c_neg   <= (b_sd[27] != b_ds[28]) && (b_sd != 28'sd0);
 17385746     c_valid <= !b_diff[27] && ({5'd0, b_diff[26:0]} > b_tdet);
 17385746     c_conf  <= (b_diff[27] || b_diff == 28'sd0) ? 8'd0 :
 17385746                ((diff_sh[26:8] != 19'd0) ? 8'd255 : diff_sh[7:0]);
 17385746     c_side  <= {b_k, b_sec, b_found, b_t2, b_sof, b_eol, b_mm, b_off};
          end
        
          // divider (8 stages) with the item's side information alongside
 059892   logic       dv_v;
 013767   logic [7:0] dv_q;
          frac_divp u_div (.clk(clk), .rst(rst), .in_v(b2), .a(c_a), .d(c_d), .out_v(dv_v), .q(dv_q));
          localparam int DSW = SW + 10;            // + neg, valid, conf
          logic [DSW-1:0] dsh [0:7];
 17385746   always_ff @(posedge clk) begin
 17385746     dsh[0] <= {c_neg, c_valid, c_conf, c_side};
 17385746     for (int i = 1; i < 8; i++) dsh[i] <= dsh[i-1];
          end
 000053   logic          d_neg, d_valid, d_sec, d_found, d_t2, d_sof, d_eol;
 007169   logic [7:0]    d_conf;
 008038   logic [AW-1:0] d_k;
 000060   logic [15:0]   d_mm, d_off;
          assign {d_neg, d_valid, d_conf, d_k, d_sec, d_found, d_t2, d_sof, d_eol, d_mm, d_off} = dsh[7];
        
          // BE3: sign fix-up, k*256 + frac (s19)
 000053   logic               b3, e_sec, e_found, e_t2, e_sof, e_eol, e_valid;
 007169   logic [7:0]         e_conf;
 000060   logic [15:0]        e_mm, e_off;
 016060   logic signed [18:0] e_kf;
 016060   logic signed [18:0] frac_s;
          assign frac_s = d_neg ? -$signed({11'd0, dv_q}) : $signed({11'd0, dv_q});
 17385746   always_ff @(posedge clk) begin
 000405     if (rst) b3 <= 1'b0;
 17385341     else     b3 <= dv_v;
 17385746     e_kf <= $signed({1'b0, d_k, 8'd0}) + frac_s;
 17385746     {e_sec, e_found, e_t2, e_sof, e_eol, e_valid, e_conf, e_mm, e_off} <=
 17385746       {d_sec, d_found, d_t2, d_sof, d_eol, d_valid, d_conf, d_mm, d_off};
          end
        
          // BE4: scaler product P = kf * MM (s36)
 000053   logic               b4, g_sec, g_found, g_t2, g_sof, g_eol, g_valid;
 007169   logic [7:0]         g_conf;
 000060   logic [15:0]        g_off;
 001444   logic signed [35:0] g_p;
 17385746   always_ff @(posedge clk) begin
 000405     if (rst) b4 <= 1'b0;
 17385341     else     b4 <= b3;
 17385746     g_p <= e_kf * $signed({1'b0, e_mm});
 17385746     {g_sec, g_found, g_t2, g_sof, g_eol, g_valid, g_conf, g_off} <=
 17385746       {e_sec, e_found, e_t2, e_sof, e_eol, e_valid, e_conf, e_off};
          end
        
          // BE5: S = P >>> 16, D = S + OFF, clamp; output word {second, TLAST, TUSER, TDATA}
 059892   logic               b5;
 000236   logic signed [20:0] h_d;
 001776   logic [15:0]        h_depth;
 000906   logic [34:0]        o_word;
          assign h_d     = $signed({g_p[35], g_p[35:16]}) + $signed({{5{g_off[15]}}, g_off});
          assign h_depth = h_d[20] ? 16'd0 : ((h_d[19:16] != 4'd0) ? 16'hFFFF : h_d[15:0]);
 17385746   always_ff @(posedge clk) begin
 000405     if (rst) b5 <= 1'b0;
 17385341     else     b5 <= b4;
 010586     if (g_sec)
 010586       o_word <= {1'b1, g_eol, 1'b0, g_valid && g_found, 1'b1, g_found, 5'd0,
 010586                  g_found ? g_conf : 8'd0, g_found ? h_depth : 16'd0};
            else
 17375160       o_word <= {1'b0, g_eol && !g_t2, g_sof, g_valid, 7'd0, g_conf, h_depth};
          end
        
          // ================================================================ output FIFO
 000089   logic        of_in_ready;
 001416   logic [34:0] of_out;
          dtof_fifo #(.W(35), .LOG2D(OL)) u_ofifo (
            .clk(clk), .rst(rst),
            .in_valid(b5), .in_ready(of_in_ready), .in_data(o_word),
            .out_valid(m_depth_tvalid), .out_ready(m_depth_tready), .out_data(of_out)
          );
          assign m_depth_tdata   = of_out[31:0];
          assign m_depth_tuser   = of_out[32];
          assign m_depth_tlast   = of_out[33];
          assign m_depth_tsecond = of_out[34];
          assign pop_depth       = m_depth_tvalid && m_depth_tready;
        
          // ================================================================ debug histogram serialiser
 001085   logic        hs_v, hs_last;
 114144   logic [1:0]  hs_cnt;
 000012   logic [63:0] hs_data;
          assign hs_ready      = !hs_v;
          assign m_hist_tvalid = hs_v;
          assign m_hist_tdata  = hs_data[16*hs_cnt +: 16];
          assign m_hist_tlast  = hs_last && (hs_cnt == 2'd3);
 17385746   always_ff @(posedge clk) begin
 000405     if (rst) begin
 000405       hs_v <= 1'b0;
 057072     end else if (sc_fire && sc_dbg) begin
 057072       hs_v <= 1'b1;
 057072     end else if (hs_v && m_hist_tready && hs_cnt == 2'd3) begin
 057072       hs_v <= 1'b0;
            end
 057072     if (sc_fire && sc_dbg) begin
 057072       hs_data <= sc_data;
 057072       hs_last <= sc_last;
 057072       hs_cnt  <= 2'd0;
 228288     end else if (hs_v && m_hist_tready) begin
 228288       hs_cnt  <= hs_cnt + 2'd1;
            end
          end
        
        `ifdef SIM_ASSERT
          logic [JW-1:0] gmax;
          assign gmax = JW'((1 << (f_l - 4'd2)) - 1);
          always @(posedge clk) begin
            if (!rst) begin
              if (sc_fire) begin
                assert (sc_first == !fe_busy) else $fatal(1, "peak_unit4: sc_first mismatch");
                assert (first_fire || (sc_last == (j_new == gmax))) else $fatal(1, "peak_unit4: sc_last at wrong group");
              end
              assert (!(sc_valid && flush && sc_ready)) else $fatal(1, "peak_unit4: scan accepted during flush");
              assert (!(done && done_d)) else $fatal(1, "peak_unit4: back-end issue overlap");
              assert (!(b5 && !of_in_ready)) else $fatal(1, "peak_unit4: output FIFO overflow");
              assert (used_q <= (OL+1)'(OD)) else $fatal(1, "peak_unit4: credit counter overflow");
            end
          end
        `endif
        
          /* verilator lint_off UNUSEDSIGNAL */
 642022   logic unused_ok;
          assign unused_ok = ^{pcs_full[19:16], sc_cfg, sc_first, sd_abs[27], g_p[15:0], of_in_ready, jm1[GW], t1_gml, sa_lft0, sa_rgt3};
          /* verilator lint_on UNUSEDSIGNAL */
        endmodule
        
