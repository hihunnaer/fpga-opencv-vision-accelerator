// ccl_pnr_wrapper: P&R harness for depth_ccl_chain (stretch 5; scripts/pnr_ccl.py). An LFSR drives
// 64 x 48 frames of depth words (SOF / EOL framing from counters), the box records are XOR-folded
// into two LEDs (so nothing is optimised away), TREADY of the box stream toggles from the LFSR.
module ccl_pnr_wrapper #(
  parameter int MAX_W = 64, parameter int MAX_H = 64, parameter int MAX_LABELS = 255
) (
  input  logic clk,
  input  logic rst,
  output logic led0,
  output logic led1
);
  logic [31:0] lfsr;
  always_ff @(posedge clk) begin
    if (rst) lfsr <= 32'hACE1_2468;
    else     lfsr <= {1'b0, lfsr[31:1]} ^ (lfsr[0] ? 32'hA300_0001 : 32'h0);
  end

  logic        tvalid, tready;
  logic [5:0]  cx;
  logic [5:0]  cy;
  logic [31:0] tdata;
  always_ff @(posedge clk) begin
    if (rst) begin
      tvalid <= 1'b0;
      cx     <= '0;
      cy     <= '0;
      tdata  <= '0;
    end else if (!tvalid || tready) begin
      tvalid <= lfsr[3];
      if (tvalid) begin
        cx <= cx + 6'd1;
        if (cx == 6'd63) cy <= (cy == 6'd47) ? 6'd0 : cy + 6'd1;
      end
      tdata <= {lfsr[31], 7'd0, lfsr[23:16], 2'b00, lfsr[13:0]};
    end
  end

  logic [63:0] b_tdata;
  logic        b_tuser, b_tlast, b_tvalid;
  depth_ccl_chain #(.MAX_W(MAX_W), .MAX_H(MAX_H), .MAX_LABELS(MAX_LABELS)) u_chain (
    .clk(clk), .rst(rst), .cfg_conf_th(8'd16), .cfg_depth_th(16'd6000), .cfg_h(16'd48), .cfg_min_area(16'd4),
    .s_axis_tdata(tdata), .s_axis_tuser(cx == 6'd0 && cy == 6'd0), .s_axis_tlast(cx == 6'd63),
    .s_axis_tvalid(tvalid), .s_axis_tready(tready),
    .m_axis_tdata(b_tdata), .m_axis_tuser(b_tuser), .m_axis_tlast(b_tlast), .m_axis_tvalid(b_tvalid),
    .m_axis_tready(lfsr[5]));

  logic [63:0] acc;
  always_ff @(posedge clk) begin
    if (rst) acc <= '0;
    else if (b_tvalid && lfsr[5]) acc <= {acc[62:0], acc[63]} ^ b_tdata ^ {62'd0, b_tuser, b_tlast};
  end
  assign led0 = ^acc[31:0];
  assign led1 = ^acc[63:32];
endmodule
