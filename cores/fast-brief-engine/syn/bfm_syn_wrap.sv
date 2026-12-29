// bfm_syn_wrap -- out-of-context timing wrapper for fbe_bfm (synthesis only, never simulate as a DUT).
// Every top-level input and output passes through one register so that nextpnr times the engine's
// internal paths and its I/O paths register-to-register (pad delays excluded). To fit the CABGA381
// pin budget the train and query streams share one 64-bit input bus (s_sel = 0 train, 1 query);
// both fbe_bfm input ports still get their own registered tdata/tvalid/tlast.
`default_nettype none

module bfm_syn_wrap #(
  parameter LANES = 16
) (
  input  wire        clk,
  input  wire        rst_n,
  input  wire [63:0] s_tdata,
  input  wire        s_sel,
  input  wire        s_tvalid,
  input  wire        s_tlast,
  output reg         s_tready,
  output reg  [63:0] m_tdata,
  output reg         m_tvalid,
  output reg         m_tlast,
  input  wire        m_tready,
  input  wire [1:0]  cfg_mode,
  input  wire        cfg_ratio_en,
  input  wire [7:0]  cfg_num,
  input  wire [7:0]  cfg_den,
  input  wire        cfg_auto_swap,
  input  wire        swap_req,
  output reg  [2:0]  st
);
  reg [63:0] t_d, q_d;
  reg        t_v, t_l, q_v, q_l, m_rdy, rst_r;
  reg [1:0]  mode_r;
  reg        ren_r, aswap_r, sreq_r;
  reg [7:0]  num_r, den_r;
  wire       t_rdy, q_rdy, mv, ml, wb, sp, bz;
  wire [63:0] md;

  always @(posedge clk) begin
    rst_r   <= rst_n;
    t_d     <= s_tdata;
    q_d     <= s_tdata;
    t_v     <= s_tvalid & ~s_sel;
    q_v     <= s_tvalid & s_sel;
    t_l     <= s_tlast;
    q_l     <= s_tlast;
    m_rdy   <= m_tready;
    mode_r  <= cfg_mode;
    ren_r   <= cfg_ratio_en;
    num_r   <= cfg_num;
    den_r   <= cfg_den;
    aswap_r <= cfg_auto_swap;
    sreq_r  <= swap_req;
    s_tready <= s_sel ? q_rdy : t_rdy;
    m_tdata  <= md;
    m_tvalid <= mv;
    m_tlast  <= ml;
    st       <= {wb, sp, bz};
  end

  fbe_bfm #(.LANES(LANES)) u_bfm (
    .clk(clk), .rst_n(rst_r),
    .s_t_axis_tdata(t_d), .s_t_axis_tvalid(t_v), .s_t_axis_tready(t_rdy), .s_t_axis_tlast(t_l),
    .s_q_axis_tdata(q_d), .s_q_axis_tvalid(q_v), .s_q_axis_tready(q_rdy), .s_q_axis_tlast(q_l),
    .m_axis_tdata(md), .m_axis_tvalid(mv), .m_axis_tready(m_rdy), .m_axis_tlast(ml),
    .cfg_mode(mode_r), .cfg_ratio_en(ren_r), .cfg_num(num_r), .cfg_den(den_r),
    .cfg_auto_swap(aswap_r), .swap_req(sreq_r), .st_wbank(wb), .st_swap_pend(sp), .st_busy(bz));
endmodule

`default_nettype wire
