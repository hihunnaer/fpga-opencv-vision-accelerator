// CSI-2 lane deskew + merge + 4-byte gearbox (byte clock domain).
// Packet bytes are distributed round robin over the active lanes (byte k on
// lane k mod L).  Each lane's aligned bytes go into a small FIFO (deskew); a
// group of L bytes is popped only when every active lane has one, which
// restores the original byte order whatever the lane skew.  The groups are
// packed into 4-byte words (o_data byte 0 = first byte, o_n = valid bytes).
// End of burst: the lanes stop at different points (packet length not a
// multiple of L, different HS-trail lengths).  As soon as one active lane has
// ended (hs low) and is empty, the bytes still waiting on the lanes before it
// (in round-robin order) are appended, the last (possibly partial or empty)
// word is sent with o_eob, the rest of the burst is discarded and the merger
// waits until every active lane has left HS.  One packet per burst: the packet
// handler uses the WC and ignores trailing bytes.
// lanes: 0 = 1 lane, 1 = 2 lanes, 2 (or 3) = 4 lanes.
module csi2_merge #(
    parameter SKEW_DEPTH = 16                // per-lane FIFO depth (power of two)
) (
    input  logic        clk,
    input  logic        rst,
    input  logic [1:0]  lanes,
    input  logic [3:0]  l_valid,
    input  logic [31:0] l_data,
    input  logic [3:0]  l_hs,                // aligner hs_d
    output logic        o_valid,
    output logic [31:0] o_data,
    output logic [2:0]  o_n,
    output logic        o_eob,
    output logic        o_ovf                // a lane FIFO overflowed (skew too large)
);
    localparam AW = $clog2(SKEW_DEPTH);
    logic [3:0] en;
    assign en = (lanes == 2'd0) ? 4'b0001 : (lanes == 2'd1) ? 4'b0011 : 4'b1111;

    // per-lane FIFOs (no writes after the flush: the rest of the burst is discarded)
    logic        active, flushed;
    logic [3:0]  ne, pop, full;
    logic [31:0] head;
    logic        clr;
    genvar g;
    generate
        for (g = 0; g < 4; g = g + 1) begin : ln
            logic [7:0]  m [0:SKEW_DEPTH-1];
            logic [AW:0] wp, rp;
            always_ff @(posedge clk) begin
                if (rst || clr) begin
                    wp <= '0; rp <= '0;
                end else begin
                    if (l_valid[g] && en[g] && !full[g] && !flushed) begin
                        m[wp[AW-1:0]] <= l_data[8*g +: 8];
                        wp <= wp + 1'b1;
                    end
                    if (pop[g]) rp <= rp + 1'b1;
                end
            end
            assign ne[g] = (wp != rp);
            assign full[g] = ((wp - rp) == SKEW_DEPTH[AW:0]);
            assign head[8*g +: 8] = m[rp[AW-1:0]];
        end
    endgenerate
    logic ovf;
    integer i2;
    assign ovf = |(l_valid & en & full) && !flushed;

    // burst control
    // a lane has ended when it was in HS during this burst and is back in LP; with lane skew a
    // lane that has not started yet is also in LP, so "started" is tracked per lane
    logic [3:0] started, done;
    assign done = started & ~l_hs & ~ne;
    logic all_have, all_lp, j_done;
    assign all_have = &(ne | ~en);
    assign all_lp   = ~|(l_hs & en);
    // first empty active lane (round-robin position of the next missing byte)
    logic [2:0] j;
    always_comb begin
        j = 3'd4;
        for (i2 = 3; i2 >= 0; i2 = i2 - 1) if (en[i2] && !ne[i2]) j = i2[2:0];
    end

    assign j_done = (j < 3'd4) && done[j[1:0]];
    // lanes popped by a flush: the active lanes before the first empty one
    logic [3:0] fpop;
    assign fpop = en & ((j == 3'd0) ? 4'b0000 : (j == 3'd1) ? 4'b0001 : (j == 3'd2) ? 4'b0011 :
                        (j == 3'd3) ? 4'b0111 : 4'b1111);

    // pop decision (stage 1)
    logic [2:0]  k;
    logic        take, flush;
    always_comb begin
        take  = active && !flushed && all_have;
        // flush when the lane the next byte must come from (the first empty active lane, j) has
        // ended: no more bytes can follow in round-robin order.  A lane that is merely late (skew,
        // still in HS) is waited for.  Also flush when every active lane is back in LP (a lane that
        // never entered HS must not hang the merger).
        flush = active && !flushed && !all_have && (j_done || all_lp);
        pop   = 4'd0;
        k     = 3'd0;
        if (take) begin
            pop = en;
            k = (lanes == 2'd0) ? 3'd1 : (lanes == 2'd1) ? 3'd2 : 3'd4;
        end else if (flush) begin
            pop = fpop;
            k = j;
        end
    end
    logic        s1_v, s1_flush;
    logic [2:0]  s1_k;
    logic [31:0] s1_d;

    // gearbox (stage 2): the lane count divides 4, so cnt + k <= 4 always: a 4-byte accumulator,
    // byte slot s takes popped byte (s - cnt) when 0 <= s - cnt < k (timing, bug_log #37)
    logic [31:0] acc, nacc;
    logic [2:0]  cnt;
    logic [3:0]  ncnt;
    integer sl;
    logic [2:0] slot, di;
    always_comb begin
        nacc = acc;
        for (sl = 0; sl < 4; sl = sl + 1) begin
            slot = sl[2:0];
            di   = slot - cnt;
            if (slot >= cnt && di < s1_k) nacc[8*sl +: 8] = s1_d[8*di[1:0] +: 8];
        end
        ncnt = {1'b0, cnt} + {1'b0, s1_k};
    end
    always_ff @(posedge clk) begin
        if (rst) begin
            active <= 1'b0; flushed <= 1'b0; acc <= '0; cnt <= '0; clr <= 1'b0; started <= '0;
            s1_v <= 1'b0; s1_flush <= 1'b0; s1_k <= '0; s1_d <= '0;
            o_valid <= 1'b0; o_eob <= 1'b0; o_n <= '0; o_data <= '0; o_ovf <= 1'b0;
        end else begin
            o_valid <= 1'b0;
            o_eob   <= 1'b0;
            o_ovf   <= ovf;
            clr     <= 1'b0;
            if (!active) begin
                if (|(l_valid & en)) active <= 1'b1;
            end
            if (!flushed) started <= started | (l_hs & en);
            // stage 1
            s1_v     <= take || flush;
            s1_flush <= flush;
            s1_k     <= k;
            s1_d     <= head;
            if (flush) flushed <= 1'b1;
            // stage 2
            if (s1_v) begin
                if (s1_flush || ncnt == 4'd4) begin
                    o_valid <= 1'b1; o_eob <= s1_flush;
                    o_data  <= nacc; o_n <= ncnt[2:0];
                    acc <= '0; cnt <= '0;
                end else begin
                    acc <= nacc; cnt <= ncnt[2:0];
                end
            end
            if (flushed && all_lp && !s1_v) begin
                active <= 1'b0; flushed <= 1'b0; clr <= 1'b1; started <= '0;
            end
        end
    end
endmodule
