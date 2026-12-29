// sd_conv1x1 -- streaming 1x1 convolution (the head, L5) on the shared folded MAC engine
// (docs/conv_engine.md). Input pixel vectors go into a 1-entry hold register; on px_start the
// hold register is copied into the (stable) window register and freed, so the next pixel is
// accepted while the current one is folded: zero bubbles for FOLD >= 2.
// s_ready = !hold_v (state only).
`default_nettype none
module sd_conv1x1 #(
    parameter int CIN      = 32,
    parameter int COUT     = 12,
    parameter int SIMD     = 1,
    parameter int PE       = 1,
    parameter int MAX_W    = 128,
    parameter int OUT_KIND = 1,
    parameter     W_FILE   = "",
    parameter     Q_FILE   = "",
    parameter int ODEPTH   = 16,
    parameter int LPS      = 2,
    parameter int OBITS    = (OUT_KIND == 0) ? 8 : 16,
    parameter int BIASW    = 32,          // sd_conv_core (nano, docs/nano.md)
    parameter int RQ_LOW   = 17,
    parameter int OSTYLE   = 2,
    parameter int RQ_SHIFT = 0
) (
    input  wire                   clk,
    input  wire                   rst_n,
    input  wire [10:0]            cfg_w,
    input  wire [10:0]            cfg_h,
    input  wire                   s_valid,
    output wire                   s_ready,
    input  wire [CIN*8-1:0]       s_data,
    input  wire                   s_sof,
    input  wire                   s_eol,
    output wire                   m_valid,
    input  wire                   m_ready,
    output wire [COUT*OBITS-1:0]  m_data,
    output wire                   m_sof,
    output wire                   m_eol
);
    localparam int AW = (MAX_W > 1) ? $clog2(MAX_W) : 1;

    // v2.3 (timing): registered limits of the quasi-static frame size, as in sd_conv3x3
    reg  [AW-1:0] wm1;
    reg  [10:0]   hm1;
    always @(posedge clk) begin
        wm1 <= AW'(cfg_w - 11'd1);
        hm1 <= cfg_h - 11'd1;
    end

    reg               hold_v;
    reg [CIN*8-1:0]   hold, cur;
    reg [AW-1:0]      cc;
    reg [10:0]        cr;
    wire              px_start;

    assign s_ready = !hold_v;
    wire wr = s_valid && s_ready;

    always @(posedge clk) begin
        if (!rst_n) begin
            hold_v <= 1'b0;
            cc     <= '0;
            cr     <= '0;
        end else begin
            if (wr)            hold_v <= 1'b1;
            else if (px_start) hold_v <= 1'b0;
            if (px_start) begin
                if (cc == wm1) begin
                    cc <= '0;
                    cr <= (cr == hm1) ? 11'd0 : cr + 11'd1;
                end else begin
                    cc <= cc + 1'b1;
                end
            end
        end
        if (wr)       hold <= s_data;
        if (px_start) cur  <= hold;
    end

    sd_conv_core #(
        .KK(1), .CIN(CIN), .COUT(COUT), .SIMD(SIMD), .PE(PE), .OUT_KIND(OUT_KIND),
        .W_FILE(W_FILE), .Q_FILE(Q_FILE), .ODEPTH(ODEPTH), .LPS(LPS), .OBITS(OBITS),
        .BIASW(BIASW), .RQ_LOW(RQ_LOW), .OSTYLE(OSTYLE), .RQ_SHIFT(RQ_SHIFT)
    ) u_core (
        .clk(clk), .rst_n(rst_n),
        .px_avail(hold_v), .px_sof((cc == '0) && (cr == '0)), .px_eol(cc == wm1),
        .px_start(px_start), .win(cur),
        .m_valid(m_valid), .m_ready(m_ready), .m_data(m_data), .m_sof(m_sof), .m_eol(m_eol));

`ifndef SYNTHESIS
    reg [AW-1:0] a_c;
    reg [10:0]   a_r;
    always @(posedge clk) begin
        if (!rst_n) begin
            a_c <= '0;
            a_r <= '0;
        end else if (wr) begin
            assert (s_sof == (a_c == '0 && a_r == '0)) else $error("sd_conv1x1: s_sof mismatch");
            assert (s_eol == (a_c == wm1))              else $error("sd_conv1x1: s_eol mismatch");
            if (a_c == wm1) begin
                a_c <= '0;
                a_r <= (a_r == hm1) ? 11'd0 : a_r + 11'd1;
            end else begin
                a_c <= a_c + 1'b1;
            end
        end
    end
`endif
endmodule
`default_nettype wire
