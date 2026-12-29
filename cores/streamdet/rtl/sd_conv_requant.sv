// sd_conv_requant -- one pipelined requant lane (free running, 1 value per clock, LAT = 5).
//
//   a   = acc + bias (exact, ACCW-bit signed; bias already folded into the accumulator)
//   t   = a * M0                         (>= 48-bit signed; here 17+ACCW bits)
//   y   = (t + 2^(s-1)) >>> s            computed as  ((t >>> (s-1)) + 1) >>> 1   (exact:
//                                        floor((floor(t/2^(s-1)) + 1)/2) == floor((t+2^(s-1))/2^s))
//   out = clamp(y, 0, 255)               OUT_KIND 0 (ReLU + saturate, uint8)
//         clamp(y, -32768, 32767)        OUT_KIND 1 (int16)
// Stages:
//   R1  partial products  pl = a[LOW-1:0]*M0 (LOWu x 16u), ph = a[ACCW-1:LOW]*M0 (signed x 17s)
//       -> two 18x18 DSP multipliers (MULT18X18D) per lane for ACCW <= 35 (LOW = 17, default)
//       LOW = 16 (iCE40 nano, docs/nano.md): pl is a 16u x 16u product = one SB_MAC16
//   R2  t = (ph << 17) + pl          (single wide add)
//   R3  u = t >>> (s-1)              (barrel shifter, 6 mux levels; wiring only when SHIFT != 0)
//   R4  v = (u + 1) >>> 1
//   R5  clamp
`default_nettype none
module sd_conv_requant #(
    parameter int ACCW     = 33,
    parameter int OUT_KIND = 0,
    parameter int LOW      = 17,      // split point of the a*M0 product (low part unsigned)
    parameter int SHIFT    = 0,       // 0: shift from sm1 (barrel shifter); 1..47: constant shift
                                      //    (every channel of the layer has this shift, nano)
    parameter int OBITS    = (OUT_KIND == 0) ? 8 : 16
) (
    input  wire              clk,
    input  wire [ACCW-1:0]   acc,     // acc + bias, signed
    input  wire [15:0]       m0,      // uint16
    input  wire [5:0]        sm1,     // shift - 1  (0..46)
    output reg  [OBITS-1:0]  y
);
    localparam int HW = ACCW - LOW;           // high part width (signed)
    localparam int TW = ACCW + 17;            // product width (signed)

    // R1
    reg [LOW+15:0]      pl;
    reg signed [HW+16:0] ph;
    reg [5:0]           sm1_1;
    wire [LOW-1:0]      a_lo = acc[LOW-1:0];
    wire signed [HW-1:0] a_hi = $signed(acc[ACCW-1:LOW]);
    always @(posedge clk) begin
        pl    <= a_lo * m0;
        ph    <= a_hi * $signed({1'b0, m0});
        sm1_1 <= sm1;
    end

    // R2
    reg signed [TW-1:0] t;
    reg [5:0]           sm1_2;
    always @(posedge clk) begin
        t     <= ($signed(TW'(ph)) <<< LOW) + $signed(TW'(pl));
        sm1_2 <= sm1_1;
    end

    // R3
    reg signed [TW-1:0] u;
    generate
        if (SHIFT == 0) begin : g_var
            always @(posedge clk) u <= t >>> sm1_2;
        end else begin : g_const
            always @(posedge clk) u <= t >>> (SHIFT - 1);
            wire unused_sm1 = &{1'b0, sm1_2};
        end
    endgenerate

    // R4
    reg signed [TW-1:0] v;
    always @(posedge clk) v <= (u + TW'(1)) >>> 1;

    // R5
    // Sign-extend INT16_MIN explicitly. Yosys 0.33 misreads a negated sized cast here.
    localparam signed [TW-1:0] LO = (OUT_KIND == 0) ? TW'(0) : {{(TW-16){1'b1}}, 16'h8000};
    localparam signed [TW-1:0] HI = (OUT_KIND == 0) ? TW'(255) :  TW'(32767);
    always @(posedge clk) begin
        if (v < LO)      y <= LO[OBITS-1:0];
        else if (v > HI) y <= HI[OBITS-1:0];
        else             y <= v[OBITS-1:0];
    end
endmodule
`default_nettype wire
