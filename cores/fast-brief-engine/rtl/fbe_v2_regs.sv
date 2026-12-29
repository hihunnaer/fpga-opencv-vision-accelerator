// fbe_v2_regs -- AXI4-Lite slave register file of fbe_top_v2 (copy of v1 fbe_regs, spec.md 5.5,
// with the v2 differences below; v1 fbe_regs is unchanged).
//   * ID = 0x46424532 ("FBE2").
//   * CTRL[1] (DESC_EN) is read-only 1: the v2 back end always computes descriptors.
//   * INFO = {NLEV[31:28], 3'b0, 1'b1 [24], MAX_W[23:8], PATCH=31 [7:0]}.
//   * LAT  = {8'd7 (orb admission L) [15:8], 8'd7 (FAST LAT) [7:0]}.
//   * KP_DETECTED / KP_EMITTED / DROP_MAXKP / DROP_FIFO (0x24..0x30) = SUM over all levels of
//     the last frame (DROP_TOTAL accumulates that sum).
//   * per level l (0..NLEV-1), last frame:  0x40+16l DETECTED, 0x44+16l EMITTED,
//     0x48+16l DROP_MAXKP, 0x4C+16l DROP_FIFO (levels >= NLEV read 0).
//
// * AW, W and AR are always latched into holding registers first; the register write /
//   read happens from those registers in a later cycle (no combinational path from the
//   AXI4-Lite input pins to the register file -- timing closure).  One outstanding write
//   and one outstanding read.  BRESP/RRESP are
//   always OKAY; unmapped reads return 0, writes to RO/unmapped are ignored.
// * Live config registers are shadowed into cfg_* on `sof` (frame start), so
//   config writes take effect at the next SOF.
// * ERR is sticky, RW1C; a set in the same cycle as a clear wins.
// * KP_FIFO_LIMIT: the full 32-bit written value (after byte strobes) is clamped to
//   1..KP_FIFO_DEPTH.
`default_nettype none

module fbe_v2_regs #(
  parameter NLEV          = 3,
  parameter MAX_W         = 1280,
  parameter PATCH         = 25,
  parameter KP_FIFO_DEPTH = 1024,
  parameter FAST_LAT      = 0,
  parameter BRIEF_LAT     = 0,
  parameter BRIEF_EN      = 1,
  parameter MAX_H         = 1024
) (
  input  wire        clk,
  input  wire        rst_n,
  // AXI4-Lite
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
  // live W/H legal (registered; used by ingress for the ERR_CFG check at SOF)
  output wire        live_cfg_ok,
  // shadowed configuration
  input  wire        sof,
  output reg         cfg_nms,
  output reg         cfg_desc,
  output reg  [7:0]  cfg_t,
  output reg  [10:0] cfg_w,
  output reg  [10:0] cfg_h,
  output reg  [20:0] cfg_max_kp,
  output reg  [10:0] cfg_limit,
  // status
  input  wire [4:0]  err_set,
  input  wire        frame_done,
  input  wire [23:0] st_detected,
  input  wire [23:0] st_emitted,
  input  wire [23:0] st_drop_maxkp,
  input  wire [23:0] st_drop_fifo,
  input  wire [NLEV*96-1:0] st_lvl          // level l at [96l +: 96] = {dfifo, dmax, emitted, detected}
);

  localparam [31:0] ID_VAL = 32'h46424532;

  // ------------------------------------------------------------ registers
  reg [1:0]  r_ctrl;
  reg [7:0]  r_thresh;
  reg [10:0] r_width, r_height;
  reg [20:0] r_max_kp;
  reg [10:0] r_limit;
  reg [4:0]  r_err;
  reg [31:0] r_frame_cnt, r_detected, r_emitted, r_drop_maxkp, r_drop_fifo, r_drop_total;
  reg [NLEV*96-1:0] r_lvl;


  // ------------------------------------------------------------ write path
  reg        aw_held, w_held;
  reg [7:0]  aw_addr;
  reg [31:0] w_data;
  reg [3:0]  w_strb;

  assign s_axil_awready = !aw_held;
  assign s_axil_wready  = !w_held;
  assign s_axil_bresp   = 2'b00;

  wire        do_wr  = aw_held && w_held && !s_axil_bvalid;
  wire [7:0]  wa     = aw_addr;
  wire [31:0] wd     = w_data;
  wire [3:0]  ws     = w_strb;

  // byte-merge helper: new value of a 32-bit register under strobes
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

  wire [31:0] m_ctrl   = merge({30'd0, r_ctrl},   wd, ws);
  wire [31:0] m_thresh = merge({24'd0, r_thresh}, wd, ws);
  wire [31:0] m_width  = merge({21'd0, r_width},  wd, ws);
  wire [31:0] m_height = merge({21'd0, r_height}, wd, ws);
  wire [31:0] m_maxkp  = merge({11'd0, r_max_kp}, wd, ws);
  wire [31:0] m_limit  = merge({21'd0, r_limit},  wd, ws);
  wire [10:0] lim_cl   = (m_limit == 32'd0) ? 11'd1 :
                         (m_limit > KP_FIFO_DEPTH) ? KP_FIFO_DEPTH[10:0] : m_limit[10:0];
  // next W/H (so live_cfg_ok is consistent with the registers in the cycle after a write)
  wire        wr_w     = do_wr && (wa[7:2] == 6'h03);
  wire        wr_h     = do_wr && (wa[7:2] == 6'h04);
  reg         r_w_ok, r_h_ok;
  assign live_cfg_ok = r_w_ok && r_h_ok;
  wire [4:0]  err_clr  = (do_wr && wa[7:2] == 6'h07 && ws[0]) ? wd[4:0] : 5'd0;

  always @(posedge clk) begin
    if (!rst_n) begin
      aw_held       <= 1'b0;
      w_held        <= 1'b0;
      s_axil_bvalid <= 1'b0;
      r_ctrl        <= 2'b11;
      r_thresh      <= 8'd20;
      r_width       <= 11'd640;
      r_height      <= 11'd480;
      r_max_kp      <= 21'h1FFFFF;
      r_limit       <= KP_FIFO_DEPTH[10:0];
      r_w_ok        <= (640 <= MAX_W);   // reset values 640 x 480
      r_h_ok        <= (480 <= MAX_H);
    end else begin
      // range flags registered with the W/H write (v2: keeps the AXI write decode off the
      // compare path); live_cfg_ok = r_w_ok & r_h_ok, valid in the cycle after the write as in v1
      if (wr_w) r_w_ok <= (m_width[10:0] >= 11'd7) && (m_width[10:0] <= MAX_W);
      if (wr_h) r_h_ok <= (m_height[10:0] >= 11'd7) && (m_height[10:0] <= MAX_H);
      if (s_axil_bvalid && s_axil_bready)
        s_axil_bvalid <= 1'b0;
      if (do_wr) begin
        aw_held       <= 1'b0;
        w_held        <= 1'b0;
        s_axil_bvalid <= 1'b1;
        case (wa[7:2])
          6'h01: r_ctrl   <= {1'b1, m_ctrl[0]};
          6'h02: r_thresh <= m_thresh[7:0];
          6'h03: r_width  <= m_width[10:0];
          6'h04: r_height <= m_height[10:0];
          6'h05: r_max_kp <= m_maxkp[20:0];
          6'h06: r_limit  <= lim_cl;
          default: ;
        endcase
      end
      // (awready = !aw_held and do_wr needs aw_held: never in the same cycle)
      if (s_axil_awvalid && s_axil_awready) begin
        aw_held <= 1'b1;
        aw_addr <= s_axil_awaddr;
      end
      if (s_axil_wvalid && s_axil_wready) begin
        w_held <= 1'b1;
        w_data <= s_axil_wdata;
        w_strb <= s_axil_wstrb;
      end
    end
  end

  // ------------------------------------------------------------ status
  wire [31:0] drop_sum = {8'd0, st_drop_maxkp} + {8'd0, st_drop_fifo};
  wire [32:0] tot_next = {1'b0, r_drop_total} + {1'b0, drop_sum};

  always @(posedge clk) begin
    if (!rst_n) begin
      r_err        <= 5'd0;
      r_frame_cnt  <= 32'd0;
      r_detected   <= 32'd0;
      r_emitted    <= 32'd0;
      r_drop_maxkp <= 32'd0;
      r_drop_fifo  <= 32'd0;
      r_drop_total <= 32'd0;
      r_lvl        <= {(NLEV*96){1'b0}};
    end else begin
      r_err <= (r_err & ~err_clr) | err_set;
      if (frame_done) begin
        r_frame_cnt  <= r_frame_cnt + 32'd1;
        r_detected   <= {8'd0, st_detected};
        r_emitted    <= {8'd0, st_emitted};
        r_drop_maxkp <= {8'd0, st_drop_maxkp};
        r_drop_fifo  <= {8'd0, st_drop_fifo};
        r_drop_total <= tot_next[32] ? 32'hFFFFFFFF : tot_next[31:0];
        r_lvl        <= st_lvl;
      end
    end
  end

  // ------------------------------------------------------------ shadow
  always @(posedge clk) begin
    if (!rst_n) begin
      cfg_nms    <= 1'b1;
      cfg_desc   <= (BRIEF_EN != 0);
      cfg_t      <= 8'd20;
      cfg_w      <= 11'd640;
      cfg_h      <= 11'd480;
      cfg_max_kp <= 21'h1FFFFF;
      cfg_limit  <= KP_FIFO_DEPTH[10:0];
    end else if (sof) begin
      cfg_nms    <= r_ctrl[0];
      cfg_desc   <= r_ctrl[1];
      cfg_t      <= r_thresh;
      cfg_w      <= r_width;
      cfg_h      <= r_height;
      cfg_max_kp <= r_max_kp;
      cfg_limit  <= r_limit;
    end
  end

  // ------------------------------------------------------------ read path
  reg       ar_held;
  reg [7:0] ar_addr;
  assign s_axil_arready = !ar_held;
  assign s_axil_rresp   = 2'b00;

  reg [31:0] rd_mux;
  integer    li, lk;
  always @(*) begin
    case (ar_addr[7:2])
      6'h00: rd_mux = ID_VAL;
      6'h01: rd_mux = {30'd0, r_ctrl};
      6'h02: rd_mux = {24'd0, r_thresh};
      6'h03: rd_mux = {21'd0, r_width};
      6'h04: rd_mux = {21'd0, r_height};
      6'h05: rd_mux = {11'd0, r_max_kp};
      6'h06: rd_mux = {21'd0, r_limit};
      6'h07: rd_mux = {27'd0, r_err};
      6'h08: rd_mux = r_frame_cnt;
      6'h09: rd_mux = r_detected;
      6'h0A: rd_mux = r_emitted;
      6'h0B: rd_mux = r_drop_maxkp;
      6'h0C: rd_mux = r_drop_fifo;
      6'h0D: rd_mux = r_drop_total;
      6'h0E: rd_mux = {NLEV[3:0], 3'd0, 1'b1, MAX_W[15:0], PATCH[7:0]};
      6'h0F: rd_mux = {16'd0, BRIEF_LAT[7:0], FAST_LAT[7:0]};
      default: rd_mux = 32'd0;
    endcase
    for (li = 0; li < NLEV; li = li + 1)
      for (lk = 0; lk < 4; lk = lk + 1)
        if (ar_addr[7:4] == 4'd4 + li[3:0] && ar_addr[3:2] == lk[1:0])
          rd_mux = {8'd0, r_lvl[96*li + 24*lk +: 24]};
  end

  always @(posedge clk) begin
    if (!rst_n) begin
      s_axil_rvalid <= 1'b0;
      s_axil_rdata  <= 32'd0;
      ar_held       <= 1'b0;
    end else begin
      if (s_axil_arvalid && s_axil_arready) begin
        ar_held <= 1'b1;
        ar_addr <= s_axil_araddr;
      end
      if (ar_held && !s_axil_rvalid) begin
        ar_held       <= 1'b0;
        s_axil_rvalid <= 1'b1;
        s_axil_rdata  <= rd_mux;
      end else if (s_axil_rvalid && s_axil_rready) begin
        s_axil_rvalid <= 1'b0;
      end
    end
  end

endmodule

`default_nettype wire
