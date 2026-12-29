// h264_luma_dc_dequant: Intra16x16 luma DC reconstruction (encode_mb):
//   fdc = hadamard4x4(lev)
//   qp >= 36: dcY = (fdc * 16*V0) << (qp/6 - 6)
//   qp <  36: dcY = (fdc * 16*V0 + 2^(5-qp/6)) >> (6 - qp/6)   (arithmetic)
// with V0 = V[qp%6][0].  Combinational; output = exact low 16 bits of dcY.
//
// Simplification used (exact, d = qp/6):
//   X = fdc * V0
//   d >= 2 : dcY = X << (d-2)          (the rounding term is shifted out)
//   d == 1 : dcY = (X + 1) >>> 1
//   d == 0 : dcY = (X + 2) >>> 2
//   i.e. dcY = ((X << d) + 2) >>> 2 for every d.
// The low 16 bits of dcY depend only on bits [17:0] of X, so the Hadamard and
// the multiply are evaluated modulo 2^18 (18-bit wrap-around arithmetic).
// V0 multiply by two-term shift-add (vmul, no DSP).  lev/dc: spatial raster, 16 x signed 16b.
module h264_luma_dc_dequant (
    input  logic [16*16-1:0] lev,
    input  logic [5:0]       qp,
    output logic [16*16-1:0] dc
);
    localparam int XW = 18;

    logic [3:0] div6;
    logic [2:0] mod6;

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

    // ---- inverse Hadamard, modulo 2^18
    logic [16*XW-1:0] t, fdc;

    for (genvar r = 0; r < 4; r++) begin : g_h
        logic [XW-1:0] a, b, c, e, sp, sq, sm, sn;   // butterflies (fanout 2)
        assign a = XW'($signed(lev[(4*r+0)*16 +: 16]));
        assign b = XW'($signed(lev[(4*r+1)*16 +: 16]));
        assign c = XW'($signed(lev[(4*r+2)*16 +: 16]));
        assign e = XW'($signed(lev[(4*r+3)*16 +: 16]));
        assign sp = a + b;
        assign sq = c + e;
        assign sm = a - b;
        assign sn = c - e;
        assign t[(4*r+0)*XW +: XW] = sp + sq;    // a+b+c+e
        assign t[(4*r+1)*XW +: XW] = sp - sq;    // a+b-c-e
        assign t[(4*r+2)*XW +: XW] = sm - sn;    // a-b-c+e
        assign t[(4*r+3)*XW +: XW] = sm + sn;    // a-b+c-e
    end

    for (genvar k = 0; k < 4; k++) begin : g_v
        logic [XW-1:0] a, b, c, e, sp, sq, sm, sn;   // butterflies (fanout 2)
        assign a = t[(0+k)*XW +: XW];
        assign b = t[(4+k)*XW +: XW];
        assign c = t[(8+k)*XW +: XW];
        assign e = t[(12+k)*XW +: XW];
        assign sp = a + b;
        assign sq = c + e;
        assign sm = a - b;
        assign sn = c - e;
        assign fdc[(0+k)*XW +: XW]  = sp + sq;
        assign fdc[(4+k)*XW +: XW]  = sp - sq;
        assign fdc[(8+k)*XW +: XW]  = sm - sn;
        assign fdc[(12+k)*XW +: XW] = sm + sn;
    end

    // ---- scale + shift
    // x * V0 (mod 2^XW) without a multiplier, V0 in {10,11,13,14,16,18}:
    //   V0 = T1 +/- T2,  T1 in {8x, 16x},  T2 in {0, 2x, 3x}
    //   10=8+2 11=8+3 13=16-3 14=16-2 16=16+0 18=16+2   (3x = x + 2x)
    // vc = {t1_is_16x, t2sel[1:0], neg}; subtraction as add of ~T2 + 1.
    function automatic logic [3:0] vcode(input logic [2:0] m);
        case (m)
            3'd0:    vcode = {1'b0, 2'd1, 1'b0};    // 10
            3'd1:    vcode = {1'b0, 2'd2, 1'b0};    // 11
            3'd2:    vcode = {1'b1, 2'd2, 1'b1};    // 13
            3'd3:    vcode = {1'b1, 2'd1, 1'b1};    // 14
            3'd4:    vcode = {1'b1, 2'd0, 1'b0};    // 16
            default: vcode = {1'b1, 2'd1, 1'b0};    // 18
        endcase
    endfunction

    function automatic logic [XW-1:0] vmul(input logic [XW-1:0] x, input logic [3:0] vc);
        logic [XW-1:0] t1, t2;
        t1 = vc[3] ? (x << 4) : (x << 3);
        case (vc[2:1])
            2'd1:    t2 = x << 1;
            2'd2:    t2 = x + (x << 1);
            default: t2 = '0;
        endcase
        vmul = t1 + (t2 ^ {XW{vc[0]}}) + XW'(vc[0]);
    endfunction

    logic [3:0] vc;
    assign vc = vcode(mod6);

    for (genvar i = 0; i < 16; i++) begin : g_s
        logic [XW-1:0] f, x;
        logic [XW-2:0] xs;      // bits [XW-1:1] of x << d
        logic [15:0]   o;
        assign f = fdc[i*XW +: XW];
        assign x = vmul(f, vc);
        // all three cases in one shifter + incrementer:
        //   dcY = ((x << d) + 2) >> 2   (mod 2^16)
        //   d=0: (x+2)>>2   d=1: (2x+2)>>2 = (x+1)>>1   d>=2: bits [1:0] of
        //   x<<d are zero, so the +2 never carries and dcY = x << (d-2)
        assign xs = (XW-1)'((x << div6) >> 1);
        assign o  = xs[16:1] + {15'd0, xs[0]};
        assign dc[i*16 +: 16] = o;
    end
endmodule
