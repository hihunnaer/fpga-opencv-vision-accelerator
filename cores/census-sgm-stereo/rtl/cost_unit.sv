// Hamming cost volume: C(d) = popcount(cL(x) ^ cR(x-d)), C = 24 for x < d.
// CB = 48 (7x7 census build): C(d) = popcount >> 1, so the cost stays 0..24 (5 b).
// The right census codes travel through a (D-1)-deep register delay line;
// slot d-1 holds cR(x-d). The delay line shifts on every ce tick (the census
// stream has exactly one tick per raster position, so x-d is always D ticks back).
module cost_unit #(
    parameter D = 64,
    parameter CB = 24               // census code bits: 24 (5x5) or 48 (7x7)
) (
    input  wire           clk,
    input  wire           ce,
    input  wire [CB-1:0]  cl,
    input  wire [CB-1:0]  cr,
    input  wire [10:0]    x,
    output reg  [D*5-1:0] cost
);
    function [5:0] popcount;
        input [CB-1:0] v;
        integer i;
        reg [5:0] s;
        begin
            s = 6'd0;
            for (i = 0; i < CB; i = i + 1) s = s + {5'd0, v[i]};
            popcount = s;
        end
    endfunction

    reg  [CB*D-1:0] dl;            // dl[(d-1)*CB +: CB] = cR(x-d) for d >= 1
    wire [CB*D-1:0] crx = {dl[CB*(D-1)-1:0], cr};   // crx[d*CB +: CB] = cR(x-d)
    always @(posedge clk) if (ce) dl <= crx;

    genvar d;
    generate
        for (d = 0; d < D; d = d + 1) begin : g
            wire [5:0] pcf = popcount(cl ^ crx[d*CB +: CB]);
            wire [4:0] pc  = (CB == 48) ? pcf[5:1] : pcf[4:0];
            if (CB == 48) begin : u48
                wire unused_lsb = pcf[0];
            end else begin : u24
                wire unused_msb = pcf[5];
            end
            if (d == 0) begin : d0
                always @(posedge clk) if (ce) cost[d*5 +: 5] <= pc;
            end else begin : dn
                always @(posedge clk) if (ce) cost[d*5 +: 5] <= (x < d) ? 5'd24 : pc;
            end
        end
    endgenerate
endmodule
