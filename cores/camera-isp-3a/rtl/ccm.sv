// Colour-correction matrix: out_i = clamp((sum_j c_ij * in_j + 512) >>> 10, 0, 4095)
// c s16 Q10.  9 multipliers (13b signed x 16b signed, fits MULT18X18D) on
// registered operands with registered products, then a 2-level pipelined
// adder tree.  Latency 4 (all stages advance on ce).  Bypass: identity.
module ccm #(
    parameter SBW = 4
) (
    input  logic           clk,
    input  logic           rst,
    input  logic           ce,
    input  logic           in_valid,
    input  logic [35:0]    in_rgb,        // {R, G, B} u12
    input  logic [SBW-1:0] in_sb,
    input  logic [143:0]   coef,          // c_ij at (i*3+j)*16 (i = out R,G,B; j = in R,G,B)
    input  logic           bypass,
    output logic           out_valid,
    output logic [35:0]    out_rgb,
    output logic [SBW-1:0] out_sb
);
    logic [3:0]     v;
    logic [SBW-1:0] sb1, sb2, sb3;
    logic [35:0]    d1, d2, d3;              // bypass delay line
    logic [35:0]    a1;                      // operands {R,G,B}
    logic [143:0]   c1;
    logic [260:0]   p2;                      // 9 x s29 products
    logic [89:0]    s3a, s3b;                // 3 x s30 partial sums

    always_ff @(posedge clk) begin
        if (rst)     v <= 4'd0;
        else if (ce) v <= {v[2:0], in_valid};
    end
    assign out_valid = v[3];

    // operand j (0 R, 1 G, 2 B) as signed 13 bit
    function automatic signed [12:0] opnd(input logic [35:0] rgb, input integer j);
        opnd = $signed({1'b0, rgb[(2-j)*12 +: 12]});
    endfunction

    function automatic [11:0] clamp12(input logic signed [29:0] s);
        logic signed [29:0] q;
        q = s >>> 10;
        if (q[29])                  clamp12 = 12'd0;
        else if (q[28:12] != 17'd0) clamp12 = 12'd4095;
        else                        clamp12 = q[11:0];
    endfunction

    genvar gi, gj;
    generate
        for (gi = 0; gi < 3; gi = gi + 1) begin : g_row
            for (gj = 0; gj < 3; gj = gj + 1) begin : g_col
                logic signed [12:0] a;
                logic signed [15:0] c;
                logic signed [28:0] p;
                assign a = opnd(a1, gj);
                assign c = $signed(c1[(gi*3+gj)*16 +: 16]);
                assign p = a * c;
                always_ff @(posedge clk) if (ce) p2[(gi*3+gj)*29 +: 29] <= p;
            end
            logic signed [29:0] pa, pb, pc, sa, sb, st;
            assign pa = $signed({p2[(gi*3+0)*29 + 28], p2[(gi*3+0)*29 +: 29]});
            assign pb = $signed({p2[(gi*3+1)*29 + 28], p2[(gi*3+1)*29 +: 29]});
            assign pc = $signed({p2[(gi*3+2)*29 + 28], p2[(gi*3+2)*29 +: 29]});
            assign sa = $signed(s3a[gi*30 +: 30]);
            assign sb = $signed(s3b[gi*30 +: 30]);
            assign st = sa + sb;
            always_ff @(posedge clk) begin
                if (ce) begin
                    s3a[gi*30 +: 30] <= pa + pb;
                    s3b[gi*30 +: 30] <= pc + 30'sd512;
                    out_rgb[(2-gi)*12 +: 12] <= bypass ? d3[(2-gi)*12 +: 12] : clamp12(st);
                end
            end
        end
    endgenerate

    always_ff @(posedge clk) begin
        if (ce) begin
            a1  <= in_rgb;
            c1  <= coef;
            sb1 <= in_sb;  d1 <= in_rgb;
            sb2 <= sb1;    d2 <= d1;
            sb3 <= sb2;    d3 <= d2;
            out_sb <= sb3;
        end
    end
endmodule
