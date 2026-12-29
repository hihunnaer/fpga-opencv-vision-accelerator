// Randomized scoreboard test of rtl/skid_buffer.sv (Icarus): random producer
// (pushes whenever in_ready & coin), random consumer; every beat must come out
// once, in order; out_valid/out_data stable while stalled; with out_ready
// always 1 the producer is never throttled.  Prints "UNIT_SKID PASS/FAIL".
`timescale 1ns/1ps
module tb_skid_icarus;
    logic clk = 0, rst = 1;
    always #5 clk = ~clk;
    logic in_valid, in_ready, out_valid, out_ready;
    logic [15:0] in_data, out_data;
    skid_buffer #(.W(16)) dut (.clk, .rst, .in_valid, .in_data, .in_ready, .out_valid, .out_data, .out_ready);
    integer sent = 0, got = 0, errors = 0, cyc = 0, phase = 0, throttled = 0;
    logic p_stall; logic [15:0] p_data;
    always @(posedge clk) begin
        if (rst) begin
            in_valid <= 0; out_ready <= 0; p_stall <= 0;
        end else begin
            cyc <= cyc + 1;
            if (in_valid && in_ready) sent = sent + 1;
            if (out_valid && out_ready) begin
                if (out_data !== got[15:0]) begin errors = errors + 1; $display("got %h exp %h", out_data, got[15:0]); end
                got = got + 1;
            end
            if (p_stall && !(out_valid && out_data == p_data)) begin errors = errors + 1; $display("unstable while stalled"); end
            p_stall <= out_valid && !out_ready;
            p_data  <= out_data;
            if (phase == 1 && !in_ready) throttled = throttled + 1;
            // producer: data = sequence number of the beat
            in_valid <= (phase == 1) ? 1'b1 : (($urandom % 100) < 70);
            in_data  <= sent[15:0];
            out_ready <= (phase == 1) ? 1'b1 : (($urandom % 100) < 40);
        end
    end
    initial begin
        repeat (3) @(posedge clk); rst = 0;
        repeat (20000) @(posedge clk);
        phase = 1;                       // full throughput section
        repeat (5000) @(posedge clk);
        phase = 2;
        repeat (100) @(posedge clk);
        if (got == 0 || sent - got > 2 || throttled > 2) errors = errors + 1;
        if (errors == 0) $display("UNIT_SKID PASS sent=%0d got=%0d", sent, got);
        else $display("UNIT_SKID FAIL errors=%0d sent=%0d got=%0d throttled=%0d", errors, sent, got, throttled);
        $finish;
    end
endmodule
