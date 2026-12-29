// Event counter crossing clock domains: counted in the source domain (one
// increment per source clock at most), kept in gray code (one bit changes per
// increment), read in the destination domain through a 2-FF synchronizer and
// converted back to binary.  A synchronized gray value is always a value the
// counter really had (one or two destination clocks old), never a torn one.
// SYNC = 1: same clock, no synchronizer.
module csi2_gcnt #(
    parameter W    = 16,
    parameter SYNC = 0
) (
    input  logic         sclk,
    input  logic         srst,
    input  logic         inc,
    input  logic         dclk,
    input  logic         drst,
    output logic [W-1:0] count
);
    logic [W-1:0] bin, gray, q1, q2;
    logic [W-1:0] bin_n;
    assign bin_n = bin + {{(W-1){1'b0}}, 1'b1};
    always_ff @(posedge sclk) begin
        if (srst) begin
            bin <= '0; gray <= '0;
        end else if (inc) begin
            bin  <= bin_n;
            gray <= bin_n ^ (bin_n >> 1);
        end
    end
    generate
        if (SYNC) begin : s
            assign q2 = gray;
            assign q1 = gray;
        end else begin : a
            always_ff @(posedge dclk) begin
                if (drst) begin q1 <= '0; q2 <= '0; end
                else begin q1 <= gray; q2 <= q1; end
            end
        end
    endgenerate
    integer i;
    always_comb begin
        count[W-1] = q2[W-1];
        for (i = W - 2; i >= 0; i = i - 1) count[i] = count[i+1] ^ q2[i];
    end
    /* verilator lint_off UNUSEDSIGNAL */
    logic [W-1:0] unused_q1;
    /* verilator lint_on UNUSEDSIGNAL */
    assign unused_q1 = q1;
endmodule
