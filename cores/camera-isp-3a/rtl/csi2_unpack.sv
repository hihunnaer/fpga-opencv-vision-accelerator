// CSI-2 RAW8 / RAW10 / RAW12 unpacker (byte clock domain).
// Payload bytes (up to 4 per clock) -> 4-pixel groups:
//   RAW8  : 4 bytes -> 4 pixels, p = byte
//   RAW10 : 5 bytes -> 4 pixels, p_k = {B_k, B4[2k+1:2k]}          (V4L2 SRGGB10P)
//   RAW12 : 6 bytes -> 4 pixels, p0 = {B0, B2[3:0]}, p1 = {B1, B2[7:4]},
//                                p2 = {B3, B5[3:0]}, p3 = {B4, B5[7:4]} (V4L2 SRGGB12P)
// A group needs >= 4 input bytes, so at most one group is produced per clock.
// The most recent group is held back until the next one (or the line end)
// arrives, so EOL can be put on the last group of the line.  Line end
// (o_line_end of csi2_packet, registered here): a complete line flushes a
// partial last group (RAW8: 1..3 pixels, RAW12: 2 pixels); a truncated line
// drops it.  FS sets SOF-pending; the first group produced afterwards carries
// SOF.  Group word = {sof, eol, n-1 [1:0], p3, p2, p1, p0} (12-bit pixels,
// zero-extended RAW8/RAW10).
module csi2_unpack (
    input  logic        clk,
    input  logic        rst,
    input  logic [1:0]  mode,             // 0 = RAW8, 1 = RAW10, 2 = RAW12
    input  logic        p_valid,
    input  logic [31:0] p_data,
    input  logic [2:0]  p_n,
    input  logic        line_end,
    input  logic        trunc,
    input  logic        fs,
    output logic        g_valid,
    output logic [51:0] g_data
);
    logic [2:0]  gb;                       // bytes per group
    assign gb = (mode == 2'd0) ? 3'd4 : (mode == 2'd1) ? 3'd5 : 3'd6;

    logic [95:0] buff;
    logic [3:0]  cnt;
    logic [95:0] nb;
    logic [3:0]  nc;
    // byte-slot insertion: slot s takes input byte (s - cnt) when 0 <= s - cnt < p_n
    // (per-slot 4:1 muxes instead of a masked variable shift - timing, bug_log #37)
    integer sl;
    logic [3:0] slot, di;
    always_comb begin
        nb = buff;
        nc = p_valid ? (cnt + {1'b0, p_n}) : cnt;
        for (sl = 0; sl < 12; sl = sl + 1) begin
            slot = sl[3:0];
            di   = slot - cnt;
            if (p_valid && slot >= cnt && di < {1'b0, p_n}) nb[8*sl +: 8] = p_data[8*di[1:0] +: 8];
        end
    end

    function automatic [47:0] unpack(input logic [1:0] m, input logic [47:0] b);
        logic [11:0] q0, q1, q2, q3;
        if (m == 2'd0) begin
            q0 = {4'd0, b[7:0]};   q1 = {4'd0, b[15:8]};
            q2 = {4'd0, b[23:16]}; q3 = {4'd0, b[31:24]};
        end else if (m == 2'd1) begin
            q0 = {2'd0, b[7:0],   b[33:32]}; q1 = {2'd0, b[15:8],  b[35:34]};
            q2 = {2'd0, b[23:16], b[37:36]}; q3 = {2'd0, b[31:24], b[39:38]};
        end else begin
            q0 = {b[7:0],   b[19:16]}; q1 = {b[15:8],  b[23:20]};
            q2 = {b[31:24], b[43:40]}; q3 = {b[39:32], b[47:44]};
        end
        unpack = {q3, q2, q1, q0};
    endfunction

    logic        le_q, tr_q, eol_pend, sof_pend;
    logic        hv;                       // held group valid
    logic [50:0] hg;                       // held {sof, n-1, pixels}
    logic        mk;                       // a group is made this clock
    logic [50:0] mg;
    logic        flush_part;
    logic [1:0]  part_n;                   // n-1 of a partial group
    logic [47:0] graw;                     // its raw bytes
    always_comb begin
        mk = 1'b0;
        flush_part = 1'b0;
        part_n = 2'd3;
        graw = nb[47:0];
        if (nc >= {1'b0, gb}) begin
            mk = 1'b1;
        end else if (le_q && !tr_q && cnt != 4'd0) begin
            flush_part = 1'b1;
            mk = 1'b1;
            // RAW8: cnt pixels; RAW12: 3 bytes = 2 pixels (RAW10 lines are multiples of 4 pixels)
            part_n = (mode == 2'd0) ? (cnt[1:0] - 2'd1) : 2'd1;
            graw = buff[47:0];
        end
    end
    // stage A -> B register: the group decision and its raw bytes; the unpack and the hold-back
    // logic run one clock later (insert -> decide -> unpack -> hold-back in one clock limited
    // byte_clk to 93-110 MHz, bug_log #40)
    logic        a_mk, a_flush, a_le, a_sof;
    logic [1:0]  a_n;
    logic [47:0] a_raw;
    assign mg = {a_sof, a_n, unpack(mode, a_raw)};

    always_ff @(posedge clk) begin
        if (rst) begin
            buff <= '0; cnt <= '0; le_q <= 1'b0; tr_q <= 1'b0; eol_pend <= 1'b0; sof_pend <= 1'b0;
            hv <= 1'b0; hg <= '0; g_valid <= 1'b0; g_data <= '0;
            a_mk <= 1'b0; a_flush <= 1'b0; a_le <= 1'b0; a_sof <= 1'b0; a_n <= '0; a_raw <= '0;
        end else begin
            le_q <= line_end;
            tr_q <= trunc;
            g_valid <= 1'b0;
            a_mk <= mk; a_flush <= flush_part; a_le <= le_q; a_n <= part_n; a_sof <= sof_pend;
            if (mk) a_raw <= graw;
            if (mk && sof_pend) sof_pend <= 1'b0;
            if (fs) sof_pend <= 1'b1;
            // buffer
            if (mk && !flush_part) begin
                buff <= (gb == 3'd4) ? (nb >> 32) : (gb == 3'd5) ? (nb >> 40) : (nb >> 48);
                cnt  <= nc - {1'b0, gb};
            end else begin
                buff <= nb;
                cnt  <= nc;
            end
            if (le_q) begin                    // line done: nothing may stay in the buffer
                buff <= '0; cnt <= '0;
            end
            // hold-back register (stage B)
            if (a_mk) begin
                if (hv) begin
                    g_valid <= 1'b1;
                    g_data  <= {hg[50], 1'b0, hg[49:0]};
                end
                hv <= 1'b1;
                hg <= mg;
            end
            if (a_le) begin
                if (a_flush) begin
                    eol_pend <= 1'b1;          // release the partial group (with EOL) next clock
                end else if (hv && !a_mk) begin
                    g_valid <= 1'b1;
                    g_data  <= {hg[50], 1'b1, hg[49:0]};
                    hv <= 1'b0;
                end
            end
            if (eol_pend) begin
                eol_pend <= 1'b0;
                g_valid <= 1'b1;
                g_data  <= {hg[50], 1'b1, hg[49:0]};
                hv <= 1'b0;
            end
        end
    end
endmodule
