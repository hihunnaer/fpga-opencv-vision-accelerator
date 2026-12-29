// Synchronous FIFO, first-word-fall-through, valid/ready on both sides.
// Storage: simple-dual-port RAM (1 write port, 1 synchronous read port ->
// EBR) plus a 3-entry output queue fed by prefetching RAM reads, so out_data
// is a register and stays stable while out_ready is low (AXI-Stream rules).
// The prefetch decision does not depend on out_ready (timing: the merge's
// ready -> pop -> read-enable -> count chain limited the 2 px/clk wrapper);
// with 3 entries that still sustains one word per cycle.
// in_ready_early = at least SLACK+1 free words (for a registered producer).
module sfifo #(
    parameter W     = 32,
    parameter DEPTH = 1024,            // power of two
    parameter SLACK = 2
) (
    input  logic         clk,
    input  logic         rst,
    input  logic         in_valid,
    output logic         in_ready,
    output logic         in_ready_early,
    input  logic [W-1:0] in_data,
    output logic         out_valid,
    input  logic         out_ready,
    output logic [W-1:0] out_data
);
    localparam AW = $clog2(DEPTH);
    logic [W-1:0]  mem [0:DEPTH-1];
    logic [AW-1:0] wp, rp;
    logic [AW:0]   cnt;                 // words in the RAM
    logic          rd_en, inflight;
    logic [W-1:0]  rdata;
    // 3-entry output queue
    logic [W-1:0]  q0, q1, q2;
    logic [1:0]    qn;

    assign in_ready       = (cnt != DEPTH[AW:0]);
    assign in_ready_early = (cnt < DEPTH[AW:0] - SLACK[AW:0]);
    assign out_valid = (qn != 2'd0);
    assign out_data  = q0;

    logic push, pop;
    assign push = in_valid && in_ready;
    assign pop  = out_valid && out_ready;
    // prefetch while the queue (including the read in flight) has room; independent of pop
    assign rd_en = (cnt != '0) && ({1'b0, qn} + {2'b00, inflight} < 3'd3);
    logic [W-1:0] n0, n1, n2;
    logic [1:0]   nc;
    always_comb begin
        n0 = q0; n1 = q1; n2 = q2; nc = qn;
        if (pop) begin n0 = q1; n1 = q2; nc = nc - 2'd1; end
        if (inflight) begin
            case (nc)
                2'd0:    n0 = rdata;
                2'd1:    n1 = rdata;
                default: n2 = rdata;
            endcase
            nc = nc + 2'd1;
        end
    end

    always_ff @(posedge clk) begin
        if (push) mem[wp] <= in_data;
        if (rd_en) rdata <= mem[rp];
    end

    always_ff @(posedge clk) begin
        if (rst) begin
            wp <= '0; rp <= '0; cnt <= '0; inflight <= 1'b0; qn <= 2'd0;
        end else begin
            if (push)  wp <= wp + 1'b1;
            if (rd_en) rp <= rp + 1'b1;
            cnt      <= cnt + {{AW{1'b0}}, push} - {{AW{1'b0}}, rd_en};
            inflight <= rd_en;
            qn <= nc;
        end
    end
    always_ff @(posedge clk) begin
        q0 <= n0; q1 <= n1; q2 <= n2;
    end

`ifndef SYNTHESIS
    always_ff @(posedge clk) if (!rst) begin
        assert (!(inflight && qn == 2'd3 && !pop));    // never overflow the output queue
    end
`endif
endmodule
