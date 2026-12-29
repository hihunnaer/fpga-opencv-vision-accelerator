// Pin-limited P&R wrapper for ae_athresh timing (not part of the design).
// All I/O is registered so only internal reg->reg paths are timed; the 56 config bits are
// loaded through a serial shift register; the 37 output bits are XOR-folded to 4 pins.
`default_nettype none
module athresh_pnr_top (
    input  wire       clk,
    input  wire       rst_n,
    input  wire       cfg_sin,      // serial config in
    input  wire [7:0] s_tdata,
    input  wire       s_tvalid,
    input  wire       s_tuser,
    input  wire       s_tlast,
    output reg        s_tready,
    input  wire       m_ready,
    output reg        m_valid,
    output reg  [3:0] m_fold,
    output reg        err_short_frame,
    output reg        err_tlast
);
  reg  [55:0] cfg_sr;
  reg  [7:0]  td_r;
  reg         tv_r, tu_r, tl_r, mr_r, rst_r;
  wire        s_tready_i, m_valid_i;
  wire [2:0]  m_bits;
  wire [15:0] m_x, m_y;
  wire        m_sof, m_eof, e_short, e_tlast;

  always @(posedge clk) begin
    cfg_sr <= {cfg_sr[54:0], cfg_sin};
    td_r   <= s_tdata;
    tv_r   <= s_tvalid;
    tu_r   <= s_tuser;
    tl_r   <= s_tlast;
    mr_r   <= m_ready;
    rst_r  <= rst_n;
    s_tready <= s_tready_i;
    m_valid  <= m_valid_i;
    m_fold   <= {^m_x, ^m_y, ^m_bits, m_sof ^ m_eof};
    err_short_frame <= e_short;
    err_tlast       <= e_tlast;
  end

  ae_athresh u_dut (
    .clk(clk), .rst_n(rst_r),
    .cfg_w(cfg_sr[15:0]), .cfg_h(cfg_sr[31:16]),
    .cfg_k0(cfg_sr[36:32]), .cfg_k1(cfg_sr[41:37]), .cfg_k2(cfg_sr[46:42]),
    .cfg_idelta(cfg_sr[55:47]),
    .s_tdata(td_r), .s_tvalid(tv_r), .s_tready(s_tready_i), .s_tuser(tu_r), .s_tlast(tl_r),
    .m_valid(m_valid_i), .m_ready(mr_r), .m_bits(m_bits), .m_x(m_x), .m_y(m_y),
    .m_sof(m_sof), .m_eof(m_eof), .err_short_frame(e_short), .err_tlast(e_tlast)
  );
endmodule
`default_nettype wire
