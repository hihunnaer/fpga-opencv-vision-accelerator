// Dual-clock FIFO with gray-coded pointers (Cummings style), byte_clk -> ISP clk.
//   write side (wclk): w_en is ignored while w_full (the sensor cannot be
//   back-pressured): w_ovf pulses for every dropped word.
//   read side (rclk): r_en while !r_empty; r_data is registered (valid the
//   clock after r_en).
// Pointers are AW+1 bits; each domain sees the other's gray pointer through a
// 2-FF synchronizer, so full/empty are conservative (late), never wrong.
// SYNC = 1: single-clock build (wclk == rclk), no synchronizer stages.
// Formal (formal/csi2_afifo.sby, two free-running clocks): each gray pointer
// changes by at most one bit per edge of its clock, the synchronized pointers
// are always a past value, and with w_en only when !w_full and r_en only when
// !r_empty the occupancy stays within 0..2^AW (no overflow / underflow).
module csi2_afifo #(
    parameter W    = 52,
    parameter AW   = 9,
    parameter SYNC = 0
) (
    input  logic         wclk,
    input  logic         wrst,
    input  logic         w_en,
    input  logic [W-1:0] w_data,
    output logic         w_full,
    output logic         w_ovf,
    input  logic         rclk,
    input  logic         rrst,
    input  logic         r_en,
    output logic [W-1:0] r_data,
    output logic         r_empty
);
    logic [W-1:0] mem [0:(1<<AW)-1];
    logic [AW:0]  wbin, wgray, rbin, rgray;
    logic [AW:0]  wq1, wq2, rq1, rq2;      // wq*: read pointer in wclk; rq*: write pointer in rclk

    function automatic [AW:0] b2g(input logic [AW:0] b);
        b2g = b ^ (b >> 1);
    endfunction

    // ---------------- write domain ----------------
    logic [AW:0] wbin_n;
    assign wbin_n = wbin + {{AW{1'b0}}, 1'b1};
    always_ff @(posedge wclk) begin
        if (wrst) begin
            wbin <= '0; wgray <= '0; w_ovf <= 1'b0;
        end else begin
            w_ovf <= w_en && w_full;
            if (w_en && !w_full) begin
                mem[wbin[AW-1:0]] <= w_data;
                wbin  <= wbin_n;
                wgray <= b2g(wbin_n);
            end
        end
    end
    generate
        if (SYNC) begin : s_w
            assign wq2 = rgray;
            assign wq1 = rgray;
        end else begin : a_w
            always_ff @(posedge wclk) begin
                if (wrst) begin wq1 <= '0; wq2 <= '0; end
                else begin wq1 <= rgray; wq2 <= wq1; end
            end
        end
    endgenerate
    assign w_full = (wgray == {~wq2[AW:AW-1], wq2[AW-2:0]});

    // ---------------- read domain ----------------
    logic [AW:0] rbin_n;
    assign rbin_n = rbin + {{AW{1'b0}}, 1'b1};
    always_ff @(posedge rclk) begin
        if (rrst) begin
            rbin <= '0; rgray <= '0;
        end else if (r_en && !r_empty) begin
            r_data <= mem[rbin[AW-1:0]];
            rbin   <= rbin_n;
            rgray  <= b2g(rbin_n);
        end
    end
    generate
        if (SYNC) begin : s_r
            assign rq2 = wgray;
            assign rq1 = wgray;
        end else begin : a_r
            always_ff @(posedge rclk) begin
                if (rrst) begin rq1 <= '0; rq2 <= '0; end
                else begin rq1 <= wgray; rq2 <= rq1; end
            end
        end
    endgenerate
    assign r_empty = (rgray == rq2);
`ifdef FORMAL
    // G4: two free clocks (sby multiclock: any interleaving of wclk / rclk edges = any ratio).
    // Environment: both resets during the first global step only; w_en / r_en obey the flags.
    function automatic [AW:0] g2b(input logic [AW:0] g);
        integer k;
        g2b[AW] = g[AW];
        for (k = AW - 1; k >= 0; k = k - 1) g2b[k] = g2b[k+1] ^ g[k];
    endfunction
    function automatic integer ones(input logic [AW:0] v);
        integer k;
        ones = 0;
        for (k = 0; k <= AW; k = k + 1) ones = ones + v[k];
    endfunction
    // resets: held in both domains until each has seen two clock edges, released together
    reg [1:0] f_wc = 2'd0, f_rc = 2'd0;
    always @(posedge wclk) if (f_wc != 2'd3) f_wc <= f_wc + 2'd1;
    always @(posedge rclk) if (f_rc != 2'd3) f_rc <= f_rc + 2'd1;
    logic f_rst;
    assign f_rst = (f_wc < 2'd2) || (f_rc < 2'd2);
    reg f_armed = 1'b0;
    always @($global_clock) f_armed <= !f_rst;
    always @(*) begin
        assume (wrst == f_rst);
        assume (rrst == f_rst);
        assume (!(w_en && w_full));
        assume (!(r_en && r_empty));
    end
    logic [AW:0] f_occ, f_rv, f_wv;
    assign f_occ = wbin - rbin;                    // true occupancy
    assign f_rv  = g2b(rq2) - rbin;                // reader's copy of the write pointer, relative to rbin
    assign f_wv  = wbin - g2b(wq2);                // writer's view of the occupancy
    always @($global_clock) begin
        if (f_armed && !f_rst) begin
            // gray pointers: at most one bit changes per step (one clock edge of their domain)
            assert (ones(wgray ^ $past(wgray)) <= 1);
            assert (ones(rgray ^ $past(rgray)) <= 1);
            assert (wgray == b2g(wbin));
            assert (rgray == b2g(rbin));
            // no overflow / underflow: occupancy within 0..2^AW
            assert (f_occ <= (1 << AW));
            // each synchronized copy is a value the other pointer really had (gray: no torn
            // multi-bit sample), never ahead of it (a copy may jump several counts when the
            // other clock is faster - only "never ahead" is claimed):
            //   rbin <= (write pointer seen by the reader) <= wbin  -> empty is never wrongly deasserted
            //   occupancy <= (occupancy seen by the writer) <= 2^AW -> full is never wrongly deasserted
            assert (f_rv <= f_occ);
            assert (f_wv >= f_occ && f_wv <= (1 << AW));
        end
    end
`endif
    /* verilator lint_off UNUSEDSIGNAL */
    logic [2*AW+1:0] unused_q1;
    /* verilator lint_on UNUSEDSIGNAL */
    assign unused_q1 = {wq1, rq1};
endmodule
