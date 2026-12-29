// fbe_v3_regs -- AXI4-Lite front end of fbe_top_v3 (docs/spec_v3.md section 2): an address splitter
// in front of the UNCHANGED fbe_v2_regs (inside fbe_top_v2) plus the v3 matcher registers.
//
// Address map (8-bit byte addresses, 32-bit registers):
//   0x00 .. 0x7F  forwarded to fbe_top_v2 (all v2 registers unchanged: ID "FBE2", CTRL, THRESH, ...,
//                 per-level counters at 0x40 + 16 l; unmapped v2 addresses read 0)
//   0x80  V3_ID    RO  0x46424533 ("FBE3")
//   0x84  MCTRL    RW  [1:0] MODE (0 match, 1 knn2, 2/3 crossCheck)   reset 0
//                      [2]   RATIO_EN (emit only records that pass the ratio test)  reset 0
//                      [3]   RESTART: write 1 = the next frame (next SOF accepted on s_axis) is matched
//                            against an EMPTY train set (new sequence). Reads 1 while pending; it is
//                            consumed (cleared) by that SOF. Writing 0 has no effect.
//                      [4]   ABORT_FLUSH: 1 = an aborted v2 frame (E footers) is not used as the train
//                            set of the next frame (that frame is matched against an empty set);
//                            0 (reset) = its valid prefix is used.
//   0x88  RATIO    RW  [7:0] NUM (reset 4), [15:8] DEN (reset 5): pass = den*d1 < num*d2
//   0x8C  MINFO    RO  [31:22] LANES, [21:11] MAX_T, [10:0] MAX_Q
//   0x90  MFTR_LO  RO  matcher footer of the last frame, bits [31:0]
//   0x94  MFTR_HI  RO  matcher footer of the last frame, bits [63:32]
//   0x98  MFRAMES  RO  number of matcher footers output since reset
//   0x9C  MSTAT    RO  [0] bfm st_wbank [1] st_swap_pend [2] st_busy [6:4] frames between SOF and
//                      matcher footer (config FIFO occupancy)
//   0xA0 .. 0xFF  unmapped: read 0, writes ignored
// The matcher configuration (MODE, RATIO_EN, NUM, DEN, RESTART, ABORT_FLUSH) is captured per frame when
// that frame's SOF beat (tuser = 1) is accepted on s_axis (fbe_top_v3 config FIFO), and is used for
// that frame's query set.
//
// Transactions: AW, W and AR are latched first (awready = !aw_held etc., one outstanding write and
// one outstanding read, as fbe_v2_regs). A held write/read to 0x00..0x7F is then replayed to the v2
// slave (valid held until its handshake) and its B/R response is registered back; a v3 access
// completes locally. BRESP/RRESP are always OKAY.
`default_nettype none

module fbe_v3_regs #(
  parameter LANES = 4,
  parameter MAX_T = 1024,
  parameter MAX_Q = 1024
) (
  input  wire        clk,
  input  wire        rst_n,
  // host AXI4-Lite
  input  wire [7:0]  s_axil_awaddr,
  input  wire        s_axil_awvalid,
  output wire        s_axil_awready,
  input  wire [31:0] s_axil_wdata,
  input  wire [3:0]  s_axil_wstrb,
  input  wire        s_axil_wvalid,
  output wire        s_axil_wready,
  output wire [1:0]  s_axil_bresp,
  output reg         s_axil_bvalid,
  input  wire        s_axil_bready,
  input  wire [7:0]  s_axil_araddr,
  input  wire        s_axil_arvalid,
  output wire        s_axil_arready,
  output reg  [31:0] s_axil_rdata,
  output wire [1:0]  s_axil_rresp,
  output reg         s_axil_rvalid,
  input  wire        s_axil_rready,
  // v2 slave
  output wire [7:0]  v_awaddr,
  output wire        v_awvalid,
  input  wire        v_awready,
  output wire [31:0] v_wdata,
  output wire [3:0]  v_wstrb,
  output wire        v_wvalid,
  input  wire        v_wready,
  input  wire        v_bvalid,
  output wire        v_bready,
  output wire [7:0]  v_araddr,
  output wire        v_arvalid,
  input  wire        v_arready,
  input  wire [31:0] v_rdata,
  input  wire        v_rvalid,
  output wire        v_rready,
  // matcher configuration (live values; captured per frame by the top)
  output reg  [1:0]  m_mode,
  output reg         m_ratio_en,
  output reg  [7:0]  m_num,
  output reg  [7:0]  m_den,
  output reg         m_restart,       // RESTART pending
  output reg         m_abort_flush,
  input  wire        restart_ack,     // the pending RESTART was captured by a SOF
  // status
  input  wire        ftr_valid,       // matcher footer leaving (update MFTR / MFRAMES)
  input  wire [63:0] ftr,
  input  wire [6:0]  mstat
);
  localparam [31:0] ID_V3 = 32'h46424533;
  /* verilator lint_off WIDTHTRUNC */
  localparam [9:0]  LANES_C = LANES;
  localparam [10:0] MAXT_C  = MAX_T;
  localparam [10:0] MAXQ_C  = MAX_Q;
  /* verilator lint_on WIDTHTRUNC */

  reg        aw_h, w_h, ar_h;
  reg [7:0]  aw_a, ar_a;
  reg [31:0] w_d;
  reg [3:0]  w_s;
  reg        wst, rst_s;          // 1 = replaying to the v2 slave
  reg        v_aw_ok, v_w_ok, v_ar_ok;
  reg [63:0] r_ftr;
  reg [31:0] r_frames;

  assign s_axil_awready = !aw_h;
  assign s_axil_wready  = !w_h;
  assign s_axil_arready = !ar_h;
  assign s_axil_bresp   = 2'b00;
  assign s_axil_rresp   = 2'b00;

  assign v_awaddr  = aw_a;
  assign v_wdata   = w_d;
  assign v_wstrb   = w_s;
  assign v_awvalid = wst && !v_aw_ok;
  assign v_wvalid  = wst && !v_w_ok;
  assign v_bready  = wst;
  assign v_araddr  = ar_a;
  assign v_arvalid = rst_s && !v_ar_ok;
  assign v_rready  = rst_s;

  function [31:0] merge;
    input [31:0] old;
    input [31:0] nw;
    input [3:0]  st;
    integer b;
    begin
      for (b = 0; b < 4; b = b + 1)
        merge[8*b +: 8] = st[b] ? nw[8*b +: 8] : old[8*b +: 8];
    end
  endfunction

  wire        w_go    = aw_h && w_h && !s_axil_bvalid && !wst;
  wire        w_local = w_go && aw_a[7];
  /* verilator lint_off UNUSEDSIGNAL */
  wire [31:0] m_mctrl = merge({27'd0, m_abort_flush, 1'b0, m_ratio_en, m_mode}, w_d, w_s);
  wire [31:0] m_ratio = merge({16'd0, m_den, m_num}, w_d, w_s);
  /* verilator lint_on UNUSEDSIGNAL */
  wire        wr_mctrl = w_local && (aw_a[7:2] == 6'h21);
  wire        wr_ratio = w_local && (aw_a[7:2] == 6'h22);

  reg [31:0] rd_mux;
  always @(*) begin
    case (ar_a[7:2])
      6'h20: rd_mux = ID_V3;
      6'h21: rd_mux = {27'd0, m_abort_flush, m_restart, m_ratio_en, m_mode};
      6'h22: rd_mux = {16'd0, m_den, m_num};
      6'h23: rd_mux = {LANES_C, MAXT_C, MAXQ_C};
      6'h24: rd_mux = r_ftr[31:0];
      6'h25: rd_mux = r_ftr[63:32];
      6'h26: rd_mux = r_frames;
      6'h27: rd_mux = {25'd0, mstat};
      default: rd_mux = 32'd0;
    endcase
  end

  always @(posedge clk) begin
    if (!rst_n) begin
      aw_h <= 1'b0; w_h <= 1'b0; ar_h <= 1'b0;
      wst <= 1'b0; rst_s <= 1'b0;
      v_aw_ok <= 1'b0; v_w_ok <= 1'b0; v_ar_ok <= 1'b0;
      s_axil_bvalid <= 1'b0;
      s_axil_rvalid <= 1'b0;
      s_axil_rdata  <= 32'd0;
      m_mode <= 2'd0; m_ratio_en <= 1'b0; m_num <= 8'd4; m_den <= 8'd5;
      m_restart <= 1'b0; m_abort_flush <= 1'b0;
      r_ftr <= 64'd0; r_frames <= 32'd0;
    end else begin
      // ---------------- capture
      if (s_axil_awvalid && s_axil_awready) begin aw_h <= 1'b1; aw_a <= s_axil_awaddr; end
      if (s_axil_wvalid && s_axil_wready)   begin w_h <= 1'b1; w_d <= s_axil_wdata; w_s <= s_axil_wstrb; end
      if (s_axil_arvalid && s_axil_arready) begin ar_h <= 1'b1; ar_a <= s_axil_araddr; end
      // ---------------- write
      if (s_axil_bvalid && s_axil_bready) s_axil_bvalid <= 1'b0;
      if (w_go) begin
        if (aw_a[7]) begin
          aw_h <= 1'b0; w_h <= 1'b0; s_axil_bvalid <= 1'b1;
        end else begin
          wst <= 1'b1; v_aw_ok <= 1'b0; v_w_ok <= 1'b0;
        end
      end
      if (wst) begin
        if (v_awvalid && v_awready) v_aw_ok <= 1'b1;
        if (v_wvalid && v_wready)   v_w_ok  <= 1'b1;
        if (v_bvalid) begin
          wst <= 1'b0; aw_h <= 1'b0; w_h <= 1'b0; s_axil_bvalid <= 1'b1;
        end
      end
      if (wr_mctrl) begin
        m_mode        <= m_mctrl[1:0];
        m_ratio_en    <= m_mctrl[2];
        m_abort_flush <= m_mctrl[4];
      end
      if (wr_ratio) begin
        m_num <= m_ratio[7:0];
        m_den <= m_ratio[15:8];
      end
      // RESTART: set by a write of 1 (wins over a capture in the same clock), cleared by its capture
      if (wr_mctrl && m_mctrl[3]) m_restart <= 1'b1;
      else if (restart_ack)       m_restart <= 1'b0;
      // ---------------- read
      if (s_axil_rvalid && s_axil_rready) s_axil_rvalid <= 1'b0;
      if (ar_h && !s_axil_rvalid && !rst_s) begin
        if (ar_a[7]) begin
          ar_h <= 1'b0; s_axil_rvalid <= 1'b1; s_axil_rdata <= rd_mux;
        end else begin
          rst_s <= 1'b1; v_ar_ok <= 1'b0;
        end
      end
      if (rst_s) begin
        if (v_arvalid && v_arready) v_ar_ok <= 1'b1;
        if (v_rvalid) begin
          rst_s <= 1'b0; ar_h <= 1'b0; s_axil_rvalid <= 1'b1; s_axil_rdata <= v_rdata;
        end
      end
      // ---------------- status
      if (ftr_valid) begin
        r_ftr    <= ftr;
        r_frames <= r_frames + 32'd1;
      end
    end
  end

`ifndef SYNTHESIS
  always @(posedge clk) begin
    if (rst_n) begin
      assert (!(v_bvalid && !wst)) else $error("fbe_v3_regs: unexpected v2 BVALID");
      assert (!(v_rvalid && !rst_s)) else $error("fbe_v3_regs: unexpected v2 RVALID");
      assert (!(wst && v_bvalid && !(v_aw_ok || (v_awvalid && v_awready))))
        else $error("fbe_v3_regs: v2 BVALID before AW");
    end
  end
`endif
endmodule

`default_nettype wire
