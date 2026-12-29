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
        // stage 3, the write on the edge into stage 4, i.e. before the frame's last
        // pixel can enter the output buffer (eof_push), which is when `publish` fires.
        // Forwarding: the read of pixel P on edge e returns the old value if the
        // previous pixel wrote the same bin on edge e; the last written (bin, value)
        // is forwarded.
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
        
            // stage 3 (after the read edge)
            logic        v3, sof3;
            logic [5:0]  b3;
            logic [22:0] rd3;
            // last write (for forwarding)
            logic        wr_last;           // a write happened on the most recent ce edge
            logic [5:0]  wb_last;
            logic [22:0] wv_last;
        
            logic [22:0] cur, nxt;
 000201     always_comb begin
 13753854         if (sof3 || !flag_acc[b3])               cur = 23'd0;
 1816087         else if (wr_last && wb_last == b3)       cur = wv_last;
 5093304         else                                     cur = rd3;
 000201         nxt = cur + 23'd1;
            end
        
            logic we;
            assign we = ce && v3;
        
 20663044     always_ff @(posedge clk) begin
 2143630         if (ce) rd3 <= mem[{bank, in_y[7:2]}];
 2133884         if (we) mem[{bank, b3}] <= nxt;
            end
        
 20663044     always_ff @(posedge clk) begin
 019974         if (rst) begin
 019974             v3 <= 1'b0; sof3 <= 1'b0; b3 <= '0;
 019974             wr_last <= 1'b0; wb_last <= '0; wv_last <= '0;
 019974             flag_acc <= '0;
 2143630         end else if (ce) begin
 18499440             v3      <= in_valid && !in_drop;
 18499440             sof3    <= in_valid && in_sof;
 18499440             b3      <= in_y[7:2];
 18499440             wr_last <= v3;
 2133600             if (v3) begin
 2133600                 wb_last <= b3;
 2133600                 wv_last <= nxt;
 2133600                 flag_acc <= (sof3 ? 64'd0 : flag_acc) | (64'd1 << b3);
 16365840             end else if (sof3) begin
%000000                 flag_acc <= 64'd0;      // first pixel of the frame was dropped
                    end
                end
            end
        
 20663044     always_ff @(posedge clk) begin
 000816         if (vis_rst) begin
 000816             bank     <= 1'b0;
 000816             flag_vis <= '0;
 000981         end else if (publish) begin
 000981             bank     <= ~bank;
 000981             flag_vis <= flag_acc;
                end
            end
        
            // AXI read port: visible bank = ~bank; 1-cycle synchronous read
            logic [22:0] rb;
            logic        fb;
 20663044     always_ff @(posedge clk) begin
 20663044         rb <= mem[{~bank, rd_idx}];
 20663044         fb <= flag_vis[rd_idx];
            end
            assign rd_data = fb ? rb : 23'd0;
        
        `ifndef SYNTHESIS
            // publication never coincides with a histogram write of the same frame
 019974     always_ff @(posedge clk) if (!rst) assert (!(publish && we));
        `endif
        endmodule
        
