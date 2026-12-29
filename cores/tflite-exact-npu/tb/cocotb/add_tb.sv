// cocotb wrapper (v1.4): the ADD datapath as wired in npu_top = add_unit (input stage) followed
// by the PPU (bias 0, output multiplier / shift, zp_out, act_min, double rounding).
module add_tb (
    input  logic          clk,
    input  logic          rst,
    input  logic          in_valid,
    input  logic          in_sec,
    input  logic [63:0]   in_data,
    input  logic [9:0]    c1,
    input  logic [30:0]   m1,
    input  logic [4:0]    rs1,
    input  logic [9:0]    c2,
    input  logic [30:0]   m2,
    input  logic [4:0]    rs2,
    input  logic [30:0]   mo,
    input  logic [4:0]    rso,
    input  logic [7:0]    zp_out,
    input  logic [7:0]    act_min,
    output logic          sum_valid,
    output logic [255:0]  sum,
    output logic          out_valid,
    output logic [63:0]   q_s8
);
    logic [11:0] side_o;
    /* verilator lint_off UNUSEDSIGNAL */
    logic [63:0] q_u8;
    /* verilator lint_on UNUSEDSIGNAL */
    add_unit #(.SW(12)) u_add (
        .clk(clk), .rst(rst), .ce(1'b1), .in_valid(in_valid), .in_sec(in_sec), .in_data(in_data),
        .in_side(12'd0), .c1(c1), .m1(m1), .rs1(rs1), .c2(c2), .m2(m2), .rs2(rs2),
        .out_valid(sum_valid), .out_sum(sum), .out_side(side_o)
    );
    ppu #(.COLS(8)) u_ppu (
        .clk(clk), .rst(rst), .ce(1'b1), .in_valid(sum_valid), .acc(sum), .bias(256'd0),
        .mult({8{mo}}), .rs({8{rso}}), .mode(8'd0), .zp_out({8{zp_out}}), .act_min({8{act_min}}),
        .out_valid(out_valid), .q_s8(q_s8), .q_u8(q_u8)
    );
endmodule
