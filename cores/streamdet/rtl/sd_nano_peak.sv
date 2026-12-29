// sd_nano_peak -- serial per-cell argmax + 3x3 local-maximum detection for the iCE40 nano variant
// (docs/nano.md). Same rule (docs/contract.md §3), same ports and output record stream as
// sd_peak: one record per detection in raster order (m_eof = 0), then one end-of-frame record
// (m_eof = 1). sd_peak decides a cell in ~6 clocks with a 3x3 window of registers, a parallel
// argmax tree and a 192-bit input register (1349 iCE40 LCs alone); the nano head delivers one
// cell per 64*F clocks, so this unit does everything one comparison per clock instead:
//
//   S_ARG  10 clocks: argmax over the 10 logits of s_data, read in place (the head engine holds
//          s_data/s_valid until the handshake; no input register). Strict '>' keeps the smallest
//          class index on ties.
//   S_ACC  handshake (s_ready = 1 only here), record {cls, score, w, h} -> cell memory
//          (3 row slots x MAX_WG, row g in slot g mod 3, 40 bit, simple dual port).
//   decisions: after cell (R, C) is stored, cell (R-1, C-1) is decided (C >= 1); after the last
//          cell of a row also (R-1, Wg-1). After the last row a virtual row R = Hg decides the
//          last grid row; then the end-of-frame record. Each decision reads the centre and the
//          8 neighbours from the cell memory, one per clock (10 clocks), and compares:
//            earlier neighbour (raster order): n <  s ; later neighbour: n <= s ; s > THRESH.
//          Neighbours outside the grid are skipped. Row R holds columns <= C at that time, which
//          are exactly the neighbours needed.
// ~35 clocks per cell (+12 at a row end), far below the cell interval of the nano head.
// v2.2: NCH = 12 (logits, w, h; packet v1, the default and the committed v1 behaviour) or 14 (+ centre
// offset dx, dy at s_data[207:192] / [223:208]); m_dx/m_dy = clamp(ch12/13, -4, 3) + 4 (the cell-centre code 4
// for NCH = 12), stored with the record (46 instead of 40 bits). WH_MAX = w/h clamp (1023 v1, 511 v2), as sd_peak.
`default_nettype none
module sd_nano_peak #(
    parameter int MAX_WG = 16,
    parameter int NCH    = 12,
    parameter int WH_MAX = 1023
) (
    input  wire          clk,
    input  wire          rst_n,
    input  wire [7:0]    cfg_wg,
    input  wire [7:0]    cfg_hg,
    input  wire [15:0]   cfg_thresh,
    input  wire          s_valid,
    output wire          s_ready,
    input  wire [16*NCH-1:0] s_data,
    input  wire          s_sof,
    input  wire          s_eol,
    output reg           m_valid,
    input  wire          m_ready,
    output reg           m_eof,
    output reg  [5:0]    m_y,
    output reg  [5:0]    m_x,
    output reg  [3:0]    m_cls,
    output reg  [15:0]   m_score,
    output reg  [9:0]    m_w,
    output reg  [9:0]    m_h,
    output reg  [2:0]    m_dx,       // centre offset codes (centre = 8*cell + code), 4 = cell centre
    output reg  [2:0]    m_dy
);
    localparam int CW = (MAX_WG > 1) ? $clog2(MAX_WG) : 1;

    localparam logic [2:0] S_IDLE = 3'd0, S_ARG = 3'd1, S_ACC = 3'd2, S_DEC = 3'd3,
                           S_EMIT = 3'd4, S_NEXT = 3'd5, S_EOF = 3'd6;
    localparam logic [1:0] P_NORM = 2'd0, P_END = 2'd1, P_VIRT = 2'd2;

    reg [2:0]  state;
    reg [1:0]  ph;               // which decision is running
    reg [7:0]  R;                // row of the arriving cell (Hg = virtual flush row)
    reg [CW-1:0] C;
    reg [1:0]  sR;               // slot of row R
    reg [3:0]  i;                // argmax index / decision step
    reg [CW-1:0] dcol;           // column of the cell being decided (row R-1)

    wire last_c = (8'(C) == cfg_wg - 8'd1);
    wire [1:0] sR1 = (sR == 2'd0) ? 2'd2 : sR - 2'd1;      // slot of row R-1
    wire [1:0] sR2 = (sR == 2'd2) ? 2'd0 : sR + 2'd1;      // slot of row R-2

    // ------------------------------------------------------------------ serial argmax
    reg signed [15:0] bsc;
    reg [3:0]         bcls;
    wire signed [15:0] lg = $signed(s_data[i*16 +: 16]);
    localparam logic [14:0] WHM = 15'(WH_MAX);
    wire [9:0] a_w = s_data[175] ? 10'd0 : ((s_data[174:160] > WHM) ? 10'(WH_MAX) : s_data[169:160]);
    wire [9:0] a_h = s_data[191] ? 10'd0 : ((s_data[190:176] > WHM) ? 10'(WH_MAX) : s_data[185:176]);
    // offset code: clamp(v, -4, 3) + 4 (same function as sd_peak)
    function automatic [2:0] ocode(input [15:0] v);
        if ($signed(v) < -16'sd4)     ocode = 3'd0;
        else if ($signed(v) > 16'sd3) ocode = 3'd7;
        else                          ocode = v[2:0] + 3'd4;
    endfunction
    localparam int RW = (NCH >= 14) ? 46 : 40;   // record {[dx, dy,] cls, score, w, h}
    wire [5:0] a_o;
    wire [45:0] rec_in = {a_o, bcls, bsc, a_w, a_h};
    if (NCH >= 14) begin : g_ofs
        assign a_o = {ocode(s_data[207:192]), ocode(s_data[223:208])};
    end else begin : g_noofs
        assign a_o = 6'd0;                       // not stored (RW = 40)
        wire unused_ofs = &{1'b0, rec_in[45:40]};
    end

    // ------------------------------------------------------------------ cell memory {[dx, dy,] cls, score, w, h}
    reg  [RW-1:0] mem [0:4*MAX_WG-1];
    reg  [RW-1:0] q;
    reg  [CW+1:0] rd_addr;
    wire        rd_en  = (state == S_DEC) && (i <= 4'd8);
    wire        wr_en  = (state == S_ACC);
    always @(posedge clk) begin
        if (wr_en) mem[{sR, C}] <= rec_in[RW-1:0];
        if (rd_en) q <= mem[rd_addr];
    end

    // decision read sequence j = i: 0 = centre, 1..8 = neighbours (dr, dc) in raster order
    reg signed [1:0] dr, dc;
    always @(*) begin
        case (i)
            4'd1: begin dr = -2'sd1; dc = -2'sd1; end
            4'd2: begin dr = -2'sd1; dc =  2'sd0; end
            4'd3: begin dr = -2'sd1; dc =  2'sd1; end
            4'd4: begin dr =  2'sd0; dc = -2'sd1; end
            4'd5: begin dr =  2'sd0; dc =  2'sd1; end
            4'd6: begin dr =  2'sd1; dc = -2'sd1; end
            4'd7: begin dr =  2'sd1; dc =  2'sd0; end
            4'd8: begin dr =  2'sd1; dc =  2'sd1; end
            default: begin dr = 2'sd0; dc = 2'sd0; end
        endcase
    end
    wire [1:0]    rslot = (dr < 0) ? sR2 : ((dr > 0) ? sR : sR1);
    wire [CW-1:0] rcol  = dcol + {{(CW-2){dc[1]}}, dc};      // dcol + dc (mod 2^CW; masked by in_c)
    // inside the grid: row R-1+dr in [0, Hg-1], column dcol+dc in [0, Wg-1]
    wire in_r = (dr < 0) ? (R >= 8'd2) : ((dr > 0) ? (R != cfg_hg) : 1'b1);
    wire in_c = (dc < 0) ? (dcol != '0) : ((dc > 0) ? (8'(dcol) != cfg_wg - 8'd1) : 1'b1);
    always @(*) rd_addr = {rslot, rcol};

    reg               p_in, p_early;     // properties of the read issued in the previous clock
    reg               ok;
    reg [RW-1:0]      crec;              // centre record
    reg signed [15:0] thr;
    always @(posedge clk) thr <= $signed(cfg_thresh);
    wire signed [15:0] nsc = $signed(q[35:20]);
    wire signed [15:0] csc = $signed(crec[35:20]);

    assign s_ready = (state == S_ACC);
    wire slot_free = !m_valid || m_ready;

    always @(posedge clk) begin
        if (!rst_n) begin
            state   <= S_IDLE;
            ph      <= P_NORM;
            R       <= '0;
            C       <= '0;
            sR      <= 2'd0;
            i       <= '0;
            dcol    <= '0;
            m_valid <= 1'b0;
            m_eof   <= 1'b0;
            m_y <= '0; m_x <= '0; m_cls <= '0; m_score <= '0; m_w <= '0; m_h <= '0;
            m_dx <= 3'd4; m_dy <= 3'd4;
        end else begin
            if (m_valid && m_ready) m_valid <= 1'b0;
            case (state)
                S_IDLE: if (s_valid) begin
                    i     <= 4'd0;
                    state <= S_ARG;
                end
                S_ARG: begin
                    if (i == 4'd0 || lg > bsc) begin
                        bsc  <= lg;
                        bcls <= i;
                    end
                    i <= i + 4'd1;
                    if (i == 4'd9) state <= S_ACC;
                end
                S_ACC: begin                          // s_valid & s_ready: cell consumed, stored
                    if (R != 8'd0 && C != '0) begin
                        dcol  <= C - 1'b1;
                        ph    <= P_NORM;
                        i     <= 4'd0;
                        state <= S_DEC;
                    end else begin
                        ph    <= P_NORM;
                        state <= S_NEXT;
                    end
                end
                S_DEC: begin
                    p_in    <= in_r && in_c;
                    p_early <= (dr < 0) || (dr == 0 && dc < 0);
                    if (i == 4'd1) begin              // centre record arrived
                        crec <= q;
                        ok   <= ($signed(q[35:20]) > thr);
                    end else if (i >= 4'd2) begin     // neighbour i-1 arrived
                        if (p_in && !(p_early ? (nsc < csc) : (nsc <= csc))) ok <= 1'b0;
                    end
                    i <= i + 4'd1;
                    if (i == 4'd9) state <= S_EMIT;
                end
                S_EMIT: if (!ok || slot_free) begin
                    if (ok) begin
                        m_valid <= 1'b1;
                        m_eof   <= 1'b0;
                        m_y     <= 6'(R - 8'd1);
                        m_x     <= 6'(dcol);
                        m_cls   <= crec[39:36];
                        m_score <= crec[35:20];
                        m_w     <= crec[19:10];
                        m_h     <= crec[9:0];
                        if (NCH >= 14) begin
                            m_dx <= crec[RW-1 -: 3];
                            m_dy <= crec[RW-4 -: 3];
                        end else begin
                            m_dx <= 3'd4;
                            m_dy <= 3'd4;
                        end
                    end
                    if (ph == P_VIRT) begin
                        if (8'(dcol) == cfg_wg - 8'd1) begin
                            state <= S_EOF;
                        end else begin
                            dcol  <= dcol + 1'b1;
                            i     <= 4'd0;
                            state <= S_DEC;
                        end
                    end else begin
                        state <= S_NEXT;
                    end
                end
                S_NEXT: begin
                    if (R != 8'd0 && last_c && ph == P_NORM) begin   // end of row: decide (R-1, Wg-1)
                        dcol  <= CW'(cfg_wg - 8'd1);
                        ph    <= P_END;
                        i     <= 4'd0;
                        state <= S_DEC;
                    end else if (last_c) begin
                        C  <= '0;
                        sR <= sR2;                              // (sR + 1) mod 3
                        if (R + 8'd1 == cfg_hg) begin           // last row stored: virtual row
                            R     <= cfg_hg;
                            dcol  <= '0;
                            ph    <= P_VIRT;
                            i     <= 4'd0;
                            state <= S_DEC;
                        end else begin
                            R     <= R + 8'd1;
                            state <= S_IDLE;
                        end
                    end else begin
                        C     <= C + 1'b1;
                        state <= S_IDLE;
                    end
                end
                S_EOF: if (slot_free) begin
                    m_valid <= 1'b1;
                    m_eof   <= 1'b1;
                    R       <= '0;
                    C       <= '0;
                    sR      <= 2'd0;
                    state   <= S_IDLE;
                end
                default: state <= S_IDLE;
            endcase
        end
    end

`ifndef SYNTHESIS
    always @(posedge clk) begin
        if (rst_n && s_valid && s_ready) begin
            if (s_sof != (R == 0 && C == 0)) $error("sd_nano_peak: sof mismatch at %0d,%0d", R, C);
            if (s_eol != last_c)              $error("sd_nano_peak: eol mismatch at %0d,%0d", R, C);
        end
    end
`endif
endmodule
`default_nettype wire
