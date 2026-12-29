// Exhaustive self-check of sd_conv_mul4x8 (all 16 x 256 operand pairs) against w*x.
// Run with and without +define+SD_MUL_DSP (tb/cocotb/conv/run_all.sh does both).
`timescale 1ns/1ps
module tb_mul4x8;
    reg  [3:0] w;
    reg  [7:0] x;
    wire signed [11:0] p;
    integer i, j, err;
    sd_conv_mul4x8 dut (.w(w), .x(x), .p(p));
    initial begin
        err = 0;
        for (i = 0; i < 16; i = i + 1)
            for (j = 0; j < 256; j = j + 1) begin
                w = i[3:0];
                x = j[7:0];
                #1;
                if (p !== 12'($signed(w) * $signed({1'b0, x}))) begin
                    err = err + 1;
                    if (err < 5) $display("MISMATCH w=%0d x=%0d p=%0d", $signed(w), x, p);
                end
            end
        if (err == 0) $display("PASS tb_mul4x8 (4096 cases)");
        else          $display("FAIL tb_mul4x8 %0d mismatches", err);
        $finish;
    end
endmodule
