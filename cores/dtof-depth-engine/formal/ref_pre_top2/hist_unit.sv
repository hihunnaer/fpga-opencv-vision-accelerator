// hist_unit — ping-pong photon histogram (spec §5).
//
// Two banks of B_P x CNT_W counters. Each bank is a plain `mem` with exactly one synchronous read
// port (registered output, address presented combinationally = "registered address" in the RAM)
// and one write port. The address / data of both ports are role-muxed by the bank-select bit `act`:
//   active bank (act)  : 3-stage RMW  S0 issue read | S1 RAM data | S2 registered data, +1 sat, write
//   idle bank  (~act)  : scan read + clear-on-write one cycle after the read (H6)
// Forwarding (H1/H2/H4): S2 base = W1 if (W1.bank,bin)==(S2.bank,bin), else W2 likewise, else RAM.
// H5: the scan of a freshly retired bank issues its first read only when S1/S2 hold no photon of
//     that bank. H7: a swap only happens when the idle bank's scan + clear is complete (scan_busy=0).
// Back-pressure: in_ready = 0 only during the post-reset clear sweep and while a completed pixel
// waits for the swap (pend). The swap is taken in the same cycle as the TLAST beat when possible,
// so 1 beat/clk is sustained while scans keep up.
module hist_unit #(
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
  output logic [CNT_W-1:0]   sc_data,
  output logic               sc_first,
  output logic               sc_last,
  output logic [19:0]        sc_pc,
  output logic [CFG_W-1:0]   sc_cfg,
  output logic [3:0]         sc_l,
  output logic               sat_pulse,
  output logic               init_busy
);
  localparam int B_P = 1 << LOG2B_P;
  localparam int AW  = LOG2B_P;
  localparam int FW  = CNT_W + 2;               // scan FIFO entry {last, first, data}
  localparam logic [CNT_W-1:0] CMAX = {CNT_W{1'b1}};
  localparam logic [AW-1:0]    AMAX = {AW{1'b1}};
  localparam logic [3:0]       LMAX = 4'(LOG2B_P);

  // ---------------------------------------------------------------- memories
  logic [CNT_W-1:0] mem0 [0:B_P-1];
  logic [CNT_W-1:0] mem1 [0:B_P-1];
  logic [AW-1:0]    ra0, ra1, wa0, wa1;
  logic [CNT_W-1:0] rd0, rd1, wd0, wd1;
  logic             we0, we1;

  always_ff @(posedge clk) begin
    if (we0) mem0[wa0] <= wd0;
    rd0 <= mem0[ra0];
  end
  always_ff @(posedge clk) begin
    if (we1) mem1[wa1] <= wd1;
    rd1 <= mem1[ra1];
  end

  // ---------------------------------------------------------------- control state
  logic          init_q;
  logic [AW-1:0] init_cnt;
  logic          act;          // active (accumulating) bank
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
  logic [AW-1:0]    sc_mask;   // (1<<sc_l)-1

  assign pc_nxt = (in_fire && in_photon && (pc_acc != 20'hFFFFF)) ? pc_acc + 20'd1 : pc_acc;

  function automatic logic [AW-1:0] mask_of(input logic [3:0] l);
    logic [AW:0] one;
    one = {{AW{1'b0}}, 1'b1} << l;
    mask_of = AW'(one - 1'b1);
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
      sc_mask   <= AMAX;
    end else begin
      if (init_q) begin
        init_cnt <= init_cnt + 1'b1;
        if (init_cnt == AMAX) init_q <= 1'b0;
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
        act     <= !act;
        pend    <= 1'b0;
        sc_pc   <= pend ? hold_pc  : pc_nxt;
        sc_cfg  <= pend ? hold_cfg : in_cfg;
        sc_l    <= pend ? hold_l   : lc;
        sc_mask <= mask_of(pend ? hold_l : lc);
      end else if (tl) begin
        pend    <= 1'b1;
      end
    end
  end

  // ---------------------------------------------------------------- active bank RMW pipeline
  logic             s1_v, s1_bk, s2_v, s2_bk;
  logic [AW-1:0]    s1_bin, s2_bin;
  logic [CNT_W-1:0] s2_ram, base, s2_new;
  logic             w1_v, w1_bk, w2_v, w2_bk;
  logic [AW-1:0]    w1_bin, w2_bin;
  logic [CNT_W-1:0] w1_val, w2_val;
  logic             h1, h2, s2_sat;

  assign h1     = w1_v && (w1_bk == s2_bk) && (w1_bin == s2_bin);
  assign h2     = w2_v && (w2_bk == s2_bk) && (w2_bin == s2_bin);
  assign base   = h1 ? w1_val : (h2 ? w2_val : s2_ram);
  assign s2_sat = (base == CMAX);
  assign s2_new = s2_sat ? CMAX : base + 1'b1;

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
    s2_bk  <= s1_bk;  s2_bin <= s1_bin;  s2_ram <= s1_bk ? rd1 : rd0;
    w1_bk  <= s2_bk;  w1_bin <= s2_bin;  w1_val <= s2_new;
    w2_bk  <= w1_bk;  w2_bin <= w1_bin;  w2_val <= w1_val;
  end

  // ---------------------------------------------------------------- idle bank scan + clear
  logic          iss_done, issue, drain_ok, iss_last;
  logic [AW-1:0] iss_addr, rd_addr;
  logic          rd_v, rd_first, rd_last;
  logic [CNT_W-1:0] rd_idle;
  logic [1:0]    fcnt, wp, rp;
  logic [FW-1:0] fq0, fq1, fq2, fhead;

  assign drain_ok = !(s1_v && (s1_bk != act)) && !(s2_v && (s2_bk != act));
  assign iss_last = (iss_addr == sc_mask);
  // FIFO space: entries after this cycle (without pop) + this issue must fit in 3.
  assign issue    = scan_busy && !iss_done && drain_ok && ((3'(fcnt) + 3'(rd_v)) <= 3'd2);
  assign rd_idle  = act ? rd0 : rd1;
  assign fhead    = (rp == 2'd0) ? fq0 : ((rp == 2'd1) ? fq1 : fq2);
  assign sc_valid = (fcnt != 2'd0);
  assign sc_data  = fhead[CNT_W-1:0];
  assign sc_first = fhead[CNT_W];
  assign sc_last  = fhead[CNT_W+1];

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

  // ---------------------------------------------------------------- port muxing
  logic rmw0, rmw1, clr0, clr1;
  assign rmw0 = s2_v && !s2_bk;
  assign rmw1 = s2_v &&  s2_bk;
  assign clr0 = rd_v &&  act;      // bank 0 idle
  assign clr1 = rd_v && !act;      // bank 1 idle

  assign ra0 = act ? iss_addr : in_bin;
  assign ra1 = act ? in_bin   : iss_addr;
  assign we0 = init_q || rmw0 || clr0;
  assign we1 = init_q || rmw1 || clr1;
  assign wa0 = init_q ? init_cnt : (rmw0 ? s2_bin : rd_addr);
  assign wa1 = init_q ? init_cnt : (rmw1 ? s2_bin : rd_addr);
  assign wd0 = (rmw0 && !init_q) ? s2_new : '0;
  assign wd1 = (rmw1 && !init_q) ? s2_new : '0;

`ifdef SIM_ASSERT
  // plain `always` (not always_ff): Icarus warns about $error inside always_ff
  always @(posedge clk) begin
    if (!rst) begin
      assert (!(rmw0 && clr0)) else $error("hist_unit: RMW/clear collision on bank 0");
      assert (!(rmw1 && clr1)) else $error("hist_unit: RMW/clear collision on bank 1");
      assert (!(fcnt == 2'd3 && rd_v && !sc_fire)) else $error("hist_unit: scan FIFO overflow");
      assert (!(init_q && (s1_v || rd_v || scan_busy))) else $error("hist_unit: activity during init");
    end
  end
`endif

`ifdef FORMAL
  // formal-only checker + inductive invariants (formal/hist_unit_fv.svh; see formal/*.sby)
`include "hist_unit_fv.svh"
`endif
endmodule
