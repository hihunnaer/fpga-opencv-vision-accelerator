// Formal top for the stream / bus protocol of rtl/dtof_top.sv (read with `read_verilog -sv -formal`;
// the RTL itself is read WITHOUT -formal, so the hist_unit checker formal/hist_unit_fv.svh is not
// pulled in here). Every dtof_top input is a free input of this module, constrained only by the
// assumptions below; all properties are about dtof_top *ports* (plus the shadow models built from
// port traffic). Yosys 0.33: immediate assert/assume/cover only; previous-cycle values are explicit
// p_* registers (see below) instead of $past.
//
// Assumptions (environment = AXI4-Stream sources/sinks, AXI4-Lite master):
//   A1 rst is high in the first cycle; it may be re-asserted at any time later (sync, active high).
//      With FV_RST_ONCE (bounded tasks only, for solver speed) rst stays low after cycle 0.
//   A2 s_axis_evt: no TVALID while rst; once TVALID && !TREADY, TVALID stays high and TDATA/TUSER/
//      TLAST are unchanged in the next cycle (unless rst)
//   A3 AXI-Lite master: no AWVALID/WVALID/ARVALID while rst; each VALID held until READY with a
//      stable payload (AWADDR / WDATA+WSTRB / ARADDR)
//   m_axis_depth_tready, m_axis_hist_tready, s_axil_bready, s_axil_rready: completely free
//
// Properties (group PROTO, all tasks incl. the unbounded `prove`):
//   S1 m_axis_depth: TVALID && !TREADY  ->  next cycle TVALID, TDATA/TUSER/TLAST unchanged
//   S2 m_axis_hist : TVALID && !TREADY  ->  next cycle TVALID, TDATA/TLAST unchanged
//   S3 the cycle after rst: no TVALID on m_axis_depth / m_axis_hist, no BVALID / RVALID,
//      s_axis_evt TREADY = 0 (post-reset clear sweep, spec §7)
//   L1 BVALID && !BREADY -> BVALID next cycle; BRESP == OKAY whenever BVALID
//   L2 RVALID && !RREADY -> RVALID next cycle, RDATA unchanged; RRESP == OKAY whenever RVALID
//   L3 no B without a request: BVALID only while exactly one AW and one W are accepted and not
//      yet answered; never more than one AW / one W / one AR outstanding
//   L4 no R without a request: RVALID <-> exactly one accepted, unanswered AR
//   L5 ready behaviour of axil_regs: AWREADY/WREADY low while BVALID or while the AW / W of the
//      pending write is already held; ARREADY == !RVALID; a write whose AW and W are both held is
//      answered (BVALID) in the next cycle
//   (FV_NO_DSTAB, task bmc_deep only: the TDATA/RDATA equality terms of S1/S2/L2 are left out)
// Properties (group FRAMING, `ifdef FV_FRAMING`; bmc*, and unbounded in prove_framing):
//   F1 m_axis_depth: TVALID only while a completed (TLAST accepted), not yet emitted input pixel
//      exists; at most OD+2 such pixels; the n-th depth beat only after the n-th pixel completed
//   F2 depth TUSER of the n-th beat == TUSER on the first beat of the n-th input pixel (§3.2)
//   F3 depth TLAST of the n-th beat == (column == W_eff-1) of the n-th input pixel, column/W_eff
//      from a reference model of §3.2 incl. the shadowed W register (§2: staging written by
//      AXI-Lite, active loaded on an accepted SOF first beat)
//   F4 m_axis_hist TLAST exactly on every 16th beat (B = 16)
//   (F1-F3 track one arbitrary pixel ordinal f_t = anyconst, so every beat is covered.)
// Covers: a depth beat, two depth beats, depth beats with TLAST and TUSER, a debug-hist beat, a
// complete debug-hist burst (TLAST beat), a register read response, a write response.
//
// PROTO is checked bounded and unbounded (prove, k-induction). FRAMING is checked bounded (bmc,
// bmc_abc) and unbounded (prove_framing, k-induction, k=24) with the strengthening invariants of
// group FINV (`ifdef FV_FINV`), which tie the reference model and the tracked pixel to every
// stall-able hist_unit / peak_unit stage (fixed-latency stages are covered by k). The only
// RTL-internal facts used are the invariants of groups INV (output/debug FIFO pointers, axil_regs
// AW/W holding flags) and FINV: their wires are left undriven here and connected to the flattened
// RTL nets by `connect -set` in formal/dtof_streams.sby; they are asserted as well, so nothing is
// assumed about the RTL.
//
// Data-path abstraction (formal/dtof_streams.sby, `cutpoint`): histogram counts, the CNT_SAT
// pulse, the depth/valid/conf results, the AXI read-data mux and the data-only config fields are
// replaced by free inputs. This is an over-approximation (every RTL trace is still a trace of the
// abstract model), so a PASS of a safety property holds for the RTL; data values themselves are
// covered by the Verilator bit-exact regression and the hist_unit conservation proof.
module dtof_streams_fv #(
  parameter int LOG2B_P    = 4,
  parameter int OFIFO_LOG2 = 3,
  parameter int COATES_P   = 0,
  parameter int FOURIER_P  = 0,
  parameter int BPC_P      = 1,     // stretch 3 (spec §4.T / §5.T): 4 bins/clk scan (tasks *_x4)
  parameter int TOP2_P     = 0      // stretch 3: top-2 peak search (tasks *_x4 / *_t2), group TOP2 below
) (
  input  logic        clk,
  input  logic        rst,
  input  logic        s_axil_awvalid,
  input  logic [7:0]  s_axil_awaddr,
  input  logic        s_axil_wvalid,
  input  logic [31:0] s_axil_wdata,
  input  logic [3:0]  s_axil_wstrb,
  input  logic        s_axil_bready,
  input  logic        s_axil_arvalid,
  input  logic [7:0]  s_axil_araddr,
  input  logic        s_axil_rready,
  input  logic [15:0] s_axis_evt_tdata,
  input  logic        s_axis_evt_tuser,
  input  logic        s_axis_evt_tlast,
  input  logic        s_axis_evt_tvalid,
  input  logic        m_axis_depth_tready,
  input  logic        m_axis_hist_tready
);
  localparam int OD = 1 << OFIFO_LOG2;
  localparam int B  = 1 << LOG2B_P;
  // stretch 3: peak_unit4 path (BPC_P = 4 or TOP2_P = 1); its output FIFO has 2^OLF words (doubled with
  // TOP2_P: two words per pixel). OLF = OFIFO_LOG2 / ODF = OD on the default path.
  localparam bit NEWPK = (BPC_P != 1) || (TOP2_P != 0);
  localparam int OLF   = OFIFO_LOG2 + ((TOP2_P != 0) ? 1 : 0);
  localparam int ODF   = 1 << OLF;

  logic        s_axil_awready, s_axil_wready, s_axil_bvalid, s_axil_arready, s_axil_rvalid;
  logic [1:0]  s_axil_bresp, s_axil_rresp;
  logic [31:0] s_axil_rdata;
  logic        s_axis_evt_tready;
  logic [31:0] m_axis_depth_tdata;
  logic        m_axis_depth_tuser, m_axis_depth_tlast, m_axis_depth_tvalid;
  logic [15:0] m_axis_hist_tdata;
  logic        m_axis_hist_tlast, m_axis_hist_tvalid;

  // COATES_P = 0 (default): the protocol proofs cover the engine without the optional Coates unit
  // (spec §1, §4.2a); task prove_coates re-runs the PROTO + INV k-induction with COATES_P = 1.
  // FOURIER_P = 1 (tasks *_f / prove_fourier): fourier_unit present (first-beat gate on s_axis_evt,
  // depth stream merged with its result FIFO); group FOURIER below.
  dtof_top #(.LOG2B_P(LOG2B_P), .OFIFO_LOG2(OFIFO_LOG2), .COATES_P(COATES_P), .FOURIER_P(FOURIER_P),
             .BPC_P(BPC_P), .TOP2_P(TOP2_P)) dut (
    .clk(clk), .rst(rst),
    .s_axil_awvalid(s_axil_awvalid), .s_axil_awready(s_axil_awready), .s_axil_awaddr(s_axil_awaddr),
    .s_axil_wvalid(s_axil_wvalid), .s_axil_wready(s_axil_wready), .s_axil_wdata(s_axil_wdata),
    .s_axil_wstrb(s_axil_wstrb),
    .s_axil_bvalid(s_axil_bvalid), .s_axil_bready(s_axil_bready), .s_axil_bresp(s_axil_bresp),
    .s_axil_arvalid(s_axil_arvalid), .s_axil_arready(s_axil_arready), .s_axil_araddr(s_axil_araddr),
    .s_axil_rvalid(s_axil_rvalid), .s_axil_rready(s_axil_rready), .s_axil_rdata(s_axil_rdata),
    .s_axil_rresp(s_axil_rresp),
    .s_axis_evt_tdata(s_axis_evt_tdata), .s_axis_evt_tuser(s_axis_evt_tuser),
    .s_axis_evt_tlast(s_axis_evt_tlast), .s_axis_evt_tvalid(s_axis_evt_tvalid),
    .s_axis_evt_tready(s_axis_evt_tready),
    .m_axis_depth_tdata(m_axis_depth_tdata), .m_axis_depth_tuser(m_axis_depth_tuser),
    .m_axis_depth_tlast(m_axis_depth_tlast), .m_axis_depth_tvalid(m_axis_depth_tvalid),
    .m_axis_depth_tready(m_axis_depth_tready),
    .m_axis_hist_tdata(m_axis_hist_tdata), .m_axis_hist_tlast(m_axis_hist_tlast),
    .m_axis_hist_tvalid(m_axis_hist_tvalid), .m_axis_hist_tready(m_axis_hist_tready)
  );

  logic f_past_valid = 1'b0;
  always @(posedge clk) f_past_valid <= 1'b1;

  // handshakes
  logic evt_hs, dep_hs, hst_hs, aw_hs, w_hs, b_hs, ar_hs, r_hs;
  assign evt_hs = s_axis_evt_tvalid && s_axis_evt_tready;
  assign dep_hs = m_axis_depth_tvalid && m_axis_depth_tready;
  assign hst_hs = m_axis_hist_tvalid && m_axis_hist_tready;
  assign aw_hs  = s_axil_awvalid && s_axil_awready;
  assign w_hs   = s_axil_wvalid && s_axil_wready;
  assign b_hs   = s_axil_bvalid && s_axil_bready;
  assign ar_hs  = s_axil_arvalid && s_axil_arready;
  assign r_hs   = s_axil_rvalid && s_axil_rready;

  // ================================================================ assumptions
  always @(*) begin
    if (!f_past_valid) assume (rst);                                        // A1
