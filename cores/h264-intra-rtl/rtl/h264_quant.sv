// h264_quant: forward quantiser, one coefficient per cycle, latency 2 (LAT=2).
//   AC  : level = sign(w) * ((|w| * MF[qp%6][cls] + f) >> qbits)
//   DC  : (is_dc=1) MF class 0, shift qbits+1, rounding 2f
//   qbits = 15 + qp/6,  f = (1 << qbits) / 3, or / 6 when inter (P MBs, golden pframe.py)
//   (golden quant / quant_ac_block /
//   the dc_lev and c_dc lines of encode_mb).
// level is saturated to +-32767; big = (unsaturated |level| > 2063).
// Widths: w is 18b signed, |w| up to 131072 -> 18b unsigned; MF <= 13107 (14b);
// product <= 1 717 960 704 (31b); + 2f (< 2^25) still < 2^31 -> 32b unsigned
// sum, exact for EVERY 18-bit input and every qp 0..63 (qp/6 up to 10).
// cls = 3 (not a legal POS_CLASS) is treated as class 2.
// One 18x14 unsigned multiplier (maps to one MULT18X18D).
module h264_quant (
    input  logic               clk,
    input  logic               rst_n,
    input  logic               in_valid,
    input  logic signed [17:0] w,
    input  logic        [5:0]  qp,
    input  logic        [1:0]  cls,
    input  logic               is_dc,
    input  logic               inter,      // P MB rounding: f = 2^qbits/6 (= the /3 value >> 1)
    output logic               out_valid,
    output logic signed [15:0] level,
    output logic               big
);
    // ---------------- stage 0 (comb): qp/6, qp%6, MF, |w|
    logic [3:0]  div6;
    logic [2:0]  mod6;
    logic [1:0]  mcls;
    logic [13:0] mf;
    logic [17:0] absw;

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

    assign mcls = is_dc ? 2'd0 : ((cls == 2'd3) ? 2'd2 : cls);

    always_comb begin
        case ({mod6, mcls})
            {3'd0, 2'd0}: mf = 14'd13107;
            {3'd0, 2'd1}: mf = 14'd5243;
            {3'd0, 2'd2}: mf = 14'd8066;
            {3'd1, 2'd0}: mf = 14'd11916;
            {3'd1, 2'd1}: mf = 14'd4660;
            {3'd1, 2'd2}: mf = 14'd7490;
            {3'd2, 2'd0}: mf = 14'd10082;
            {3'd2, 2'd1}: mf = 14'd4194;
            {3'd2, 2'd2}: mf = 14'd6554;
            {3'd3, 2'd0}: mf = 14'd9362;
            {3'd3, 2'd1}: mf = 14'd3647;
            {3'd3, 2'd2}: mf = 14'd5825;
            {3'd4, 2'd0}: mf = 14'd8192;
            {3'd4, 2'd1}: mf = 14'd3355;
            {3'd4, 2'd2}: mf = 14'd5243;
            {3'd5, 2'd0}: mf = 14'd7282;
            {3'd5, 2'd1}: mf = 14'd2893;
            {3'd5, 2'd2}: mf = 14'd4559;
            default:      mf = 14'd0;
        endcase
    end

    // two's-complement magnitude; -131072 -> 18'h20000 (= 131072 unsigned)
    assign absw = w[17] ? (~w + 18'd1) : w;

    // ---------------- stage 1 registers: product + control
    logic        v1;
    logic [31:0] prod1;
    logic        neg1;
    logic        dc1, inter1;
    logic [3:0]  div1;

    always_ff @(posedge clk) begin
        if (!rst_n) v1 <= 1'b0;
        else        v1 <= in_valid;
        prod1 <= 32'(absw) * 32'(mf);
        neg1  <= w[17];
        dc1   <= is_dc;
        inter1 <= inter;
        div1  <= div6;
    end

    // ---------------- stage 2 (comb): + f, >> qbits, sign, saturate
    logic [24:0] f1;         // f = (1 << (15+div)) / 3, div 0..10
    logic [3:0]  sh2;
    logic [16:0] z2;
    logic [14:0] mag2;

    always_comb begin
        case (div1)
            4'd0:    f1 = 25'd10922;      // 2^15/3
            4'd1:    f1 = 25'd21845;      // 2^16/3
            4'd2:    f1 = 25'd43690;
            4'd3:    f1 = 25'd87381;
            4'd4:    f1 = 25'd174762;
            4'd5:    f1 = 25'd349525;
            4'd6:    f1 = 25'd699050;
            4'd7:    f1 = 25'd1398101;
            4'd8:    f1 = 25'd2796202;
            4'd9:    f1 = 25'd5592405;
            default: f1 = 25'd11184810;   // 2^25/3 (div 10, qp 60..63)
        endcase
    end

    // >> (15 + div + dc): constant part first, then a 17-bit shifter (0..11)
    assign sh2  = div1 + {3'd0, dc1};
    logic [24:0] fs;
    assign fs   = inter1 ? (f1 >> 1) : f1;     // floor(floor(2^q/3)/2) == floor(2^q/6)
    assign z2   = 17'((prod1 + (dc1 ? {6'd0, fs, 1'b0} : {7'd0, fs})) >> 15) >> sh2;  // <= 65536
    assign mag2 = z2[16:15] != 2'b00 ? 15'h7fff : z2[14:0];

    always_ff @(posedge clk) begin
        if (!rst_n) out_valid <= 1'b0;
        else        out_valid <= v1;
        level <= neg1 ? -$signed({1'b0, mag2}) : $signed({1'b0, mag2});
        big   <= (z2 > 17'd2063);
    end
endmodule
