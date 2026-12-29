// fv_requant -- formal harness for rtl/sd_conv_requant.sv (v2.5 proof N2-rq, docs/formal.md "v2.5").
//
// The requant lane of the nano conv engine in isolation: acc (ACCW-bit signed), m0 (uint16) and sm1 are
// free every clock. Reference (contract §2, written from the contract, not from the RTL):
//     t = acc * M0 (signed, 64-bit);  y = (t + 2^(s-1)) >>> s;  out = clamp(y, 0, 255)  (OUT_KIND 0)
//                                                              clamp(y, -32768, 32767) (OUT_KIND 1)
// with s = SHIFT (constant-shift configuration of the nano engine) or sm1 + 1 (SHIFT 0). The reference is
// computed on the inputs of clock t and compared with the DUT output of clock t + 5 (LAT = 5).
// The lane is a feed-forward pipeline (no feedback): every output depends only on the inputs 5 clocks
// earlier, so a proof over 6 clocks from an arbitrary state (k-induction, k = 6) covers every behaviour.
// NM0 > 0: m0 restricted to the NM0 values in M0SET (16 bits each, value i at [16i +: 16]) -- the M0 values
// of one layer's q-ROM -- instead of free (used where the all-M0 proof did not finish, see requant.sby).
`default_nettype none
module fv_requant #(
    parameter int ACCW     = 17,
    parameter int LOW      = 16,
    parameter int SHIFT    = 4,
    parameter int OUT_KIND = 0,
    parameter int NM0      = 0,
    parameter logic [255:0] M0SET = '0
) (
    input wire            clk,
    input wire [ACCW-1:0] acc,
    input wire [15:0]     m0,
    input wire [5:0]      sm1
);
    localparam int OBITS = (OUT_KIND == 0) ? 8 : 16;
    wire [OBITS-1:0] y;
    sd_conv_requant #(.ACCW(ACCW), .OUT_KIND(OUT_KIND), .LOW(LOW), .SHIFT(SHIFT), .OBITS(OBITS)) dut (
        .clk(clk), .acc(acc), .m0(m0), .sm1(sm1), .y(y));

`ifdef FORMAL
    reg m0_ok;
    integer k;
    always @* begin
        m0_ok = (NM0 == 0);
        for (k = 0; k < 16; k = k + 1)
            if (k < NM0 && m0 == M0SET[16*k +: 16]) m0_ok = 1'b1;
    end
    always @* begin
        if (SHIFT == 0) assume (sm1 <= 6'd46);       // s = 1..47 (contract §2)
        assume (m0_ok);
    end
    // reference on the inputs of this clock
    reg signed [63:0] t, r;
    reg [OBITS-1:0]   ref_now;
    integer s;
    always @* begin
        s = (SHIFT == 0) ? (32'(sm1) + 1) : SHIFT;
        t = $signed({{(64 - ACCW){acc[ACCW-1]}}, acc}) * $signed({48'd0, m0});
        r = (t + (64'sd1 <<< (s - 1))) >>> s;
        if (OUT_KIND == 0) ref_now = (r < 0) ? 8'd0 : ((r > 64'sd255) ? 8'd255 : r[7:0]);
        else ref_now = OBITS'((r < -64'sd32768) ? -64'sd32768 : ((r > 64'sd32767) ? 64'sd32767 : r));
    end
    reg [OBITS-1:0] rd1, rd2, rd3, rd4, rd5;
    reg [2:0]       n = 3'd0;                       // clocks since the start (saturating at 5)
    always @(posedge clk) begin
        {rd5, rd4, rd3, rd2, rd1} <= {rd4, rd3, rd2, rd1, ref_now};
        if (n != 3'd5) n <= n + 3'd1;
    end
    always @(posedge clk) if (n == 3'd5) assert (y == rd5);
`endif
endmodule
`default_nettype wire
