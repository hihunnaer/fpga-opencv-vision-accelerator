// Formal-only wrapper for rtl/skid_buffer.sv (SymbiYosys, Yosys 0.33).
//
// The DUT is treated as a black box: every property below is written on its
// ports only.  (The RTL's own `ifdef FORMAL block is elaborated as well and
// adds its anyconst-index scoreboard to the same proof.)
//
// Scoreboard: an independent occupancy count (accepted - emitted beats) plus
// one "tagged token": at an arbitrary (anyseq-chosen) push the wrapper
// records the data and the number of beats already queued in front of it.
// That beat must leave exactly when all beats in front of it have left, with
// the same data -> no loss, no duplication, no reordering, no corruption.
// Because the tag is picked by the solver, the check covers every beat of
// every trace and is inductive (no unbounded counter is needed).
//
// Macros:
//   SKID_COVER     : reachability (cover) statements only, no asserts.
//   SKID_WHITEBOX  : add invariants on the DUT internals (count, s1) so that
//                    k-induction converges.  w_* are connected by the .sby
//                    script after `flatten` (no bind / hierarchical refs in
//                    Yosys 0.33).
module skid_buffer_props #(
    parameter W = 27
) (
    input  logic         clk,
    input  logic         rst,
    input  logic         in_valid,
    input  logic [W-1:0] in_data,
    input  logic         out_ready
);
    logic         in_ready, out_valid;
    logic [W-1:0] out_data;

    skid_buffer #(.W(W)) dut (
        .clk(clk), .rst(rst),
        .in_valid(in_valid), .in_data(in_data), .in_ready(in_ready),
        .out_valid(out_valid), .out_data(out_data), .out_ready(out_ready)
    );

    // ---------------------------------------------------------------
    // reset in the first cycle
    // ---------------------------------------------------------------
    reg f_past_valid;
    initial f_past_valid = 1'b0;
    always @(posedge clk) f_past_valid <= 1'b1;
    always @(*) if (!f_past_valid) assume (rst);

    wire push = in_valid && in_ready;
    wire pop  = out_valid && out_ready;

    // ---------------------------------------------------------------
    // occupancy model (accepted - emitted), 3 bits so that an overflow
    // to 3 would be visible
    // ---------------------------------------------------------------
    reg [2:0] f_occ;
    always @(posedge clk)
        if (rst) f_occ <= 3'd0;
        else     f_occ <= f_occ + {2'd0, push} - {2'd0, pop};

    // ---------------------------------------------------------------
    // tagged token
    // ---------------------------------------------------------------
    (* anyseq *) wire f_pick;          // solver chooses which push to tag
    reg         f_armed;               // a tagged beat is inside the buffer
    reg [2:0]   f_ahead;               // beats in front of it
    reg [W-1:0] f_tdata;

    // beats in front of a beat pushed now = current occupancy minus a beat
    // that leaves in this same cycle
    wire [2:0] f_ahead_new = f_occ - {2'd0, pop};

    always @(posedge clk) begin
        if (rst) begin
            f_armed <= 1'b0;
            f_ahead <= 3'd0;
        end else begin
            if (f_armed && pop) begin
                if (f_ahead == 3'd0) f_armed <= 1'b0;      // tagged beat leaves
                else                 f_ahead <= f_ahead - 3'd1;
            end
            if (!f_armed && push && f_pick) begin
                f_armed <= 1'b1;
                f_ahead <= f_ahead_new;
                f_tdata <= in_data;
            end
        end
    end

    // previous-cycle samples (explicit, instead of $past)
    reg         p_stall, p_ready_run;
    reg [W-1:0] p_data;
    always @(posedge clk) begin
        p_stall     <= !rst && out_valid && !out_ready;
        p_data      <= out_data;
        p_ready_run <= !rst && in_ready && out_ready;
    end

`ifndef SKID_COVER
`ifdef SKID_WHITEBOX
    wire [1:0]   w_count;
    wire [W-1:0] w_s1;
    always @(posedge clk) if (f_past_valid && !rst) begin
        assert ({1'b0, w_count} == f_occ);
        if (f_armed && f_ahead == 3'd1) assert (w_s1 == f_tdata);
    end
`endif
    always @(posedge clk) if (f_past_valid && !rst) begin
        // occupancy <= 2 and the flags agree with it
        assert (f_occ <= 3'd2);
        assert (out_valid == (f_occ != 3'd0));
        // s_tready as designed: registered, high iff a slot is free after
        // this cycle, i.e. occupancy <= 1 -> a push is always accepted
        assert (in_ready == (f_occ <= 3'd1));
        // full throughput: with out_ready held high, in_ready never drops
        if (p_ready_run) assert (in_ready);

        // tagged beat: it is still inside, and leaves in order with its data
        if (f_armed) begin
            assert (f_ahead < f_occ);
            if (f_ahead == 3'd0) assert (out_valid && out_data == f_tdata);
        end

        // AXI-Stream master rules: tvalid held until the handshake,
        // tdata stable while stalled
        if (p_stall) begin
            assert (out_valid);
            assert (out_data == p_data);
        end
    end
`else
    // ---------------------------------------------------------------
    // reachability: the interesting corners are not vacuous
    // ---------------------------------------------------------------
    reg [3:0] f_pops;
    always @(posedge clk)
        if (rst) f_pops <= 4'd0;
        else if (pop && f_pops != 4'hf) f_pops <= f_pops + 4'd1;
    always @(posedge clk) if (f_past_valid && !rst) begin
        cover (f_occ == 3'd2);                                  // buffer full
        cover (!in_ready);                                      // backpressure
        cover (push && pop);                                    // pass-through
        cover (f_armed && f_ahead == 3'd1 && pop);              // tag behind one beat
        cover (f_armed && f_ahead == 3'd0 && pop && p_stall);   // tag leaves after a stall
        cover (f_pops == 4'd5 && f_occ == 3'd2);                // sustained traffic
    end
`endif
endmodule
