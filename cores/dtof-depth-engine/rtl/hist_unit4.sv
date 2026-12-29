// hist_unit4 — ping-pong photon histogram with a 4 bins/clk scan (BPC_P = 4; spec §5, §5.T).
//
// Same protocol, pipeline and hazard handling as hist_unit (1 photon/clk RMW with W1/W2 forwarding,
// H1-H7 of spec §5), but each bank is split into 4 interleaved sub-banks (lane l = bin[1:0], address
// bin >> 2), each a plain `mem` of B_P/4 x CNT_W with exactly one synchronous read port and one write
// port (8 simple dual-port memories in total):
//   active bank (act)  : photon RMW on sub-bank bin[1:0] at address bin >> 2 (the other three lanes of
//                        the active bank read the same address and ignore the data)
//   idle bank  (~act)  : the scan reads all four lanes at group address g (bins 4g .. 4g+3) in one
//                        clock and clears all four one cycle after the read (H6)
// The scan stream carries one group of 4 bins per beat, lane l in sc_data[16*l +: 16] (bin 4g + l),
// sc_first on group 0 and sc_last on group (1 << (L-2)) - 1; L >= 4 so a scan is >= 4 beats.
// The post-reset clear sweep takes B_P/4 cycles (all 8 sub-banks in parallel).
module hist_unit4 #(
  parameter int LOG2B_P = 10,
  parameter int CFG_W   = 64,
  parameter int CNT_W   = 16
) (
  input  logic               clk,
  input  logic               rst,
  input  logic               in_valid,
  output logic               in_ready,
  input  logic               in_photon,
  input  logic [LOG2B_P-1:0] in_bin,
  input  logic               in_last,
  input  logic [3:0]         in_l,
  input  logic [CFG_W-1:0]   in_cfg,
  output logic               sc_valid,
  input  logic               sc_ready,
  output logic [4*CNT_W-1:0] sc_data,
  output logic               sc_first,
  output logic               sc_last,
  output logic [19:0]        sc_pc,
  output logic [CFG_W-1:0]   sc_cfg,
  output logic [3:0]         sc_l,
  output logic               sat_pulse,
  output logic               init_busy
);
  localparam int AW  = LOG2B_P;                 // bin index width
  localparam int GW  = LOG2B_P - 2;             // group (sub-bank address) width
  localparam int G_P = 1 << GW;
  localparam int DW  = 4 * CNT_W;
  localparam int FW  = DW + 2;                  // scan FIFO entry {last, first, 4 lanes}
  localparam logic [CNT_W-1:0] CMAX = {CNT_W{1'b1}};
  localparam logic [GW-1:0]    GMAX = {GW{1'b1}};
  localparam logic [3:0]       LMAX = 4'(LOG2B_P);

  // ---------------------------------------------------------------- memories (bank b, lane l)
  // rd_all[(4*b + l)*CNT_W +: CNT_W] = registered read data of bank b, lane l
  logic [8*CNT_W-1:0] rd_all;
  logic [1:0]         rmw, clr;     // photon write / scan clear on bank b (defined below)
  logic [GW-1:0]      iss_addr, rd_addr;
  logic [AW-1:0]      s2_bin;
  logic [CNT_W-1:0]   s2_new;
  logic               init_q;
  logic [GW-1:0]      init_cnt;
  logic               act;          // active (accumulating) bank
`ifdef FORMAL
  // formal-only (formal/hist_unit4_fv.svh): tracked bin f_t and its word in every sub-bank
  (* anyconst *) logic [AW-1:0] f_t;
  logic [8*CNT_W-1:0] fv_words;     // [(4*b + l)*CNT_W +: CNT_W] = bank b, lane l, address f_t >> 2
`endif

  generate
    for (genvar b = 0; b < 2; b++) begin : g_bank
      for (genvar l = 0; l < 4; l++) begin : g_lane
        logic [CNT_W-1:0] mem [0:G_P-1];
        logic [GW-1:0]    ra, wa;
        logic [CNT_W-1:0] wd, rdq;
        logic             we, sel;
        assign sel = rmw[b] && (s2_bin[1:0] == 2'(l));
        assign ra  = (act != 1'(b)) ? iss_addr : in_bin[AW-1:2];     // bank b idle: scan address
        assign we  = init_q || sel || clr[b];
        assign wa  = init_q ? init_cnt : (sel ? s2_bin[AW-1:2] : rd_addr);
        assign wd  = (sel && !init_q) ? s2_new : '0;
        always_ff @(posedge clk) begin
          if (we) mem[wa] <= wd;
          rdq <= mem[ra];
        end
        assign rd_all[(4*b + l)*CNT_W +: CNT_W] = rdq;
`ifdef FORMAL
        assign fv_words[(4*b + l)*CNT_W +: CNT_W] = mem[f_t[AW-1:2]];
`endif
      end
    end
  endgenerate

  // ---------------------------------------------------------------- control state
  logic          pend;         // TLAST accepted, swap not yet done
  logic          scan_busy;    // idle bank holds a pixel not yet fully scanned + cleared
  logic          in_fire, tl, swap, idle_free, sc_fire;
  logic [3:0]    lc;

  assign init_busy = init_q;
  assign in_ready  = !init_q && !pend;
  assign in_fire   = in_valid && in_ready;
  assign tl        = in_fire && in_last;
  assign sc_fire   = sc_valid && sc_ready;
  assign idle_free = !scan_busy || (sc_fire && sc_last);
  assign swap      = (tl || pend) && idle_free;
  assign lc        = (in_l < 4'd4) ? 4'd4 : ((in_l > LMAX) ? LMAX : in_l);

  // per-pixel sideband
  logic [19:0]      pc_acc, pc_nxt, hold_pc;
  logic [CFG_W-1:0] hold_cfg;
  logic [3:0]       hold_l;
  logic [GW-1:0]    sc_gmask;  // (1 << (sc_l - 2)) - 1 = last group index

  assign pc_nxt = (in_fire && in_photon && (pc_acc != 20'hFFFFF)) ? pc_acc + 20'd1 : pc_acc;

  function automatic logic [GW-1:0] gmask_of(input logic [3:0] l);
    logic [GW:0] one;
    one = {{GW{1'b0}}, 1'b1} << (l - 4'd2);
    gmask_of = GW'(one - 1'b1);
  endfunction

  always_ff @(posedge clk) begin
    if (rst) begin
      init_q    <= 1'b1;
      init_cnt  <= '0;
      act       <= 1'b0;
      pend      <= 1'b0;
      pc_acc    <= '0;
      hold_pc   <= '0;
      hold_cfg  <= '0;
      hold_l    <= LMAX;
      sc_pc     <= '0;
      sc_cfg    <= '0;
      sc_l      <= LMAX;
      sc_gmask  <= GMAX;
    end else begin
      if (init_q) begin
        init_cnt <= init_cnt + 1'b1;
        if (init_cnt == GMAX) init_q <= 1'b0;
      end
      if (tl) begin
        pc_acc   <= '0;
        hold_pc  <= pc_nxt;
        hold_cfg <= in_cfg;
        hold_l   <= lc;
      end else begin
        pc_acc   <= pc_nxt;
      end
      if (swap) begin
        act      <= !act;
        pend     <= 1'b0;
        sc_pc    <= pend ? hold_pc  : pc_nxt;
        sc_cfg   <= pend ? hold_cfg : in_cfg;
        sc_l     <= pend ? hold_l   : lc;
        sc_gmask <= gmask_of(pend ? hold_l : lc);
      end else if (tl) begin
        pend     <= 1'b1;
      end
    end
  end

  // ---------------------------------------------------------------- active bank RMW pipeline
  logic             s1_v, s1_bk, s2_v, s2_bk;
  logic [AW-1:0]    s1_bin;
  logic [CNT_W-1:0] s2_ram, base;
  logic [2:0]       s1_sel;
  logic             w1_v, w1_bk, w2_v, w2_bk;
  logic [AW-1:0]    w1_bin, w2_bin;
  logic [CNT_W-1:0] w1_val, w2_val;
  logic             h1, h2, s2_sat;

  assign h1     = w1_v && (w1_bk == s2_bk) && (w1_bin == s2_bin);
  assign h2     = w2_v && (w2_bk == s2_bk) && (w2_bin == s2_bin);
  assign base   = h1 ? w1_val : (h2 ? w2_val : s2_ram);
  assign s2_sat = (base == CMAX);
  assign s2_new = s2_sat ? CMAX : base + 1'b1;
  assign s1_sel = {s1_bk, s1_bin[1:0]};

  always_ff @(posedge clk) begin
    if (rst) begin
      s1_v <= 1'b0; s2_v <= 1'b0; w1_v <= 1'b0; w2_v <= 1'b0; sat_pulse <= 1'b0;
    end else begin
      s1_v      <= in_fire && in_photon;
      s2_v      <= s1_v;
      w1_v      <= s2_v;
      w2_v      <= w1_v;
      sat_pulse <= s2_v && s2_sat;
    end
    s1_bk  <= act;    s1_bin <= in_bin;
    s2_bk  <= s1_bk;  s2_bin <= s1_bin;  s2_ram <= rd_all[32'(s1_sel)*CNT_W +: CNT_W];
    w1_bk  <= s2_bk;  w1_bin <= s2_bin;  w1_val <= s2_new;
    w2_bk  <= w1_bk;  w2_bin <= w1_bin;  w2_val <= w1_val;
  end

  // ---------------------------------------------------------------- idle bank scan + clear
  logic          iss_done, issue, drain_ok, iss_last;
  logic          rd_v, rd_first, rd_last;
  logic [DW-1:0] rd_idle;
  logic [1:0]    fcnt, wp, rp;
  logic [FW-1:0] fq0, fq1, fq2, fhead;

  assign drain_ok = !(s1_v && (s1_bk != act)) && !(s2_v && (s2_bk != act));
  assign iss_last = (iss_addr == sc_gmask);
  // FIFO space: entries after this cycle (without pop) + this issue must fit in 3.
  assign issue    = scan_busy && !iss_done && drain_ok && ((3'(fcnt) + 3'(rd_v)) <= 3'd2);
  assign rd_idle  = act ? rd_all[4*CNT_W-1:0] : rd_all[8*CNT_W-1:4*CNT_W];
  assign fhead    = (rp == 2'd0) ? fq0 : ((rp == 2'd1) ? fq1 : fq2);
  assign sc_valid = (fcnt != 2'd0);
  assign sc_data  = fhead[DW-1:0];
  assign sc_first = fhead[DW];
  assign sc_last  = fhead[DW+1];

  function automatic logic [1:0] inc3(input logic [1:0] p);
    inc3 = (p == 2'd2) ? 2'd0 : p + 2'd1;
  endfunction

  always_ff @(posedge clk) begin
    if (rst) begin
      scan_busy <= 1'b0;
      iss_done  <= 1'b1;
      iss_addr  <= '0;
      rd_v      <= 1'b0;
      fcnt      <= 2'd0;
      wp        <= 2'd0;
      rp        <= 2'd0;
    end else begin
      if (swap) begin
        scan_busy <= 1'b1;
        iss_done  <= 1'b0;
        iss_addr  <= '0;
      end else begin
        if (sc_fire && sc_last) scan_busy <= 1'b0;
        if (issue) begin
          iss_addr <= iss_addr + 1'b1;
          if (iss_last) iss_done <= 1'b1;
        end
      end
      rd_v <= issue;
      if (rd_v) wp <= inc3(wp);
      if (sc_fire) rp <= inc3(rp);
      fcnt <= fcnt + 2'(rd_v) - 2'(sc_fire);
    end
    rd_addr  <= iss_addr;
    rd_first <= (iss_addr == '0);
    rd_last  <= iss_last;
    if (rd_v && wp == 2'd0) fq0 <= {rd_last, rd_first, rd_idle};
    if (rd_v && wp == 2'd1) fq1 <= {rd_last, rd_first, rd_idle};
    if (rd_v && wp == 2'd2) fq2 <= {rd_last, rd_first, rd_idle};
  end

  // ---------------------------------------------------------------- port roles (muxing: g_bank above)
  assign rmw[0] = s2_v && !s2_bk;
  assign rmw[1] = s2_v &&  s2_bk;
  assign clr[0] = rd_v &&  act;      // bank 0 idle
  assign clr[1] = rd_v && !act;      // bank 1 idle

`ifdef SIM_ASSERT
  always @(posedge clk) begin
    if (!rst) begin
      assert (!(rmw[0] && clr[0])) else $error("hist_unit4: RMW/clear collision on bank 0");
      assert (!(rmw[1] && clr[1])) else $error("hist_unit4: RMW/clear collision on bank 1");
      assert (!(fcnt == 2'd3 && rd_v && !sc_fire)) else $error("hist_unit4: scan FIFO overflow");
      assert (!(init_q && (s1_v || rd_v || scan_busy))) else $error("hist_unit4: activity during init");
    end
  end
`endif

`ifdef FORMAL
  // formal-only checker + inductive invariants (formal/hist_unit4_fv.svh; formal/hist_conservation.sby, task kind4)
`include "hist_unit4_fv.svh"
`endif
endmodule
