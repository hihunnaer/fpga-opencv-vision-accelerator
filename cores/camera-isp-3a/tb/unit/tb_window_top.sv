// Unit-test wrapper: win5 feeding dpc and demosaic in parallel
// (test-only; driven by tb/unit/tb_window.cpp).
module tb_window_top (
  input  logic             clk,
  input  logic             rst,
  input  logic             ce,
  input  logic [11:0]      width,
  input  logic [11:0]      height,
  input  logic             in_valid,
  input  logic [11:0]      in_data,
  input  logic [0:0]       in_sb,
  input  logic [1:0]       cfa_phase,
  input  logic [11:0]      dpc_t,
  input  logic             dpc_bypass,
  input  logic             dem_mode,
  input  logic             dem_bypass,
  // win5
  output logic             w_valid,
  output logic [299:0]     w_win,
  output logic [0:0]       w_sb,
  output logic [10:0]      w_x,
  output logic [10:0]      w_y,
  output logic             w_sof,
  output logic             w_eol,
  output logic             w_eof,
  output logic             busy,
  // dpc
  output logic             d_valid,
  output logic [11:0]      d_pix,
  output logic             d_fire,
  output logic [0:0]       d_sb,
  output logic [10:0]      d_x,
  output logic [10:0]      d_y,
  output logic             d_sof,
  output logic             d_eol,
  output logic             d_eof,
  // demosaic
  output logic             m_valid,
  output logic [35:0]      m_rgb,
  output logic [0:0]       m_sb,
  output logic [10:0]      m_x,
  output logic [10:0]      m_y,
  output logic             m_sof,
  output logic             m_eol,
  output logic             m_eof
);
  win5 #(.DW(12), .SBW(1), .MAXW(2048)) u_win5 (
    .clk(clk), .rst(rst), .ce(ce), .width(width), .height(height),
    .in_valid(in_valid), .in_data(in_data), .in_sb(in_sb),
    .out_valid(w_valid), .out_win(w_win), .out_sb(w_sb), .out_x(w_x), .out_y(w_y),
    .out_sof(w_sof), .out_eol(w_eol), .out_eof(w_eof), .busy(busy));

  dpc #(.SBW(1)) u_dpc (
    .clk(clk), .rst(rst), .ce(ce), .in_valid(w_valid), .in_win(w_win), .in_sb(w_sb),
    .in_x(w_x), .in_y(w_y), .in_sof(w_sof), .in_eol(w_eol), .in_eof(w_eof),
    .dpc_t(dpc_t), .bypass(dpc_bypass),
    .out_valid(d_valid), .out_pix(d_pix), .out_fire(d_fire), .out_sb(d_sb),
    .out_x(d_x), .out_y(d_y), .out_sof(d_sof), .out_eol(d_eol), .out_eof(d_eof));

  demosaic #(.SBW(1)) u_dem (
    .clk(clk), .rst(rst), .ce(ce), .in_valid(w_valid), .in_win(w_win), .in_sb(w_sb),
    .in_x(w_x), .in_y(w_y), .in_sof(w_sof), .in_eol(w_eol), .in_eof(w_eof),
    .cfa_phase(cfa_phase), .mode(dem_mode), .bypass(dem_bypass),
    .out_valid(m_valid), .out_rgb(m_rgb), .out_sb(m_sb),
    .out_x(m_x), .out_y(m_y), .out_sof(m_sof), .out_eol(m_eol), .out_eof(m_eof));
endmodule
