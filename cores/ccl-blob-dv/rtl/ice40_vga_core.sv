// Clock-domain-free part of the iCE40 UP5K VGA demo (docs/spec_rc.md 7): one clock (the pixel clock) for
// everything. Simulated in Verilator by tb/ice40/vga_tb.cpp; wrapped with the PLL by rtl/ice40_vga_top.sv.
//   vga_pattern (640x480@60 timing + moving shapes, 8-bit luminance)
//   -> binarize (lum > THRESH)
//   -> pixel FIFO (2^FIFO_AW entries, EBR): the camera cannot be stalled. If the FIFO is full the rest of the frame
//      is dropped and an ABORT token follows (when space is free); the core then emits that frame's marker with
//      framing_err (records already streamed are genuine blobs). A frame that starts while the abort token is still
//      pending is skipped entirely.
//   -> cca_core_rc (MAX_W=640, MAX_LABELS=512: LABEL_CAP 511 >= floor((3*640+1)/4) = 480), r_ready = 1
//   -> vga_overlay (boxes of frame N drawn over frame N+1) -> 4:4:4 RGB
module ice40_vga_core #(
    parameter int FIFO_AW  = 12,
    parameter int THRESH   = 127,
    parameter int MIN_AREA = 4
) (
    input  logic        clk,
    input  logic        rst,
    input  logic [1:0]  sel,
    input  logic [1:0]  dbg_hold,           // test hook (tied 0 on the board): [0] stall the core input, [1] the draw engine
    output logic        vga_hs,
    output logic        vga_vs,
    output logic [3:0]  vga_r,
    output logic [3:0]  vga_g,
    output logic [3:0]  vga_b,
    // status / monitors (simulation; LEDs on the board)
    output logic        mon_push,           // a pixel entered the pixel FIFO (mon_fg its value)
    output logic        mon_fg,
    output logic        mon_frame_fed,
    output logic        mon_rv,
    output logic [31:0] mon_rd,
    output logic        mon_rl,
    output logic        mon_frame_done,
    output logic [31:0] mon_stall,          // core STALL_CYCLES of the last frame (valid at mon_frame_done)
    output logic [15:0] mon_line_stall_max, // max core-not-ready cycles between two EOL accepts, last frame
    output logic [FIFO_AW:0] mon_fifo_peak, // max pixel-FIFO level during the last frame period
    output logic [15:0] st_drop,            // frames aborted by pixel-FIFO overflow
    output logic [15:0] st_skip,            // frames skipped (abort token still pending at their start)
    output logic [15:0] st_late,
    output logic [15:0] st_box_drop,
    output logic [15:0] st_markers,
    output logic [15:0] st_ferr
);
    // ------------------------------------------------------------------ pattern + binarize
    logic       p_act, p_sof, p_eofl, p_hs, p_vs, p_fend;
    logic [7:0] p_lum;
    logic [9:0] p_x, p_y;
    vga_pattern u_pat (
        .clk(clk), .rst(rst), .sel(sel), .o_active(p_act), .o_sof(p_sof), .o_eof_line(p_eofl), .o_hsync(p_hs),
        .o_vsync(p_vs), .o_lum(p_lum), .o_x(p_x), .o_y(p_y), .o_frame_end(p_fend));
    wire fg = p_lum > 8'(THRESH);

    // ------------------------------------------------------------------ pixel FIFO writer
    localparam logic [1:0] W_WAIT = 2'd0, W_RUN = 2'd1, W_DROP = 2'd2;
    logic [1:0] wst;
    logic       abort_need;
    logic       f_ready, f_mv, f_pop;
    logic [1:0] f_q;
    logic [FIFO_AW:0] f_level;
    logic       push;
    logic [1:0] push_d;
    always_comb begin
        push = 1'b0; push_d = {1'b0, fg};
        case (wst)
            W_WAIT: push = p_sof;                                  // FIFO is empty after reset
            W_RUN:  push = p_act && f_ready;
            W_DROP: begin
                if (abort_need) begin push = f_ready; push_d = 2'b10; end
                else if (p_sof) push = f_ready;
            end
            default: ;
        endcase
    end
    fwft_fifo #(.DW(2), .AW(FIFO_AW)) u_pixq (
        .clk(clk), .rst(rst), .s_valid(push), .s_ready(f_ready), .s_data(push_d),
        .m_valid(f_mv), .m_ready(f_pop), .m_data(f_q), .level(f_level));
    always_ff @(posedge clk) begin
        mon_frame_fed <= 1'b0;
        if (rst) begin
            wst <= W_WAIT; abort_need <= 1'b0; st_drop <= '0; st_skip <= '0;
        end else begin
            case (wst)
                W_WAIT: if (p_sof) begin wst <= W_RUN; mon_frame_fed <= 1'b1; end
                W_RUN: if (p_act && !f_ready) begin
                    wst <= W_DROP;
                    // full at a frame's first pixel: the previous frame is complete, skip this one (no abort)
                    if (p_sof) st_skip <= st_skip + 1'b1;
                    else begin abort_need <= 1'b1; st_drop <= st_drop + 1'b1; end
                end else if (p_sof) mon_frame_fed <= 1'b1;
                W_DROP: begin
                    if (abort_need) begin
                        if (f_ready) abort_need <= 1'b0;                 // abort token pushed
                        if (p_sof) st_skip <= st_skip + 1'b1;
                    end else if (p_sof) begin
                        if (f_ready) begin wst <= W_RUN; mon_frame_fed <= 1'b1; end
                        else st_skip <= st_skip + 1'b1;
                    end
                end
                /* verilator coverage_off */
                default: wst <= W_WAIT;   // unreachable: 3 states decoded
                /* verilator coverage_on */
            endcase
        end
    end
    assign mon_push = push && push_d[1] == 1'b0;
    assign mon_fg   = push_d[0];

    // ------------------------------------------------------------------ core adapter
    logic [9:0] ax;
    logic [8:0] ay;
    logic       c_ready;
    wire        c_eol = (ax == 10'd639);
    wire        c_eof = c_eol && (ay == 9'd479);
    wire        c_valid = f_mv && !dbg_hold[0];
    assign f_pop = c_valid && c_ready;
    always_ff @(posedge clk) begin
        if (rst) begin ax <= '0; ay <= '0; end
        else if (f_pop) begin
            if (f_q[1]) begin ax <= '0; ay <= '0; end
            else if (c_eol) begin ax <= '0; ay <= c_eof ? 9'd0 : ay + 1'b1; end
            else ax <= ax + 1'b1;
        end
    end

    logic        r_valid, r_last, frame_done, st_ovf, st_ab;
    logic [31:0] r_data, st_blobs, st_allocs, st_stall;
    logic [15:0] st_peak;
    cca_core_rc #(.MAX_W(640), .MAX_LABELS(512)) u_core (
        .clk(clk), .rst(rst),
        .i_valid(c_valid), .i_ready(c_ready), .i_bit(f_q[0]), .i_eol(c_eol), .i_eof(c_eof), .i_abort(f_q[1]),
        .cfg_w(16'd640), .cfg_min_area(21'(MIN_AREA)),
        .r_valid(r_valid), .r_data(r_data), .r_last(r_last), .r_ready(1'b1),
        .frame_done(frame_done), .st_blob_count(st_blobs), .st_peak_live(st_peak), .st_allocs(st_allocs),
        .st_stall_cycles(st_stall), .st_overflow(st_ovf), .st_abort(st_ab));
    assign mon_rv = r_valid; assign mon_rd = r_data; assign mon_rl = r_last;
    assign mon_frame_done = frame_done; assign mon_stall = st_stall;

    // per-line stall (core not ready between two EOL accepts) and FIFO peak, per frame
    logic        in_frame;
    logic [15:0] lstall, lmax;
    logic [FIFO_AW:0] fpeak;
    always_ff @(posedge clk) begin
        if (rst) begin
            in_frame <= 1'b0; lstall <= '0; lmax <= '0; mon_line_stall_max <= '0; fpeak <= '0; mon_fifo_peak <= '0;
        end else begin
            if (f_pop && !f_q[1]) in_frame <= !c_eof;
            if (f_pop && f_q[1]) in_frame <= 1'b0;
            if (f_pop && c_eol && !f_q[1]) begin
                lstall <= '0;
                if (lstall > lmax) lmax <= lstall;
            end else if (in_frame && !c_ready && lstall != 16'hFFFF) lstall <= lstall + 1'b1;
            if (frame_done) begin mon_line_stall_max <= lmax; lmax <= '0; end
            if (p_fend) begin mon_fifo_peak <= fpeak; fpeak <= '0; end
            else if (f_level > fpeak) fpeak <= f_level;
        end
    end

    // ------------------------------------------------------------------ overlay + video out (stage P2)
    logic ov, draw_idle;
    vga_overlay u_ov (
        .clk(clk), .rst(rst), .hold_draw(dbg_hold[1]), .r_valid(r_valid), .r_data(r_data), .r_last(r_last),
        .frame_fed(mon_frame_fed),
        .p_active(p_act), .p_x(p_x), .p_y(p_y), .p_frame_end(p_fend), .o_ov(ov),
        .st_late(st_late), .st_box_drop(st_box_drop), .st_markers(st_markers), .st_ferr(st_ferr),
        .o_draw_idle(draw_idle));
    logic [7:0] lum1, lum2;
    logic       hs1, hs2, vs1, vs2;
    always_ff @(posedge clk) begin
        if (rst) begin
            lum1 <= '0; lum2 <= '0; hs1 <= 1'b1; hs2 <= 1'b1; vs1 <= 1'b1; vs2 <= 1'b1;
            vga_r <= '0; vga_g <= '0; vga_b <= '0; vga_hs <= 1'b1; vga_vs <= 1'b1;
        end else begin
            lum1 <= p_lum; lum2 <= lum1; hs1 <= p_hs; hs2 <= hs1; vs1 <= p_vs; vs2 <= vs1;
            vga_hs <= hs2; vga_vs <= vs2;
            if (ov) begin vga_r <= 4'hF; vga_g <= 4'h0; vga_b <= 4'h0; end
            else if (lum2 <= 8'd16) begin vga_r <= 4'h0; vga_g <= 4'h0; vga_b <= (lum2 != 8'd0) ? 4'h3 : 4'h0; end
            else begin vga_r <= lum2[7:4]; vga_g <= lum2[7:4]; vga_b <= lum2[7:4]; end
        end
    end
    wire unused_ok = &{1'b0, p_eofl, st_blobs, st_allocs, st_peak, st_ovf, st_ab, draw_idle};
endmodule
