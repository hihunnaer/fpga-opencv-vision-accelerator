//      // verilator_coverage annotation
        // Accumulator RAM (1024 x COLS x s32, COLS = 8 by default) with read-modify-write.
        //   cycle P   : in_valid (psum from the array) -> ACC read address
        //   cycle P+1 : ACC data; sum = (first ? 0 : acc) + sext(psum) -> registered
        //   cycle P+2 : non-last K-tile: ACC write; last K-tile: out_valid/out_sum (to the PPU)
        // Hazard-free if the same address is not presented again within 3 cycles (KT_MIN >= 3).
        module acc_unit #(
            parameter int SW   = 12,  // sideband width passed through with the last K-tile
            parameter int COLS = 8    // lanes (output channels per N-tile)
        ) (
            input  logic          clk,
            input  logic          rst,
            input  logic          ce,
            input  logic          in_valid,
            input  logic [COLS*20-1:0] in_psum,
            input  logic          in_first,
            input  logic          in_last,
            input  logic [9:0]    in_addr,
            input  logic [SW-1:0] in_side,
            output logic          out_valid,
            output logic [COLS*32-1:0] out_sum,
            output logic [SW-1:0] out_side
        );
            logic [COLS*32-1:0] acc_rdata;
            logic s1_v, s1_first, s1_last; logic [9:0] s1_acc; logic [SW-1:0] s1_side; logic [COLS*20-1:0] s1_psum;
            logic s2_v, s2_last; logic [9:0] s2_acc; logic [SW-1:0] s2_side; logic [COLS*32-1:0] s2_sum;
            logic [COLS*32-1:0] sum_c;
        
 10627892     always_ff @(posedge clk) begin
 000066         if (rst) begin
 000066             s1_v <= 1'b0; s2_v <= 1'b0;
 000528         end else if (ce) begin
 10627298             s1_v <= in_valid; s2_v <= s1_v;
                end
            end
            genvar g;
            generate
                for (g = 0; g < COLS; g = g + 1) begin : g_sum
                    assign sum_c[g*32 +: 32] = (s1_first ? 32'd0 : acc_rdata[g*32 +: 32]) +
                                               {{12{s1_psum[g*20+19]}}, s1_psum[g*20 +: 20]};
                end
            endgenerate
 10627892     always_ff @(posedge clk) begin
 000528         if (ce) begin
 10627364             s1_first <= in_first; s1_last <= in_last; s1_acc <= in_addr; s1_side <= in_side; s1_psum <= in_psum;
 10627364             s2_last <= s1_last; s2_acc <= s1_acc; s2_side <= s1_side; s2_sum <= sum_c;
                end
            end
            sdp_ram #(.DW(COLS*32), .AW(10)) u_acc (
                .clk(clk), .we(ce && s2_v && !s2_last), .waddr(s2_acc), .wdata(s2_sum),
                .re(ce && in_valid), .raddr(in_addr), .rdata(acc_rdata)
            );
            assign out_valid = s2_v && s2_last;
            assign out_sum   = s2_sum;
            assign out_side  = s2_side;
        endmodule
        
