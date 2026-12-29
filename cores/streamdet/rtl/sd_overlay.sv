// sd_overlay -- annotated video output (STRETCH 1, docs/overlay.md, contract §4.6).
//
// Inputs (all forked inside the generated `--overlay` top, the detection path is unchanged):
//   s_px_*   accepted input pixels after sd_in_stage (zero-filled, always complete frames)
//   s_rec_*  sd_peak records (detections in raster order, then one end-of-frame record)
//   prog_rows  number of grid rows of the frame FOLLOWING the last end-of-frame record received
//            on s_rec whose records have all been received on s_rec (sd_ovl_progress). Any
//            conservative (smaller) value is legal: it only delays the output.
// Output: AXI4-Stream video, UG934: TUSER = SOF on the first pixel, TLAST = EOL,
//         TDATA[7:0] = G, [15:8] = B, [23:16] = R. Grey pixel p -> (p,p,p); box outline pixels
//         -> PALETTE[class] (drawing rule: contract §4.6, golden.overlay_frame()).
//
// Structure
//   delay line  sd_fifo of {sof, pixel} (DL_DEPTH, simple dual port; sized by gen_rtl.py)
//   ring        2^RING_AW detection records {eof, y, x, cls, hw, hh, dx, dy} (hw/hh already clamped to
//               HMAX_HALF), written in arrival order, freed in order (fp) by the painter. Box centre
//               = (8x + dx, 8y + dy) (v2.2 sub-cell offset; dx = dy = 4 is the cell centre of packet v1)
//   painter     for output row y: waits until (a) the row bank is free and (b) every grid row
//               whose boxes can touch y is complete: 8*prog_rows > y + HMAX_HALF (a box centre of grid
//               row R lies in 8R..8R+7), or the
//               end-of-frame record of the frame has been received. Then it scans the ring from
//               fp (the first record that can still touch y or a later row) and paints the
//               outline pixels of row y into a row bank (painter's algorithm in record order,
//               so the later detection in raster order wins). Records whose box cannot reach
//               row y or below any more are freed (fp++). After the last row of the frame the
//               rest of the frame's records up to and including its end-of-frame record are freed.
//   row banks   2 x MAX_W x {valid, cls} (ping-pong): the painter fills bank y&1 while the
//               emitter outputs row y-1 from the other bank; the emitter clears every entry it
//               has read (write of 0 one clock after the read, never the read address).
//   emitter     pops the delay line in lockstep with its own (x,y) counters, reads the bank,
//               and drives the output register.
// Correctness never depends on timing: rows wait for progress, the emitter waits for the
// painter, the input waits for delay-line space. Deadlock freedom needs DL_DEPTH and the ring
// depth above the bounds in docs/overlay.md (checked by gen_rtl.py).
`default_nettype none
module sd_overlay #(
    parameter int MAX_W     = 128,
    parameter int DL_DEPTH  = 1024,
    parameter int RING_AW   = 8,
    parameter int HMAX_HALF = 32,
    parameter int DLW       = $clog2(DL_DEPTH + 1)
) (
    input  wire              clk,
    input  wire              rst_n,
    input  wire [10:0]       cfg_w,
    input  wire [10:0]       cfg_h,
    // pixel tap (after sd_in_stage)
    input  wire              s_px_valid,
    output wire              s_px_ready,
    input  wire [7:0]        s_px_data,
    input  wire              s_px_sof,
    // detection records (fork of the sd_peak output)
    input  wire              s_rec_valid,
    output wire              s_rec_ready,
    input  wire              s_rec_eof,
    input  wire [5:0]        s_rec_y,
    input  wire [5:0]        s_rec_x,
    input  wire [3:0]        s_rec_cls,
    input  wire [9:0]        s_rec_w,
    input  wire [9:0]        s_rec_h,
    input  wire [2:0]        s_rec_dx,     // centre offset codes: centre = 8*cell + code
    input  wire [2:0]        s_rec_dy,
    input  wire [7:0]        prog_rows,
    // AXI4-Stream video out
    output reg  [23:0]       m_vid_tdata,
    output reg               m_vid_tvalid,
    input  wire              m_vid_tready,
    output reg               m_vid_tuser,
    output reg               m_vid_tlast,
    // status
    output wire              busy,
    output wire [DLW-1:0]    dl_level,
    output wire [RING_AW:0]  ring_level
);
    localparam int RD  = 1 << RING_AW;
    localparam int XW  = (MAX_W > 1) ? $clog2(MAX_W) : 1;
    localparam logic [10:0] HM = 11'(HMAX_HALF);
    localparam logic [RING_AW:0] RDV = {1'b1, {RING_AW{1'b0}}};   // = RD

    // ================================================================== delay line
    wire       dl_valid;
    wire       dl_pop;
    wire [8:0] dl_data;
    sd_fifo #(.WIDTH(9), .DEPTH(DL_DEPTH)) u_dl (
        .clk(clk), .rst_n(rst_n),
        .s_valid(s_px_valid), .s_ready(s_px_ready), .s_data({s_px_sof, s_px_data}),
        .m_valid(dl_valid), .m_ready(dl_pop), .m_data(dl_data), .level(dl_level));

    // ================================================================== record ring
    reg  [RING_AW:0] wp, fp;          // write / free pointer (one wrap bit)
    reg  [RING_AW:0] eof_wr;          // end-of-frame records written
    reg  [RING_AW:0] fr_done;         // frames completely painted and freed
    wire [RING_AW:0] rcnt = wp - fp;
    assign ring_level  = rcnt;
    assign s_rec_ready = (rcnt != RDV);
    wire rec_push = s_rec_valid && s_rec_ready;
    wire [5:0] hw_in = (s_rec_w[9:1] > 9'(HMAX_HALF)) ? 6'(HMAX_HALF) : s_rec_w[6:1];
    wire [5:0] hh_in = (s_rec_h[9:1] > 9'(HMAX_HALF)) ? 6'(HMAX_HALF) : s_rec_h[6:1];
    wire [34:0] rec_word = {s_rec_eof, s_rec_y, s_rec_x, s_rec_cls, hw_in, hh_in, s_rec_dx, s_rec_dy};

    reg               r_re;
    reg  [RING_AW-1:0] r_addr;
    wire [34:0]       r_q;
    sd_ram_sdp #(.DW(35), .DEPTH(RD)) u_ring (
        .clk(clk), .we(rec_push), .waddr(wp[RING_AW-1:0]), .wdata(rec_word),
        .re(r_re), .raddr(r_addr), .rdata(r_q));

    wire eof_avail = (eof_wr != fr_done);   // end-of-frame record of the painter's frame is in

    // ================================================================== painter
    localparam logic [3:0] P_INIT = 4'd0, P_WAIT = 4'd1, P_RD = 4'd2, P_EV = 4'd3, P_S0 = 4'd4,
                           P_S1 = 4'd5, P_SPAN = 4'd6, P_DONE = 4'd7, P_FRD = 4'd8, P_FEV = 4'd9;
    reg [3:0]         p_st;
    reg [9:0]         py;              // row being painted (H <= 512)
    reg               pbank;           // bank of row py
    reg [RING_AW:0]   idx;             // scan pointer
    reg [1:0]         full;            // bank painted, not yet emitted
    reg [3:0]         pr_cls;
    reg [XW-1:0]      pr_x0, pr_x1, pr_cur, pr_xe;
    reg               pr_x0ok, pr_x1ok;
    reg [XW-1:0]      init_x;

    // decoded ring word (valid in P_EV / P_FEV)
    wire        q_eof = r_q[34];
    wire [10:0] q_ry  = {2'b00, r_q[33:28], 3'b000};     // 8*cell_y: smallest centre row of this grid row
    wire [10:0] q_cy  = {2'b00, r_q[33:28], r_q[2:0]};   // 8*cell_y + dy
    wire [10:0] q_cx  = {2'b00, r_q[27:22], r_q[5:3]};   // 8*cell_x + dx
    wire [3:0]  q_cls = r_q[21:18];
    wire [10:0] q_hw  = {5'd0, r_q[17:12]};
    wire [10:0] q_hh  = {5'd0, r_q[11:6]};
    wire [10:0] yy    = {1'b0, py};

    // this and every later record (grid rows >= this one, centres >= 8*cell_y) start below y
    wire ev_stop  = q_eof || (q_ry > yy + HM);
    wire ev_dead  = (q_cy + HM < yy);                     // cannot touch row y or any later row
    wire ev_touch = (q_cy <= yy + q_hh) && (yy <= q_cy + q_hh);
    wire ev_edge  = (yy + q_hh == q_cy) || (yy == q_cy + q_hh);   // top or bottom edge row
    wire ev_x0ok  = (q_cx >= q_hw);
    wire ev_x1ok  = (q_cx + q_hw < cfg_w);
    wire [10:0] ev_x0 = q_cx - q_hw;
    wire [10:0] ev_x1 = q_cx + q_hw;
    wire [10:0] ev_xs = ev_x0ok ? ev_x0 : 11'd0;
    wire [10:0] ev_xe = ev_x1ok ? ev_x1 : cfg_w - 11'd1;

    wire prog_ok = eof_avail || ({prog_rows, 3'b000} > yy + HM);   // 8*prog > y + HMAX

    // painter write port (to bank pbank, or both banks while clearing after reset)
    reg           p_we;
    reg [XW-1:0]  p_wx;
    always @* begin
        p_we = 1'b0;
        p_wx = pr_cur;
        case (p_st)
            P_S0:   begin p_we = pr_x0ok; p_wx = pr_x0; end
            P_S1:   begin p_we = pr_x1ok; p_wx = pr_x1; end
            P_SPAN: begin p_we = 1'b1;    p_wx = pr_cur; end
            default: ;
        endcase
        r_re   = 1'b0;
        r_addr = idx[RING_AW-1:0];
        if (p_st == P_RD && idx != wp) r_re = 1'b1;
        if (p_st == P_FRD && fp != wp) begin r_re = 1'b1; r_addr = fp[RING_AW-1:0]; end
    end

    // ================================================================== emitter
    reg  [10:0]   ex, ey;
    reg           ebank;
    reg           s1_v, s1_bank, s1_sof, s1_eol;
    reg  [7:0]    s1_px;
    reg  [XW-1:0] s1_x;
    wire          out_free = !m_vid_tvalid || m_vid_tready;
    wire          s1_adv   = s1_v && out_free;
    wire          issue    = full[ebank] && dl_valid && (!s1_v || s1_adv);
    assign dl_pop = issue;
    wire          e_clr    = s1_adv;        // clear the bank entry s1 has read

    // ================================================================== row banks
    wire [4:0] bq0, bq1;
    wire       init_we = (p_st == P_INIT);
    wire       we0 = init_we || (e_clr && !s1_bank) || (p_we && !pbank);
    wire       we1 = init_we || (e_clr &&  s1_bank) || (p_we &&  pbank);
    wire [XW-1:0] wa0 = init_we ? init_x : ((e_clr && !s1_bank) ? s1_x : p_wx);
    wire [XW-1:0] wa1 = init_we ? init_x : ((e_clr &&  s1_bank) ? s1_x : p_wx);
    wire [4:0]    wd0 = (init_we || (e_clr && !s1_bank)) ? 5'd0 : {1'b1, pr_cls};
    wire [4:0]    wd1 = (init_we || (e_clr &&  s1_bank)) ? 5'd0 : {1'b1, pr_cls};
    sd_ram_sdp #(.DW(5), .DEPTH(MAX_W)) u_bank0 (
        .clk(clk), .we(we0), .waddr(wa0), .wdata(wd0),
        .re(issue && !ebank), .raddr(ex[XW-1:0]), .rdata(bq0));
    sd_ram_sdp #(.DW(5), .DEPTH(MAX_W)) u_bank1 (
        .clk(clk), .we(we1), .waddr(wa1), .wdata(wd1),
        .re(issue && ebank), .raddr(ex[XW-1:0]), .rdata(bq1));

    // ================================================================== palette
    // fixed 10-entry palette (R,G,B); classes 10..15 cannot occur (argmax of 10 logits) -> white.
    // Packed as UG934 RGB: {R, B, G}.
    function automatic [23:0] pal(input [3:0] c);
        case (c)
            4'd0: pal = {8'd230, 8'd75,  8'd25 };   // (230, 25, 75)
            4'd1: pal = {8'd60,  8'd75,  8'd180};   // (60, 180, 75)
            4'd2: pal = {8'd255, 8'd25,  8'd225};   // (255, 225, 25)
            4'd3: pal = {8'd0,   8'd200, 8'd130};   // (0, 130, 200)
            4'd4: pal = {8'd245, 8'd48,  8'd130};   // (245, 130, 48)
            4'd5: pal = {8'd145, 8'd180, 8'd30 };   // (145, 30, 180)
            4'd6: pal = {8'd70,  8'd240, 8'd240};   // (70, 240, 240)
            4'd7: pal = {8'd240, 8'd230, 8'd50 };   // (240, 50, 230)
            4'd8: pal = {8'd210, 8'd60,  8'd245};   // (210, 245, 60)
            4'd9: pal = {8'd250, 8'd212, 8'd190};   // (250, 190, 212)
            default: pal = 24'hFFFFFF;
        endcase
    endfunction
    wire [4:0] s1_q = s1_bank ? bq1 : bq0;

    // ================================================================== sequential logic
    wire p_set  = (p_st == P_DONE);
    wire e_rowend = e_clr && s1_eol;

    always @(posedge clk) begin
        if (!rst_n) begin
            wp <= '0; fp <= '0; eof_wr <= '0; fr_done <= '0;
            p_st <= P_INIT; py <= '0; pbank <= 1'b0; idx <= '0; full <= 2'b00;
            pr_cls <= '0; pr_x0 <= '0; pr_x1 <= '0; pr_cur <= '0; pr_xe <= '0;
            pr_x0ok <= 1'b0; pr_x1ok <= 1'b0; init_x <= '0;
            ex <= '0; ey <= '0; ebank <= 1'b0;
            s1_v <= 1'b0; s1_bank <= 1'b0; s1_sof <= 1'b0; s1_eol <= 1'b0; s1_px <= '0; s1_x <= '0;
            m_vid_tvalid <= 1'b0; m_vid_tdata <= '0; m_vid_tuser <= 1'b0; m_vid_tlast <= 1'b0;
        end else begin
            // ---------------- ring write side
            if (rec_push) begin
                wp <= wp + 1'b1;
                if (s_rec_eof) eof_wr <= eof_wr + 1'b1;
            end
            // ---------------- bank flags (set by the painter, cleared by the emitter)
            if (p_set && !pbank)              full[0] <= 1'b1;
            else if (e_rowend && !s1_bank)    full[0] <= 1'b0;
            if (p_set && pbank)               full[1] <= 1'b1;
            else if (e_rowend && s1_bank)     full[1] <= 1'b0;
            // ---------------- painter
            case (p_st)
                P_INIT: begin                         // clear both banks after reset
                    init_x <= init_x + 1'b1;
                    if (init_x == XW'(MAX_W - 1)) p_st <= P_WAIT;
                end
                P_WAIT: if (!full[pbank] && prog_ok) begin
                    idx  <= fp;
                    p_st <= P_RD;
                end
                P_RD: p_st <= (idx == wp) ? P_DONE : P_EV;
                P_EV: begin
                    if (ev_stop) p_st <= P_DONE;
                    else begin
                        if (idx == fp && ev_dead) fp <= fp + 1'b1;
                        idx     <= idx + 1'b1;
                        pr_cls  <= q_cls;
                        pr_x0   <= ev_x0[XW-1:0];
                        pr_x1   <= ev_x1[XW-1:0];
                        pr_x0ok <= ev_x0ok;
                        pr_x1ok <= ev_x1ok;
                        pr_cur  <= ev_xs[XW-1:0];
                        pr_xe   <= ev_xe[XW-1:0];
                        if (!ev_touch)    p_st <= P_RD;
                        else if (ev_edge) p_st <= P_SPAN;
                        else              p_st <= P_S0;
                    end
                end
                P_S0: p_st <= P_S1;
                P_S1: p_st <= P_RD;
                P_SPAN: begin
                    if (pr_cur == pr_xe) p_st <= P_RD;
                    else pr_cur <= pr_cur + 1'b1;
                end
                P_DONE: begin
                    pbank <= ~pbank;
                    if (yy == cfg_h - 11'd1) begin
                        py   <= '0;
                        p_st <= P_FRD;
                    end else begin
                        py   <= py + 1'b1;
                        p_st <= P_WAIT;
                    end
                end
                P_FRD: if (fp != wp) p_st <= P_FEV;      // free the rest of the frame
                P_FEV: begin
                    fp <= fp + 1'b1;
                    if (q_eof) begin
                        fr_done <= fr_done + 1'b1;
                        p_st    <= P_WAIT;
                    end else begin
                        p_st <= P_FRD;
                    end
                end
                default: p_st <= P_WAIT;
            endcase
            // ---------------- emitter
            if (issue) begin
                s1_v    <= 1'b1;
                s1_px   <= dl_data[7:0];
                s1_bank <= ebank;
                s1_x    <= ex[XW-1:0];
                s1_sof  <= (ex == 11'd0) && (ey == 11'd0);
                s1_eol  <= (ex == cfg_w - 11'd1);
                if (ex == cfg_w - 11'd1) begin
                    ex    <= '0;
                    ebank <= ~ebank;
                    ey    <= (ey == cfg_h - 11'd1) ? 11'd0 : ey + 11'd1;
                end else begin
                    ex <= ex + 11'd1;
                end
            end else if (s1_adv) begin
                s1_v <= 1'b0;
            end
            if (s1_adv) begin
                m_vid_tvalid <= 1'b1;
                m_vid_tdata  <= s1_q[4] ? pal(s1_q[3:0]) : {s1_px, s1_px, s1_px};
                m_vid_tuser  <= s1_sof;
                m_vid_tlast  <= s1_eol;
            end else if (m_vid_tready) begin
                m_vid_tvalid <= 1'b0;
            end
        end
    end

    // busy: the overlay holds pixels / records / a partly emitted frame. The bank clear after
    // reset (P_INIT, MAX_W clocks) does not count: it uses no frame state, frames simply wait.
    wire unused_ovl = &{1'b0, s_rec_w[0], s_rec_h[0], ev_xs[10:XW], ev_xe[10:XW]};

    assign busy = (dl_level != '0) || (rcnt != '0) || (full != 2'b00) || s1_v || m_vid_tvalid ||
                  (p_st != P_WAIT && p_st != P_INIT) || (py != '0) || (ex != '0) || (ey != '0);

`ifndef SYNTHESIS
    always @(posedge clk) begin
        if (rst_n) begin
            if (issue && (dl_data[8] != ((ex == 11'd0) && (ey == 11'd0))))
                $error("sd_overlay: delay-line SOF misaligned with the emitter position (%0d,%0d)", ex, ey);
            // the progress contract: no record of a grid row that was already reported complete
            if (rec_push && !s_rec_eof && ({2'b00, s_rec_y} < prog_rows))
                $error("sd_overlay: record of row %0d arrived after prog_rows = %0d", s_rec_y, prog_rows);
            if (p_st == P_FEV && fp == wp)
                $error("sd_overlay: flush read beyond the ring write pointer");
        end
    end
`endif
endmodule
`default_nettype wire
