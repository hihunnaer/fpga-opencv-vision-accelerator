// Synchronous FIFO for the 33-bit {tlast, tdata} blob-record stream (register based, small).
module record_fifo #(
    parameter int DW    = 33,
    parameter int DEPTH = 32
) (
    input  logic          clk,
    input  logic          rst,
    input  logic          s_valid,
    output logic          s_ready,
    input  logic [DW-1:0] s_data,
    output logic          m_valid,
    input  logic          m_ready,
    output logic [DW-1:0] m_data
);
    localparam int AW = $clog2(DEPTH);
    logic [DW-1:0] mem [0:DEPTH-1];
    logic [AW:0]   wp, rp, cnt;
    wire           push = s_valid && s_ready;
    wire           pop  = m_valid && m_ready;
    wire  [AW:0]   cnt_n = cnt + {{AW{1'b0}}, push} - {{AW{1'b0}}, pop};
    // registered flags: no combinational path from m_ready / counters into the producer
    always_ff @(posedge clk) begin
        if (rst) begin
            wp <= '0; rp <= '0; cnt <= '0; s_ready <= 1'b1; m_valid <= 1'b0;
        end else begin
            if (push) begin
                mem[wp[AW-1:0]] <= s_data;
                wp <= wp + 1'b1;
            end
            if (pop) rp <= rp + 1'b1;
            cnt     <= cnt_n;
            s_ready <= (cnt_n != DEPTH[AW:0]);
            m_valid <= (cnt_n != '0);
        end
    end
    assign m_data = mem[rp[AW-1:0]];
endmodule