`ifdef FV_RST_ONCE
    if (f_past_valid) assume (!rst);                                        // A1' (bmc only)
`endif
    if (rst) begin                                                          // A2/A3: reset
      assume (!s_axis_evt_tvalid);
      assume (!s_axil_awvalid);
      assume (!s_axil_wvalid);
      assume (!s_axil_arvalid);
    end
  end

  // ================================================================ AXI-Lite shadow (ports only)
  // f_aw / f_w : an AW / W was accepted and its B has not been accepted yet (0/1; a second one
  //              while set is flagged by L3); f_ar : an AR was accepted, its R not yet accepted.
  logic f_aw, f_w, f_ar;
  logic f_aw_ovf, f_w_ovf, f_ar_ovf;     // a second request while one is outstanding
  always @(posedge clk) begin
    if (rst) begin
      f_aw <= 1'b0; f_w <= 1'b0; f_ar <= 1'b0;
      f_aw_ovf <= 1'b0; f_w_ovf <= 1'b0; f_ar_ovf <= 1'b0;
    end else begin
      if (aw_hs) begin f_aw <= 1'b1; if (f_aw) f_aw_ovf <= 1'b1; end
      if (w_hs)  begin f_w  <= 1'b1; if (f_w)  f_w_ovf  <= 1'b1; end
      if (b_hs)  begin f_aw <= 1'b0; f_w <= 1'b0; end
      if (ar_hs) begin f_ar <= 1'b1; if (f_ar) f_ar_ovf <= 1'b1; end
      if (r_hs)  f_ar <= 1'b0;
    end
  end

  // Previous-cycle copies (explicit registers instead of $past: Yosys 0.33 `formalff -setundef`
  // hits an internal assertion on nested `if`s with $past inside clocked formal blocks). All
  // temporal properties below are written in always @(*) on these copies.
  logic        p_rst = 1'b1;
  logic        p_evt_stall, p_aw_stall, p_w_stall, p_ar_stall;
  logic [15:0] p_evt_tdata;
  logic        p_evt_tuser, p_evt_tlast;
  logic [7:0]  p_awaddr, p_araddr;
  logic [31:0] p_wdata;
  logic [3:0]  p_wstrb;
  logic        p_dep_stall, p_hst_stall, p_b_stall, p_r_stall, p_wr_due;
  logic [31:0] p_dep_tdata, p_rdata;
  logic        p_dep_tuser, p_dep_tlast;
  logic [15:0] p_hst_tdata;
  logic        p_hst_tlast;
  always @(posedge clk) begin
    p_rst       <= rst;
    p_evt_stall <= s_axis_evt_tvalid && !s_axis_evt_tready;
    p_evt_tdata <= s_axis_evt_tdata;
    p_evt_tuser <= s_axis_evt_tuser;
    p_evt_tlast <= s_axis_evt_tlast;
    p_aw_stall  <= s_axil_awvalid && !s_axil_awready;
    p_awaddr    <= s_axil_awaddr;
    p_w_stall   <= s_axil_wvalid && !s_axil_wready;
    p_wdata     <= s_axil_wdata;
    p_wstrb     <= s_axil_wstrb;
    p_ar_stall  <= s_axil_arvalid && !s_axil_arready;
    p_araddr    <= s_axil_araddr;
    p_dep_stall <= m_axis_depth_tvalid && !m_axis_depth_tready;
    p_dep_tdata <= m_axis_depth_tdata;
    p_dep_tuser <= m_axis_depth_tuser;
    p_dep_tlast <= m_axis_depth_tlast;
    p_hst_stall <= m_axis_hist_tvalid && !m_axis_hist_tready;
    p_hst_tdata <= m_axis_hist_tdata;
    p_hst_tlast <= m_axis_hist_tlast;
    p_b_stall   <= s_axil_bvalid && !s_axil_bready;
    p_r_stall   <= s_axil_rvalid && !s_axil_rready;
    p_rdata     <= s_axil_rdata;
    p_wr_due    <= f_aw && f_w && !s_axil_bvalid;
  end

  logic f_ok;            // previous and current cycle both out of reset
  assign f_ok = f_past_valid && !p_rst && !rst;
  always @(*) begin
    if (f_ok && p_evt_stall) begin                                          // A2
      assume (s_axis_evt_tvalid);
      assume (s_axis_evt_tdata == p_evt_tdata);
      assume (s_axis_evt_tuser == p_evt_tuser);
      assume (s_axis_evt_tlast == p_evt_tlast);
    end
    if (f_ok && p_aw_stall) begin                                           // A3
      assume (s_axil_awvalid);
      assume (s_axil_awaddr == p_awaddr);
    end
    if (f_ok && p_w_stall) begin
      assume (s_axil_wvalid);
      assume (s_axil_wdata == p_wdata);
      assume (s_axil_wstrb == p_wstrb);
    end
    if (f_ok && p_ar_stall) begin
      assume (s_axil_arvalid);
      assume (s_axil_araddr == p_araddr);
    end
  end

  // ================================================================ PROTO assertions
  always @(*) begin
    if (f_past_valid && !rst) begin
      // L1/L2 response codes
      if (s_axil_bvalid) assert (s_axil_bresp == 2'b00);
      if (s_axil_rvalid) assert (s_axil_rresp == 2'b00);
      // L3: at most one outstanding AW / W / AR, B only with a full request
      assert (!f_aw_ovf && !f_w_ovf && !f_ar_ovf);
      if (s_axil_bvalid) assert (f_aw && f_w);
      // L4
      assert (s_axil_rvalid == f_ar);
      // L5 ready behaviour
      assert (s_axil_arready == !s_axil_rvalid);
      if (s_axil_bvalid) assert (!s_axil_awready && !s_axil_wready);
      if (!s_axil_bvalid) begin
        assert (s_axil_awready == !f_aw);
        assert (s_axil_wready  == !f_w);
      end
    end
  end

  // properties about the transition prev -> now; `!p_rst` only (a reset asserted *now* acts at
  // the next edge, so the outputs of this cycle must still follow the rules)
  logic f_pok;
  assign f_pok = f_past_valid && !p_rst;
  always @(*) begin
    if (f_pok && p_dep_stall) begin                                         // S1
      assert (m_axis_depth_tvalid);
`ifndef FV_NO_DSTAB
      assert (m_axis_depth_tdata == p_dep_tdata);
`endif
      assert (m_axis_depth_tuser == p_dep_tuser);
      assert (m_axis_depth_tlast == p_dep_tlast);
    end
    if (f_pok && p_hst_stall) begin                                         // S2
      assert (m_axis_hist_tvalid);
`ifndef FV_NO_DSTAB
      assert (m_axis_hist_tdata == p_hst_tdata);
`endif
      assert (m_axis_hist_tlast == p_hst_tlast);
    end
    if (f_pok && p_b_stall) assert (s_axil_bvalid);                         // L1
    if (f_pok && p_r_stall) begin                                           // L2
      assert (s_axil_rvalid);
`ifndef FV_NO_DSTAB
      assert (s_axil_rdata == p_rdata);
`endif
    end
    if (f_pok && p_wr_due) assert (s_axil_bvalid);                          // L5
    if (f_past_valid && p_rst) begin                                        // S3
      assert (!m_axis_depth_tvalid);
      assert (!m_axis_hist_tvalid);
      assert (!s_axil_bvalid);
      assert (!s_axil_rvalid);
      assert (!s_axis_evt_tready);
    end
  end

`ifdef FV_INV
  // ================================================================ INV (RTL-internal, asserted)
  // Undriven here; `connect -set` in the .sby ties them to dut.u_peak.u_{o,h}fifo.{wp,rp,cnt} and
  // dut.u_regs.{aw,w}_have.
  // dtof_fifo: cnt <= D and wp - rp == cnt (mod D). Needed only to make S1/S2 inductive (an
  // unreachable cnt/pointer mismatch would let a push overwrite the head entry).
  logic [OLF-1:0]        f_inv_of_wp, f_inv_of_rp;
  logic [OLF:0]          f_inv_of_cnt;
  logic                  f_inv_hf_wp, f_inv_hf_rp;
  logic [1:0]            f_inv_hf_cnt;
  // axil_regs: the AW/W holding flags are clear while B is pending (needed for L5: otherwise an
  // unreachable "BVALID with AW held" state survives any k while BREADY stays low)
  logic                  f_inv_aw_have, f_inv_w_have;
  // FOURIER_P = 1: the depth word also waits for the head of the Fourier result FIFO (f_inv_rf_cnt,
  // tied by connect -set in the fourier tasks; constant 1 otherwise)
  logic [4:0]            f_inv_rf_cnt;
  logic                  f_rf_nonempty;
  generate
    if (FOURIER_P != 0) begin : g_inv_f
      assign f_rf_nonempty = (f_inv_rf_cnt != 5'd0);
    end else begin : g_inv_nf
      assign f_rf_nonempty = 1'b1;
      assign f_inv_rf_cnt  = 5'd1;
    end
  endgenerate
  logic [OLF-1:0]        f_of_diff;
  logic                  f_hf_diff;
  assign f_of_diff = f_inv_of_wp - f_inv_of_rp;
  assign f_hf_diff = f_inv_hf_wp ^ f_inv_hf_rp;
  always @(*) begin
    if (f_past_valid && !rst) begin
      assert (f_inv_of_cnt <= (OLF+1)'(ODF));
      assert (f_of_diff == f_inv_of_cnt[OLF-1:0]);
      assert (m_axis_depth_tvalid == ((f_inv_of_cnt != '0) && f_rf_nonempty));
      if (!NEWPK) begin               // peak_unit's debug FIFO (peak_unit4: a serialiser register instead)
        assert (f_inv_hf_cnt <= 2'd2);
        assert (f_hf_diff == f_inv_hf_cnt[0]);
        assert (m_axis_hist_tvalid == (f_inv_hf_cnt != '0));
      end
      if (s_axil_bvalid) assert (!f_inv_aw_have && !f_inv_w_have);
    end
  end
`endif

`ifdef FV_FRAMING
  // ================================================================ FRAMING reference model
  // Shadowed W register (spec §2): staging written when the write is performed (the cycle in
  // which AW and W are both held and no B is pending -> B rises next cycle, checked by L5).
  function automatic logic [31:0] f_merge(input logic [31:0] old, input logic [31:0] nw,
                                          input logic [3:0] s);
    logic [31:0] m;
    m = {{8{s[3]}}, {8{s[2]}}, {8{s[1]}}, {8{s[0]}}};
    f_merge = (old & ~m) | (nw & m);
  endfunction

  logic [7:0]  f_wa;
  logic [31:0] f_wd;
  logic [3:0]  f_ws;
  logic [11:0] f_stg_w, f_act_wm1, f_stg_wm1, f_wnew;
  logic        f_do_wr;
  assign f_do_wr   = f_aw && f_w && !s_axil_bvalid;
  assign f_wnew    = 12'(f_merge({20'd0, f_stg_w}, f_wd, f_ws));
  assign f_stg_wm1 = (f_stg_w == 12'd0) ? 12'd0 : f_stg_w - 12'd1;

  // input pixel tracking (spec §3.1/§3.2)
  logic        f_first, f_psof, f_peol;
  logic [11:0] f_col_nxt, f_ccol, f_cwm1;
  // Tracked pixel (F1-F3): instead of a queue of all in-flight pixels, one arbitrary pixel
  // ordinal f_t (anyconst) is recorded when its TLAST beat is accepted and checked when the
  // f_t-th depth beat is presented. Since f_t is universally quantified, every beat is checked.
  // Ordinals are 8 bit and wrap in unbounded runs; all checks use differences (f_t - f_out_n,
  // f_in_n - f_out_n <= OD+2), and the record is re-taken each time f_in_n == f_t, so the
  // recorded values always belong to the in-flight pixel with that ordinal.
  (* anyconst *) logic [7:0] f_t;
  logic [7:0]  f_in_n, f_out_n, f_pend;
  logic [3:0]  f_hidx;
  logic        f_rec, f_rec_sof, f_rec_eol;  // tracked pixel recorded / its SOF, EOL
  logic        f_sof_now, f_tsof, f_teol;
  logic [11:0] f_pcol, f_tcol;          // column latched at the first beat / of the TLAST beat
  assign f_sof_now = f_first && s_axis_evt_tuser;
  assign f_ccol    = f_sof_now ? 12'd0 : f_col_nxt;
  assign f_cwm1    = f_sof_now ? f_stg_wm1 : f_act_wm1;
  // values of the pixel whose TLAST beat is on the bus (single-beat pixel: from this beat)
  assign f_tsof    = f_first ? s_axis_evt_tuser : f_psof;
  assign f_teol    = f_first ? (f_ccol == f_cwm1) : f_peol;
  assign f_tcol    = f_first ? f_ccol : f_pcol;
  assign f_pend    = f_in_n - f_out_n;
  // TOP2 (TOP2_P = 1): shadowed CTRL.bit2 like W (staging written by AXI-Lite, active loaded at an accepted
  // SOF first beat); a pixel's top-2 flag is the value active for its first beat, recorded per pixel ordinal
  // in f_t2q (32 entries > the ODF + 2 pixels that can be pending). The classification of the depth beats
  // comes from this model only, never from the DUT's TDATA: a pixel with the flag emits exactly two words
  // (f_half = 0: its first word, f_half = 1: its second word), one without it one word; f_out_n counts
  // pixels whose last word has been taken. The DUT's marker bit TDATA[30] is then asserted equal to f_half (T1).
  logic        f_stg_t2, f_act_t2, f_pt2, f_tt2, f_rec_t2, f_half, f_sec_now, f_two;
  logic [31:0] f_t2q;
  assign f_tt2     = (TOP2_P != 0) && (f_first ? (f_sof_now ? f_stg_t2 : f_act_t2) : f_pt2);
  assign f_sec_now = (TOP2_P != 0) && f_half;
  assign f_two     = (TOP2_P != 0) && f_t2q[f_out_n[4:0]];       // the pixel being output has two words

  always @(posedge clk) begin
    if (aw_hs) f_wa <= s_axil_awaddr;
    if (w_hs) begin f_wd <= s_axil_wdata; f_ws <= s_axil_wstrb; end
    if (rst) begin
      f_stg_w   <= 12'd32;
      f_act_wm1 <= 12'd31;
      f_first   <= 1'b1;
      f_col_nxt <= 12'd0;
      f_psof    <= 1'b0;
      f_peol    <= 1'b0;
      f_in_n    <= 8'd0;
      f_out_n   <= 8'd0;
      f_hidx    <= 4'd0;
      f_rec     <= 1'b0;
      f_stg_t2  <= 1'b0;
      f_act_t2  <= 1'b0;
      f_half    <= 1'b0;
    end else begin
      if (f_do_wr && {f_wa[7:2], 2'b00} == 8'h08) f_stg_w <= f_wnew;
      if (f_do_wr && {f_wa[7:2], 2'b00} == 8'h30 && f_ws[0]) f_stg_t2 <= f_wd[2];
      if (evt_hs) begin
        f_first <= s_axis_evt_tlast;
        if (f_first) begin
          f_psof <= s_axis_evt_tuser;
          f_peol <= (f_ccol == f_cwm1);
          f_pcol <= f_ccol;
          f_pt2  <= f_tt2;
          if (s_axis_evt_tuser) begin
            f_act_wm1 <= f_stg_wm1;
            f_act_t2  <= f_stg_t2;
          end
        end
        if (s_axis_evt_tlast) begin
          if (f_in_n == f_t) begin
            f_rec     <= 1'b1;
            f_rec_sof <= f_tsof;
            f_rec_eol <= f_teol;
            f_rec_t2  <= f_tt2;
          end
          f_t2q[f_in_n[4:0]] <= f_tt2;
          f_in_n      <= f_in_n + 8'd1;
          f_col_nxt   <= f_teol ? 12'd0 : f_tcol + 12'd1;
        end
      end
      if (dep_hs) begin
        if (!f_half && f_two) f_half <= 1'b1;                // first of two words taken
        else begin f_half <= 1'b0; f_out_n <= f_out_n + 8'd1; end   // the pixel's last word taken
      end
      if (hst_hs) f_hidx  <= f_hidx + 4'd1;
    end
  end

  always @(*) begin
    if (f_past_valid && !rst) begin
      assert (f_pend <= 8'(ODF + 2));                                       // F1
      if (m_axis_depth_tvalid) assert (f_pend != 8'd0);                     // F1
      if (m_axis_depth_tvalid && f_out_n == f_t) begin
        assert (f_rec);                                                     // F1
        if (!f_sec_now) begin
          assert (m_axis_depth_tuser == f_rec_sof);                         // F2
          assert (m_axis_depth_tlast == (f_rec_eol && !((TOP2_P != 0) && f_rec_t2)));   // F3 (T2: TLAST moves)
        end else begin
          assert (!m_axis_depth_tuser);                                     // T2 no TUSER on a second word
          assert (m_axis_depth_tlast == f_rec_eol);                         // T3 TLAST on the pixel's last word
        end
        if (TOP2_P != 0) assert (f_two == f_rec_t2);                        // model consistency
      end
      if (TOP2_P != 0) begin
        if (f_half) assert (f_two);                                         // model consistency
        if (m_axis_depth_tvalid) assert (m_axis_depth_tdata[30] == f_half); // T1 DUT marker == model
      end
      if (m_axis_hist_tvalid) assert (m_axis_hist_tlast == (f_hidx == 4'(B - 1)));   // F4
    end
  end

`ifdef FV_FINV
  // ================================================================ FINV (RTL-internal, asserted)
  // Strengthening invariants that make FRAMING (F1-F4) k-inductive (task prove_framing). Like INV,
  // the f_c_* wires are left undriven here and tied to RTL nets by `connect -set` in the .sby; every
  // line below is asserted, nothing about the RTL is assumed. Pixel bookkeeping (ordinals relative
  // to the next depth beat f_out_n): oldest first, a pixel is in the output FIFO (of_cnt entries),
  // the peak back end / FIR / front end (used_q counts everything from the first scan beat to the
  // depth pop), the hist_unit scan not yet started by peak_unit (scan_busy && !fe_busy), or the
  // hist_unit pending slot (pend). The fixed-latency FIR / back-end stages (never stalled) need no
  // invariant: k > their latency.
  localparam int C_SOF = 0, C_EOL = 1, C_DBG = 2;   // in f_c_*_cfg (= cfg bits 101..103)
  // dtof_top / axil_regs
  (* keep *) logic        f_c_first_q, f_c_sof_q;
  (* keep *) logic [11:0] f_c_col_q, f_c_col_nxt_q, f_c_stg_w, f_c_act_wm1, f_c_dec_wm1;
  (* keep *) logic [7:0]  f_c_aw_q;
  (* keep *) logic [31:0] f_c_wd_q;
  (* keep *) logic [3:0]  f_c_ws_q;
  // hist_unit
  (* keep *) logic         f_c_pend, f_c_scan_busy, f_c_iss_done, f_c_rd_v, f_c_rd_first, f_c_rd_last;
  (* keep *) logic [2:0]   f_c_hold_cfg, f_c_sc_cfg;     // cfg bits {dbg, eol, sof} (cfg[103:101])
  (* keep *) logic [LOG2B_P-1:0] f_c_iss_addr, f_c_rd_addr;
  (* keep *) logic [1:0]   f_c_fcnt, f_c_hrp, f_c_hwp;
  (* keep *) logic [17:0]  f_c_fq0, f_c_fq1, f_c_fq2;   // scan FIFO entries {last, first, count[15:0]}
  // peak_unit
  (* keep *) logic [OFIFO_LOG2:0] f_c_used;
  (* keep *) logic        f_c_fe_busy, f_c_pk_sof, f_c_pk_eol, f_c_a_sof, f_c_a_eol;
  (* keep *) logic [LOG2B_P:0] f_c_j;
  (* keep *) logic        f_c_v0, f_c_v1, f_c_v2, f_c_v3, f_c_v4;
  (* keep *) logic [LOG2B_P-1:0] f_c_i0, f_c_i1, f_c_i2, f_c_i3, f_c_i4;
  (* keep *) logic        f_c_b1, f_c_b2, f_c_b3, f_c_b4, f_c_b5, f_c_dv_run, f_c_dv_done;
  (* keep *) logic        f_c_b_sof, f_c_b_eol;
  (* keep *) logic [1:0]  f_c_fl_cnt;
  (* keep *) logic [LOG2B_P-1:0] f_c_sc_mask;
  (* keep *) logic [3:0]  f_c_hold_l;
  (* keep *) logic        f_c_l0, f_c_l1, f_c_l2, f_c_l3, f_c_l4, f_c_done5;
  (* keep *) logic [33:0] f_c_o_word;
  // output FIFO words mem[0..7] ({tlast, tuser, tdata}) and debug FIFO words mem[0..1] ({tlast,
  // tdata}); one wire per word (connect -set takes a single RTL name)
  (* keep *) logic [33:0] f_c_om0, f_c_om1, f_c_om2, f_c_om3, f_c_om4, f_c_om5, f_c_om6, f_c_om7;
  (* keep *) logic [16:0] f_c_hm0, f_c_hm1;
  // coates_unit (COATES_P = 1 only; the rtl is read with -DCOATES_FV_AUX, see coates_unit.sv)
  (* keep *) logic        f_cc_v1, f_cc_v2, f_cc_v3, f_cc_v3r, f_cc_v4, f_cc_v4b, f_cc_v5, f_cc_v6, f_cc_v7, f_cc_vo;
  (* keep *) logic [3:0]  f_cc_t1, f_cc_t2, f_cc_t3, f_cc_t3r, f_cc_t4, f_cc_t4b, f_cc_t5;  // {p, f, l, t}
  (* keep *) logic [1:0]  f_cc_t6, f_cc_t7, f_cc_to;                                       // {f, l}
  (* keep *) logic [11:0] f_cc_q1, f_cc_q2, f_cc_q3, f_cc_q3r, f_cc_q4, f_cc_q4b, f_cc_q5, f_cc_q6, f_cc_q7, f_cc_qo;
  (* keep *) logic [10:0] f_cc_in_cnt;
  (* keep *) logic        f_cc_in_tog, f_cc_out_tog, f_cc_slot_pend, f_cc_ofirst_pend, f_cc_dbg_q;
  logic [2*OD-1:0] f_c_om;             // {tlast, tuser} of word k at [2k+1:2k]
  logic [1:0]      f_c_hm;             // tlast of word k at [k]
  assign f_c_om = {f_c_om7[33:32], f_c_om6[33:32], f_c_om5[33:32], f_c_om4[33:32],
                   f_c_om3[33:32], f_c_om2[33:32], f_c_om1[33:32], f_c_om0[33:32]};
  assign f_c_hm = {f_c_hm1[16], f_c_hm0[16]};

  logic [7:0]  f_ot, f_o_wait, f_o_pend;
  logic        f_wait, f_infl, f_bin0_inflight;
  logic [LOG2B_P-1:0] f_fidx;          // beats of the current scan already taken by peak_unit
  logic [LOG2B_P:0]   f_iss;           // beats issued by the hist_unit scan engine
  logic [3:0]  f_hsum;
  assign f_ot     = f_t - f_out_n;                       // tracked pixel, relative ordinal
  assign f_infl   = f_ot < f_pend;
  // coates_unit (COATES_P = 1): input pixel in progress (1..B-1 beats taken) / not yet started by
  // peak_unit (its toggle differs from the output toggle)
  logic f_cc_inmid, f_cc_w2;
  assign f_cc_inmid = f_cc_in_cnt >= 11'd1 && f_cc_in_cnt <= 11'(B - 1);
  assign f_cc_w2    = f_cc_in_cnt != 11'd0 && f_cc_in_tog != f_cc_out_tog;
  generate
    if (COATES_P != 0) begin : g_wait_c
      assign f_wait = (f_c_scan_busy && !f_cc_inmid) || f_cc_w2;
    end else begin : g_wait
      assign f_wait = f_c_scan_busy && !f_c_fe_busy;
    end
  endgenerate
  assign f_o_wait = 8'(f_c_used);
  assign f_o_pend = 8'(f_c_used) + 8'(f_wait);
  assign f_bin0_inflight = (f_c_v0 && f_c_i0 == '0) || (f_c_v1 && f_c_i1 == '0)
                        || (f_c_v2 && f_c_i2 == '0) || (f_c_v3 && f_c_i3 == '0)
                        || (f_c_v4 && f_c_i4 == '0);
  logic f_be_occ;
  assign f_be_occ = f_c_b1 || f_c_b2 || f_c_dv_run || f_c_dv_done || f_c_b3 || f_c_b4 || f_c_b5;
  // beats of the current hist_unit scan taken by its consumer: peak_unit (COATES_P = 0) or
  // coates_unit (COATES_P = 1); f_pkidx: beats of peak_unit's current scan taken by peak_unit
  logic [LOG2B_P-1:0] f_pkidx;
  assign f_pkidx  = f_c_fe_busy ? LOG2B_P'(f_c_j + 1'b1) : '0;
  assign f_fidx   = (COATES_P != 0) ? (f_cc_inmid ? LOG2B_P'(f_cc_in_cnt) : '0) : f_pkidx;
  assign f_iss    = {1'b0, f_fidx} + (LOG2B_P+1)'(f_c_fcnt) + (LOG2B_P+1)'(f_c_rd_v);
  assign f_hsum   = f_hidx + 4'(f_inv_hf_cnt);

  function automatic logic [OFIFO_LOG2-1:0] f_slot(input logic [OFIFO_LOG2-1:0] rp, input int i);
    f_slot = rp + OFIFO_LOG2'(i);
  endfunction
  function automatic logic [17:0] f_fq_at(input logic [1:0] p, input logic [17:0] e0,
                                          input logic [17:0] e1, input logic [17:0] e2);
    f_fq_at = (p == 2'd0) ? e0 : ((p == 2'd1) ? e1 : e2);
  endfunction
  function automatic logic [1:0] f_inc3(input logic [1:0] p);
    f_inc3 = (p == 2'd2) ? 2'd0 : p + 2'd1;
  endfunction
  logic [17:0] f_fe0, f_fe1, f_fe2;
  assign f_fe0 = f_fq_at(f_c_hrp, f_c_fq0, f_c_fq1, f_c_fq2);
  assign f_fe1 = f_fq_at(f_inc3(f_c_hrp), f_c_fq0, f_c_fq1, f_c_fq2);
  assign f_fe2 = f_fq_at(f_inc3(f_inc3(f_c_hrp)), f_c_fq0, f_c_fq1, f_c_fq2);

  always @(*) begin
    if (f_past_valid && !rst) begin
      // ---- input side: reference model == RTL state
      assert (f_c_first_q == f_first);
      assert (f_c_col_nxt_q == f_col_nxt);
      if (!f_first) begin
        assert (f_c_col_q == f_pcol && f_c_sof_q == f_psof);
        assert (f_peol == (f_c_col_q == f_c_act_wm1));
      end
      assert (f_c_stg_w == f_stg_w && f_c_act_wm1 == f_act_wm1 && f_c_dec_wm1 == f_stg_wm1);
      if (!s_axil_bvalid && f_aw) assert (f_c_aw_q == f_wa);
      if (!s_axil_bvalid && f_w)  assert (f_c_wd_q == f_wd && f_c_ws_q == f_ws);
      // ---- pixel bookkeeping
      assert (f_pend == f_o_pend + 8'(f_c_pend));
      assert (f_inv_of_cnt <= f_c_used && f_c_used <= (OFIFO_LOG2+1)'(OD));
      if (f_infl) assert (f_rec);
      if (COATES_P == 0 && f_c_fe_busy) assert (f_c_scan_busy);
      if (COATES_P != 0 && f_cc_inmid) assert (f_c_scan_busy);
      for (int i = 0; i < OD; i++)
        if ((OFIFO_LOG2+1)'(i) < f_inv_of_cnt && f_ot == 8'(i))
            assert (f_c_om[2*f_slot(f_inv_of_rp, i)] == f_rec_sof
                    && f_c_om[2*f_slot(f_inv_of_rp, i) + 1] == f_rec_eol);
      if (f_c_used != '0 && f_ot == 8'(f_c_used) - 8'd1)
        assert (f_c_pk_sof == f_rec_sof && f_c_pk_eol == f_rec_eol);
      // a_* (argmax side band) holds the latest pixel whose bin 0 reached the argmax stage: the
      // newest pixel once captured, else the one before it
      if (f_c_used != '0 && f_c_j >= (LOG2B_P+1)'(3) && !f_bin0_inflight)
        assert (f_c_a_sof == f_c_pk_sof && f_c_a_eol == f_c_pk_eol);
      else if (f_c_used >= (OFIFO_LOG2+1)'(2) && f_ot == 8'(f_c_used) - 8'd2)
        assert (f_c_a_sof == f_rec_sof && f_c_a_eol == f_rec_eol);
      // every pixel in peak_unit is in exactly one place: FE (scan in progress), FE flush, end
      // token in FIR stage 0..4, done5 (argmax done), back end, output FIFO
      assert (f_c_used == (OFIFO_LOG2+1)'(f_c_fe_busy) + (OFIFO_LOG2+1)'(f_c_fl_cnt != 2'd0)
              + (OFIFO_LOG2+1)'(f_c_l0) + (OFIFO_LOG2+1)'(f_c_l1) + (OFIFO_LOG2+1)'(f_c_l2)
              + (OFIFO_LOG2+1)'(f_c_l3) + (OFIFO_LOG2+1)'(f_c_l4) + (OFIFO_LOG2+1)'(f_c_done5)
              + (OFIFO_LOG2+1)'(f_be_occ) + f_inv_of_cnt);
      assert (!(f_c_fe_busy && f_c_fl_cnt != 2'd0));
      // FE position: j_q = B-1 at the last beat, +1 per flush cycle, then B+2 until the next scan
      if (f_c_fl_cnt != 2'd0) assert (f_c_j == (LOG2B_P+1)'(B + 2) - (LOG2B_P+1)'(f_c_fl_cnt));
      else if (!f_c_fe_busy && f_c_used != '0) assert (f_c_j == (LOG2B_P+1)'(B + 2));
      assert (3'(f_c_fl_cnt != 2'd0) + 3'(f_c_l0) + 3'(f_c_l1) + 3'(f_c_l2) + 3'(f_c_l3)
              + 3'(f_c_l4) + 3'(f_c_done5) <= 3'd1);
      assert (!(f_c_done5 && f_be_occ));
      // a bin-0 token in FIR stage k belongs to the scan in progress, 3+k beats in at most
      if (f_c_v0 && f_c_i0 == '0) assert (f_c_fe_busy && f_c_j == (LOG2B_P+1)'(3));
      if (f_c_v1 && f_c_i1 == '0) assert (f_c_fe_busy && f_c_j >= (LOG2B_P+1)'(3) && f_c_j <= (LOG2B_P+1)'(4));
      if (f_c_v2 && f_c_i2 == '0) assert (f_c_fe_busy && f_c_j >= (LOG2B_P+1)'(3) && f_c_j <= (LOG2B_P+1)'(5));
      if (f_c_v3 && f_c_i3 == '0) assert (f_c_fe_busy && f_c_j >= (LOG2B_P+1)'(3) && f_c_j <= (LOG2B_P+1)'(6));
      if (f_c_v4 && f_c_i4 == '0) assert (f_c_fe_busy && f_c_j >= (LOG2B_P+1)'(3) && f_c_j <= (LOG2B_P+1)'(7));
      // back end (one pixel, b1 .. b5): the oldest pixel not in the output FIFO
      if (f_be_occ) begin
        assert (f_c_used > f_inv_of_cnt);
        if (f_ot == 8'(f_inv_of_cnt)) assert (f_c_b_sof == f_rec_sof && f_c_b_eol == f_rec_eol);
      end
      if (f_c_b5) assert (f_c_o_word[32] == f_c_b_sof && f_c_o_word[33] == f_c_b_eol);
      assert ((OFIFO_LOG2+1)'(f_c_b1) + (OFIFO_LOG2+1)'(f_c_b2) + (OFIFO_LOG2+1)'(f_c_dv_run)
              + (OFIFO_LOG2+1)'(f_c_dv_done) + (OFIFO_LOG2+1)'(f_c_b3) + (OFIFO_LOG2+1)'(f_c_b4)
              + (OFIFO_LOG2+1)'(f_c_b5) <= (OFIFO_LOG2+1)'(1));
      if (f_wait && f_ot == f_o_wait)
        assert (f_c_sc_cfg[C_SOF] == f_rec_sof && f_c_sc_cfg[C_EOL] == f_rec_eol);
      if (f_c_pend && f_ot == f_o_pend)
        assert (f_c_hold_cfg[C_SOF] == f_rec_sof && f_c_hold_cfg[C_EOL] == f_rec_eol);
      // ---- hist_unit scan engine vs peak_unit front end (B = 16 beats, L = LOG2B_P)
      assert (f_c_sc_mask == LOG2B_P'(B - 1) && f_c_hold_l == 4'(LOG2B_P));   // L = LOG2B_P
      if (!f_c_scan_busy) assert (f_c_iss_done && !f_c_rd_v && f_c_fcnt == 2'd0);
      else if (f_c_iss_done) assert (f_iss == (LOG2B_P+1)'(B));
      else assert (f_iss == {1'b0, f_c_iss_addr});
      if (f_c_rd_v) assert (f_c_rd_addr == f_fidx + LOG2B_P'(f_c_fcnt)
                            && f_c_rd_first == (f_c_rd_addr == '0)
                            && f_c_rd_last == (f_c_rd_addr == LOG2B_P'(B - 1)));
      if (f_c_fcnt >= 2'd1) assert (f_fe0[16] == (f_fidx == '0)
                                    && f_fe0[17] == (f_fidx == LOG2B_P'(B - 1)));
      if (f_c_fcnt >= 2'd2) assert (f_fe1[16] == (f_fidx + 1'b1 == '0)
                                    && f_fe1[17] == (f_fidx + 1'b1 == LOG2B_P'(B - 1)));
      if (f_c_fcnt == 2'd3) assert (f_fe2[16] == (f_fidx + 2'd2 == '0)
                                    && f_fe2[17] == (f_fidx + 2'd2 == LOG2B_P'(B - 1)));
      assert (f_c_fcnt != 2'd3 || !f_c_rd_v);
      assert (f_c_hrp != 2'd3 && f_c_hwp != 2'd3);
      assert (f_c_hwp == ((f_c_fcnt == 2'd0) ? f_c_hrp : ((f_c_fcnt == 2'd1) ? f_inc3(f_c_hrp)
                          : ((f_c_fcnt == 2'd2) ? f_inc3(f_inc3(f_c_hrp)) : f_c_hrp))));
      if (f_c_fe_busy) assert (f_c_j < (LOG2B_P+1)'(B - 1));
      // ---- debug histogram (F4): beats output + queued == beats of the current debug scan
      assert (f_hsum == ((f_c_fe_busy && ((COATES_P != 0) ? f_cc_dbg_q : f_c_sc_cfg[C_DBG])) ? 4'(f_pkidx) : 4'd0));
      if (f_inv_hf_cnt != 2'd0) assert (f_c_hm[f_inv_hf_rp] == (f_hidx == 4'(B - 1)));
      if (f_inv_hf_cnt == 2'd2) assert (f_c_hm[!f_inv_hf_rp] == (f_hidx + 4'd1 == 4'(B - 1)));
    end
  end

  // ---- coates_unit (COATES_P = 1): event chain. Every event has a sequence number {toggle, idx}
  // (idx 0 = first-tag event, 1..B-1 = bin idx-1, B = slot event = bin B-1). Walking from the last
  // beat peak_unit took (virtual oldest stage O) through the valid stages out, s7, s6, s5, s4b, s4,
  // s3r, s3, s2, s1 to the next event the input side will generate (virtual stage s0), each valid
  // event is the successor of the previous one, except that the first-tag event (idx 0) is dropped
  // at S5 -> S6 and may be missing if a post-S6 position lies between the two.
  function automatic logic [11:0] f_nxt(input logic [11:0] q);
    f_nxt = (q[10:0] == 11'(B)) ? {!q[11], 11'd0} : {q[11], q[10:0] + 11'd1};
  endfunction
  logic [11:0] f_cq [0:9];
  logic        f_cv [0:9];
  logic [11:0] f_co, f_cs0, f_cprev, f_cn;
  int          f_cprev_pos;
  logic        f_cdrop, f_cok;
  always @(*) begin
    f_cq[0] = f_cc_qo;  f_cv[0] = f_cc_vo;     // oldest
    f_cq[1] = f_cc_q7;  f_cv[1] = f_cc_v7;
    f_cq[2] = f_cc_q6;  f_cv[2] = f_cc_v6;
    f_cq[3] = f_cc_q5;  f_cv[3] = f_cc_v5;
    f_cq[4] = f_cc_q4b; f_cv[4] = f_cc_v4b;
    f_cq[5] = f_cc_q4;  f_cv[5] = f_cc_v4;
    f_cq[6] = f_cc_q3r; f_cv[6] = f_cc_v3r;
    f_cq[7] = f_cc_q3;  f_cv[7] = f_cc_v3;
    f_cq[8] = f_cc_q2;  f_cv[8] = f_cc_v2;
    f_cq[9] = f_cc_q1;  f_cv[9] = f_cc_v1;     // newest
    f_co  = {f_cc_out_tog, f_c_fe_busy ? 11'(f_c_j + 1'b1) : 11'(B)};
    f_cs0 = f_cc_slot_pend ? {f_cc_in_tog, 11'(B)}
          : (f_cc_inmid ? {f_cc_in_tog, f_cc_in_cnt} : {!f_cc_in_tog, 11'd0});
    f_cok = 1'b1;
    f_cprev = f_co;
    f_cprev_pos = -1;                          // -1 = O (beyond the output register)
    for (int k = 0; k <= 10; k++) begin
      if (k == 10 || f_cv[k]) begin
        f_cn = (k == 10) ? f_cs0 : f_cq[k];
        // a dropped first-tag event lies between: some post-S6 position (0..2) strictly between
        f_cdrop = (f_cprev_pos == -1) || (f_cprev_pos + 1 <= 2 && f_cprev_pos + 1 < k);
        if (!(f_cn == f_nxt(f_cprev) || (f_cdrop && f_nxt(f_cprev) == {!f_cprev[11], 11'd0}
                                         && f_cn == f_nxt(f_nxt(f_cprev)))))
          f_cok = 1'b0;
        f_cprev = f_cn;
        f_cprev_pos = k;
      end
    end
  end
  always @(*) begin
    if (COATES_P != 0 && f_past_valid && !rst) begin
      assert (f_cok);
      assert (f_cc_in_cnt <= 11'(B));
      if (f_cc_slot_pend) assert (f_cc_in_cnt == 11'(B));
      assert (f_cc_ofirst_pend == (f_cc_in_cnt == 11'd1));
      if (f_cc_w2) assert (f_cc_inmid);
      // tags == functions of the sequence number
      if (f_cc_v1)  assert (f_cc_t1  == {f_cc_q1[10:0]  != 0, f_cc_q1[10:0]  == 1, f_cc_q1[10:0]  == 11'(B), f_cc_q1[10:0]  == 0});
      if (f_cc_v2)  assert (f_cc_t2  == {f_cc_q2[10:0]  != 0, f_cc_q2[10:0]  == 1, f_cc_q2[10:0]  == 11'(B), f_cc_q2[10:0]  == 0});
      if (f_cc_v3)  assert (f_cc_t3  == {f_cc_q3[10:0]  != 0, f_cc_q3[10:0]  == 1, f_cc_q3[10:0]  == 11'(B), f_cc_q3[10:0]  == 0});
      if (f_cc_v3r) assert (f_cc_t3r == {f_cc_q3r[10:0] != 0, f_cc_q3r[10:0] == 1, f_cc_q3r[10:0] == 11'(B), f_cc_q3r[10:0] == 0});
      if (f_cc_v4)  assert (f_cc_t4  == {f_cc_q4[10:0]  != 0, f_cc_q4[10:0]  == 1, f_cc_q4[10:0]  == 11'(B), f_cc_q4[10:0]  == 0});
      if (f_cc_v4b) assert (f_cc_t4b == {f_cc_q4b[10:0] != 0, f_cc_q4b[10:0] == 1, f_cc_q4b[10:0] == 11'(B), f_cc_q4b[10:0] == 0});
      if (f_cc_v5)  assert (f_cc_t5  == {f_cc_q5[10:0]  != 0, f_cc_q5[10:0]  == 1, f_cc_q5[10:0]  == 11'(B), f_cc_q5[10:0]  == 0});
      if (f_cc_v6)  assert (f_cc_q6[10:0] != 0 && f_cc_t6 == {f_cc_q6[10:0] == 1, f_cc_q6[10:0] == 11'(B)});
      if (f_cc_v7)  assert (f_cc_q7[10:0] != 0 && f_cc_t7 == {f_cc_q7[10:0] == 1, f_cc_q7[10:0] == 11'(B)});
      if (f_cc_vo)  assert (f_cc_qo[10:0] != 0 && f_cc_to == {f_cc_qo[10:0] == 1, f_cc_qo[10:0] == 11'(B)});
    end
  end
`endif
`endif

`ifdef FV_FOURIER
  // ================================================================ FOURIER (FOURIER_P = 1; RTL-internal, asserted)
  // fourier_unit hand-over / back-pressure safety. The f_f_* wires are tied to the flattened RTL by
  // `connect -set` in the .sby (tag fourier); every line is asserted, nothing is assumed. The data
  // path of the unit (ROM data, accumulators, H0 coefficients, products, R, divider, result word) is
  // cut to free values in the .sby: the decoder control (state machine, batch issue, counters) is
  // data independent and stays exact.
  //   FA  result FIFO never pushed while full
  //   FB  no beat reaches the accumulators while a completed record is held there (rec_hold)
  //   FC  conservation: in-flight count (pixels started - depth words emitted) ==
  //       pixel in progress + completed records in A/B/C + held record + record in H0 + result being
  //       pushed + result FIFO entries; with the in-flight limit (FD) this gives FA, and since every
  //       stage is a single in-order path it also gives "exactly one result per pixel, in order"
  //       (the FIFO is popped exactly with each depth word, dtof_top merge)
  //   FD  in-flight count <= 16
  //   FE  H0 busy <=> decoder state != IDLE; a push happens only in IDLE
  //   FM  the result FIFO is popped exactly when a depth word is handed over (pairing of the k-th
  //       depth word with the k-th result)
  //   FG/FH strengthening: at most 2 pending records, at most 1 while H0 is busy or a pixel is in
  //       progress, none in the pipe while one is held
  (* keep *) logic [4:0] f_f_inflight, f_f_rf_cnt;
  (* keep *) logic [3:0] f_f_rf_wp, f_f_rf_rp;
  (* keep *) logic [3:0] f_f_st;
  (* keep *) logic       f_f_h0_busy, f_f_rec_hold, f_f_rf_push, f_f_first_q, f_f_pop;
  (* keep *) logic       f_f_av, f_f_al, f_f_bv, f_f_bl, f_f_cv, f_f_cl;
  logic [2:0] f_f_npend;
  logic [3:0] f_f_rf_diff;
  logic [5:0] f_f_sum;
  assign f_f_npend   = 3'(f_f_av && f_f_al) + 3'(f_f_bv && f_f_bl) + 3'(f_f_cv && f_f_cl) + 3'(f_f_rec_hold);
  assign f_f_rf_diff = f_f_rf_wp - f_f_rf_rp;
  assign f_f_sum     = 6'(!f_f_first_q) + 6'(f_f_npend) + 6'(f_f_h0_busy) + 6'(f_f_rf_push) + 6'(f_f_rf_cnt);
`ifdef FV_INV
  assign f_inv_rf_cnt = f_f_rf_cnt;
`endif
  always @(*) begin
    if (f_past_valid && !rst) begin
      assert (f_f_rf_cnt <= 5'd16);
      assert (f_f_rf_diff == f_f_rf_cnt[3:0]);
      if (f_f_rf_push) assert (f_f_rf_cnt != 5'd16);                                  // FA
      if (f_f_rec_hold) assert (!f_f_av && !f_f_bv && !f_f_cv);                     // FB (+ FH)
      assert (6'(f_f_inflight) == f_f_sum);                                         // FC
      assert (f_f_inflight <= 5'd16);                                               // FD
      assert (f_f_pop == dep_hs);                                                   // FM
      assert (f_f_h0_busy == (f_f_st != 4'd0));                                     // FE
      if (f_f_rf_push) assert (f_f_st == 4'd0);
      assert (f_f_npend <= 3'd2);                                                   // FG
      if (f_f_h0_busy || !f_f_first_q) assert (f_f_npend <= 3'd1);
      if (f_f_rec_hold) assert (f_f_first_q);
      if (!f_f_first_q && f_f_h0_busy) assert (f_f_npend == 3'd0);
    end
  end
  // Fourier covers (task cover_f): a record held while H0 decodes, a first beat held by the Fourier
  // gate alone (hist_unit ready), H0 in the search of a Fourier record, the in-flight count >= 3
  (* keep *) logic f_f_hu_ready, f_f_first_ok, f_f_h_en;
  always @(*) begin
    if (!rst) begin
      cover (f_f_rec_hold);                                                         // C10 Fourier: record held while H0 decodes
      cover (s_axis_evt_tvalid && f_f_first_q && f_f_hu_ready && !f_f_first_ok);   // C11 Fourier: first beat held by the Fourier gate alone
      cover (f_f_h_en && f_f_st == 4'd2);                                           // C12 Fourier: H0 searching a Fourier record
      cover (f_f_inflight >= 5'd3);                                                 // C13 Fourier: >= 3 pixels in flight
      cover (f_f_rf_push);                                                          // C14 Fourier: result pushed into the result FIFO
    end
  end
`ifdef FV_REACH_FPUSH
  // completed Fourier decode as a reachability witness for abc bmc3 (task reach_fpush_f): the
  // negated cover is asserted; a "failed assertion" is the witness trace of the push of a result
  // whose record had FOURIER_EN = 1 (h_en holds the record's flag until the next record is loaded,
  // which can happen at the earliest at the end of the push cycle)
  always @(*) if (!rst) assert (!(f_f_rf_push && f_f_h_en));                   // RF = C15
`endif
`endif

  // ================================================================ covers
  logic [1:0] f_ndep;
  logic       f_hlast_seen, f_sec_seen;
  always @(posedge clk) begin
    if (rst) begin
      f_ndep       <= 2'd0;
      f_hlast_seen <= 1'b0;
      f_sec_seen   <= 1'b0;
    end else begin
      if (dep_hs && (TOP2_P != 0) && m_axis_depth_tdata[30]) f_sec_seen <= 1'b1;
      if (dep_hs && f_ndep != 2'd3) f_ndep <= f_ndep + 2'd1;
      if (hst_hs && m_axis_hist_tlast) f_hlast_seen <= 1'b1;
    end
  end
  always @(*) begin
    if (!rst) begin
      cover (dep_hs);                                     // C1 first depth beat
`ifndef FV_NO_C2
      cover (dep_hs && f_ndep == 2'd1);                   // C2 second depth beat
`endif
      cover (dep_hs && m_axis_depth_tlast);               // C3 depth beat with TLAST (EOL)
      cover (dep_hs && m_axis_depth_tuser);               // C4 depth beat with TUSER (SOF)
      cover (hst_hs);                                     // C5 debug-hist beat
      cover (hst_hs && m_axis_hist_tlast);                // C6 last beat of a debug-hist burst
      cover (r_hs);                                       // C7 register read response
      cover (b_hs);                                       // C8 write response
      cover (m_axis_depth_tvalid && !m_axis_depth_tready && f_hlast_seen);   // C9 stalled depth after a hist burst
`ifndef FV_NO_T2COV
      if (TOP2_P != 0) begin
        cover (dep_hs && m_axis_depth_tdata[30]);                                       // C16 top-2: second word
        cover (dep_hs && m_axis_depth_tdata[30] && m_axis_depth_tlast);                 // C17 top-2: second word with TLAST
        cover (dep_hs && m_axis_depth_tdata[30] && f_ndep == 2'd1);                     // C18 top-2: second word right after its primary
        cover (dep_hs && !m_axis_depth_tdata[30] && f_ndep == 2'd2);                    // C19 top-2: next pixel's primary after a second word
      end
`endif
    end
  end
`ifdef FV_REACH_T2A
  // C17 as a witness for abc bmc3 (task reach_t2a_x4): a second (top-2) word with TLAST accepted
  always @(*) if (!rst) assert (!(dep_hs && m_axis_depth_tdata[30] && m_axis_depth_tlast));  // RT2A = C17
`endif
`ifdef FV_REACH_T2B
  // C19 as a witness (task reach_t2b_x4): primary word of the next pixel after a second word (3rd depth beat)
  always @(*) if (!rst) assert (!(dep_hs && !m_axis_depth_tdata[30] && f_ndep == 2'd2 && f_sec_seen));  // RT2B = C19
`endif
`ifdef FV_REACH_T2C
  // first second (top-2) word accepted (task reach_t2c_t2, BPC_P = 1 / TOP2_P = 1 / COATES_P = 1): locates the
  // first depth beats of that build, which bmc_abc_t2's depth must include
  always @(*) if (!rst) assert (!(dep_hs && m_axis_depth_tdata[30]));                  // RT2C = C16
`endif
`ifdef FV_REACH_C2
  // C2 as a reachability witness for abc bmc3 (task reach_c2): the negated cover is asserted, so a
  // "failed assertion" here IS the witness trace of a second depth beat. smtbmc needs ~17 min for
  // the UNSAT steps 59..76 of C2 alone; abc bmc3 finds the step-77 witness in about a minute.
  always @(*) if (!rst) assert (!(dep_hs && f_ndep == 2'd1));                  // R2 = C2
`endif
endmodule
