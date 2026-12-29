// sd_fifo -- synchronous first-word-fall-through FIFO, valid/ready on both sides.
//
// Total capacity = DEPTH entries (DEPTH >= 2):
//   * DEPTH-1 entries in a simple-dual-port storage array (1 write port, 1 registered read
//     port, never the same address in the same cycle -> yosys infers a 1W/1R RAM, or
//     LUT-RAM/registers for small depths),
//   * 1 entry in the output stage.
// Output stage = two registers and a select: `rq` (the RAM read register) and `bq` (bypass
// register, loaded directly from s_data when the storage is empty and the output is free).
// The bypass gives 1-cycle latency and full throughput for every DEPTH >= 2.
//
// s_ready is purely count based (register compare); m_valid is a register:
// no combinational path m_ready -> s_ready or s_valid -> m_valid.
// `level` = number of entries currently held (storage + output stage), 0..DEPTH.
`default_nettype none
module sd_fifo #(
    parameter int WIDTH = 8,
    parameter int DEPTH = 4,
    parameter int LW    = $clog2(DEPTH + 1)
) (
    input  wire              clk,
    input  wire              rst_n,
    input  wire              s_valid,
    output wire              s_ready,
    input  wire [WIDTH-1:0]  s_data,
    output reg               m_valid,
    input  wire              m_ready,
    output wire [WIDTH-1:0]  m_data,
    output wire [LW-1:0]     level
);
    localparam int MD = DEPTH - 1;                    // storage entries
    localparam int AW = (MD > 1) ? $clog2(MD) : 1;
    localparam int CW = $clog2(MD + 1);

    reg [WIDTH-1:0] mem [0:MD-1];
    reg [WIDTH-1:0] rq, bq;
    reg             sel_b;
    reg [AW-1:0]    wptr, rptr;
    reg [CW-1:0]    cnt;                              // entries in storage

    wire push     = s_valid && s_ready;
    wire out_free = !m_valid || m_ready;
    wire byp      = push && (cnt == 0) && out_free;   // straight into the output stage
    wire wr       = push && !byp;
    wire rd       = (cnt != 0) && out_free;           // storage head -> output stage

    assign s_ready = (cnt != CW'(MD));
    assign level   = LW'(cnt) + LW'(m_valid);
    assign m_data  = sel_b ? bq : rq;

    always @(posedge clk) begin
        if (wr) mem[wptr] <= s_data;
    end
    always @(posedge clk) begin
        if (rd) rq <= mem[rptr];
    end
    always @(posedge clk) begin
        if (byp) bq <= s_data;
    end

    always @(posedge clk) begin
        if (!rst_n) begin
            wptr    <= '0;
            rptr    <= '0;
            cnt     <= '0;
            m_valid <= 1'b0;
            sel_b   <= 1'b0;
        end else begin
            if (wr) wptr <= (wptr == AW'(MD - 1)) ? '0 : wptr + 1'b1;
            if (rd) rptr <= (rptr == AW'(MD - 1)) ? '0 : rptr + 1'b1;
            cnt <= cnt + CW'(wr) - CW'(rd);
            if (rd || byp)    m_valid <= 1'b1;
            else if (m_ready) m_valid <= 1'b0;
            if (rd)       sel_b <= 1'b0;
            else if (byp) sel_b <= 1'b1;
        end
    end

`ifndef SYNTHESIS
    initial begin
        if (DEPTH < 2) $fatal(1, "sd_fifo: DEPTH must be >= 2");
    end
`endif
endmodule
`default_nettype wire
