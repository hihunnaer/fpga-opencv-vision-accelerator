// H.264 intra encoder front-end: AXI4-Stream video (UG934 4:2:2) input and
// two-bank macroblock-row buffer (4:2:0).
//
// Input format (one pixel per beat):
//   s_tdata[7:0] = Y, s_tdata[15:8] = Cb at even x / Cr at odd x,
//   s_tuser = SOF (first pixel of a frame), s_tlast = EOL (last pixel of a line).
//
// Each bank holds one MB row: 16 luma lines and 8 Cb + 8 Cr 4:2:0 lines.
// 4:2:0 chroma line j = (a+b+1)>>1 of 4:2:2 lines 2j and 2j+1 (golden
// chroma422_to_420).  The even 4:2:2 line's chroma (Cb and Cr packed four
// samples per 32-bit half) is kept in a line memory; on the odd line the
// average is written into the 4:2:0 bank.  Pixels are packed 4 per 32-bit
// word (lowest x at [7:0]) before being written.
//
// Config (cfg_width/cfg_height/cfg_qp) is sampled when a SOF beat is
// accepted.  Bad config (0 or > MAX_W / MAX_H): the SOF beat is consumed, err
// bit 4 is raised and the whole frame is dropped (beats are discarded
// silently until the next SOF).
//
// Frame cropping (any W x H, Stretch 3; same rule as golden pad_to_mbs):
//   horizontally, after the EOL beat the line is extended to the next multiple
//   of 16 with generated beats (s_tready low) repeating the last Y and the last
//   Cb / Cr of the line (odd W: the last column's missing Cr = previous Cr of the
//   line, 128 if W == 1); vertically nothing is written: the frame ends after
//   line H-1, an odd last 4:2:2 line is written to 4:2:0 as its own average, and
//   reads of lines below the last valid line of the last MB row return that line
//   (address clamp on the read ports).  row_crop = SPS frame_crop_right/bottom.
//
// Protocol errors (err bit / pulse):
//   b0 early EOL    : TLAST on a beat with x != W-1 (beat consumed)
//   b1 missing EOL  : no TLAST on the beat with x == W-1 (beat consumed)
//   b2 SOF mid-frame: TUSER on any beat after the frame's first beat
//                     (beat NOT consumed; it starts the next frame)
//   b3 data before SOF: non-SOF beat while waiting for SOF after reset or
//                     after a correctly completed frame (beat dropped)
//   b4 bad config   : SOF accepted with an invalid cfg_width / cfg_height
// On b0/b1/b2 the frame is completed with Y=Cb=Cr=128 from x=0 of the
// offending line (4:2:2 domain, i.e. if the offending line is odd its 4:2:0
// chroma line is the average of the real even line and 128) to the last
// line; s_tready is low during the fill.  Afterwards the block waits for SOF,
// discarding non-SOF beats silently (no b3 for the tail of a broken frame).
// frame_err pulses once per filled frame.
//
// s_tready: high when the write bank is free (otherwise both banks are full
// and the block waits for row_release); in the wait-for-SOF states non-SOF
// beats and SOF beats with bad config are always accepted (dropped).
module h264_frontend #(
    parameter int MAX_W = 2048,
    parameter int MAX_H = 2048
) (
    input  logic        clk,
    input  logic        rst_n,
    // AXI4-Stream video in
    input  logic [15:0] s_tdata,
    input  logic        s_tuser,
    input  logic        s_tlast,
    input  logic        s_tvalid,
    output logic        s_tready,
    // configuration (sampled at SOF acceptance)
    input  logic [11:0] cfg_width,
    input  logic [11:0] cfg_height,
    input  logic [5:0]  cfg_qp,
    input  logic        cfg_dbk,        // deblocking enable, sampled with the other config at SOF
    input  logic        cfg_i4,         // Intra4x4 enable, sampled at SOF
    input  logic        cfg_rc,         // rate control enable, sampled at SOF
    input  logic        cfg_pen,        // P pictures enable, sampled at SOF
    input  logic [10:0] cfg_cab,        // {slice_rows[7:0], cabac_init_idc[1:0], CABAC}, sampled at SOF
    input  logic [7:0]  cfg_gop,
    // MB row hand-off
    output logic        row_valid,
    output logic        row_bank,
    output logic        row_first,
    output logic        row_last,
    output logic [7:0]  row_w_mbs,
    output logic [7:0]  row_h_mbs,
    output logic [5:0]  row_qp,
    output logic        row_dbk,
    output logic        row_i4,
    output logic        row_rc,
    output logic        row_pen,
    output logic [10:0] row_cab,
    output logic [7:0]  row_gop,
    output logic [5:0]  row_crop,       // {frame_crop_right_offset, frame_crop_bottom_offset} (units of 2)
    output logic [7:0]  row_mby,
    input  logic        row_release,
    // luma read port (registered, 1-cycle latency)
    input  logic        ly_bank,
    input  logic [3:0]  ly_y,
    input  logic [8:0]  ly_xw,
    output logic [31:0] ly_data,
    // chroma read port (registered, 1-cycle latency)
    input  logic        c_bank,
    input  logic        c_comp,
    input  logic [2:0]  c_y,
    input  logic [7:0]  c_xw,
    output logic [31:0] c_data,
    // status: sticky flags (cleared by reset only), 1-cycle pulses
    // bit mapping = CSR ERR register (b0 early EOL .. b4 bad config)
    output logic [4:0]  err_flags,
    output logic [4:0]  err_pulse,
    output logic        frame_err,
    output logic        busy
);
    localparam int LXW = $clog2(MAX_W / 4);     // luma word index bits
    localparam int CXW = $clog2(MAX_W / 8);     // chroma word index bits
    localparam int LAW = 1 + 4 + LXW;
    localparam int CAW = 1 + 3 + CXW;
    localparam logic [12:0] MAXW13 = 13'(MAX_W);
    localparam logic [12:0] MAXH13 = 13'(MAX_H);

    localparam logic [2:0] S_WAIT  = 3'd0;  // wait SOF, flag other beats
    localparam logic [2:0] S_DROP  = 3'd1;  // wait SOF, drop silently
    localparam logic [2:0] S_FRAME = 3'd2;  // receiving a frame
    localparam logic [2:0] S_FILL  = 3'd3;  // filling the rest with 128
    localparam logic [2:0] S_PADX  = 3'd4;  // extending a line to a multiple of 16 (cropping)

    logic [2:0]  state;
    logic [11:0] fw;            // frame width (pixels)
    logic [11:0] fwp;           // padded (coded) width
    logic [3:0]  fhl;           // last valid line of the last MB row
    logic [5:0]  fcrop, m_crop0, m_crop1;
    logic [3:0]  m_hl0, m_hl1;  // last valid line per bank (15 except in the last row)
    logic [7:0]  last_y, last_cb, last_cr;
    logic [7:0]  fw_mbs, fh_mbs;
    logic [5:0]  fqp;
    logic        fdbk, m_dbk0, m_dbk1, fi4, m_i40, m_i41, frc, m_rc0, m_rc1, fpen, m_pen0, m_pen1;
    logic [7:0]  fgop, m_gop0, m_gop1;
    logic [10:0] fcab, m_cab0, m_cab1;
    logic [11:0] x;             // pixel x within the line
    logic [3:0]  ly;            // line within the MB row
    logic [7:0]  mby;           // MB row index
    logic        wr_bank, rd_bank;
    logic [1:0]  bank_full;
    logic [23:0] ypack, crpack;      // last 3 samples (Y, Cr)
    logic [31:0] cbpack;             // last 4 Cb samples

    // per-bank row metadata
    logic [1:0]  m_first, m_last;
    logic [7:0]  m_mby0, m_mby1, m_w0, m_w1, m_h0, m_h1;
    logic [5:0]  m_qp0, m_qp1;

    // ------------------------------------------------------------------
    // control
    // ------------------------------------------------------------------
    logic cfg_ok, in_wait, bank_free, acc, sof_ok;
    logic pix_in, pix_fill, pix_fire, xlast, xplast, wfull, last_line;
    logic [11:0] cfg_wpad;
    logic e_early, e_miss, e_sof, e_data, e_cfg, perr;
    logic line_end, row_end, frame_end;
    logic [7:0] pix_y, pix_c;

    assign cfg_ok = (cfg_width  != 12'd0) && ({1'b0, cfg_width}  <= MAXW13) &&
                    (cfg_height != 12'd0) && ({1'b0, cfg_height} <= MAXH13);
    assign cfg_wpad = 12'({(13'(cfg_width) + 13'd15) >> 4, 4'b0000});
    assign in_wait   = (state == S_WAIT) || (state == S_DROP);
    assign bank_free = !bank_full[wr_bank];

    always_comb begin
        case (state)
            S_WAIT, S_DROP: s_tready = !(s_tuser && cfg_ok) || bank_free;
            S_FRAME:        s_tready = !s_tuser && bank_free;
            default:        s_tready = 1'b0;
        endcase
    end

    assign acc      = s_tvalid && s_tready;
    assign sof_ok   = in_wait && s_tuser && cfg_ok;
    assign pix_in   = acc && ((state == S_FRAME) || sof_ok);
    assign pix_fill = ((state == S_FILL) || (state == S_PADX)) && bank_free;
    assign pix_fire = pix_in || pix_fill;
    // x == W-1 of a received beat (on the SOF beat x = 0 and the width is cfg_width)
    assign xlast    = in_wait ? (cfg_width == 12'd1) : (x == fw - 12'd1);
    assign xplast   = (x == fwp - 12'd1);                       // last pixel of the padded line
    assign wfull    = in_wait ? (cfg_wpad == cfg_width) : (fwp == fw);
    assign last_line = (mby == fh_mbs - 8'd1) && (ly == fhl);

    assign e_early = pix_in && s_tlast && !xlast;
    assign e_miss  = pix_in && !s_tlast && xlast;
    assign e_sof   = (state == S_FRAME) && s_tvalid && s_tuser;
    assign e_data  = (state == S_WAIT) && acc && !s_tuser;
    assign e_cfg   = in_wait && acc && s_tuser && !cfg_ok;
    assign perr    = e_early || e_miss || e_sof;

    // a received line ends here if it needs no padding; generated pixels end at the padded width
    assign line_end  = pix_fire && !perr && (pix_in ? (xlast && wfull) : xplast);
    assign row_end   = line_end && ((ly == 4'd15) || last_line);
    assign frame_end = line_end && last_line;

    always_comb begin
        if (state == S_FILL)      begin pix_y = 8'h80;  pix_c = 8'h80; end
        else if (state == S_PADX) begin pix_y = last_y; pix_c = x[0] ? last_cr : last_cb; end
        else                      begin pix_y = s_tdata[7:0]; pix_c = s_tdata[15:8]; end
    end
    always_ff @(posedge clk) begin
        if (pix_in) begin
            last_y <= s_tdata[7:0];
            if (x[0]) last_cr <= s_tdata[15:8];
            else begin
                last_cb <= s_tdata[15:8];
                if (x == 12'd0) last_cr <= 8'h80;     // no Cr seen yet on this line
            end
        end
    end

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            state     <= S_WAIT;
            fw        <= 12'd16;
            fwp       <= 12'd16;
            fhl       <= 4'd15;
            fcrop     <= 6'd0;
            fw_mbs    <= 8'd1;
            fh_mbs    <= 8'd1;
            fqp       <= 6'd0;
            fdbk      <= 1'b0;
            x         <= 12'd0;
            ly        <= 4'd0;
            mby       <= 8'd0;
            err_flags <= 5'd0;
            err_pulse <= 5'd0;
            frame_err <= 1'b0;
        end else begin
            err_pulse <= {e_cfg, e_data, e_sof, e_miss, e_early};
            err_flags <= err_flags | {e_cfg, e_data, e_sof, e_miss, e_early};
            frame_err <= perr;

            if (e_cfg) state <= S_DROP;

            if (sof_ok && acc) begin
                fw     <= cfg_width;
                fwp    <= cfg_wpad;
                fw_mbs <= 8'((13'(cfg_width) + 13'd15) >> 4);
                fh_mbs <= 8'((13'(cfg_height) + 13'd15) >> 4);
                fhl    <= 4'(cfg_height - 12'd1);
                // SPS crop offsets in units of 2: (coded - displayed rounded up to even) / 2
                fcrop  <= {3'((cfg_wpad - (cfg_width + 12'(cfg_width[0]))) >> 1),
                           3'((12'({(13'(cfg_height) + 13'd15) >> 4, 4'b0000}) - (cfg_height + 12'(cfg_height[0]))) >> 1)};
                fqp    <= cfg_qp;
                fdbk   <= cfg_dbk;
                fi4    <= cfg_i4;
                frc    <= cfg_rc;
                fpen   <= cfg_pen;
                fgop   <= cfg_gop;
                fcab   <= cfg_cab;
                state  <= S_FRAME;
            end

            if (perr) begin
                // restart the offending line and fill the rest with 128
                x     <= 12'd0;
                state <= S_FILL;
            end else if (pix_fire) begin
                if (pix_in && xlast && !wfull) begin
                    x     <= x + 12'd1;           // extend the line to the padded width
                    state <= S_PADX;
                end else if (pix_in ? xlast : xplast) begin
                    if (state == S_PADX) state <= S_FRAME;
                    x <= 12'd0;
                    if (frame_end) begin              // after line H-1 (may be inside an MB row)
                        ly    <= 4'd0;
                        mby   <= 8'd0;
                        state <= (state == S_FILL) ? S_DROP : S_WAIT;
                    end else if (ly == 4'd15) begin
                        ly  <= 4'd0;
                        mby <= mby + 8'd1;
                    end else begin
                        ly <= ly + 4'd1;
                    end
                end else begin
                    x <= x + 12'd1;
                end
            end
        end
    end

    // ------------------------------------------------------------------
    // bank management
    // ------------------------------------------------------------------
    logic release_ok;
    logic [1:0] bank_full_n;
    assign release_ok = row_release && bank_full[rd_bank];

    always_comb begin
        bank_full_n = bank_full;
        if (row_end)    bank_full_n[wr_bank] = 1'b1;
        if (release_ok) bank_full_n[rd_bank] = 1'b0;
    end

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            wr_bank   <= 1'b0;
            rd_bank   <= 1'b0;
            bank_full <= 2'b00;
            m_first   <= 2'b00;
            m_last    <= 2'b00;
            m_mby0 <= 8'd0; m_mby1 <= 8'd0;
            m_w0   <= 8'd0; m_w1   <= 8'd0;
            m_h0   <= 8'd0; m_h1   <= 8'd0;
            m_qp0  <= 6'd0; m_qp1  <= 6'd0; m_dbk0 <= 1'b0; m_dbk1 <= 1'b0; m_i40 <= 1'b0; m_i41 <= 1'b0; m_rc0 <= 1'b0; m_rc1 <= 1'b0; m_pen0 <= 1'b0; m_pen1 <= 1'b0; m_gop0 <= '0; m_gop1 <= '0; m_cab0 <= '0; m_cab1 <= '0;
            m_hl0  <= 4'd15; m_hl1 <= 4'd15; m_crop0 <= 6'd0; m_crop1 <= 6'd0;
        end else begin
            bank_full <= bank_full_n;
            if (release_ok) rd_bank <= !rd_bank;
            if (row_end) begin
                wr_bank <= !wr_bank;
                m_first[wr_bank] <= (mby == 8'd0);
                m_last[wr_bank]  <= frame_end;
                if (wr_bank) begin
                    m_mby1 <= mby; m_w1 <= fw_mbs; m_h1 <= fh_mbs; m_qp1 <= fqp; m_dbk1 <= fdbk; m_i41 <= fi4; m_rc1 <= frc; m_pen1 <= fpen; m_gop1 <= fgop; m_cab1 <= fcab;
                    m_hl1 <= frame_end ? fhl : 4'd15; m_crop1 <= fcrop;
                end else begin
                    m_mby0 <= mby; m_w0 <= fw_mbs; m_h0 <= fh_mbs; m_qp0 <= fqp; m_dbk0 <= fdbk; m_i40 <= fi4; m_rc0 <= frc; m_pen0 <= fpen; m_gop0 <= fgop; m_cab0 <= fcab;
                    m_hl0 <= frame_end ? fhl : 4'd15; m_crop0 <= fcrop;
                end
            end
        end
    end

    assign row_valid = bank_full[rd_bank];
    assign row_bank  = rd_bank;
    assign row_first = m_first[rd_bank];
    assign row_last  = m_last[rd_bank];
    assign row_mby   = rd_bank ? m_mby1 : m_mby0;
    assign row_w_mbs = rd_bank ? m_w1   : m_w0;
    assign row_h_mbs = rd_bank ? m_h1   : m_h0;
    assign row_qp    = rd_bank ? m_qp1  : m_qp0;
    assign row_dbk   = rd_bank ? m_dbk1 : m_dbk0;
    assign row_i4    = rd_bank ? m_i41  : m_i40;
    assign row_crop  = rd_bank ? m_crop1 : m_crop0;
    assign row_rc    = rd_bank ? m_rc1 : m_rc0;
    assign row_pen   = rd_bank ? m_pen1 : m_pen0;
    assign row_gop   = rd_bank ? m_gop1 : m_gop0;
    assign row_cab   = rd_bank ? m_cab1 : m_cab0;
    assign busy      = (state == S_FRAME) || (state == S_FILL) || (state == S_PADX) || (bank_full != 2'b00);

    // ------------------------------------------------------------------
    // datapath: packing and memories
    // ------------------------------------------------------------------
    function automatic logic [31:0] avg4(input logic [31:0] a, input logic [31:0] b);
        avg4 = 32'd0;
        for (int i = 0; i < 4; i++)
            avg4[i*8 +: 8] = 8'(({1'b0, a[i*8 +: 8]} + {1'b0, b[i*8 +: 8]} + 9'd1) >> 1);
    endfunction

    logic [31:0] y_word, cr_word;
    logic [63:0] lm_rdata;
    logic        grp_end;
    assign y_word  = {pix_y, ypack};
    assign cr_word = {pix_c, crpack};
    assign grp_end = pix_fire && (x[2:0] == 3'd7);

    always_ff @(posedge clk) begin
        if (pix_fire) begin
            ypack <= y_word[31:8];
            if (x[0]) crpack <= cr_word[31:8];
            else      cbpack <= {pix_c, cbpack[31:8]};
        end
    end

    // vertical padding: luma lines below the last valid one read that line
    logic [3:0] hl_y, ly_y_eff;
    assign hl_y     = ly_bank ? m_hl1 : m_hl0;
    assign ly_y_eff = (ly_y > hl_y) ? hl_y : ly_y;

    // luma bank memory: {bank, line, word}
    h264_fe_sdpram #(.DW(32), .AW(LAW)) u_luma (
        .clk   (clk),
        .we    (pix_fire && (x[1:0] == 2'd3)),
        .waddr ({wr_bank, ly, x[LXW+1:2]}),
        .wdata (y_word),
        .raddr ({ly_bank, ly_y_eff, ly_xw[LXW-1:0]}),
        .rdata (ly_data)
    );

    // even 4:2:2 chroma line memory: {Cr word, Cb word} per 8 pixels
    h264_fe_sdpram #(.DW(64), .AW(CXW)) u_cline (
        .clk   (clk),
        .we    (grp_end && !ly[0]),
        .waddr (x[CXW+2:3]),
        .wdata ({cr_word, cbpack}),
        .raddr (x[CXW+2:3]),
        .rdata (lm_rdata)
    );

    logic [CAW-1:0] c_waddr, c_raddr;
    logic [31:0]    cb_rdata, cr_rdata, cb_wdata, cr_wdata;
    logic           c_comp_q, c_we, own_c;
    logic [2:0]     hl_c;
    logic [2:0]     c_y_eff;
    assign c_waddr = {wr_bank, ly[3:1], x[CXW+2:3]};
    // vertical padding: chroma lines below the last valid one read that line
    assign hl_c    = c_bank ? m_hl1[3:1] : m_hl0[3:1];
    assign c_y_eff = (c_y > hl_c) ? hl_c : c_y;
    assign c_raddr = {c_bank, c_y_eff, c_xw[CXW-1:0]};
    // odd height: the last (even) 4:2:2 line is its own pair -> written as is
    assign own_c    = last_line && !ly[0];
    assign c_we     = grp_end && (ly[0] || own_c);
    assign cb_wdata = own_c ? cbpack  : avg4(lm_rdata[31:0], cbpack);
    assign cr_wdata = own_c ? cr_word : avg4(lm_rdata[63:32], cr_word);

    h264_fe_sdpram #(.DW(32), .AW(CAW)) u_cb (
        .clk   (clk),
        .we    (c_we),
        .waddr (c_waddr),
        .wdata (cb_wdata),
        .raddr (c_raddr),
        .rdata (cb_rdata)
    );

    h264_fe_sdpram #(.DW(32), .AW(CAW)) u_cr (
        .clk   (clk),
        .we    (c_we),
        .waddr (c_waddr),
        .wdata (cr_wdata),
        .raddr (c_raddr),
        .rdata (cr_rdata)
    );

    always_ff @(posedge clk) c_comp_q <= c_comp;
    assign c_data = c_comp_q ? cr_rdata : cb_rdata;

`ifndef SYNTHESIS
    // simulation-only check (plain always: $error is not synthesizable)
    always @(posedge clk) begin
        if (rst_n) begin
            assert (!(pix_fire && !bank_free)) else $error("pixel written into a full bank");
        end
    end
`endif
endmodule
