// fbe_bfm -- v3 brute-force Hamming matcher, cv2.BFMatcher(NORM_HAMMING)-exact (docs/spec_v3.md).
//
// Golden: model/bfm_golden.py (bfm_frame = the exact m_axis beats), itself checked against
// cv2.BFMatcher by model/check_bfm_golden.py (G1). Unit test: tb/bfm_unit (G2).
//
// =============================================================================================
// PORTS
//   clk, rst_n                 single clock, synchronous active-low reset (clears all state; both
//                              train banks become empty, M = 0)
//   s_t_axis_* (64-bit)        TRAIN descriptors -> write bank (st_wbank)
//   s_q_axis_* (64-bit)        QUERY descriptors -> matched against the read bank (~st_wbank)
//   m_axis_*   (64-bit)        records + one footer per query set (tlast on the footer)
//   CSR (plain register ports, "AXI-Lite-style" registers of the integration top):
//     cfg_mode[1:0]   0 = match, 1 = knn2, 2 = crossCheck (3 = crossCheck as well, reported raw)
//     cfg_ratio_en    1 = emit only records whose ratio test passes
//     cfg_num, cfg_den  8-bit ratio num/den: pass = second exists & den*d1 < num*d2
//                     mode / ratio_en / num / den are sampled at the FIRST beat of every query set
//     cfg_auto_swap   1 = a train tlast requests a bank swap (sampled with that tlast)
//     swap_req        1-clock pulse: request one bank swap
//   status: st_wbank (bank written by s_t_axis; queries read ~st_wbank), st_swap_pend, st_busy
//           (a query set is in progress: from its first beat to its footer)
//
// INPUT FRAMING (both s_t_axis and s_q_axis)
//   4 beats per descriptor, beat w = descriptor bits [64w+63:64w] (OpenCV byte b = bits [8b+7:8b]).
//   tlast ends a set: on word position 3 the set ends after that descriptor; on position 0 the beat
//   is a pure terminator (data ignored; an empty set = one terminator beat); on position 1 or 2 the
//   partial descriptor is dropped and the footer fmt flag is set. Index = arrival order in the set.
//   Train descriptors beyond MAX_T and queries beyond MAX_Q are consumed, not used, and flagged
//   (t_ovf / q_ovf); stored N = min(n, MAX_Q), M = min(m, MAX_T).
//
// BANKS (ping-pong, train j in lane j % LANES, row j / LANES)
//   s_t_axis always writes bank st_wbank (RAM write one clock after the handshake); a query set always
//   reads bank ~st_wbank. A pending swap
//   (swap_req pulse, or train tlast with cfg_auto_swap) executes as soon as no query set is in
//   progress and no train set is half loaded; while it is pending, a NEW train or query set is not
//   started (tready = 0 on its first beat). Standalone use (auto swap): load T, then send Q ->
//   matched against T; load T' during Q's processing, it is used by the next query set.
//   Integration rule (sequence mode, auto swap): the first beat of query set k must be accepted no
//   later than the tlast of train set k (e.g. one stream broadcast in lockstep to both inputs), so
//   that set k is matched against train set k-1 while being loaded as the next train set.
//
// OUTPUT RECORD (one per emitted result, in increasing query index)
//   [63:60] 4'h3
//   [59]    pass    = (M >= 2) & (den*d1 < num*d2)  (always computed with the true second, any mode)
//   [58]    valid2  = (mode != 0) & (M >= 2)
//   [57:49] d2      second-best distance   (0 if valid2 = 0)
//   [48:39] j2      second-best train index (0 if valid2 = 0)
//   [38:30] d1      best distance
//   [29:20] j1      best train index (smallest index on ties)
//   [19:10] 0
//   [9:0]   i       query index
//   mode 0/1: one record per query (M >= 1); mode 2/3: only queries with bq[f(i)].idx == i
//   (crossCheck); ratio_en: additionally only pass = 1. M = 0 or N = 0: no records.
//   (d1, j1), (d2, j2) = the two smallest (d, j) pairs in lexicographic order (= stable sort).
// FOOTER (one per query set, tlast = 1)
//   [63:60] 4'hF  [59:58] mode  [57] ratio_en  [56] t_ovf  [55] q_ovf
//   [54]    fmt   (partial descriptor dropped in this query set or in the train set of the read bank)
//   [53:43] records emitted  [42:32] N  [31:21] M
//   [20:0]  cycles = footer clock - first-beat clock of the query set (saturating at 2^21-1)
//
// DATAPATH / THROUGHPUT
//   Per clock LANES (query, train) pairs: RAM (1) + output register (1) + XOR/popcount (4) =
//   distances 6 clocks after issue, then a registered top-2 tree (log2 LANES levels, strict <,
//   lower lanes win ties) and a running top-2 over the groups of one query (earlier groups win
//   ties), then 2 record stages (ratio products, compare). A query occupies max(4, G) issue clocks,
//   G = ceil(M / LANES); queries issue back to back (no bubble). The input needs 4 beats per query,
//   so the sustained rate is max(4, G) clocks per query (input-bound when G <= 4, compute-bound
//   at exactly G clocks per query otherwise). Per query set: 5 clocks before the first issue, a
//   fixed drain of NS+4 = 10 + log2(LANES) clocks after the last issue (the pipeline latency is
//   fixed, no in-flight counter), crossCheck replay N + 6 clocks, 1 clock footer. A new query set
//   starts after the previous footer (sets are processed one at a time).
//   Timing (75 MHz at LANES=16, ECP5 -6): train RAM writes, the bq read address, the replay bq row
//   and the issue-slot flag are registered; q_iss loads whenever the issue slot is free.
// SINGLE-PASS CROSSCHECK
//   Per lane a table bq[j] = (dist, query idx) (MAX_T/LANES x 19 bit SDP RAM; LUT RAM at LANES=16). Every pair (i, j)
//   of a crossCheck set updates bq[j] when i == 0 (unconditional: every j < M is visited by query 0,
//   so no clearing is needed) or d < bq[j].dist (strict: earlier i wins ties). Read at issue+5,
//   compare at issue+7 and written at the end of issue+7. RMW hazard: the same row is revisited
//   only by the next query, >= 4 issue clocks later (minimum query period 4), i.e. its read is
//   issued at >= issue+9 > issue+7, so no forwarding is needed (asserted in simulation; tested
//   with M = 1 .. 2*LANES*depth). The 4-beat input format alone already spaces crossCheck queries
//   >= 4 clocks apart (crossCheck issue needs no output credits); the minimum period makes the
//   guarantee independent of the input. Forward results go to a MAX_Q-entry buffer; after the last query
//   the buffer is replayed (1 per clock) and a record is emitted iff bq[f(i)].idx == i.
// BACK-PRESSURE
//   OFIFO_DEPTH-entry output FIFO with credits: a slot is reserved when a query (mode 0/1) or a
//   replay read is issued, or a footer is pushed; released on pop or when a result is filtered out.
//   The datapath never stalls internally.
// =============================================================================================
`default_nettype none

module fbe_bfm #(
  parameter LANES       = 16,    // train descriptors compared per clock (1, 2, 4, 8, 16, ...)
  parameter MAX_T       = 1024,  // train capacity per bank (power of 2, <= 1024, >= 4*LANES)
  parameter MAX_Q       = 1024,  // query capacity per set (power of 2, <= 1024)
  parameter OFIFO_DEPTH = 16     // output FIFO entries (power of 2, >= 8)
) (
  input  wire        clk,
  input  wire        rst_n,
  // train stream
  input  wire [63:0] s_t_axis_tdata,
  input  wire        s_t_axis_tvalid,
  output wire        s_t_axis_tready,
  input  wire        s_t_axis_tlast,
  // query stream
  input  wire [63:0] s_q_axis_tdata,
  input  wire        s_q_axis_tvalid,
  output wire        s_q_axis_tready,
  input  wire        s_q_axis_tlast,
  // results
  output wire [63:0] m_axis_tdata,
  output wire        m_axis_tvalid,
  input  wire        m_axis_tready,
  output wire        m_axis_tlast,
  // CSR
  input  wire [1:0]  cfg_mode,
  input  wire        cfg_ratio_en,
  input  wire [7:0]  cfg_num,
  input  wire [7:0]  cfg_den,
  input  wire        cfg_auto_swap,
  input  wire        swap_req,
  output wire        st_wbank,
  output wire        st_swap_pend,
  output wire        st_busy
);
  localparam LW    = $clog2(LANES);
  localparam DEPTH = MAX_T / LANES;          // rows per bank per lane
  localparam RW    = $clog2(DEPTH);          // row index width
  localparam AW    = RW + 1;                 // + bank bit
  localparam QW    = $clog2(MAX_Q);          // forward buffer address
  localparam IW    = 10;                     // index fields
  localparam CW    = 11;                     // counts 0..1024
  localparam PL    = 4;                      // popcount latency
  localparam DS    = 2 + PL;                 // issue -> distance (RAM, RAM output register, popcount)
  localparam TL    = LW;                     // top-2 tree latency
  localparam NS    = DS + TL;                // issue -> tree root
  localparam OW    = $clog2(OFIFO_DEPTH);
  /* verilator lint_off WIDTHTRUNC */
  localparam [4:0] DRAIN_N = NS + 3;      // issue -> leaving record stage r2
  /* verilator lint_on WIDTHTRUNC */
  localparam BQW   = 9 + IW;                 // bq entry {dist, qidx}
  localparam FW    = 1 + 9 + IW + 9 + IW;    // forward buffer entry {pass, d2, j2, d1, j1}
  localparam SBW   = 4 + RW + IW + LANES;    // sideband {gv, first_g, last_g, first_q, c, qi, mask}
  localparam [8:0]  SENT     = 9'd511;
  localparam [37:0] T2_EMPTY = {SENT, {IW{1'b0}}, SENT, {IW{1'b0}}};
  localparam [1:0] PH_RUN = 2'd0, PH_DRAIN = 2'd1, PH_REPLAY = 2'd2, PH_FTR = 2'd3;
  localparam [CW-1:0] MAXT_C = MAX_T;
  localparam [CW-1:0] MAXQ_C = MAX_Q;
  /* verilator lint_off WIDTHTRUNC */
  localparam [CW-1:0] LMASK = LANES - 1;
  /* verilator lint_on WIDTHTRUNC */
  localparam [RW-1:0] C3 = 3;

  // top-2 entry {d1[8:0], j1[9:0], d2[8:0], j2[9:0]} sorted by (d, j). lo holds the lower indices.
  function [37:0] t2_merge;
    input [37:0] lo;
    input [37:0] hi;
    begin
      if (hi[37:29] < lo[37:29]) begin
        if (hi[18:10] < lo[37:29]) t2_merge = {hi[37:19], hi[18:0]};
        else                       t2_merge = {hi[37:19], lo[37:19]};
      end else begin
        if (hi[37:29] < lo[18:10]) t2_merge = {lo[37:19], hi[37:19]};
        else                       t2_merge = {lo[37:19], lo[18:0]};
      end
    end
  endfunction

  // ------------------------------------------------------------------ banks / swap
  reg          wbank;
  reg          swap_pend;
  reg  [CW-1:0] mcnt0, mcnt1;               // train set size per bank
  reg          movf0, movf1, mfmt0, mfmt1;  // overflow / fmt flag of the train set per bank
  reg          set_act;                     // a query set is in progress
  reg          t_inset;                     // a train set is half loaded

  wire swap_do = swap_pend & ~set_act & ~t_inset;

  // ------------------------------------------------------------------ train parser
  reg  [1:0]   t_pos;
  reg  [191:0] t_asm;
  reg  [CW-1:0] t_cnt;
  reg          t_ovf_c, t_fmt_c;

  assign s_t_axis_tready = ~(swap_pend & ~t_inset);
  wire         t_acc  = s_t_axis_tvalid & s_t_axis_tready;
  wire         t_full = t_acc & (t_pos == 2'd3);
  wire         t_room = (t_cnt < MAXT_C);
  wire         t_wr   = t_full & t_room;
  wire [255:0] t_desc = {s_t_axis_tdata, t_asm};
  wire         t_end  = t_acc & s_t_axis_tlast;
  wire [CW-1:0] t_cnt_fin = t_cnt + {{(CW-1){1'b0}}, t_wr};
  wire         t_ovf_fin = t_ovf_c | (t_full & ~t_room);
  wire         t_fmt_fin = t_fmt_c | (t_pos == 2'd1) | (t_pos == 2'd2);

  // ------------------------------------------------------------------ query parser
  reg  [1:0]   q_pos;
  reg  [191:0] q_asm;
  reg          eos_seen;
  reg  [CW-1:0] n_q;                        // stored queries of this set
  reg          q_ovf_c, q_fmt_c;
  reg          pq_v, pq_eos;                // pending slot: query and/or end of set
  reg  [255:0] pq;
  reg  [IW-1:0] pq_idx;

  // latched per-set configuration
  reg  [1:0]   mode_r;
  reg          ratio_en_r;
  reg  [7:0]   num_r, den_r;
  reg  [CW-1:0] m_r;
  reg          t_ovf_r, t_fmt_r;
  reg  [20:0]  cyc;
  reg  [CW-1:0] rec_cnt;
  reg  [1:0]   ph;

  wire q_can  = set_act ? ~eos_seen : ~swap_pend;
  wire q_need = (q_pos == 2'd3) | s_q_axis_tlast;
  assign s_q_axis_tready = q_can & (~q_need | (~pq_v & ~pq_eos));
  wire q_acc   = s_q_axis_tvalid & s_q_axis_tready;
  wire q_start = q_acc & ~set_act;
  wire q_room  = (n_q < MAXQ_C);
  wire mode_x  = mode_r[1];                 // crossCheck

  // ------------------------------------------------------------------ issue
  reg          busy;
  reg  [255:0] q_iss;
  reg  [IW-1:0] qi_iss;
  reg  [RW-1:0] c;                          // issue clock within the query (group index)
  reg  [RW-1:0] g_last;                     // last group = (M-1) / LANES (registered from m_r)
  reg  [RW-1:0] c_max;                      // max(g_last, 3): minimum query period 4
  reg           c_at_max;                   // c == c_max (registered)
  reg  [4:0]    drain;                      // DRAIN countdown: the pipeline latency is fixed
  reg  [OW:0]   free;                       // output credits
  wire          free_nz = (free != {(OW+1){1'b0}});

  /* verilator lint_off UNUSEDSIGNAL */
  wire [CW-1:0] m_r_m1 = m_r - 1'b1;
  /* verilator lint_on UNUSEDSIGNAL */
  wire [RW-1:0] g_last_d = (m_r == {CW{1'b0}}) ? {RW{1'b0}} : m_r_m1[LW +: RW];
  wire          iss_last = busy & c_at_max;
  wire          slot_free = ~busy | c_at_max;
  wire          m_zero   = (m_r == {CW{1'b0}});
  wire          load_q   = pq_v & ~m_zero & slot_free & (mode_x | free_nz);
  wire          drop_q   = pq_v & m_zero;
  wire          gv0      = busy & (c <= g_last);

  wire [LANES-1:0] mask0;
  genvar mk;
  generate
    for (mk = 0; mk < LANES; mk = mk + 1) begin : g_mask
      localparam [CW-1:0] MK = mk;
      wire [CW-1:0] jj = ({{(CW-RW){1'b0}}, c} << LW) | MK;
      assign mask0[mk] = gv0 & (jj < m_r);
    end
  endgenerate

  wire [SBW-1:0] sb0 = {gv0, (c == {RW{1'b0}}), (c == g_last), (qi_iss == {IW{1'b0}}), c, qi_iss, mask0};
  reg  [NS*SBW-1:0] sbp;                    // sbp[(k-1)*SBW +: SBW] = sideband issued k clocks ago
  /* verilator lint_off UNUSEDSIGNAL */
  wire [SBW-1:0] sb4  = sbp[3*SBW +: SBW];
  wire [SBW-1:0] sb5  = sbp[4*SBW +: SBW];
  wire [SBW-1:0] sb6  = sbp[(DS-1)*SBW +: SBW];
  wire [SBW-1:0] sbr  = sbp[(NS-1)*SBW +: SBW];
  /* verilator lint_on UNUSEDSIGNAL */
  wire          sb5_gv   = sb5[SBW-1];
  wire [RW-1:0] sb5_c    = sb5[LANES+IW +: RW];
  wire          sb6_fq   = sb6[SBW-4];
  wire [RW-1:0] sb6_c    = sb6[LANES+IW +: RW];
  wire [IW-1:0] sb6_qi   = sb6[LANES +: IW];
  wire [LANES-1:0] sb6_m = sb6[LANES-1:0];
  wire          rt_v     = sbr[SBW-1];
  wire          rt_first = sbr[SBW-2];
  wire          rt_last  = sbr[SBW-3];
  wire [IW-1:0] rt_qi    = sbr[LANES +: IW];

  // ------------------------------------------------------------------ replay control
  reg  [CW-1:0] rp_i;                       // next forward-buffer entry to replay
  reg  [5:1]    rpv;                        // replay pipeline valid (stage k = k clocks after read)
  reg  [IW-1:0] rpi1, rpi2, rpi3, rpi4, rpi5;
  reg  [FW-1:0] rpf2, rpf3, rpf4, rpf5;
  reg           rp_keep5;
  wire          rp_iss = (ph == PH_REPLAY) & (rp_i < n_q) & free_nz;
  wire [FW-1:0] fwd_rdata;
  /* verilator lint_off UNUSEDSIGNAL */
  wire [IW-1:0] fwd_j1  = fwd_rdata[IW-1:0];
  /* verilator lint_on UNUSEDSIGNAL */
  wire [RW-1:0] rp_row  = fwd_j1[LW +: RW];          // replay bq row (registered into bq_raddr)

  // ------------------------------------------------------------------ lanes: train RAM, popcount, bq
  wire [256*LANES-1:0] rdata;
  reg  [256*LANES-1:0] rdata_r;
  reg  [255:0]         q_s1, q_s2;
  wire [9*LANES-1:0]   hd;
  wire [BQW*LANES-1:0] bq_rdata;
  reg  [BQW*LANES-1:0] bq_old;              // bq_rdata registered (forward: issue+7, replay: +4)
  reg  [9*LANES-1:0]   bq_d;
  reg  [LANES-1:0]     bq_wv;
  reg                  bq_first;
  reg  [IW-1:0]        bq_qi;
  reg  [RW-1:0]        bq_row;
  reg  [RW-1:0]        bq_raddr;                  // registered: = sb5_c (forward) / rpf2 row (replay)
  reg                  rbank;                     // = ~wbank (registered copy: read-address fanout)
  // train writes are registered (one clock late) to cut the handshake -> 128-BRAM write-enable path;
  // the written bank can be read at the earliest 4 clocks after its tlast (swap, then query issue)
  reg  [LANES-1:0]     tw_we;
  reg  [AW-1:0]        tw_addr;
  reg  [255:0]         tw_data;
  wire [AW-1:0]        t_waddr  = {wbank, t_cnt[LW +: RW]};
  wire [AW-1:0]        t_raddr  = {rbank, c};

  genvar l;
  generate
    for (l = 0; l < LANES; l = l + 1) begin : g_lane
      localparam [CW-1:0] LC = l;
      wire [8:0]     old_d = bq_old[BQW*l + IW +: 9];
      wire           bq_we = bq_wv[l] & (bq_first | (bq_d[9*l +: 9] < old_d));
      fbe_bfm_ram #(.W(256), .AW(AW)) u_tram (
        .clk(clk), .we(tw_we[l]), .waddr(tw_addr), .wdata(tw_data), .re(1'b1), .raddr(t_raddr),
        .rdata(rdata[256*l +: 256]));
      always @(posedge clk) begin
        tw_we[l] <= t_wr && ((t_cnt & LMASK) == LC);
        if (!rst_n) tw_we[l] <= 1'b0;
      end
      fbe_bfm_popcnt u_pc (
        .clk(clk), .a(rdata_r[256*l +: 256]), .b(q_s2), .cnt(hd[9*l +: 9]));
      fbe_bfm_ram #(.W(BQW), .AW(RW)) u_bq (
        .clk(clk), .we(bq_we), .waddr(bq_row), .wdata({bq_d[9*l +: 9], bq_qi}),
        .re(1'b1), .raddr(bq_raddr), .rdata(bq_rdata[BQW*l +: BQW]));
    end
  endgenerate

  always @(posedge clk) begin
    tw_addr <= t_waddr;
    bq_raddr <= (ph == PH_REPLAY) ? rp_row : sb4[LANES+IW +: RW];
    tw_data <= t_desc;
    rdata_r <= rdata;
    q_s1    <= q_iss;
    q_s2    <= q_s1;
    sbp     <= {sbp[(NS-1)*SBW-1:0], sb0};
    bq_old  <= bq_rdata;
    bq_d    <= hd;
    bq_wv   <= sb6_m & {LANES{mode_x & (ph != PH_REPLAY)}};
    bq_first <= sb6_fq;
    bq_qi   <= sb6_qi;
    bq_row  <= sb6_c;
    if (!rst_n) begin
      sbp   <= {(NS*SBW){1'b0}};
      bq_wv <= {LANES{1'b0}};
    end
  end

  // ------------------------------------------------------------------ top-2 tree
  // heap layout: node n has children 2n+1 (lower lanes) and 2n+2; leaves at LANES-1+lane.
  wire [(2*LANES-1)*38-1:0] tn;
  genvar n;
  generate
    for (n = 0; n < LANES; n = n + 1) begin : g_leaf
      localparam [CW-1:0] LN = n;
      /* verilator lint_off UNUSEDSIGNAL */
      wire [CW-1:0] jj = ({{(CW-RW){1'b0}}, sb6_c} << LW) | LN;
      /* verilator lint_on UNUSEDSIGNAL */
      assign tn[(LANES-1+n)*38 +: 38] = sb6_m[n] ? {hd[9*n +: 9], jj[IW-1:0], SENT, {IW{1'b0}}} : T2_EMPTY;
    end
    for (n = 0; n < LANES - 1; n = n + 1) begin : g_node
      reg [37:0] r;
      always @(posedge clk) r <= t2_merge(tn[(2*n+1)*38 +: 38], tn[(2*n+2)*38 +: 38]);
      assign tn[n*38 +: 38] = r;
    end
  endgenerate

  // running top-2 over the groups of one query, then 2 record stages
  reg  [37:0]   acc;
  reg           res_v;
  reg  [IW-1:0] res_qi;
  reg           r1_v, r2_v;
  reg  [37:0]   r1_t, r2_t;
  reg  [IW-1:0] r1_qi, r2_qi;
  reg  [16:0]   r1_p1, r1_p2;
  reg           r2_pass;
  wire          v2_int = (m_r > {{(CW-1){1'b0}}, 1'b1});
  always @(posedge clk) begin
    if (rt_v) acc <= rt_first ? tn[37:0] : t2_merge(acc, tn[37:0]);
    res_v  <= rt_v & rt_last;
    res_qi <= rt_qi;
    r1_v   <= res_v;
    r1_t   <= acc;
    r1_qi  <= res_qi;
    r1_p1  <= {9'd0, den_r} * {8'd0, acc[37:29]};
    r1_p2  <= {9'd0, num_r} * {8'd0, acc[18:10]};
    r2_v   <= r1_v;
    r2_t   <= r1_t;
    r2_qi  <= r1_qi;
    r2_pass <= v2_int & (r1_p1 < r1_p2);
    if (!rst_n) begin
      res_v <= 1'b0;
      r1_v  <= 1'b0;
      r2_v  <= 1'b0;
    end
  end

  wire          v2_out = v2_int & (mode_r != 2'd0);
  wire [8:0]    r2_d2  = v2_out ? r2_t[18:10] : 9'd0;
  wire [IW-1:0] r2_j2  = v2_out ? r2_t[9:0]   : {IW{1'b0}};
  wire [FW-1:0] r2_f   = {r2_pass, r2_d2, r2_j2, r2_t[37:29], r2_t[28:19]};
  wire          r2_keep = ~ratio_en_r | r2_pass;

  // forward buffer (crossCheck): entry i = forward result of query i
  fbe_bfm_ram #(.W(FW), .AW(QW)) u_fwd (
    .clk(clk), .we(r2_v & mode_x), .waddr(r2_qi[QW-1:0]), .wdata(r2_f),
    .re(rp_iss), .raddr(rp_i[QW-1:0]), .rdata(fwd_rdata));

  // replay: +1 fwd data, +2 bq read address, +3 bq data, +4 bq_old, +5 compare result
  wire [IW-1:0]  rpf4_j1 = rpf4[IW-1:0];
  wire [CW-1:0]  rp_lane = {{(CW-IW){1'b0}}, rpf4_j1} & LMASK;
  reg  [IW-1:0]  rp_bqi;
  integer k;
  always @(*) begin
    rp_bqi = {IW{1'b0}};
    for (k = 0; k < LANES; k = k + 1)
      if (rp_lane == k[CW-1:0]) rp_bqi = bq_old[BQW*k +: IW];
  end
  always @(posedge clk) begin
    rpv   <= {rpv[4:1], rp_iss};
    rpi1  <= rp_i[IW-1:0];
    rpi2  <= rpi1;
    rpi3  <= rpi2;
    rpi4  <= rpi3;
    rpi5  <= rpi4;
    rpf2  <= fwd_rdata;
    rpf3  <= rpf2;
    rpf4  <= rpf3;
    rpf5  <= rpf4;
    rp_keep5 <= (rp_bqi == rpi4) & (~ratio_en_r | rpf4[FW-1]);
    if (!rst_n) rpv <= 5'd0;
  end

  // ------------------------------------------------------------------ output FIFO
  function [63:0] rec_fmt;
    input [FW-1:0] f;
    input [IW-1:0] qi;
    input          v2;
    begin
      // f = {pass, d2, j2, d1, j1} (d2/j2 already zero when valid2 = 0)
      rec_fmt = {4'h3, f[FW-1], v2, f[FW-2 -: 9], f[FW-11 -: IW], f[IW+8 -: 9], f[IW-1:0], 10'd0, qi};
    end
  endfunction

  wire        fw_push = r2_v & ~mode_x & r2_keep;
  wire        fw_drop = r2_v & ~mode_x & ~r2_keep;
  wire        rp_push = rpv[5] & rp_keep5;
  wire        rp_drop = rpv[5] & ~rp_keep5;
  wire        ftr_push = (ph == PH_FTR) & free_nz;
  wire        q_ovf_f = q_ovf_c;
  wire [63:0] ftr = {4'hF, mode_r, ratio_en_r, t_ovf_r, q_ovf_f, q_fmt_c | t_fmt_r, rec_cnt, n_q, m_r, cyc};

  reg  [64:0] ofm [0:OFIFO_DEPTH-1];
  reg  [OW-1:0] o_wp, o_rp;
  reg  [OW:0]   of_cnt;
  wire        o_push = fw_push | rp_push | ftr_push;
  wire [64:0] o_din  = ftr_push ? {1'b1, ftr} : {1'b0, fw_push ? rec_fmt(r2_f, r2_qi, v2_out) : rec_fmt(rpf5, rpi5, v2_out)};
  wire        o_pop  = m_axis_tvalid & m_axis_tready;
  wire [64:0] o_head = ofm[o_rp];
  assign m_axis_tvalid = (of_cnt != {(OW+1){1'b0}});
  assign m_axis_tdata  = o_head[63:0];
  assign m_axis_tlast  = o_head[64];

  always @(posedge clk) begin
    if (o_push) ofm[o_wp] <= o_din;
  end

  wire [OW:0] n_res = {{OW{1'b0}}, (load_q & ~mode_x) | rp_iss | ftr_push};
  wire [OW:0] n_rel = {{OW{1'b0}}, o_pop} + {{OW{1'b0}}, fw_drop} + {{OW{1'b0}}, rp_drop};

  assign st_wbank     = wbank;
  assign st_swap_pend = swap_pend;
  assign st_busy      = set_act;

  // ------------------------------------------------------------------ control
  always @(posedge clk) begin
    // ---- banks / swap
    swap_pend <= swap_req | (t_end & cfg_auto_swap) | (swap_pend & ~swap_do);
    if (swap_do) begin
      wbank <= ~wbank;
      rbank <= wbank;
    end

    // ---- train parser
    // assembly words load on tvalid alone (not on the handshake: keeps the tready -> 192-bit enable
    // fanout off the critical path); the accepting clock always loads, so the word is the accepted beat
    if (s_t_axis_tvalid) begin
      case (t_pos)
        2'd0: t_asm[63:0]    <= s_t_axis_tdata;
        2'd1: t_asm[127:64]  <= s_t_axis_tdata;
        2'd2: t_asm[191:128] <= s_t_axis_tdata;
        default: ;
      endcase
    end
    if (t_acc) begin
      if (s_t_axis_tlast) begin
        t_inset <= 1'b0;
        t_pos   <= 2'd0;
        t_cnt   <= {CW{1'b0}};
        t_ovf_c <= 1'b0;
        t_fmt_c <= 1'b0;
        if (wbank) begin mcnt1 <= t_cnt_fin; movf1 <= t_ovf_fin; mfmt1 <= t_fmt_fin; end
        else       begin mcnt0 <= t_cnt_fin; movf0 <= t_ovf_fin; mfmt0 <= t_fmt_fin; end
      end else begin
        t_inset <= 1'b1;
        t_pos   <= t_pos + 1'b1;
        t_cnt   <= t_cnt_fin;
        t_ovf_c <= t_ovf_fin;
      end
    end

    // ---- query parser
    // q_asm / pq / pq_idx load on tvalid (pq: while the pending slot is free), not on the handshake (timing:
    // the 448-bit enable fanout no longer depends on tready); a word-3 beat is accepted only while the
    // slot is free, so the accepting clock always loads pq; other loads are overwritten or unused (pq_v = 0)
    if (s_q_axis_tvalid) begin
      case (q_pos)
        2'd0: q_asm[63:0]    <= s_q_axis_tdata;
        2'd1: q_asm[127:64]  <= s_q_axis_tdata;
        2'd2: q_asm[191:128] <= s_q_axis_tdata;
        default: ;
      endcase
      if (q_pos == 2'd3 && !pq_v) begin
        pq     <= {s_q_axis_tdata, q_asm};
        pq_idx <= n_q[IW-1:0];
      end
    end
    if (q_acc) begin
      if (q_pos == 2'd3) begin
        if (q_room) begin
          pq_v   <= 1'b1;
          n_q    <= n_q + 1'b1;
        end else begin
          q_ovf_c <= 1'b1;
        end
      end
      if (s_q_axis_tlast) begin
        pq_eos   <= 1'b1;
        eos_seen <= 1'b1;
        q_pos    <= 2'd0;
        if ((q_pos == 2'd1) || (q_pos == 2'd2)) q_fmt_c <= 1'b1;
      end else begin
        q_pos <= q_pos + 1'b1;
      end
    end
    if (q_start) begin
      set_act    <= 1'b1;
      mode_r     <= cfg_mode;
      ratio_en_r <= cfg_ratio_en;
      num_r      <= cfg_num;
      den_r      <= cfg_den;
      m_r        <= wbank ? mcnt0 : mcnt1;
      t_ovf_r    <= wbank ? movf0 : movf1;
      t_fmt_r    <= wbank ? mfmt0 : mfmt1;
      cyc        <= 21'd0;
    end else if (set_act && cyc != 21'h1FFFFF) begin
      cyc <= cyc + 1'b1;
    end
    g_last <= g_last_d;
    c_max  <= (g_last < C3) ? C3 : g_last;

    // ---- issue
    // q_iss / qi_iss load whenever the issue slot is free (if no query is loaded, busy stays 0 and
    // they are don't care; the group issued in this clock has already been captured by q_s1)
    if (slot_free) begin
      q_iss  <= pq;
      qi_iss <= pq_idx;
    end
    if (load_q) begin
      busy     <= 1'b1;
      c        <= {RW{1'b0}};
      c_at_max <= 1'b0;                     // c_max >= 3
      pq_v     <= 1'b0;
    end else begin
      if (drop_q) pq_v <= 1'b0;
      if (busy) begin
        if (iss_last) busy <= 1'b0;
        else begin
          c        <= c + 1'b1;
          c_at_max <= (c + 1'b1 == c_max);
        end
      end
    end

    // ---- phases
    case (ph)
      PH_RUN:
        if (pq_eos && !pq_v && !busy && set_act) begin
          ph     <= PH_DRAIN;
          pq_eos <= 1'b0;
          drain  <= DRAIN_N;                // last result leaves r2 NS+3 clocks after its issue
        end
      PH_DRAIN:
        if (drain != 5'd0) drain <= drain - 1'b1;
        else begin
          rp_i <= {CW{1'b0}};
          ph   <= (mode_x && !m_zero && n_q != {CW{1'b0}}) ? PH_REPLAY : PH_FTR;
        end
      PH_REPLAY: begin
        if (rp_iss) rp_i <= rp_i + 1'b1;
        if (rp_i == n_q && rpv == 5'd0) ph <= PH_FTR;
      end
      default:
        if (ftr_push) begin
          ph       <= PH_RUN;
          set_act  <= 1'b0;
          eos_seen <= 1'b0;
          n_q      <= {CW{1'b0}};
          q_ovf_c  <= 1'b0;
          q_fmt_c  <= 1'b0;
        end
    endcase
    if (ftr_push)                rec_cnt <= {CW{1'b0}};
    else if (fw_push | rp_push)  rec_cnt <= rec_cnt + 1'b1;

    // ---- output FIFO
    if (o_push) o_wp <= o_wp + 1'b1;
    if (o_pop)  o_rp <= o_rp + 1'b1;
    of_cnt <= of_cnt + {{OW{1'b0}}, o_push} - {{OW{1'b0}}, o_pop};
    free   <= free - n_res + n_rel;

    if (!rst_n) begin
      wbank     <= 1'b0;
      rbank     <= 1'b1;
      swap_pend <= 1'b0;
      mcnt0 <= {CW{1'b0}}; mcnt1 <= {CW{1'b0}};
      movf0 <= 1'b0; movf1 <= 1'b0; mfmt0 <= 1'b0; mfmt1 <= 1'b0;
      set_act  <= 1'b0;
      t_inset  <= 1'b0;
      t_pos    <= 2'd0;
      t_cnt    <= {CW{1'b0}};
      t_ovf_c  <= 1'b0;
      t_fmt_c  <= 1'b0;
      q_pos    <= 2'd0;
      eos_seen <= 1'b0;
      n_q      <= {CW{1'b0}};
      q_ovf_c  <= 1'b0;
      q_fmt_c  <= 1'b0;
      pq_v     <= 1'b0;
      pq_eos   <= 1'b0;
      mode_r   <= 2'd0;
      ratio_en_r <= 1'b0;
      m_r      <= {CW{1'b0}};
      t_ovf_r  <= 1'b0;
      t_fmt_r  <= 1'b0;
      cyc      <= 21'd0;
      rec_cnt  <= {CW{1'b0}};
      ph       <= PH_RUN;
      busy     <= 1'b0;
      c        <= {RW{1'b0}};
      g_last   <= {RW{1'b0}};
      c_max    <= C3;
      c_at_max <= 1'b0;
      drain    <= 5'd0;
      rp_i     <= {CW{1'b0}};
      o_wp     <= {OW{1'b0}};
      o_rp     <= {OW{1'b0}};
      of_cnt   <= {(OW+1){1'b0}};
      free     <= OFIFO_DEPTH[OW:0];
    end
  end

`ifndef SYNTHESIS
  reg [CW-1:0] inflight;                   // sim only: queries issued whose result has not left r2
  always @(posedge clk) begin
    inflight <= inflight + {{(CW-1){1'b0}}, load_q} - {{(CW-1){1'b0}}, r2_v};
    if (!rst_n) inflight <= {CW{1'b0}};
    if (rst_n) begin
      assert (!(ph == PH_DRAIN && drain == 5'd0 && inflight != {CW{1'b0}})) else $error("fbe_bfm: drain too short");
      assert (!(busy && c_at_max != (c == c_max))) else $error("fbe_bfm: c_at_max");
    end
  end
  initial begin
    if ((1 << LW) != LANES || (1 << RW) != DEPTH || DEPTH < 4 || MAX_T > 1024 || MAX_Q > 1024 ||
        (1 << QW) != MAX_Q || (1 << OW) != OFIFO_DEPTH || OFIFO_DEPTH < 8 || LANES > 1024) begin
      $display("fbe_bfm: unsupported parameters LANES=%0d MAX_T=%0d MAX_Q=%0d OFIFO_DEPTH=%0d",
               LANES, MAX_T, MAX_Q, OFIFO_DEPTH);
      $finish;
    end
  end
  always @(posedge clk) begin
    if (rst_n) begin
      assert (!((fw_push && rp_push) || (fw_push && ftr_push) || (rp_push && ftr_push))) else $error("fbe_bfm: two pushes in one clock");
      assert (!(o_push && of_cnt == OFIFO_DEPTH && !o_pop)) else $error("fbe_bfm: output FIFO overflow");
      assert ({1'b0, free} + {1'b0, of_cnt} <= OFIFO_DEPTH) else $error("fbe_bfm: credit bookkeeping");
      assert (!(load_q && drop_q)) else $error("fbe_bfm: load and drop");
      // bq read-modify-write: a row is never read while a write to it is still pending
      // (read at issue+5; pending writes are the rows at issue+6 (registered) and issue+7 (written))
      assert (!(sb5_gv && bq_raddr != sb5_c)) else $error("fbe_bfm: bq read address");
      assert (rbank == ~wbank) else $error("fbe_bfm: rbank");
      assert (!(mode_x && sb5_gv && sb6[SBW-1] && sb5_c == sb6_c)) else $error("fbe_bfm: bq RMW hazard (+1)");
      assert (!(sb5_gv && (bq_wv != {LANES{1'b0}}) && sb5_c == bq_row)) else $error("fbe_bfm: bq RMW hazard (+2)");
      assert (!(busy && g_last != g_last_d)) else $error("fbe_bfm: g_last stale during issue");
      assert (!(t_wr && t_cnt >= MAXT_C)) else $error("fbe_bfm: train overflow write");
      assert (!(swap_do && (set_act || t_inset))) else $error("fbe_bfm: swap during a set");
    end
  end
`endif
endmodule

`default_nettype wire
