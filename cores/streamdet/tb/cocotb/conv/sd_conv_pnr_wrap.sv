// P&R-only wrapper (not part of the design): keeps the IO count of sd_conv3x3 small so that
// nextpnr-ecp5 can place it. s_data comes from a 64-bit LFSR, m_data is XOR-reduced.
`default_nettype none
module sd_conv_pnr_wrap #(
    parameter int CIN = 16, parameter int COUT = 32, parameter int SIMD = 8, parameter int PE = 1,
    parameter int MAX_W = 128, parameter W_FILE = "", parameter Q_FILE = ""
) (
    input  wire clk, input wire rst_n, input wire din, input wire s_valid, input wire m_ready,
    output wire s_ready, output reg dout, output wire m_valid
);
    reg [63:0] lfsr;
    always @(posedge clk) lfsr <= {lfsr[62:0], din ^ lfsr[63] ^ lfsr[62] ^ lfsr[60] ^ lfsr[59]};
    wire [CIN*8-1:0] sd;
    genvar i;
    generate for (i = 0; i < CIN*8; i = i + 1) begin : g_d
        assign sd[i] = lfsr[(i*7) % 64] ^ lfsr[(i*13 + 5) % 64];
    end endgenerate
    wire [COUT*8-1:0] md;
    wire m_sof, m_eol;
    sd_conv3x3 #(.CIN(CIN), .COUT(COUT), .SIMD(SIMD), .PE(PE), .MAX_W(MAX_W),
                 .W_FILE(W_FILE), .Q_FILE(Q_FILE)) u (
        .clk(clk), .rst_n(rst_n), .cfg_w(lfsr[10:0] | 11'd2), .cfg_h(lfsr[21:11] | 11'd2),
        .s_valid(s_valid), .s_ready(s_ready), .s_data(sd), .s_sof(lfsr[30]), .s_eol(lfsr[31]),
        .m_valid(m_valid), .m_ready(m_ready), .m_data(md), .m_sof(m_sof), .m_eol(m_eol));
    always @(posedge clk) dout <= ^{md, m_sof, m_eol};
endmodule
`default_nettype wire
