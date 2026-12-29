// wta_miter: rtl/argmin_tree.sv (N=8, W=8) against a for-loop reference argmin with
// strict '<' (lowest index wins ties), delayed by the same pipeline latency.
// ce is free. The reference pipeline is a ce-gated delay line of the INPUT vector,
// so the comparison is valid once LAT ce-ticks have been taken (fill counter).
// For k-induction, helper assertions tie the tree's registered level-2 nodes
// (REG_EVERY=2: heights 2 and 3) to the reference argmin of the delayed halves.
module wta_miter_wrap #(
    parameter REG_EVERY = 2
) (
    input  wire        clk,
    input  wire        ce,
    input  wire [63:0] din
);
    localparam N = 8, W = 8, IW = 3;
    localparam LAT = (REG_EVERY == 0) ? 0 : (3 + REG_EVERY - 1) / REG_EVERY;

    wire [IW-1:0] idx;
    wire [W-1:0]  vmin;
    argmin_tree #(.N(N), .W(W), .REG_EVERY(REG_EVERY)) u_dut (
        .clk(clk), .ce(ce), .din(din), .idx(idx), .vmin(vmin));

    // reference argmin over lanes [lo, hi) of a vector, strict '<'
    function [IW+W-1:0] ref_argmin;
        input [63:0] v;
        input integer lo;
        input integer hi;
        integer j;
        reg [W-1:0] bv;
        reg [IW-1:0] bi;
        begin
            bv = v[lo*W +: W];
            bi = lo;
            for (j = 0; j < N; j = j + 1)
`ifdef NEG_TIE
                if (j > lo && j < hi && v[j*W +: W] <= bv) begin   // sanity mutation: must FAIL
`else
                if (j > lo && j < hi && v[j*W +: W] < bv) begin
`endif
                    bv = v[j*W +: W];
                    bi = j;
                end
            ref_argmin = {bi, bv};
        end
    endfunction

    // ce-gated input delay line (LAT stages) + fill counter
    reg [63:0] dl [0:2];
    reg [1:0]  fill = 2'd0;
    integer s;
    always @(posedge clk)
        if (ce) begin
            dl[0] <= din;
            for (s = 1; s < 3; s = s + 1) dl[s] <= dl[s-1];
            if (fill != 2'd3) fill <= fill + 2'd1;
        end

    wire [63:0] din_lat = (LAT == 0) ? din : dl[(LAT == 0) ? 0 : LAT - 1];
    wire [IW+W-1:0] ref_full = ref_argmin(din_lat, 0, 8);
    wire filled = (fill >= LAT);

`ifdef FORMAL
    always @* if (filled) begin
        assert (idx  == ref_full[W +: IW]);
        assert (vmin == ref_full[W-1:0]);
    end
`endif

    generate
        if (REG_EVERY == 2) begin : helper
            // driven by `connect -set` in the .sby script
            wire [IW+W-1:0] probe_n2;   // u_dut.nd[2].r.q : argmin of lanes 0..3, 1 tick late
            wire [IW+W-1:0] probe_n3;   // u_dut.nd[3].r.q : argmin of lanes 4..7, 1 tick late
            wire [IW+W-1:0] r2 = ref_argmin(dl[0], 0, 4);
            wire [IW+W-1:0] r3 = ref_argmin(dl[0], 4, 8);
`ifdef FORMAL
            always @* if (fill >= 2'd1) begin
                assert (probe_n2 == r2);
                assert (probe_n3 == r3);
            end
`endif
        end
    endgenerate
endmodule
