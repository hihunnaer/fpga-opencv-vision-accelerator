//      // verilator_coverage annotation
        // AE statistics: 64-bin luma histogram (stretch goal "AE").
        //   bin = Y >> 2, Y = BT.601 full-range luma of the gamma output (taken from
        //   CSC stage 2, so it is the same Y as cv2.COLOR_RGB2YCrCb, also in RGB mode).
        //   23-bit count per bin (2048x2048 = 2^22 pixels can fall in one bin); pixels with drop = 1 are not counted.
        // Storage: one 128 x 23 RAM = 2 banks (accumulate / visible), 1 write port +
        // 2 synchronous read ports (pipeline read-modify-write, AXI read) -> EBR.
        // Clearing: a 64-bit "touched" flag vector per bank instead of a clear pass:
        // the first pixel of a frame starts a fresh bank (count = 0 for every bin
        // whose flag is not set).
        // Publication is shared with the AWB statistics hand-shake (spec §3.4): when
        // `publish` (= awb done && accept) is high the banks swap and the visible
        // flags take the accumulating flags.  So the histogram is frozen while
        // stats_ready = 1, discarded for aborted frames, and reset by the hard reset
        // only (bank pointer, visible flags).
        // Timing: Y is valid at CSC stage 2; the read happens on the ce edge into
        // stage 3, the old count is registered on the edge into stage 4 and the
        // incremented count written on the edge after that, still before the frame's
        // last pixel can enter the output buffer (eof_push, CSC stage 5), which is
        // when `publish` fires.
        // Forwarding: pixel P (stage 3) sees the count of P-1 (stage 4, not yet
        // written) and of P-2 (written on the edge of P's read, which returns the old
        // value); the newer one wins.
        module ae_hist (
            input  logic        clk,
            input  logic        rst,        // datapath reset (hard or soft)
            input  logic        vis_rst,    // hard reset: bank pointer + visible flags
            input  logic        ce,
            input  logic        in_valid,   // CSC stage-2 valid
            /* verilator lint_off UNUSEDSIGNAL */
            input  logic [7:0]  in_y,       // bin = in_y[7:2]
            /* verilator lint_on UNUSEDSIGNAL */
            input  logic        in_drop,
            input  logic        in_sof,
            input  logic        publish,
            input  logic [5:0]  rd_idx,     // AXI read port (visible bank)
            output logic [22:0] rd_data
        );
            logic [22:0] mem [0:127];
            logic        bank;              // accumulating bank
            logic [63:0] flag_acc, flag_vis;
        
            // stage 3 (after the read edge): pixel P, raw RAM data
            logic        v3, sof3;
            logic [5:0]  b3;
            logic [22:0] rd3;
            // stage 4: pixel P-1, its old count c4 (written as c4 + 1 on the next edge)
            logic        v4;
            logic [5:0]  b4;
            logic [22:0] c4, n4;
            // last write (edge of the read of P): pixel P-2
            logic        wr_last;
            logic [5:0]  wb_last;
            logic [22:0] wv_last;
        
            // the RAM output only feeds a mux into c4; the increment runs from c4
            // (bug_log #38: RAM DO -> mux -> +1 -> RAM DI was the 2 px/clk critical path)
            logic [22:0] cur;
            assign n4 = c4 + 23'd1;
 001197     always_comb begin
 49140786         if (sof3 || !flag_acc[b3])               cur = 23'd0;
 3017228         else if (v4 && b4 == b3)                 cur = n4;        // P-1, not yet written
 1055750         else if (wr_last && wb_last == b3)       cur = wv_last;   // P-2, written on the read edge
 13413988         else                                     cur = rd3;
            end
        
            logic we;
            assign we = ce && v4;
        
 66626555     always_ff @(posedge clk) begin
 1102622         if (ce) rd3 <= mem[{bank, in_y[7:2]}];
 5147068         if (we) mem[{bank, b4}] <= n4;
            end
        
 66626555     always_ff @(posedge clk) begin
 113715         if (rst) begin
 113715             v3 <= 1'b0; sof3 <= 1'b0; b3 <= '0;
 113715             v4 <= 1'b0; b4 <= '0; c4 <= '0;
 113715             wr_last <= 1'b0; wb_last <= '0; wv_last <= '0;
 113715             flag_acc <= '0;
 1101425         end else if (ce) begin
 65411415             v3      <= in_valid && !in_drop;
 65411415             sof3    <= in_valid && in_sof;
 65411415             b3      <= in_y[7:2];
 65411415             v4      <= v3;
 65411415             b4      <= b3;
 65411415             c4      <= cur;
 65411415             wr_last <= v4;
 65411415             wb_last <= b4;
 65411415             wv_last <= n4;
 5147068             if (v3) begin
 5147068                 flag_acc <= (sof3 ? 64'd0 : flag_acc) | (64'd1 << b3);
 60264347             end else if (sof3) begin
%000000                 flag_acc <= 64'd0;      // first pixel not counted (outside the statistics window)
                    end
                end
            end
        
 66626555     always_ff @(posedge clk) begin
 076608         if (vis_rst) begin
 076608             bank     <= 1'b0;
 076608             flag_vis <= '0;
 000897         end else if (publish) begin
 000897             bank     <= ~bank;
 000897             flag_vis <= flag_acc;
                end
            end
        
            // AXI read port: visible bank = ~bank; 1-cycle synchronous read
            logic [22:0] rb;
            logic        fb;
 66626555     always_ff @(posedge clk) begin
 66626555         rb <= mem[{~bank, rd_idx}];
 66626555         fb <= flag_vis[rd_idx];
            end
            assign rd_data = fb ? rb : 23'd0;
        
        `ifndef SYNTHESIS
            // publication never coincides with a histogram write of the same frame
 113715     always_ff @(posedge clk) if (!rst) begin
 66512840         assert (!(publish && we));
            end
        `endif
        endmodule
        
