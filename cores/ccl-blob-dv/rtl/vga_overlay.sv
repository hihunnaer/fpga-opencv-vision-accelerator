// Bounding-box overlay for the iCE40 VGA demo (rtl/ice40_vga_top.sv, docs/spec_rc.md 7).
//   record parser : blob records of cca_core_rc (r_ready = 1 always) -> box tokens {x0,y0,x1,y1}; marker -> token
//   box FIFO      : 256 entries (EBR); a box is dropped (counted) when fewer than 2 slots are free, a marker never
//   draw engine   : draws each box outline into the DRAW buffer (640x480x1 bit, 40 words of 16 px per line,
//                   19,200 words in 2 SPRAMs), read-modify-write, 2 cycles per 16-px word
//   display       : reads the DISPLAY buffer one word per 16 pixels and clears each word after reading it, so a
//                   buffer is empty again when the frame has been shown
//   swap          : at the end of every frame period the buffers swap: frame N's boxes are shown during frame N+1.
//                   If frame N's marker has not been drawn by then the frame is LATE (counted): the rest of its
//                   boxes is discarded (the overlay of that frame is incomplete, never mixed into frame N+1's).
// Display pipeline: p_* inputs are stage P0 (vga_pattern outputs); o_ov is aligned with stage P2.
module vga_overlay (
    input  logic        clk,
    input  logic        rst,
    input  logic        hold_draw,       // test hook (0 on the board): the draw engine takes no new token
    // record stream of the core
    input  logic        r_valid,
    input  logic [31:0] r_data,
    input  logic        r_last,
    // frames fed to the core (pulse at the first pixel of each frame pushed into the pixel FIFO)
    input  logic        frame_fed,
    // display position (stage P0)
    input  logic        p_active,
    input  logic [9:0]  p_x,
    input  logic [9:0]  p_y,
    input  logic        p_frame_end,
    output logic        o_ov,            // overlay bit of the pixel at stage P2
    // status
    output logic [15:0] st_late,         // frames whose overlay was not complete at the swap
    output logic [15:0] st_box_drop,     // boxes dropped (box FIFO full)
    output logic [15:0] st_markers,      // markers drawn
    output logic [15:0] st_ferr,         // markers with framing_err (frames aborted by pixel-FIFO overflow)
    output logic        o_draw_idle
);
    // ------------------------------------------------------------------ record parser
    logic [2:0]  pb;
    logic [9:0]  bx0;
    logic [8:0]  by0;
    logic        tok_v;
    logic [39:0] tok;
    always_ff @(posedge clk) begin
        tok_v <= 1'b0;
        if (rst) begin
            pb <= '0; bx0 <= '0; by0 <= '0; tok <= '0;
        end else if (r_valid) begin
            if (r_last) begin
                tok_v <= 1'b1; tok <= {1'b1, r_data[1], 38'd0};      // marker (M1): {1, framing_err}
                pb <= '0;
            end else if (pb == 3'd0 && r_data[31:24] == 8'hEF) begin
                pb <= '0;                                             // M0
            end else begin
                if (pb == 3'd0) begin bx0 <= r_data[9:0]; by0 <= r_data[24:16]; end
                if (pb == 3'd1) begin
                    tok_v <= 1'b1;
                    tok <= {2'b00, bx0, by0, 10'(bx0 + r_data[9:0] - 10'd1), 9'(by0 + r_data[24:16] - 9'd1)};
                end
                pb <= (pb == 3'd4) ? 3'd0 : pb + 3'd1;
            end
        end
    end

    // ------------------------------------------------------------------ box FIFO
    logic        bf_ready, bf_mv, bf_pop;
    logic [39:0] bf_q;
    logic [8:0]  bf_level;
    wire         is_mark = tok[39];
    wire         room2 = bf_level < 9'd255;            // >= 2 free slots (256 RAM + 1 output register)
    wire         bf_push = tok_v && (is_mark ? bf_ready : room2);
    fwft_fifo #(.DW(40), .AW(8)) u_boxq (
        .clk(clk), .rst(rst), .s_valid(bf_push), .s_ready(bf_ready), .s_data(tok),
        .m_valid(bf_mv), .m_ready(bf_pop), .m_data(bf_q), .level(bf_level));

    // ------------------------------------------------------------------ buffers
    logic        disp_sel;                 // pair used by the display; the draw engine uses !disp_sel
    logic        dw_we, ds_we;
    logic [14:0] dw_a, ds_a;
    logic [15:0] dw_d, dw_q, ds_q, q0, q1;
    wire         p0_we = disp_sel ? dw_we : ds_we;
    wire  [14:0] p0_a  = disp_sel ? dw_a : ds_a;
    wire  [15:0] p0_d  = disp_sel ? dw_d : 16'd0;
    wire         p1_we = disp_sel ? ds_we : dw_we;
    wire  [14:0] p1_a  = disp_sel ? ds_a : dw_a;
    wire  [15:0] p1_d  = disp_sel ? 16'd0 : dw_d;
    spram_pair u_buf0 (.clk(clk), .we(p0_we), .addr(p0_a), .wd(p0_d), .rd(q0));
    spram_pair u_buf1 (.clk(clk), .we(p1_we), .addr(p1_a), .wd(p1_d), .rd(q1));
    assign ds_q = disp_sel ? q1 : q0;
    assign dw_q = disp_sel ? q0 : q1;

    // ------------------------------------------------------------------ display (read + clear)
    logic        p1_fetch, p1_act, p2_act;
    logic [15:0] sreg;
    wire  [14:0] row_base = {p_y, 5'd0} + {2'd0, p_y, 3'd0};          // y * 40
    wire         fetch = p_active && (p_x[3:0] == 4'd0);
    logic [14:0] p1_addr;
    always_comb begin
        ds_we = 1'b0; ds_a = row_base + {9'd0, p_x[9:4]};
        if (p1_fetch) begin ds_we = 1'b1; ds_a = p1_addr; end          // clear the word read one cycle ago
    end
    always_ff @(posedge clk) begin
        if (rst) begin
            p1_fetch <= 1'b0; p1_act <= 1'b0; p2_act <= 1'b0; sreg <= '0; p1_addr <= '0;
        end else begin
            p1_fetch <= fetch;
            p1_addr  <= row_base + {9'd0, p_x[9:4]};
            p1_act   <= p_active;
            p2_act   <= p1_act;
            sreg     <= p1_fetch ? ds_q : {1'b0, sreg[15:1]};
        end
    end
    assign o_ov = p2_act && sreg[0];

    // ------------------------------------------------------------------ swap / late accounting
    logic [15:0] fed, markers_drawn, discard_to;
    logic        discard, swap_pend;
    wire         swap_req = p_active == 1'b0 && p_y == 10'd524 && p_x == 10'd700;

    // ------------------------------------------------------------------ draw engine
    localparam logic [1:0] D_IDLE = 2'd0, D_RD = 2'd1, D_WR = 2'd2;
    logic [1:0]  ds;
    logic [9:0]  x0, x1;
    logic [8:0]  y0, y1, cy;
    logic [5:0]  wx;
    wire         span   = (cy == y0) || (cy == y1);
    wire  [5:0]  w0 = x0[9:4], w1 = x1[9:4];
    wire  [3:0]  lo = (wx == w0) ? x0[3:0] : 4'd0;
    wire  [3:0]  hi = (wx == w1) ? x1[3:0] : 4'd15;
    wire  [15:0] m_span = (16'hFFFF << lo) & (16'hFFFF >> (4'd15 - hi));
    wire  [15:0] m_edge = ((wx == w0) ? (16'd1 << x0[3:0]) : 16'd0) | ((wx == w1) ? (16'd1 << x1[3:0]) : 16'd0);
    wire  [14:0] cy_base = {1'b0, cy, 5'd0} + {3'd0, cy, 3'd0};
    assign dw_a  = cy_base + {9'd0, wx};
    assign dw_we = (ds == D_WR);
    assign dw_d  = dw_q | (span ? m_span : m_edge);
    assign bf_pop = (ds == D_IDLE) && bf_mv && !swap_pend && !hold_draw;
    assign o_draw_idle = (ds == D_IDLE);

    always_ff @(posedge clk) begin
        if (rst) begin
            ds <= D_IDLE; x0 <= '0; x1 <= '0; y0 <= '0; y1 <= '0; cy <= '0; wx <= '0;
            disp_sel <= 1'b0; fed <= '0; markers_drawn <= '0; discard <= 1'b0; discard_to <= '0; swap_pend <= 1'b0;
            st_late <= '0; st_box_drop <= '0; st_markers <= '0; st_ferr <= '0;
        end else begin
            if (frame_fed) fed <= fed + 1'b1;
            if (tok_v && !bf_push) st_box_drop <= st_box_drop + 1'b1;
            if (swap_req) swap_pend <= 1'b1;
            case (ds)
                D_IDLE: if (bf_pop) begin
                    if (bf_q[39]) begin
                        markers_drawn <= markers_drawn + 1'b1;
                        st_markers <= st_markers + 1'b1;
                        if (bf_q[38]) st_ferr <= st_ferr + 1'b1;
                        if (discard && markers_drawn + 1'b1 == discard_to) discard <= 1'b0;
                    end else if (!discard) begin
                        x0 <= bf_q[37:28]; y0 <= bf_q[27:19]; x1 <= bf_q[18:9]; y1 <= bf_q[8:0];
                        cy <= bf_q[27:19]; wx <= bf_q[37:32];
                        ds <= D_RD;
                    end
                end
                D_RD: ds <= D_WR;
                D_WR: begin
                    ds <= D_RD;
                    if (span ? (wx == w1) : (wx == w1 || w0 == w1)) begin
                        // row done
                        if (cy == y1) ds <= D_IDLE;
                        else begin cy <= cy + 1'b1; wx <= w0; end
                    end else wx <= span ? wx + 1'b1 : w1;
                end
                /* verilator coverage_off */
                default: ds <= D_IDLE;   // unreachable: 3 states decoded
                /* verilator coverage_on */
            endcase
            if (p_frame_end) begin
                disp_sel  <= !disp_sel;
                swap_pend <= 1'b0;
                if (markers_drawn != fed || ds != D_IDLE) begin
                    st_late <= st_late + 1'b1;
                    discard <= (markers_drawn != fed);
                    discard_to <= fed;
                    ds <= D_IDLE;                          // abort a box in progress
                end
            end
        end
    end
    wire unused_ok = &{1'b0, r_data[15:10]};   // record fields above 10 bits are 0 for W, H <= 640
endmodule
