// h264_dequant_ac: d = (level * V[qp%6][cls]) << (qp/6)   (golden dequant_ac),
// combinational, output = exact low 16 bits (two's complement wrap).
// Because only the low 16 bits are required and the operation is a ring
// homomorphism mod 2^16, everything is computed modulo 2^16: level (16b) x V
// by a two-term shift-add (vmul, no DSP), then a left shift by qp/6 (0..10).
// cls = 3 is treated as class 2.
module h264_dequant_ac (
    input  logic signed [15:0] level,
    input  logic        [5:0]  qp,
    input  logic        [1:0]  cls,
    output logic signed [15:0] d
);
    logic [3:0]  div6;
    logic [2:0]  mod6;
    logic [1:0]  mcls;
    logic [4:0]  v;
    logic [15:0] p;
    localparam int XW = 16;

    // qp -> {qp/6, qp%6} as a 64-entry ROM (qp 52..63 extrapolated)
    function automatic logic [6:0] qp_dm(input logic [5:0] q);
        case (q)
            6'd0: qp_dm = {4'd0, 3'd0}; 6'd1: qp_dm = {4'd0, 3'd1}; 6'd2: qp_dm = {4'd0, 3'd2};
            6'd3: qp_dm = {4'd0, 3'd3}; 6'd4: qp_dm = {4'd0, 3'd4}; 6'd5: qp_dm = {4'd0, 3'd5};
            6'd6: qp_dm = {4'd1, 3'd0}; 6'd7: qp_dm = {4'd1, 3'd1}; 6'd8: qp_dm = {4'd1, 3'd2};
            6'd9: qp_dm = {4'd1, 3'd3}; 6'd10: qp_dm = {4'd1, 3'd4}; 6'd11: qp_dm = {4'd1, 3'd5};
            6'd12: qp_dm = {4'd2, 3'd0}; 6'd13: qp_dm = {4'd2, 3'd1}; 6'd14: qp_dm = {4'd2, 3'd2};
            6'd15: qp_dm = {4'd2, 3'd3}; 6'd16: qp_dm = {4'd2, 3'd4}; 6'd17: qp_dm = {4'd2, 3'd5};
            6'd18: qp_dm = {4'd3, 3'd0}; 6'd19: qp_dm = {4'd3, 3'd1}; 6'd20: qp_dm = {4'd3, 3'd2};
            6'd21: qp_dm = {4'd3, 3'd3}; 6'd22: qp_dm = {4'd3, 3'd4}; 6'd23: qp_dm = {4'd3, 3'd5};
            6'd24: qp_dm = {4'd4, 3'd0}; 6'd25: qp_dm = {4'd4, 3'd1}; 6'd26: qp_dm = {4'd4, 3'd2};
            6'd27: qp_dm = {4'd4, 3'd3}; 6'd28: qp_dm = {4'd4, 3'd4}; 6'd29: qp_dm = {4'd4, 3'd5};
            6'd30: qp_dm = {4'd5, 3'd0}; 6'd31: qp_dm = {4'd5, 3'd1}; 6'd32: qp_dm = {4'd5, 3'd2};
            6'd33: qp_dm = {4'd5, 3'd3}; 6'd34: qp_dm = {4'd5, 3'd4}; 6'd35: qp_dm = {4'd5, 3'd5};
            6'd36: qp_dm = {4'd6, 3'd0}; 6'd37: qp_dm = {4'd6, 3'd1}; 6'd38: qp_dm = {4'd6, 3'd2};
            6'd39: qp_dm = {4'd6, 3'd3}; 6'd40: qp_dm = {4'd6, 3'd4}; 6'd41: qp_dm = {4'd6, 3'd5};
            6'd42: qp_dm = {4'd7, 3'd0}; 6'd43: qp_dm = {4'd7, 3'd1}; 6'd44: qp_dm = {4'd7, 3'd2};
            6'd45: qp_dm = {4'd7, 3'd3}; 6'd46: qp_dm = {4'd7, 3'd4}; 6'd47: qp_dm = {4'd7, 3'd5};
            6'd48: qp_dm = {4'd8, 3'd0}; 6'd49: qp_dm = {4'd8, 3'd1}; 6'd50: qp_dm = {4'd8, 3'd2};
            6'd51: qp_dm = {4'd8, 3'd3}; 6'd52: qp_dm = {4'd8, 3'd4}; 6'd53: qp_dm = {4'd8, 3'd5};
            6'd54: qp_dm = {4'd9, 3'd0}; 6'd55: qp_dm = {4'd9, 3'd1}; 6'd56: qp_dm = {4'd9, 3'd2};
            6'd57: qp_dm = {4'd9, 3'd3}; 6'd58: qp_dm = {4'd9, 3'd4}; 6'd59: qp_dm = {4'd9, 3'd5};
            6'd60: qp_dm = {4'd10, 3'd0}; 6'd61: qp_dm = {4'd10, 3'd1}; 6'd62: qp_dm = {4'd10, 3'd2};
            6'd63: qp_dm = {4'd10, 3'd3};
            default: qp_dm = 7'd0;
        endcase
    endfunction

    assign {div6, mod6} = qp_dm(qp);

    assign mcls = (cls == 2'd3) ? 2'd2 : cls;

    always_comb begin
        case ({mod6, mcls})
            {3'd0, 2'd0}: v = 5'd10;
            {3'd0, 2'd1}: v = 5'd16;
            {3'd0, 2'd2}: v = 5'd13;
            {3'd1, 2'd0}: v = 5'd11;
            {3'd1, 2'd1}: v = 5'd18;
            {3'd1, 2'd2}: v = 5'd14;
            {3'd2, 2'd0}: v = 5'd13;
            {3'd2, 2'd1}: v = 5'd20;
            {3'd2, 2'd2}: v = 5'd16;
            {3'd3, 2'd0}: v = 5'd14;
            {3'd3, 2'd1}: v = 5'd23;
            {3'd3, 2'd2}: v = 5'd18;
            {3'd4, 2'd0}: v = 5'd16;
            {3'd4, 2'd1}: v = 5'd25;
            {3'd4, 2'd2}: v = 5'd20;
            {3'd5, 2'd0}: v = 5'd18;
            {3'd5, 2'd1}: v = 5'd29;
            {3'd5, 2'd2}: v = 5'd23;
            default:      v = 5'd0;
        endcase
    end

    // x * V (mod 2^XW) for the dequant scale V, without a multiplier:
    //   V = T1 +/- T2,  T1 in {8x, 16x, 32x, 24x},  T2 in {0, x, 2x, 3x, 4x}
    //   10=8+2 11=8+3 13=16-3 14=16-2 16=16+0 18=16+2 20=16+4
    //   23=24-1 25=24+1 29=32-3          (3x = x + 2x: one shared adder)
    // vc = {t1sel[1:0], t2sel[2:0], neg}; subtraction as add of ~T2 + 1.
    function automatic logic [5:0] vcode(input logic [4:0] vv);
        case (vv)
            5'd10:   vcode = {2'd0, 3'd2, 1'b0};
            5'd11:   vcode = {2'd0, 3'd3, 1'b0};
            5'd13:   vcode = {2'd1, 3'd3, 1'b1};
            5'd14:   vcode = {2'd1, 3'd2, 1'b1};
            5'd16:   vcode = {2'd1, 3'd0, 1'b0};
            5'd18:   vcode = {2'd1, 3'd2, 1'b0};
            5'd20:   vcode = {2'd1, 3'd4, 1'b0};
            5'd23:   vcode = {2'd3, 3'd1, 1'b1};
            5'd25:   vcode = {2'd3, 3'd1, 1'b0};
            5'd29:   vcode = {2'd2, 3'd3, 1'b1};
            default: vcode = 6'd0;
        endcase
    endfunction

    function automatic logic [XW-1:0] vmul(input logic [XW-1:0] x, input logic [5:0] vc);
        logic [XW-1:0] x3, t1, t2;
        x3 = x + (x << 1);
        case (vc[5:4])
            2'd0:    t1 = x << 3;
            2'd1:    t1 = x << 4;
            2'd2:    t1 = x << 5;
            default: t1 = x3 << 3;
        endcase
        case (vc[3:1])
            3'd1:    t2 = x;
            3'd2:    t2 = x << 1;
            3'd3:    t2 = x3;
            3'd4:    t2 = x << 2;
            default: t2 = '0;
        endcase
        vmul = t1 + (t2 ^ {XW{vc[0]}}) + XW'(vc[0]);
    endfunction

    assign p = vmul(level, vcode(v));

    assign d = p << div6;
endmodule
