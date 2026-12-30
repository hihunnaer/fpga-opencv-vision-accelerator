// One DMA packet per grayscale frame. Output TLAST ends a row, TUSER starts
// a frame. Keep width and height fixed until the inspection result drains.
module dma_to_video (
    input  wire clk, rst,
    input  wire [10:0] width, height,
    input  wire [7:0] s_axis_tdata,
    input  wire s_axis_tvalid, s_axis_tlast,
    output wire s_axis_tready,
    output reg  [7:0] m_axis_tdata,
    output reg  m_axis_tvalid, m_axis_tuser, m_axis_tlast,
    input  wire m_axis_tready,
    output reg  packet_error
);
    reg [10:0] x, y;
    wire legal = width >= 3 && width <= 1024 && height >= 3 && height <= 1024;
    wire eol = x == width - 1'b1;
    wire eof = eol && y == height - 1'b1;
    assign s_axis_tready = !rst && !packet_error && (!m_axis_tvalid || m_axis_tready);

    always @(posedge clk) begin
        if (rst) begin
            x <= 0;
            y <= 0;
            packet_error <= 0;
            m_axis_tvalid <= 0;
            m_axis_tdata <= 0;
            m_axis_tuser <= 0;
            m_axis_tlast <= 0;
        end else if (s_axis_tready) begin
            m_axis_tvalid <= 0;
            if (s_axis_tvalid) begin
                if (!legal || (s_axis_tlast != eof)) begin
                    // Suppress the offending beat. Reset both blocks to
                    // discard any part of this packet already downstream.
                    packet_error <= 1;
                end else begin
                    m_axis_tvalid <= 1;
                    m_axis_tdata <= s_axis_tdata;
                    m_axis_tuser <= x == 0 && y == 0;
                    m_axis_tlast <= eol;
                    x <= eol ? 0 : x + 1'b1;
                    if (eol) y <= eof ? 0 : y + 1'b1;
                end
            end
        end
    end
endmodule
