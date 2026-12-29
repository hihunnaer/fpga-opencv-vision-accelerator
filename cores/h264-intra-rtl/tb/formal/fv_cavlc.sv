// Formal harness for h264_cavlc_blk (Stretch 5), bounded model check.
// One block with arbitrary (anyconst) coefficients -- any positions, any 16-bit values, at most
// NZ_MAX nonzero (bounds the unrolling: the block then ends within ~20 cycles) -- max_num in
// {4 (with nC = -1), 15, 16 (with nC 0..16)}, lanes >= max_num zero; started in cycle 1; code_ready = 1.
// Properties:
//   every codeword has 1 <= code_len <= 32
//   done within 24 cycles, exactly once; total_coeff == number of nonzero coefficients
//   number of codewords == 1 (coeff_token + T1 signs) + (TotalCoeff - T1) levels
//                        + (total_zeros coded: 0 < TotalCoeff < max_num)
//                        + run_before codes (one per coefficient while zerosLeft > 0, last excluded)
module fv_cavlc #(parameter int NZ_MAX = 4) (input logic clk);
    (* anyconst *) logic [255:0] coefs;
    (* anyconst *) logic [4:0]   max_num;
    (* anyconst *) logic [5:0]   nc;
    logic rst_n, start, code_valid, busy, done;
    logic [5:0]  code_len;
    logic [31:0] code_bits;
    logic [4:0]  total_coeff;
    logic [7:0]  t = 8'd0;   // cycle counter (explicit init)
    always @(posedge clk) t <= (t == 8'hff) ? t : t + 8'd1;
    assign rst_n = (t != 8'd0);
    assign start = (t == 8'd1);
    always @(*) begin
        assume (max_num == 5'd4 ? nc == 6'h3f : ((max_num == 5'd15 || max_num == 5'd16) && nc <= 6'd16));
        for (int k = 0; k < 16; k++) if (5'(k) >= max_num) assume (coefs[k*16 +: 16] == 16'd0);
        assume (tc <= 5'(NZ_MAX));
        // input contract of h264_cavlc_blk: |level| <= 2063 (Baseline CAVLC range; larger -> I_PCM upstream).
        // (Found by this check: without it a lane of 8192 is silently read as 0 -- 13-bit lanes.)
        for (int k = 0; k < 16; k++)
            assume ($signed(coefs[k*16 +: 16]) <= 16'sd2063 && $signed(coefs[k*16 +: 16]) >= -16'sd2063);
    end
    h264_cavlc_blk dut (.clk(clk), .rst_n(rst_n), .start(start), .coefs(coefs), .max_num(max_num), .nc(nc),
                        .code_valid(code_valid), .code_ready(1'b1), .code_len(code_len), .code_bits(code_bits),
                        .busy(busy), .done(done), .total_coeff(total_coeff));
    // reference counts
    logic [4:0] tc, t1, tz, nruns;
    always @(*) begin
        logic [4:0] zl, seen;
        logic       t1run;
        tc = '0; t1 = '0; tz = '0; nruns = '0; seen = '0; t1run = 1'b1;
        for (int k = 15; k >= 0; k--) if (coefs[k*16 +: 16] != 16'd0) tc = tc + 5'd1;
        // trailing ones: up to 3 consecutive +-1 from the highest frequency coefficient
        for (int k = 15; k >= 0; k--)
            if (coefs[k*16 +: 16] != 16'd0) begin
                if (t1run && t1 < 5'd3 && (coefs[k*16 +: 16] == 16'd1 || coefs[k*16 +: 16] == 16'hffff)) t1 = t1 + 5'd1;
                else t1run = 1'b0;
            end
        // total_zeros = zeros below the highest nonzero coefficient
        for (int k = 0; k < 16; k++)
            if (coefs[k*16 +: 16] == 16'd0) begin
                logic above;
                above = 1'b0;
                for (int j = k + 1; j < 16; j++) if (coefs[j*16 +: 16] != 16'd0) above = 1'b1;
                if (above) tz = tz + 5'd1;
            end
        // run_before: one code per coefficient (high to low) while zerosLeft > 0, except the last one
        zl = tz;
        for (int k = 15; k >= 0; k--)
            if (coefs[k*16 +: 16] != 16'd0) begin
                seen = seen + 5'd1;
                if (seen < tc && zl > 5'd0) begin
                    logic [4:0] r;
                    r = '0;
                    for (int j = k - 1; j >= 0; j--) begin
                        logic stop;
                        stop = 1'b0;
                        for (int i = j; i < k; i++) if (coefs[i*16 +: 16] != 16'd0) stop = 1'b1;
                        if (!stop) r = r + 5'd1;
                    end
                    nruns = nruns + 5'd1;
                    zl = zl - r;
                end
            end
    end
    logic [5:0] ncodes;
    logic       finished;
    always @(posedge clk) begin
        if (!rst_n) begin ncodes <= '0; finished <= 1'b0; end
        else begin
            if (code_valid) ncodes <= ncodes + 6'd1;
            if (done) finished <= 1'b1;
        end
    end
    always @(posedge clk) if (rst_n) begin
        if (code_valid) assert (code_len >= 6'd1 && code_len <= 6'd32);
        if (done) begin
            assert (!finished);
            assert (total_coeff == tc);
            assert (6'(ncodes) + 6'(code_valid) ==
                    6'd1 + 6'(tc - t1) + ((tc != 5'd0 && tc < max_num) ? 6'd1 : 6'd0) + 6'(nruns));
        end
        if (t == 8'd24) assert (finished);
    end
endmodule
