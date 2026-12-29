//      // verilator_coverage annotation
        // 2-entry output skid buffer with a *registered* in_ready.
        //
        // in_ready (a flop) promises that a push in this cycle is accepted, whatever
        // out_ready does in this cycle.  It is computed from the occupancy *after*
        // the current cycle's push/pop: in_ready_next = (count_next <= 1).
        // With out_ready held high the buffer never fills (count <= 1), so a
        // producer that pushes every cycle keeps in_ready = 1 (full throughput).
        //
        // In isp_top, in_ready is the global datapath clock enable `ce`.
        module skid_buffer #(
            parameter W = 27
        ) (
            input  logic         clk,
            input  logic         rst,
            input  logic         in_valid,     // push = in_valid & in_ready
            input  logic [W-1:0] in_data,
            output logic         in_ready,     // registered
            output logic         out_valid,    // registered
            output logic [W-1:0] out_data,     // registered (head entry)
            input  logic         out_ready
        );
            logic [W-1:0] s1;                  // second entry
            logic [1:0]   count;
            logic         push, pop;
            logic [1:0]   count_next;
        
            assign push = in_valid & in_ready;
            assign pop  = out_valid & out_ready;
        
 000100     always_comb begin
 000100         count_next = count;
 501530         if (push && !pop)      count_next = count + 2'd1;
 494350         else if (!push && pop) count_next = count - 2'd1;
            end
        
 7801605     always_ff @(posedge clk) begin
 003531         if (rst) begin
 003531             count     <= 2'd0;
 003531             out_valid <= 1'b0;
 003531             in_ready  <= 1'b1;
 7798074         end else begin
 7798074             count     <= count_next;
 7798074             out_valid <= (count_next != 2'd0);
 7798074             in_ready  <= (count_next <= 2'd1);
                end
            end
        
            // data path (no reset needed)
 7801605     always_ff @(posedge clk) begin
 205469         if (push && !pop) begin
 073741             if (count == 2'd0) out_data <= in_data;
 131728             else               s1       <= in_data;
 205469         end else if (!push && pop) begin
 073741             if (count == 2'd2) out_data <= s1;
 328935         end else if (push && pop) begin
%000000             if (count == 2'd1) out_data <= in_data;
%000000             else begin                       // count == 2
%000000                 out_data <= s1;
%000000                 s1       <= in_data;
                    end
                end
            end
        
        `ifndef SYNTHESIS
            // simulation checks (cheap): never overflow / underflow
 003531     always_ff @(posedge clk) if (!rst) begin
 7798074         assert (count <= 2'd2);
 7798074         assert (!(push && count == 2'd2 && !pop));
 7798074         assert (out_valid == (count != 2'd0));
            end
        `endif
        
        `ifdef FORMAL
            // ---------------------------------------------------------------------
            // Formal properties (SymbiYosys, smtbmc/abc pdr).  Properties:
            //  * no data loss / duplication / reordering: the N-th accepted input
            //    (N = anyconst) is the N-th output, with the same data;
            //  * out_valid is held until the handshake; out_data stable while stalled;
            //  * occupancy consistent with ready.
            // ---------------------------------------------------------------------
            reg f_init = 1'b1;
            always @(posedge clk) f_init <= 1'b0;
            always @(*) if (f_init) assume (rst);
        
            (* anyconst *) reg [7:0] f_n;          // which beat we track
            reg [7:0]   f_in_cnt, f_out_cnt;
            reg [W-1:0] f_data;
            reg         f_got;
            reg         f_prev_stall;
            reg [W-1:0] f_prev_data;
            always @(posedge clk) begin
                if (rst) begin
                    f_in_cnt <= 8'd0; f_out_cnt <= 8'd0; f_got <= 1'b0; f_prev_stall <= 1'b0;
                end else begin
                    if (push) begin
                        f_in_cnt <= f_in_cnt + 8'd1;
                        if (f_in_cnt == f_n) begin f_data <= in_data; f_got <= 1'b1; end
                    end
                    if (pop) f_out_cnt <= f_out_cnt + 8'd1;
                    f_prev_stall <= out_valid && !out_ready;
                    f_prev_data  <= out_data;
                end
            end
            // bound the counters (no wrap inside the proof horizon)
            always @(*) if (!f_init) assume (f_in_cnt != 8'hff);
        
            always @(posedge clk) if (!rst && !f_init) begin
                // occupancy == accepted - delivered
                assert ({6'd0, count} == f_in_cnt - f_out_cnt);
                assert (f_in_cnt >= f_out_cnt);
                assert (in_ready == (count <= 2'd1));
                assert (out_valid == (count != 2'd0));
                // tracked beat leaves in order with its data
                if (pop && f_out_cnt == f_n) begin
                    assert (f_got);
                    assert (out_data == f_data);
                end
                // AXI-Stream: valid held, data stable while stalled
                if (f_prev_stall) begin
                    assert (out_valid);
                    assert (out_data == f_prev_data);
                end
            end
        `endif
        endmodule
        
