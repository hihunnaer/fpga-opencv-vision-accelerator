// First-word-fall-through FIFO on an sdp_ram (1W + 1R, registered read): the RAM output register is the FIFO
// output register. Used by the iCE40 VGA demo (pixel FIFO, box FIFO). 2^AW entries in the RAM + 1 in the output
// register. `level` = entries held (RAM + output), registered.
module fwft_fifo #(
    parameter int DW = 2,
    parameter int AW = 12
) (
    input  logic          clk,
    input  logic          rst,
    input  logic          s_valid,
    output logic          s_ready,
    input  logic [DW-1:0] s_data,
    output logic          m_valid,
    input  logic          m_ready,
    output logic [DW-1:0] m_data,
    output logic [AW:0]   level
);
    logic [AW:0] wp, rp;                       // RAM write / next-read pointers (one extra bit)
    wire         push = s_valid && s_ready;
    wire         pop  = m_valid && m_ready;
    wire         rd   = (wp != rp) && (!m_valid || pop);
    sdp_ram #(.DW(DW), .DEPTH(1 << AW)) u_mem (
        .clk(clk), .we(push), .wa(wp[AW-1:0]), .wd(s_data), .re(rd), .ra(rp[AW-1:0]), .rd(m_data));
    assign s_ready = (wp - rp) != (AW+1)'(1 << AW);
    always_ff @(posedge clk) begin
        if (rst) begin
            wp <= '0; rp <= '0; m_valid <= 1'b0; level <= '0;
        end else begin
            if (push) wp <= wp + 1'b1;
            if (rd) rp <= rp + 1'b1;
            if (rd) m_valid <= 1'b1;
            else if (pop) m_valid <= 1'b0;
            level <= level + (AW+1)'(push) - (AW+1)'(pop);
        end
    end
endmodule
