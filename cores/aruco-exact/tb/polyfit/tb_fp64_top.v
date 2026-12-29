// Top for the fp64 Verilator test: ae_fp64mul + ae_i2d at the widths used by ae_polyfit.
module tb_fp64_top (
    input  wire        clk,
    input  wire        rst_n,
    input  wire        start,
    input  wire [63:0] a,
    input  wire [63:0] b,
    output wire        done,
    output wire        busy,
    output wire [63:0] y,
    input  wire [52:0] iv,
    output wire [63:0] d53,
    output wire [63:0] d46,
    output wire [63:0] d32
);
    ae_fp64mul u_mul (.clk(clk), .rst_n(rst_n), .start(start), .a(a), .b(b),
                      .done(done), .busy(busy), .y(y));
    // the three widths with the three pipeline depths (outputs read after 3 clocks)
    ae_i2d #(.IW(53), .LAT(0)) u_i53 (.clk(clk), .v(iv), .d(d53));
    ae_i2d #(.IW(46), .LAT(2)) u_i46 (.clk(clk), .v(iv[45:0]), .d(d46));
    ae_i2d #(.IW(32), .LAT(1)) u_i32 (.clk(clk), .v(iv[31:0]), .d(d32));
endmodule
