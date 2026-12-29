// match_syn_wrap -- out-of-context timing wrapper for fbe_match (synthesis only).
// Every top-level input and output of fbe_match passes through one register so that
// nextpnr times the matcher's internal paths and its I/O paths register-to-register
// (pad-to-register delays are excluded). Not functionally equivalent at the AXI level
// (handshakes are delayed by a cycle); never simulate this as a DUT.
`default_nettype none

module match_syn_wrap (
  input  wire        clk,
  input  wire        rst_n,
  input  wire [63:0] s_tdata,
  input  wire        s_tvalid,
  input  wire        s_tlast,
  output reg         s_tready,
  output reg  [63:0] m_tdata,
  output reg         m_tvalid,
  output reg         m_tlast,
  input  wire        m_tready
);
  reg [63:0] s_tdata_r;
  reg        s_tvalid_r, s_tlast_r, m_tready_r, rst_r;
  wire       s_tready_w, m_tvalid_w, m_tlast_w;
  wire [63:0] m_tdata_w;

  always @(posedge clk) begin
    rst_r      <= rst_n;
    s_tdata_r  <= s_tdata;
    s_tvalid_r <= s_tvalid;
    s_tlast_r  <= s_tlast;
    m_tready_r <= m_tready;
    s_tready   <= s_tready_w;
    m_tdata    <= m_tdata_w;
    m_tvalid   <= m_tvalid_w;
    m_tlast    <= m_tlast_w;
  end

  fbe_match u_match (
    .clk(clk), .rst_n(rst_r),
    .s_axis_tdata(s_tdata_r), .s_axis_tvalid(s_tvalid_r), .s_axis_tready(s_tready_w),
    .s_axis_tlast(s_tlast_r),
    .m_axis_tdata(m_tdata_w), .m_axis_tvalid(m_tvalid_w), .m_axis_tready(m_tready_r),
    .m_axis_tlast(m_tlast_w));
endmodule

`default_nettype wire
