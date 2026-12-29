// Full register slice (2-entry skid buffer) for a valid/ready stream: breaks the combinational
// valid->ready and data paths in both directions, 1 beat/clk throughput.
module axis_skid #(
    parameter int DW = 8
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
    logic          skid_v;
    logic [DW-1:0] skid_d;
    assign s_ready = !skid_v;
    always_ff @(posedge clk) begin
        if (rst) begin
            m_valid <= 1'b0; skid_v <= 1'b0; m_data <= '0; skid_d <= '0;
        end else begin
            if (!m_valid || m_ready) begin
                // output register free: load from skid first, else from input
                if (skid_v) begin
                    m_valid <= 1'b1; m_data <= skid_d; skid_v <= 1'b0;
                end else begin
                    m_valid <= s_valid; m_data <= s_data;
                end
            end else if (s_valid && s_ready) begin
                // output stalled: park the incoming beat in the skid register
                skid_v <= 1'b1; skid_d <= s_data;
            end
        end
    end
endmodule
