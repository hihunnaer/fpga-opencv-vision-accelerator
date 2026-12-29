// DVI demo core for the ULX3S (stretch goal; simulation top for the TMDS checks).
//   power-on: an AXI4-Lite master writes the ISP configuration (640x480 RAW12
//   RGGB, BL 64, unity WB, identity CCM, MHC, RGB output) and the three sRGB
//   gamma tables from a ROM; then every display frame:
//   tpg_bayer (one frame per vertical blanking) -> isp_top -> output FIFO ->
//   640x480@60 timing -> 3 TMDS encoders.
// The display locks when the FIFO head at the first active pixel is the ISP's
// SOF pixel; otherwise it shows black and discards FIFO data up to the next SOF
// (counted in `resyncs`).  One clock domain (pixel clock).
// CSI2 = 1 (v2.x self-test build): the test pattern goes through a CSI-2 link inside the FPGA:
// tpg_bayer -> csi2_tx_lite (1 lane, RAW8, word-level D-PHY) -> csi2_rx (SYNC = 1) -> isp_top.
// The transmitter is paced like a sensor (it cannot be stalled): FS at display line 518, line k
// at display line (k + 519) mod 525, FE after line 479 -- 6 lines ahead of the display, which
// covers the ISP's 4-line latency.  The ISP runs in RAW8 (BL 4, DPC_T 16).  csi2_rx counters
// are polled over its AXI4-Lite port (csi_*).
module dvi_core #(
    parameter CSI2 = 0
) (
    input  logic       clk,
    input  logic       rst,
    output logic [9:0] tmds_r,
    output logic [9:0] tmds_g,
    output logic [9:0] tmds_b,
    output logic       cfg_done,
    output logic       locked,
    output logic [15:0] resyncs,
    output logic [15:0] csi_errs,        // CSI2: CRC_ERR + ECC_BAD + FIFO_OVF + TX underruns (0 = clean)
    output logic [15:0] csi_frames       // CSI2: FRAMES counter of csi2_rx
);
    // ------------------------------------------------------------------
    // configuration sequencer (AXI4-Lite master)
    // ------------------------------------------------------------------
    // fixed register list: {addr, value}
    // 26 items: 25 registers, then (after the gamma tables) CTRL
    localparam [4:0]   RLAST = 5'd24;        // = NREG - 2: last ordinary register (CTRL is written at the end)
    function automatic [39:0] reg_item(input logic [4:0] i);
        case (i)
            5'd0:  reg_item = {8'h0C, 32'd640};    // WIDTH
            5'd1: reg_item = {8'h10, 32'd480};    // HEIGHT
            5'd2: reg_item = {8'h14, CSI2 ? 32'd8 : 32'd12};      // RAW_BITS
            5'd3: reg_item = {8'h18, 32'd0};      // CFA_PHASE RGGB
            5'd4: reg_item = {8'h1C, CSI2 ? 32'd16 : 32'd256};    // DPC_T
            5'd5: reg_item = {8'h20, CSI2 ? 32'd4 : 32'd64};      // BL0..3
            5'd6: reg_item = {8'h24, CSI2 ? 32'd4 : 32'd64};
            5'd7: reg_item = {8'h28, CSI2 ? 32'd4 : 32'd64};
            5'd8: reg_item = {8'h2C, CSI2 ? 32'd4 : 32'd64};
            5'd9: reg_item = {8'h30, 32'd256};    // WB gains
            5'd10: reg_item = {8'h34, 32'd256};
            5'd11: reg_item = {8'h38, 32'd256};
            5'd12: reg_item = {8'h3C, 32'd0};      // DEMOSAIC_MODE MHC
            5'd13: reg_item = {8'h40, 32'd1024};   // CCM identity
            5'd14: reg_item = {8'h44, 32'd0};
            5'd15: reg_item = {8'h48, 32'd0};
            5'd16: reg_item = {8'h4C, 32'd0};
            5'd17: reg_item = {8'h50, 32'd1024};
            5'd18: reg_item = {8'h54, 32'd0};
            5'd19: reg_item = {8'h58, 32'd0};
            5'd20: reg_item = {8'h5C, 32'd0};
            5'd21: reg_item = {8'h60, 32'd1024};
            5'd22: reg_item = {8'h70, 32'd1};      // CSC_MODE RGB
            5'd23: reg_item = {8'h74, CSI2 ? 32'd4 : 32'd64};     // AWB thresholds
            5'd24: reg_item = {8'h78, CSI2 ? 32'd250 : 32'd4000};
            default: reg_item = {8'h08, 32'd1}; // CTRL enable (last)
        endcase
    endfunction

    logic [7:0]  gam_rom [0:4095];
    initial $readmemh("gamma_srgb.hex", gam_rom);

    // sequence: NREG-1 registers, then for each table: SEL, ADDR=0, 4096 x DATA; then CTRL
    localparam [2:0] Q_REG = 3'd0, Q_SEL = 3'd1, Q_ADDR = 3'd2, Q_DATA = 3'd3, Q_CTRL = 3'd4, Q_DONE = 3'd5;
    logic [2:0]  qs;
    logic [4:0]  ri;
    logic [1:0]  tab;
    logic [12:0] gi;
    logic [7:0]  rom_q;
    always_ff @(posedge clk) rom_q <= gam_rom[gi[11:0]];

    logic [7:0]  awaddr;
    logic [31:0] wdata;
    logic        awvalid, wvalid, bready, awready, wready, bvalid;
    logic        aw_done, w_done, busy_w, rom_ok;

    always_comb begin
        case (qs)
            Q_REG:   {awaddr, wdata} = reg_item(ri);
            Q_SEL:   {awaddr, wdata} = {8'h64, 30'd0, tab};
            Q_ADDR:  {awaddr, wdata} = {8'h68, 32'd0};
            Q_DATA:  {awaddr, wdata} = {8'h6C, 24'd0, rom_q};
            default: {awaddr, wdata} = reg_item(RLAST + 5'd1);
        endcase
    end
    assign awvalid = busy_w && !aw_done;
    assign wvalid  = busy_w && !w_done;
    assign bready  = busy_w && aw_done && w_done;

    always_ff @(posedge clk) begin
        if (rst) begin
            qs <= Q_REG; ri <= '0; tab <= '0; gi <= '0; busy_w <= 1'b0; aw_done <= 1'b0; w_done <= 1'b0;
            rom_ok <= 1'b0;
        end else if (qs != Q_DONE) begin
            if (!busy_w) begin
                // start the next write (DATA waits one cycle for the ROM read)
                if (qs != Q_DATA || rom_ok) begin busy_w <= 1'b1; rom_ok <= 1'b0; end
                else rom_ok <= 1'b1;
            end else begin
                if (awvalid && awready) aw_done <= 1'b1;
                if (wvalid && wready)   w_done  <= 1'b1;
                if (bready && bvalid) begin
                    busy_w <= 1'b0; aw_done <= 1'b0; w_done <= 1'b0;
                    case (qs)
                        Q_REG:  if (ri == RLAST) qs <= Q_SEL; else ri <= ri + 5'd1;
                        Q_SEL:  qs <= Q_ADDR;
                        Q_ADDR: begin qs <= Q_DATA; gi <= '0; end
                        Q_DATA: if (gi == 13'd4095) begin
                                    if (tab == 2'd2) qs <= Q_CTRL; else begin tab <= tab + 2'd1; qs <= Q_SEL; end
                                end else gi <= gi + 13'd1;
                        Q_CTRL: qs <= Q_DONE;
                        default: ;
                    endcase
                end
            end
        end
    end
    assign cfg_done = (qs == Q_DONE);

    // ------------------------------------------------------------------
    // video timing, source, ISP, FIFO
    // ------------------------------------------------------------------
    logic [9:0] vx, vy;
    logic       de, hs_n, vs_n, fstart;
    vtg u_vtg (.clk, .rst, .x(vx), .y(vy), .de, .hs_n, .vs_n, .frame_start(fstart));

    logic        t_user, t_last, t_valid, t_ready;
    /* verilator lint_off UNUSEDSIGNAL */
    logic        t_busy, m_last;
    /* verilator lint_on UNUSEDSIGNAL */
    logic [15:0] t_data;
    // ISP input (the test pattern directly, or the CSI-2 receiver's output)
    logic [15:0] i_data;
    logic        i_user, i_last, i_valid, i_ready;
    logic        tpg_start;

    logic [23:0] m_data;
    logic        m_user, m_valid, m_ready;
    /* verilator lint_off UNUSEDSIGNAL */
    logic        dbg_dv, dbg_gv, irq_u, ar_r, rv_r, f_ire;
    logic [35:0] dbg_dr;
    logic [23:0] dbg_gr;
    logic [11:0] wl;
    logic [1:0]  bresp, rresp;
    logic [31:0] rdata;
    /* verilator lint_on UNUSEDSIGNAL */
    isp_top #(.MAX_W(640), .MAX_H(480)) u_isp (
        .clk, .rst,
        .s_axis_tdata(i_data), .s_axis_tuser(i_user), .s_axis_tlast(i_last), .s_axis_tvalid(i_valid),
        .s_axis_tready(i_ready),
        .m_axis_tdata(m_data), .m_axis_tuser(m_user), .m_axis_tlast(m_last), .m_axis_tvalid(m_valid),
        .m_axis_tready(m_ready),
        .s_axil_awaddr(awaddr), .s_axil_awvalid(awvalid), .s_axil_awready(awready),
        .s_axil_wdata(wdata), .s_axil_wstrb(4'hF), .s_axil_wvalid(wvalid), .s_axil_wready(wready),
        .s_axil_bresp(bresp), .s_axil_bvalid(bvalid), .s_axil_bready(bready),
        .s_axil_araddr(8'h00), .s_axil_arvalid(1'b0), .s_axil_arready(ar_r), .s_axil_rdata(rdata),
        .s_axil_rresp(rresp), .s_axil_rvalid(rv_r), .s_axil_rready(1'b1),
        .dbg_dem_valid(dbg_dv), .dbg_dem_rgb(dbg_dr), .dbg_gam_valid(dbg_gv), .dbg_gam_rgb(dbg_gr),
        .irq(irq_u), .cfg_width_live(wl));

    tpg_bayer u_tpg (.clk, .rst, .start(tpg_start), .busy(t_busy),
                     .tdata(t_data), .tuser(t_user), .tlast(t_last), .tvalid(t_valid), .tready(t_ready));
    generate
        if (CSI2) begin : csi
            // sensor-like pacing from the display timing (see header)
            logic fs_p, ln_p, fe_p, tx_busy, tx_unr, frame_on, c_done;
            logic [8:0] ln;                      // next line to send
            logic [15:0] fno;
            logic [9:0] vy_ln;                   // display line of line `ln`: (ln + 519) mod 525
            assign vy_ln = (ln < 9'd6) ? (10'd519 + {1'b0, ln}) : ({1'b0, ln} - 10'd6);
            assign fs_p = cfg_done && c_done && vx == 10'd2 && vy == 10'd518;
            assign ln_p = vx == 10'd2 && ln != 9'd480 && vy == vy_ln && frame_on;
            assign fe_p = vx == 10'd2 && ln == 9'd480 && frame_on;
            always_ff @(posedge clk) begin
                if (rst) begin ln <= '0; fno <= '0; frame_on <= 1'b0; end
                else begin
                    if (fs_p) begin frame_on <= 1'b1; ln <= '0; fno <= fno + 16'd1; end
                    else if (ln_p) ln <= ln + 9'd1;
                    else if (fe_p) frame_on <= 1'b0;
                end
            end
            assign tpg_start = fs_p;
            logic [7:0] l_d;
            logic       l_hs;
            csi2_tx_lite u_tx (.clk, .rst, .send_fs(fs_p), .send_fe(fe_p), .send_line(ln_p), .frame_no(fno),
                               .line_wc(16'd640), .s_tdata(t_data[11:0]), .s_tvalid(t_valid), .s_tready(t_ready),
                               .lane_data(l_d), .lane_hs(l_hs), .busy(tx_busy), .underrun(tx_unr));
            // csi2_rx CSR: configure, then poll the counters
            logic [7:0]  c_aw, c_ar;
            logic [31:0] c_wd, c_rd;
            logic        c_awv, c_awr, c_wv, c_wr, c_bv, c_arv, c_arr, c_rv;
            logic [1:0]  c_br, c_rr;
            logic [2:0]  c_i;
            logic [1:0]  c_p;
            logic [15:0] r_crc, r_ecc, r_ovf;
            always_comb begin
                case (c_i)
                    3'd0: {c_aw, c_wd} = {8'h08, 32'd0};       // VC
                    3'd1: {c_aw, c_wd} = {8'h0C, 32'h2A};      // DT RAW8
                    3'd2: {c_aw, c_wd} = {8'h10, 32'd640};     // WIDTH
                    3'd3: {c_aw, c_wd} = {8'h14, 32'd480};     // HEIGHT
                    default: {c_aw, c_wd} = {8'h04, 32'd1};    // CTRL: enable, 1 lane
                endcase
                case (c_p)
                    2'd0: c_ar = 8'h2C;                        // CRC_ERR
                    2'd1: c_ar = 8'h28;                        // ECC_BAD
                    2'd2: c_ar = 8'h44;                        // FIFO_OVF
                    default: c_ar = 8'h3C;                     // FRAMES
                endcase
            end
            logic c_wpend;
            assign c_awv = !c_done && c_wpend;
            assign c_wv  = c_awv;
            assign c_arv = c_done && !c_rv;
            always_ff @(posedge clk) begin
                if (rst) begin
                    c_i <= '0; c_done <= 1'b0; c_wpend <= 1'b1; c_p <= '0;
                    r_crc <= '0; r_ecc <= '0; r_ovf <= '0; csi_frames <= '0;
                end else begin
                    if (c_awv && c_awr) c_wpend <= 1'b0;
                    if (c_bv) begin
                        if (c_i == 3'd4) c_done <= 1'b1;
                        else begin c_i <= c_i + 3'd1; c_wpend <= 1'b1; end
                    end
                    if (c_rv) begin
                        case (c_p)
                            2'd0: r_crc <= c_rd[15:0];
                            2'd1: r_ecc <= c_rd[15:0];
                            2'd2: r_ovf <= c_rd[15:0];
                            default: csi_frames <= c_rd[15:0];
                        endcase
                        c_p <= c_p + 2'd1;
                    end
                end
            end
            assign csi_errs = r_crc + r_ecc + r_ovf + {15'd0, tx_unr};
            /* verilator lint_off UNUSEDSIGNAL */
            logic [1:0] c_rr_u, c_br_u;
            logic       c_arr_u, tx_busy_u;
            /* verilator lint_on UNUSEDSIGNAL */
            assign c_rr_u = c_rr; assign c_br_u = c_br; assign c_arr_u = c_arr; assign tx_busy_u = tx_busy;
            csi2_rx #(.SYNC(1), .FIFO_AW(9)) u_rx (
                .clk, .rst, .byte_clk(clk), .lane_data({24'd0, l_d}), .lane_hs({3'd0, l_hs}), .lane_ce(1'b1),
                .m_axis_tdata(i_data), .m_axis_tuser(i_user), .m_axis_tlast(i_last), .m_axis_tvalid(i_valid),
                .m_axis_tready(i_ready),
                .s_axil_awaddr(c_aw), .s_axil_awvalid(c_awv), .s_axil_awready(c_awr), .s_axil_wdata(c_wd),
                .s_axil_wvalid(c_wv), .s_axil_wready(c_wr), .s_axil_bresp(c_br), .s_axil_bvalid(c_bv),
                .s_axil_bready(1'b1), .s_axil_araddr(c_ar), .s_axil_arvalid(c_arv), .s_axil_arready(c_arr),
                .s_axil_rdata(c_rd), .s_axil_rresp(c_rr), .s_axil_rvalid(c_rv), .s_axil_rready(1'b1),
                .o_yuv(yuv_u));
            /* verilator lint_off UNUSEDSIGNAL */
            logic c_wr_u, yuv_u;
            /* verilator lint_on UNUSEDSIGNAL */
            assign c_wr_u = c_wr;
        end else begin : direct
            assign tpg_start = cfg_done && vx == 10'd0 && vy == 10'd480;
            assign {i_data, i_user, i_last, i_valid} = {t_data, t_user, t_last, t_valid};
            assign t_ready = i_ready;
            assign csi_errs = '0;
            assign csi_frames = '0;
        end
    endgenerate

    logic        f_v, f_pop;
    logic [24:0] f_q;
    sfifo #(.W(25), .DEPTH(1024)) u_fifo (
        .clk, .rst, .in_valid(m_valid), .in_ready(m_ready), .in_ready_early(f_ire),
        .in_data({m_user, m_data}), .out_valid(f_v), .out_ready(f_pop), .out_data(f_q));

    // ------------------------------------------------------------------
    // frame lock + TMDS
    // ------------------------------------------------------------------
    logic lk;
    always_ff @(posedge clk) begin
        if (rst) begin
            lk <= 1'b0; resyncs <= '0;
        end else if (fstart) begin
            lk <= f_v && f_q[24];
            if (!(f_v && f_q[24])) resyncs <= resyncs + 16'd1;
        end else if (de && lk && !f_v) begin
            lk <= 1'b0;                          // underrun
        end
    end
    logic show;
    assign show  = de && (fstart ? (f_v && f_q[24]) : lk) && f_v;
    // pop while displaying; while unlocked, discard everything up to (not including) the next SOF
    assign f_pop = show || (!lk && !fstart && f_v && !f_q[24] && cfg_done);
    assign locked = lk;

    logic [7:0] r8, g8, b8;
    assign r8 = show ? f_q[23:16] : 8'd0;
    assign b8 = show ? f_q[15:8]  : 8'd0;
    assign g8 = show ? f_q[7:0]   : 8'd0;
    tmds_enc u_er (.clk, .rst, .de, .d(r8), .c(2'b00), .q(tmds_r));
    tmds_enc u_eg (.clk, .rst, .de, .d(g8), .c(2'b00), .q(tmds_g));
    tmds_enc u_eb (.clk, .rst, .de, .d(b8), .c({vs_n, hs_n}), .q(tmds_b));
endmodule
