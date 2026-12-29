// fv_fifo -- formal harness for rtl/sd_fifo.sv (SymbiYosys, docs/formal.md, proof A1).
//
// All harness inputs are free (solver-chosen every clock): s_valid, s_data, m_ready, rst_n,
// pick. No assumption is made about the upstream source or the downstream sink except that
// rst_n is low in the first clock (the scoreboard resets together with the DUT whenever
// rst_n = 0, so a reset at any later time is covered as well).
//
// Scoreboard (tagged-token technique):
//   f_cnt   = pushes - pops since the last reset (abstract occupancy).
//   One arbitrary push is tagged: the solver raises `pick` on the push it wants to follow
//   (at most one per reset epoch). The tag records the pushed value and the number of items
//   ahead of it (f_cnt after this clock's pop). Every pop decrements the counter; the pop at
//   which it is 0 must deliver exactly the tagged value, and the tag is then retired.
//   Because the tagged push is arbitrary, EVERY item leaves the FIFO exactly once, at its
//   in-order position, with unchanged data (no loss, no duplication, no reordering, no
//   corruption); together with level == f_cnt no extra item can appear.
// Further properties: AXI-stream output rules (m_valid held until m_ready, m_data stable
// while stalled), 0 <= level <= DEPTH, no output bubble (level != 0 -> m_valid), s_ready
// low only when level >= DEPTH-1 (the documented one-cycle refill transient), and a drain
// bound: with m_ready = 1 and s_valid = 0 for DEPTH consecutive clocks the FIFO is empty.
`default_nettype none
module fv_fifo #(
    parameter int WIDTH = 3,
    parameter int DEPTH = 3
) (
    input wire             clk,
    input wire             rst_n,
    input wire             s_valid,
    input wire [WIDTH-1:0] s_data,
    input wire             m_ready,
    input wire             pick
);
    localparam int LW = $clog2(DEPTH + 1);
    localparam int SW = LW + 1;

    wire             s_ready, m_valid;
    wire [WIDTH-1:0] m_data;
    wire [LW-1:0]    level;

    sd_fifo #(.WIDTH(WIDTH), .DEPTH(DEPTH)) dut (
        .clk(clk), .rst_n(rst_n),
        .s_valid(s_valid), .s_ready(s_ready), .s_data(s_data),
        .m_valid(m_valid), .m_ready(m_ready), .m_data(m_data),
        .level(level)
    );

`ifdef FORMAL
    reg f_past = 1'b0;
    always @(posedge clk) f_past <= 1'b1;
    always @* if (!f_past) assume (!rst_n);

    wire push = s_valid && s_ready;
    wire pop  = m_valid && m_ready;

    reg [SW-1:0]    f_cnt;
    reg             tr_armed, tr_done;
    reg [WIDTH-1:0] tr_val;
    reg [SW-1:0]    tr_ahead;
    reg [5:0]       drain_run;
    reg             tr_full;            // the FIFO was full while the tagged item was inside          // consecutive clocks with m_ready=1, s_valid=0 (saturating)

    always @(posedge clk) begin
        if (!rst_n) begin
            f_cnt     <= '0;
            tr_armed  <= 1'b0;
            tr_done   <= 1'b0;
            tr_ahead  <= '0;
            drain_run <= '0;
            tr_full   <= 1'b0;
        end else begin
            if (tr_armed && level == LW'(DEPTH)) tr_full <= 1'b1;
            f_cnt <= f_cnt + SW'(push) - SW'(pop);
            if (push && pick && !tr_armed && !tr_done) begin
                tr_armed <= 1'b1;
                tr_val   <= s_data;
                tr_ahead <= f_cnt - SW'(pop);
            end
            if (tr_armed && pop) begin
                if (tr_ahead == '0) begin
                    tr_armed <= 1'b0;
                    tr_done  <= 1'b1;
                end else begin
                    tr_ahead <= tr_ahead - 1'b1;
                end
            end
            if (m_ready && !s_valid) drain_run <= (drain_run == 6'h3f) ? drain_run : drain_run + 1'b1;
            else                     drain_run <= '0;
        end
    end

    always @(posedge clk) begin
        if (f_past && rst_n) begin
            // occupancy bookkeeping
            assert (SW'(level) == f_cnt);
            assert (f_cnt <= SW'(DEPTH));
            // no bubble in the output stage, s_ready only low when (almost) full
            if (level != '0) assert (m_valid);
            if (!s_ready)    assert (f_cnt >= SW'(DEPTH - 1));
            // tagged token: still inside, and delivered unchanged in its in-order slot
            if (tr_armed) assert (tr_ahead < f_cnt);
            if (tr_armed && pop && tr_ahead == '0) assert (m_data == tr_val);
            // drain bound
            if (drain_run >= 6'(DEPTH)) assert (level == '0);
        end
        // AXI-stream output rules
        if (f_past && $past(rst_n) && rst_n && $past(m_valid) && !$past(m_ready)) begin
            assert (m_valid);
            assert (m_data == $past(m_data));
        end
    end

    // reachability (cover mode)
    always @(posedge clk) begin
        if (f_past && rst_n) begin
            cover (level == LW'(DEPTH));                       // completely full
            cover (tr_done && tr_full && f_cnt == '0);              // tagged item passed a full FIFO
            cover (push && pop && level == LW'(DEPTH - 1));    // simultaneous push/pop near full
        end
    end

`ifdef FV_INV
    // v2.5: helper invariants for k-induction (formal/fifo_kind.sby). Yosys 0.33 has no hierarchical
    // references, so the DUT's internal state is observed through the obs_* wires below: they have no
    // driver in this file and are tied to the flattened DUT signals by `connect -set obs_x \dut.x` in
    // the .sby script (after flatten / memory_map). An undriven obs_* wire would be a free value, which
    // can only make an assertion fail, never pass; the two `link` assertions additionally tie the
    // observations to the DUT ports (level and m_data are recomputed from them).
    localparam int MD  = DEPTH - 1;
    localparam int OAW = (MD > 1) ? $clog2(MD) : 1;
    localparam int OCW = $clog2(MD + 1);
    (* keep *) wire [OAW-1:0]      obs_wptr, obs_rptr;
    (* keep *) wire [OCW-1:0]      obs_cnt;
    (* keep *) wire                obs_sel_b;
    (* keep *) wire [WIDTH-1:0]    obs_rq, obs_bq;
    (* keep *) wire [MD*WIDTH-1:0] obs_mem;          // {mem[MD-1], ..., mem[0]}
    // storage slot of the tagged item: item j >= 1 behind the output stage is mem[(rptr + j - 1) mod MD]
    localparam int XW = OAW + SW + 1;
    wire [XW-1:0] tg_lin = XW'(obs_rptr) + XW'(tr_ahead) - XW'(1);
    wire [XW-1:0] tg_idx = (tg_lin >= XW'(MD)) ? tg_lin - XW'(MD) : tg_lin;
    reg [WIDTH-1:0] tg_mem;
    integer mi;
    always @* begin
        tg_mem = '0;
        for (mi = 0; mi < MD; mi = mi + 1)
            if (tg_idx == XW'(mi)) tg_mem = obs_mem[mi * WIDTH +: WIDTH];
    end
    always @(posedge clk) begin
        if (f_past && rst_n) begin
            // link: the observations are the DUT's state
            assert (32'(level) == 32'(obs_cnt) + 32'(m_valid));
            assert (m_data == (obs_sel_b ? obs_bq : obs_rq));
            // pointer / count bookkeeping
            assert (32'(obs_cnt) <= 32'(MD));
            assert (32'(obs_rptr) < 32'(MD));
            assert (32'(obs_wptr) < 32'(MD));
            assert (32'(obs_wptr) == ((32'(obs_rptr) + 32'(obs_cnt) >= 32'(MD)) ?
                                      32'(obs_rptr) + 32'(obs_cnt) - 32'(MD) : 32'(obs_rptr) + 32'(obs_cnt)));
            if (!m_valid) assert (obs_cnt == '0);
            // drain: every drain clock pops one item
            if (level != '0) assert (32'(level) + 32'(drain_run) <= 32'(DEPTH));
            // tagged item: in the output stage (0 ahead) or in its storage slot
            if (tr_armed) assert (!tr_done);
            if (tr_armed && tr_ahead == '0) assert (m_valid && m_data == tr_val);
            if (tr_armed && tr_ahead != '0) assert (tg_mem == tr_val);
        end
    end
`endif
`endif
endmodule
`default_nettype wire
