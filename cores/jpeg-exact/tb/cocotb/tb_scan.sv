// tb_scan: cocotb wrapper for the entropy back end, wired as in jpeg_enc_top:
//   huff_enc -> skid_buf(33) -> bit_packer -> byte_stuffer
// in  : symbol {last, tbl, dc, rs[7:0], mag[11:0]}
// out : {last, byte} of the stuffed scan
module tb_scan (
  input  logic        clk,
  input  logic        rst,
  input  logic [22:0] in_data,
  input  logic        in_valid,
  output logic        in_ready,
  output logic [8:0]  out_data,
  output logic        out_valid,
  input  logic        out_ready
);
  logic [32:0] h_data, h2_data;
  logic        h_valid, h_ready, h2_valid, h2_ready;
  logic [7:0]  p_byte, b_byte;
  logic        p_last, p_valid, p_ready, b_last;

  logic        cd_ren, miss;
  logic [9:0]  cd_raddr;
  huff_enc u_huff (.clk(clk), .rst(rst), .opt(1'b0), .in_data(in_data), .in_valid(in_valid), .in_ready(in_ready),
                   .out_data(h_data), .out_valid(h_valid), .out_ready(h_ready),
                   .cd_ren(cd_ren), .cd_raddr(cd_raddr), .cd_rdata(21'd0), .miss(miss));   // Annex K tables
  skid_buf #(.W(33)) u_sk (.clk(clk), .rst(rst), .in_data(h_data), .in_valid(h_valid), .in_ready(h_ready),
                           .out_data(h2_data), .out_valid(h2_valid), .out_ready(h2_ready));
  logic        p_raw;
  bit_packer u_pack (.clk(clk), .rst(rst), .in_data(h2_data), .in_valid(h2_valid), .in_ready(h2_ready),
                     .out_byte(p_byte), .out_last(p_last), .out_raw(p_raw), .out_valid(p_valid), .out_ready(p_ready));
  byte_stuffer u_stuff (.clk(clk), .rst(rst), .in_byte(p_byte), .in_last(p_last), .in_raw(p_raw), .in_valid(p_valid),
                        .in_ready(p_ready), .out_byte(b_byte), .out_last(b_last), .out_valid(out_valid),
                        .out_ready(out_ready));
  assign out_data = {b_last, b_byte};
endmodule
