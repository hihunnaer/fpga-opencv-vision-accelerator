// h264_mb_core.sv -- macroblock "stage A": intra prediction + mode decision,
// forward transform/quant, reconstruction (dequant + IDCT), I_PCM fallback.
//
// Per MB (sequential, ~1 MB in flight):
//   TOPRD  read top neighbours (recon of previous MB row, last line)
//   SETUP  DC / plane parameters
//   LSAD   64 words: SAD of V/H/DC/Plane 16x16 predictions (4 px/clk)
//   CSAD   32 words: SAD of chroma DC/H/V/Plane (Cb+Cr)
//   DECIDE lowest SAD, ties -> lowest mode number
//   LFWD   16 luma blocks: residual -> 4x4 core transform -> quant (AC)
//   LDC    luma DC Hadamard (>>1) -> quant
//   CFWD   8 chroma blocks, CDC chroma DC 2x2 Hadamard -> quant
//   RECON  dequant + IDCT + pred + clip -> recon buffer, top line, left column
//   PCM    (if any |level|>2063) recon = source, PCM samples to level buffer
//   I4     (if enabled) Intra4x4 luma path in h264_i4_engine: levels + recon written directly;
//          I_NxN chosen if its cost < SAD16 + 6*lambda, then the I16 luma forward/recon is skipped
//   DONE   publish level packet to stage B, recon MB to debug streamer
// Level buffer word map (52-bit word = 4 lanes x 13-bit signed levels, raster row of a 4x4):
//   0..63   luma AC block b row r at b*4+r (lane = column; lane0 of row0 unused)
//   64..67  luma DC matrix rows (spatial raster, row = block row)
//   68,69   chroma DC Cb, Cr (lanes c0..c3)
//   70..85  Cb AC block b row r at 70+b*4+r ; 86..101 Cr AC
//   PCM:    0..63 luma raster words (y*4+xw), 64..79 Cb (y*2+xw), 80..95 Cr; lane = 8-bit sample
module h264_mb_core #(
    parameter int MAX_W = 2048,
    parameter int P_MAX_W = 176,      // P pictures (Stretch 6) up to this size (on-chip reference store)
    parameter int P_MAX_H = 144
) (
    input  logic        clk,
    input  logic        rst_n,
    // MB-row handoff from the front-end
    input  logic        row_valid,
    input  logic        row_bank,
    input  logic        row_first,
    input  logic        row_last,
    input  logic [7:0]  row_w_mbs,
    input  logic [7:0]  row_h_mbs,
    input  logic [7:0]  row_mby,
    input  logic [5:0]  row_qp,
    input  logic        row_dbk,
    input  logic        row_i4,
    input  logic [5:0]  row_crop,
    input  logic        row_rc,         // picture under rate control: QP from (rc_q_cur, rc_q_prev, rc_fd)
    input  logic [5:0]  rc_q_cur,
    input  logic [5:0]  rc_q_prev,
    input  logic [15:0] rc_fd,          // pictures that have left the encoder
    input  logic        row_pen,        // P pictures enabled (CTRL[5]) for this picture
    input  logic [10:0] row_cab,        // {slice_rows, cabac_init_idc, CABAC} (CTRL[16:6]) for this picture
    input  logic [7:0]  row_gop,        // IDR period
    // reference store (h264_refstore): read port and written-picture count
    output logic        ref_bank,
    output logic [$clog2(P_MAX_W * P_MAX_H * 3 / 8)-1:0] ref_addr,
    input  logic [31:0] ref_data,
    input  logic [15:0] ref_dpc,
    output logic        row_release,
    // row-buffer read ports (1-cycle latency)
    output logic        ly_bank,
    output logic [3:0]  ly_y,
    output logic [8:0]  ly_xw,
    input  logic [31:0] ly_data,
    output logic        c_bank,
    output logic        c_comp,
    output logic [2:0]  c_y,
    output logic [7:0]  c_xw,
    input  logic [31:0] c_data,
    // level packets to stage B
    output logic [1:0]  pkt_full,
    output logic [152:0] pkt_meta0,     // {slice first / last, top avail, cab[2:0], P fields[22:0], crop[5:0], mcode[63:0], i4, cbp_l4[3:0], meta[48:0]} (S_DONE)
    output logic [152:0] pkt_meta1,
    input  logic        pkt_release,
    input  logic        pkt_rel_bank,
    input  logic        lbb_bank,
    input  logic [6:0]  lbb_addr,
    output logic [51:0] lbb_data,
    // reconstruction debug stream (32-bit words, MB order: 64 Y, 16 Cb, 16 Cr)
    output logic [31:0] rec_tdata,
    output logic        rec_tvalid,
    input  logic        rec_tready,
    output logic        rec_tlast,
    output logic        rec_tuser,
    output logic [71:0] rec_tmeta,      // {inter, mvx, mvy, nz16, dbk, qp (0 for I_PCM), mbx, mby, w_mbs, h_mbs}
    input  logic        rec_en,        // 0: reconstruction words are discarded (port never stalls the encoder)
    output logic        busy
);
    localparam int MAX_WMB = MAX_W / 16;
    localparam int LW = 13;   // level lane width in the level buffer

    // ------------------------------------------------------------------ state
    localparam logic [4:0] S_IDLE = 5'd0, S_WAITBUF = 5'd1, S_TOPRD = 5'd2, S_SETUP = 5'd3,
                           S_LSAD = 5'd4, S_CSAD = 5'd5, S_DECIDE = 5'd6,
                           S_FRD = 5'd7, S_FTX = 5'd8, S_FQ = 5'd9,
                           S_DCQ = 5'd11,
                           S_RSETUP = 5'd13, S_RRD = 5'd14, S_RTX = 5'd15, S_RWR = 5'd16,
                           S_PCM = 5'd17, S_DONE = 5'd18, S_SADW = 5'd19, S_DCH = 5'd20,
                           S_DCY = 5'd21, S_PTAB = 5'd22, S_DEC0 = 5'd23, S_I4 = 5'd24, S_I4D = 5'd25,
                           S_MVP = 5'd26, S_MVP2 = 5'd27, S_MEW = 5'd28;
    logic [4:0] st;
    logic        p2_v;
    logic [6:0]  p2_i;
    logic [31:0] p2_d;
    logic [51:0] lba_qr;
    logic        lq_v, dq2_v;
    logic [1:0]  lq_i, dq2_i;
    logic [63:0] dq2_d;
    logic [31:0] src_w;

    // frame / row parameters
    logic [7:0] w_mbs, h_mbs, mby, mbx;
    logic       rbank, rfirst, rlast, dbk, i4en;
    logic       use4;              // this MB is coded I_NxN (luma by the Intra4x4 engine)
    logic       pmb;               // P macroblock (picture coded as P; Stretch 6)
    logic [31:0] me_pl_data;       // MC luma prediction for the engine in inter mode
    // picture-level P state
    logic       pic_p;             // this picture is a P picture
    logic [7:0] gpos;              // position in the GOP (0 = IDR)
    logic [7:0] pw, ph;            // size of the previous picture
    logic       idr_par;           // idr_pic_id of the next IDR (parity of the IDR count)
    logic       pic_idr_id;
    logic [3:0] pic_fnum;
    assign pmb = pic_p;
    localparam logic [7:0] PMAXWM = 8'(P_MAX_W / 16);
    localparam logic [7:0] PMAXHM = 8'(P_MAX_H / 16);
    logic       want_p;            // the picture offered by the front-end would be a P picture
    logic       pcabf;             // entropy coding mode of the previous picture: a change needs an IDR (new PPS)
    logic [5:0] pcrop;             // cropping of the previous picture: a change needs an IDR (new SPS)
    assign want_p = row_pen && (row_gop > 8'd1) && (gpos != 8'd0) && (row_w_mbs == pw) && (row_h_mbs == ph)
                    && (row_w_mbs <= PMAXWM) && (row_h_mbs <= PMAXHM) && (row_cab[0] == pcabf) && (row_crop == pcrop);
    logic [16:0] bsad;             // SAD of the chosen Intra16x16 mode
    logic [5:0] qp, qpc;
    logic       availA, availB;
    // multi-slice (v2.1): slices of sr whole MB rows (sr = 0: one slice).  srow = row index inside the
    // slice; the MB row above is available iff srow != 0 (with one slice srow == mby).
    logic [7:0] sr, srow;
    assign availA = (mbx != 8'd0);
    assign availB = (srow != 8'd0);

    logic [5:0] qpc_c;
    h264_chroma_qp u_cqp (.qp(qp), .qpc(qpc_c));
    always_ff @(posedge clk) qpc <= qpc_c;    // qp only changes in S_IDLE; first use is many cycles later

    // neighbours
    logic [127:0] top_y, left_y, left_next_y;
    logic [63:0]  top_cb, top_cr, left_cb, left_cr, left_next_cb, left_next_cr;
    logic [7:0]   tl_y, tl_cb, tl_cr;
    logic [31:0]  topr_y;          // row above, x = 16..19 (top-right MB), for Intra4x4
    logic [15:0]  mode_left, mode_top;   // 4x4 modes of the neighbour MBs (2 = not I_NxN)

    // generic counters
    logic [6:0] cnt;          // issue counter
    logic       rd_v;         // read data valid this cycle
    logic [6:0] rd_i;         // item index of the data
    logic [4:0] blk;          // block index (luma 0..15, chroma 0..7 = comp*4+b)
    logic       chroma_ph;    // 0: luma blocks, 1: chroma blocks

    // ------------------------------------------------------------------ top line buffers
    logic [31:0] tly_mem [0:MAX_W/4-1];
    logic [31:0] tlcb_mem [0:MAX_W/8-1];
    logic [31:0] tlcr_mem [0:MAX_W/8-1];
    logic [31:0] tly_q, tlcb_q, tlcr_q;
    logic        tl_we_y, tl_we_c;
    logic [8:0]  tl_waddr_y;
    logic [7:0]  tl_waddr_c;
    logic        tl_wcomp;
    logic [31:0] tl_wdata;
    logic [8:0]  tl_raddr_y;
    logic [7:0]  tl_raddr_c;
    always_ff @(posedge clk) begin
        if (tl_we_y) tly_mem[tl_waddr_y] <= tl_wdata;
        if (tl_we_c && !tl_wcomp) tlcb_mem[tl_waddr_c] <= tl_wdata;
        if (tl_we_c && tl_wcomp) tlcr_mem[tl_waddr_c] <= tl_wdata;
        tly_q  <= tly_mem[tl_raddr_y];
        tlcb_q <= tlcb_mem[tl_raddr_c];
        tlcr_q <= tlcr_mem[tl_raddr_c];
    end
    assign tl_raddr_y = 9'({mbx, 2'b00}) + 9'(cnt[2:0]);   // cnt 4: top-right MB (Intra4x4)
    assign tl_raddr_c = 8'({mbx, 1'b0}) + 8'(cnt[0]);

    // ------------------------------------------------------------------ level buffer (2 banks)
    logic [51:0] lb_mem_a [0:255];
    logic [51:0] lb_mem_b [0:255];
    logic        lb_we;
    logic [6:0]  lb_waddr;
    logic [51:0] lb_wdata;
    logic [6:0]  lba_addr;
    logic [51:0] lba_q;
    logic        wb;   // level bank being written by stage A
    always_ff @(posedge clk) begin
        if (lb_we) begin
            lb_mem_a[{wb, lb_waddr}] <= lb_wdata;
            lb_mem_b[{wb, lb_waddr}] <= lb_wdata;
        end
        lba_q    <= lb_mem_a[{wb, lba_addr}];
        lbb_data <= lb_mem_b[{lbb_bank, lbb_addr}];
    end

    // ------------------------------------------------------------------ recon buffer (2 banks x 96 words)
    logic [31:0] rc_mem [0:255];
    logic        rc_we;
    logic [6:0]  rc_waddr;
    logic [31:0] rc_wdata;
    logic        rcw;        // recon bank written by stage A
    logic [1:0]  rc_full;
    logic [1:0]  rc_first;   // MB is first of frame (tuser)
    logic [71:0] rc_meta [0:1];
    logic        rc_clr;
    logic        rrb;        // recon bank read by the streamer
    logic [6:0]  rr_addr;
    logic [31:0] rc_q;
    always_ff @(posedge clk) begin
        if (rc_we) rc_mem[{rcw, rc_waddr}] <= rc_wdata;
        rc_q <= rc_mem[{rrb, rr_addr}];
    end

    // ------------------------------------------------------------------ packets / full flags
    logic [1:0]  lb_full;
    logic [152:0] meta_r0, meta_r1;
    logic [2:0]   cab;
    logic [5:0]   crop;
    logic [15:0]  fs;               // pictures started by stage A
    logic         rc_ok;
    assign rc_ok = (fs == rc_fd) || (fs == rc_fd + 16'd1);
    assign pkt_full  = lb_full;
    assign pkt_meta0 = meta_r0;
    assign pkt_meta1 = meta_r1;

    // ------------------------------------------------------------------ prediction parameters
    logic [14:0] pa16;  logic signed [11:0] pb16, pc16;
    logic [13:0] pa8cb, pa8cr; logic signed [11:0] pb8cb, pc8cb, pb8cr, pc8cr;
    h264_plane16_setup u_p16 (.top(top_y), .left(left_y), .tl(tl_y), .a(pa16), .b(pb16), .c(pc16));
    h264_plane8_setup  u_p8b (.top(top_cb), .left(left_cb), .tl(tl_cb), .a(pa8cb), .b(pb8cb), .c(pc8cb));
    h264_plane8_setup  u_p8r (.top(top_cr), .left(left_cr), .tl(tl_cr), .a(pa8cr), .b(pb8cr), .c(pc8cr));

    logic [14:0] pa16_r; logic signed [11:0] pb16_r, pc16_r;
    logic [13:0] pa8_r [0:1]; logic signed [11:0] pb8_r [0:1]; logic signed [11:0] pc8_r [0:1];
    logic [7:0]  dcl_r;           // luma DC prediction
    logic [31:0] dcc_r [0:1];     // chroma DC prediction: 4 blocks x 8 bit per comp

    // sums for DC
    logic [11:0] sum_top16, sum_left16;
    logic [9:0]  st_c [0:1][0:1];  // [comp][half] top sums
    logic [9:0]  sl_c [0:1][0:1];  // [comp][half] left sums
    always_comb begin
        sum_top16 = '0; sum_left16 = '0;
        for (int i = 0; i < 16; i++) begin
            sum_top16  = sum_top16 + 12'(top_y[i*8 +: 8]);
            sum_left16 = sum_left16 + 12'(left_y[i*8 +: 8]);
        end
        for (int h = 0; h < 2; h++) begin
            st_c[0][h] = 10'(top_cb[(h*4+0)*8 +: 8]) + 10'(top_cb[(h*4+1)*8 +: 8]) + 10'(top_cb[(h*4+2)*8 +: 8]) + 10'(top_cb[(h*4+3)*8 +: 8]);
            st_c[1][h] = 10'(top_cr[(h*4+0)*8 +: 8]) + 10'(top_cr[(h*4+1)*8 +: 8]) + 10'(top_cr[(h*4+2)*8 +: 8]) + 10'(top_cr[(h*4+3)*8 +: 8]);
            sl_c[0][h] = 10'(left_cb[(h*4+0)*8 +: 8]) + 10'(left_cb[(h*4+1)*8 +: 8]) + 10'(left_cb[(h*4+2)*8 +: 8]) + 10'(left_cb[(h*4+3)*8 +: 8]);
            sl_c[1][h] = 10'(left_cr[(h*4+0)*8 +: 8]) + 10'(left_cr[(h*4+1)*8 +: 8]) + 10'(left_cr[(h*4+2)*8 +: 8]) + 10'(left_cr[(h*4+3)*8 +: 8]);
        end
    end
    // registered sums (timing, v2.1): top_y is last written two cycles before S_SETUP (S_TOPRD rd_i 3; rd_i 4
    // writes topr_y and enters S_SETUP), left_y at the end of the previous MB, so the copies are valid there
    logic [11:0] sum_top16_q, sum_left16_q;
    always_ff @(posedge clk) begin
        sum_top16_q <= sum_top16; sum_left16_q <= sum_left16;
    end
    logic [7:0] dcl_c;
    always_comb begin
        if (availA && availB) dcl_c = 8'((13'(sum_top16_q) + 13'(sum_left16_q) + 13'd16) >> 5);
        else if (availA)      dcl_c = 8'((sum_left16_q + 12'd8) >> 4);
        else if (availB)      dcl_c = 8'((sum_top16_q + 12'd8) >> 4);
        else                  dcl_c = 8'd128;
    end
    // chroma DC per 4x4 block (bx,by): blocks 0:(0,0) 1:(1,0) 2:(0,1) 3:(1,1)
    function automatic [7:0] cdc(input logic [1:0] b, input logic aA, input logic aB,
                                 input logic [9:0] ts, input logic [9:0] ls);
        logic [10:0] s2;
        begin
            s2 = 11'(ts) + 11'(ls) + 11'd4;
            if (b == 2'd0 || b == 2'd3) begin
                if (aA && aB) cdc = 8'(s2 >> 3);
                else if (aA)  cdc = 8'((ls + 10'd2) >> 2);
                else if (aB)  cdc = 8'((ts + 10'd2) >> 2);
                else          cdc = 8'd128;
            end else if (b == 2'd1) begin
                if (aB)       cdc = 8'((ts + 10'd2) >> 2);
                else if (aA)  cdc = 8'((ls + 10'd2) >> 2);
                else          cdc = 8'd128;
            end else begin
                if (aA)       cdc = 8'((ls + 10'd2) >> 2);
                else if (aB)  cdc = 8'((ts + 10'd2) >> 2);
                else          cdc = 8'd128;
            end
        end
    endfunction

    // ------------------------------------------------------------------ mode decision
    logic [1:0]  lmode, cmode;
    logic [1:0]  lp01, lp23, cp01, cp23;     // mode-decision tree, level 1 winners
    logic [16:0] ls01, ls23, cs01, cs23;
    logic        lh01, ch23;
    logic [16:0] sad_l [0:3];
    logic [16:0] sad_c [0:3];

    // ------------------------------------------------------------------ lane prediction
    // current processing coordinate: lanes are x0..x0+3 on line y
    logic [3:0] cur_x0, cur_y;     // luma (0..15)
    logic       cur_comp;          // chroma component
    logic [7:0] lp [0:3][0:3];     // luma pred [mode][lane] (address phase, combinational)
    logic [7:0] cp [0:3][0:3];     // chroma pred [mode][lane] (uses cur_x0[2:0], cur_y[2:0])
    logic [127:0] lp_r, cp_r;      // registered: aligned with the RAM data one cycle later

    function automatic [7:0] ad8(input logic [7:0] a, input logic [7:0] b);
        begin
            if (a > b) ad8 = a - b;
            else ad8 = b - a;
        end
    endfunction

    function automatic [7:0] clip8(input logic signed [19:0] v);
        begin
            if (v < 0) clip8 = 8'd0;
            else if (v > 20'sd255) clip8 = 8'd255;
            else clip8 = v[7:0];
        end
    endfunction

    // Plane prediction tables, built incrementally in S_PTAB (no multipliers):
    //   luma  : bt16[x] = b*(x-7),  ct16[y] = a + 16 + c*(y-7)     x,y = 0..15
    //   chroma: bt8[comp][x] = b*(x-3), ct8[comp][y] = a + 16 + c*(y-3)   x,y = 0..7
    //   pred  = clip1((ct[y] + bt[x]) >> 5)
    logic [16*20-1:0] bt16, ct16;
    logic [8*20-1:0]  bt8 [0:1];
    logic [8*20-1:0]  ct8 [0:1];
    logic signed [19:0] ab16, ac16;
    logic signed [19:0] ab8 [0:1];
    logic signed [19:0] ac8 [0:1];
    always_ff @(posedge clk) begin
        if (st == S_PTAB) begin
            logic signed [19:0] nb, nc;
            if (cnt == 7'd0) begin
                nb = -(20'(pb16_r) <<< 3) + 20'(pb16_r);
                nc = 20'($signed({5'b0, pa16_r})) + 20'sd16 - (20'(pc16_r) <<< 3) + 20'(pc16_r);
            end else begin
                nb = ab16 + 20'(pb16_r);
                nc = ac16 + 20'(pc16_r);
            end
            ab16 <= nb; ac16 <= nc;
            for (int e = 0; e < 16; e++)
                if (cnt[3:0] == 4'(e)) begin bt16[e*20 +: 20] <= nb; ct16[e*20 +: 20] <= nc; end
            for (int c = 0; c < 2; c++) begin
                if (cnt == 7'd0) begin
                    nb = -(20'(pb8_r[c]) <<< 2) + 20'(pb8_r[c]);
                    nc = 20'($signed({6'b0, pa8_r[c]})) + 20'sd16 - (20'(pc8_r[c]) <<< 2) + 20'(pc8_r[c]);
                end else begin
                    nb = ab8[c] + 20'(pb8_r[c]);
                    nc = ac8[c] + 20'(pc8_r[c]);
                end
                ab8[c] <= nb; ac8[c] <= nc;
                for (int e = 0; e < 8; e++)
                    if (cnt[3:0] == 4'(e)) begin bt8[c][e*20 +: 20] <= nb; ct8[c][e*20 +: 20] <= nc; end
            end
        end
    end

    // prediction pipeline: stage 1 (address cycle) = table/neighbour selection,
    // stage 2 = plane add + clip; lp_r/cp_r valid 2 cycles after the address cycle
    logic signed [19:0] pl_row, cpl_row;
    logic signed [19:0] pl_bx [0:3];
    logic signed [19:0] cpl_bx [0:3];
    always_comb begin
        logic signed [19:0] rowv, t;
        logic [3:0]  x;
        logic [2:0]  xc, yc;
        logic [63:0] tc, lc;
        logic [31:0] dcc;
        // luma
        rowv = '0;
        for (int e = 0; e < 16; e++) if (cur_y == 4'(e)) rowv = ct16[e*20 +: 20];
        pl_row = rowv;
        for (int k = 0; k < 4; k++) begin
            x = cur_x0 + 4'(k);
            lp[0][k] = top_y[x*8 +: 8];
            lp[1][k] = left_y[cur_y*8 +: 8];
            lp[2][k] = dcl_r;
            t = '0;
            for (int e = 0; e < 16; e++) if (x == 4'(e)) t = bt16[e*20 +: 20];
            pl_bx[k] = t;
            lp[3][k] = 8'd0;          // plane: computed in stage 2 from pl_row/pl_bx
        end
        // chroma
        tc  = cur_comp ? top_cr : top_cb;
        lc  = cur_comp ? left_cr : left_cb;
        dcc = dcc_r[cur_comp];
        yc  = cur_y[2:0];
        rowv = '0;
        for (int e = 0; e < 8; e++) if (yc == 3'(e)) rowv = ct8[cur_comp][e*20 +: 20];
        cpl_row = rowv;
        for (int k = 0; k < 4; k++) begin
            xc = cur_x0[2:0] + 3'(k);
            cp[0][k] = dcc[{yc[2], xc[2]}*8 +: 8];      // (P MBs: replaced by the MC rows in stage 2)
            cp[1][k] = lc[yc*8 +: 8];
            cp[2][k] = tc[xc*8 +: 8];
            t = '0;
            for (int e = 0; e < 8; e++) if (xc == 3'(e)) t = bt8[cur_comp][e*20 +: 20];
            cpl_bx[k] = t;
            cp[3][k] = 8'd0;
        end
    end

    logic [95:0] lp1, cp1;                  // stage-1 registers: modes 0..2 x 4 lanes
    logic        mcx_1;                     // P: which half of the MC chroma row (x0 = 0 / 4)
    always_ff @(posedge clk) mcx_1 <= cur_x0[2];
    logic signed [19:0] pl_row_r, cpl_row_r;
    logic [79:0] pl_bx_r, cpl_bx_r;
    always_ff @(posedge clk) begin
        for (int m = 0; m < 3; m++)
            for (int k = 0; k < 4; k++) begin
                lp1[(m*4+k)*8 +: 8] <= lp[m][k];
                cp1[(m*4+k)*8 +: 8] <= cp[m][k];
            end
        pl_row_r <= pl_row; cpl_row_r <= cpl_row;
        for (int k = 0; k < 4; k++) begin pl_bx_r[k*20 +: 20] <= pl_bx[k]; cpl_bx_r[k*20 +: 20] <= cpl_bx[k]; end
        // stage 2
        lp_r[95:0] <= lp1; cp_r[95:0] <= cp1;
        if (pmb) cp_r[31:0] <= mcx_1 ? me_pcd[63:32] : me_pcd[31:0];   // P: MC chroma prediction (mode 0)
        for (int k = 0; k < 4; k++) begin
            lp_r[(12+k)*8 +: 8] <= clip8((pl_row_r + $signed(pl_bx_r[k*20 +: 20])) >>> 5);
            cp_r[(12+k)*8 +: 8] <= clip8((cpl_row_r + $signed(cpl_bx_r[k*20 +: 20])) >>> 5);
        end
    end
    // RAM data / valid / state delayed by one more cycle to line up with lp_r/cp_r
    logic [31:0] src_q;
    logic        rd_v2;
    logic [6:0]  rd_i2;
    logic [4:0]  st1, st2;
    always_ff @(posedge clk) begin
        src_q <= src_w;
        rd_v2 <= rst_n && rd_v;
        rd_i2 <= rd_i;
        st1 <= st; st2 <= st1;
    end

    // selected prediction lanes
    logic [31:0] pred_sel;
    always_comb begin
        for (int k = 0; k < 4; k++)
            pred_sel[k*8 +: 8] = chroma_ph ? cp_r[({cmode, 2'b00} + 4'(k))*8 +: 8] : lp_r[({lmode, 2'b00} + 4'(k))*8 +: 8];
    end

    // SAD lane sums for all modes, source = luma or chroma read data
    logic [10:0] lane_sad [0:3];
    always_comb begin
        for (int m = 0; m < 4; m++) begin
            lane_sad[m] = '0;
            for (int k = 0; k < 4; k++) begin
                logic [7:0] s, p;
                s = src_q[k*8 +: 8];
                p = (st2 == S_CSAD) ? cp_r[(m*4+k)*8 +: 8] : lp_r[(m*4+k)*8 +: 8];
                lane_sad[m] = lane_sad[m] + 11'(ad8(s, p));
            end
        end
    end

    // ------------------------------------------------------------------ forward transform & quant
    logic [16*9-1:0]  res_r;
    logic [16*16-1:0] coef_c, coef_r;
    h264_fwd4x4 u_fwd (.res(res_r), .coef(coef_c));

    logic [16*13-1:0] dcw_r;          // 16 luma W[0], spatial raster (13 bit signed)
    logic [16*16-1:0] dcw_ext;
    logic [16*20-1:0] had_c;
    always_comb
        for (int i = 0; i < 16; i++)
            dcw_ext[i*16 +: 16] = 16'($signed(dcw_r[i*13 +: 13]));
    h264_hadamard4x4 #(.IW(16), .OW(20)) u_had (.x(dcw_ext), .y(had_c));
    logic [16*20-1:0] had_r;
    always_ff @(posedge clk) if (st == S_DCH) had_r <= had_c;
    logic [4*13-1:0] cdcw_r [0:1];    // chroma W[0] per comp: 4 x 13 bit

    // quantiser lanes (inputs registered for timing: issue -> reg -> h264_quant)
    logic        q_in_v, q_in_vc;
    logic [17:0] q_w [0:3];
    logic [17:0] q_wc [0:3];
    logic [1:0]  q_cls [0:3];
    logic [1:0]  q_clsc [0:3];
    logic        q_isdc, q_isdcc;
    logic [5:0]  q_qp, q_qpc;
    always_ff @(posedge clk) begin
        q_in_v <= rst_n && q_in_vc;
        q_isdc <= q_isdcc;
        q_qp   <= q_qpc;
        for (int k = 0; k < 4; k++) begin q_w[k] <= q_wc[k]; q_cls[k] <= q_clsc[k]; end
    end
    logic [3:0]  q_ov;
    logic [15:0] q_lev [0:3];
    logic [3:0]  q_big;
    genvar gk;
    generate
        for (gk = 0; gk < 4; gk++) begin : g_q
            h264_quant u_q (.clk(clk), .rst_n(rst_n), .in_valid(q_in_v), .w(q_w[gk]), .qp(q_qp),
                            .cls(q_cls[gk]), .is_dc(q_isdc), .inter(pmb), .out_valid(q_ov[gk]),
                            .level(q_lev[gk]), .big(q_big[gk]));
        end
    endgenerate

    // position class from the LSBs of row/column (only parity matters)
    function automatic [1:0] pcls(input logic r0, input logic c0);
        begin
            if (!r0 && !c0) pcls = 2'd0;
            else if (r0 && c0) pcls = 2'd1;
            else pcls = 2'd2;
        end
    endfunction

    // quant issue / output bookkeeping
    logic [2:0] qi;            // issue row counter
    logic [2:0] qo;            // output row counter
    logic [6:0] q_base;        // level buffer base word
    logic [1:0] q_kind;        // 0 luma AC, 1 luma DC, 2 chroma AC, 3 chroma DC
    logic [2:0] q_rows;        // rows to issue (4 or 2)
    logic       any_lac, any_cac, any_cdc, big;
    logic [16*16-1:0] dclev_r;          // luma DC levels spatial raster
    logic [4*16-1:0]  cdclev_r [0:1];   // chroma DC levels

    // ------------------------------------------------------------------ dequant / idct
    // luma DC dequant (8.5.10), pipelined: f = H*c*H registered, then
    // dcY = ((f*V0 << qp/6) + 2) >>> 2  (== spec formula for qp<36 and qp>=36; exact mod 2^16)
    logic [16*16-1:0] dcy_r;
    logic [16*20-1:0] ihad_c, ihad_r;
    h264_hadamard4x4 #(.IW(16), .OW(20)) u_ihad (.x(dclev_r), .y(ihad_c));
    logic [2:0]  dcy_j;          // S_DCY step 0..5 (operand select 0..3, last write at 5)
    logic [1:0]  dsc_j, dsc_j2;
    logic        dsc_v, dsc_v2;      // dsc_v: operand registered; dsc_v2: product registered (scale pipeline)
    logic [17:0] dsc_f [0:3];     // registered operand (timing: keeps the DSP path short)
    logic [15:0] dsc_o [0:3];
    genvar gs;
    generate
        for (gs = 0; gs < 4; gs++) begin : g_dsc
            h264_luma_dc_scale u_dsc (.clk(clk), .f(dsc_f[gs]), .qp(qp), .dc(dsc_o[gs]));
        end
    endgenerate
    always_ff @(posedge clk) begin
        dsc_v <= 1'b0;
        dsc_v2 <= dsc_v;
        dsc_j2 <= dsc_j;
        if (st == S_RSETUP) begin ihad_r <= ihad_c; dcy_j <= '0; end
        if (st == S_DCY) begin
            if (dcy_j < 3'd4) begin
                for (int k = 0; k < 4; k++)
                    for (int e = 0; e < 4; e++)
                        if (dcy_j[1:0] == 2'(e)) dsc_f[k] <= ihad_r[(e*4+k)*20 +: 18];
                dsc_v <= 1'b1;
                dsc_j <= dcy_j[1:0];
            end
            dcy_j <= dcy_j + 3'd1;
        end
        if (dsc_v2)
            for (int k = 0; k < 4; k++)
                for (int e = 0; e < 4; e++)
                    if (dsc_j2 == 2'(e)) dcy_r[(e*4+k)*16 +: 16] <= dsc_o[k];
    end
    // chroma DC dequant (8.5.11.2): dcC = ((f*16*V0) << qpc/6) >> 5 == (f * K0) >>> 1,
    // K0 = V0 << qpc/6 (= h264_dequant_ac(level=1, cls=0)). f (2x2 Hadamard) is registered
    // in S_RSETUP, the multiply happens in the first S_DCY cycle (timing).
    // Arithmetic identity checked exhaustively in tb/unit/tq/test_dc_identities.py
    logic [4*16-1:0] dcc_deq_r [0:1];
    logic [4*18-1:0] cf_r [0:1];
    logic [15:0] k0c_c, k0c_r;
    h264_dequant_ac u_k0c (.level(16'd1), .qp(qpc), .cls(2'd0), .d(k0c_c));
    always_ff @(posedge clk) begin
        k0c_r <= k0c_c;
        if (st == S_RSETUP)
            for (int c = 0; c < 2; c++) begin
                logic signed [17:0] a0, a1, a2, a3;
                a0 = 18'($signed(cdclev_r[c][0*16 +: 16])); a1 = 18'($signed(cdclev_r[c][1*16 +: 16]));
                a2 = 18'($signed(cdclev_r[c][2*16 +: 16])); a3 = 18'($signed(cdclev_r[c][3*16 +: 16]));
                cf_r[c][0*18 +: 18] <= a0 + a1 + a2 + a3;
                cf_r[c][1*18 +: 18] <= a0 - a1 + a2 - a3;
                cf_r[c][2*18 +: 18] <= a0 + a1 - a2 - a3;
                cf_r[c][3*18 +: 18] <= a0 - a1 - a2 + a3;
            end
        if (st == S_DCY && dcy_j == 3'd0)
            for (int c = 0; c < 2; c++)
                for (int k = 0; k < 4; k++) begin
                    /* verilator lint_off UNUSEDSIGNAL */
                    logic [17:0] pr;
                    /* verilator lint_on UNUSEDSIGNAL */
                    pr = cf_r[c][k*18 +: 18] * 18'(k0c_r);       // mod 2^18: only bits [16:1] are kept
                    dcc_deq_r[c][k*16 +: 16] <= pr[16:1];
                end
    end

    // AC dequant: d = (level*V[qp%6][cls]) << qp/6 = level * K[cls] (mod 2^16).
    // K is computed once per MB phase with the unit-tested h264_dequant_ac (level = 1)
    // and registered, so each lane is a single 13x14 multiply (timing).
    logic [15:0] dq_d [0:3];
    logic [5:0]  dq_qp;
    logic        dq_row;
    logic [15:0] kq_c [0:2];
    genvar gc;
    generate
        for (gc = 0; gc < 3; gc++) begin : g_k
            h264_dequant_ac u_k (.level(16'd1), .qp(dq_qp), .cls(2'(gc)), .d(kq_c[gc]));
        end
    endgenerate
    // per-lane constants for even rows (classes 0,2,0,2) and odd rows (2,1,2,1), registered
    logic [63:0] k_even, k_odd;
    always_ff @(posedge clk) begin
        k_even <= {kq_c[2], kq_c[0], kq_c[2], kq_c[0]};   // dq_qp reg -> kq_c -> k_*: 2 cycles
        k_odd  <= {kq_c[1], kq_c[2], kq_c[1], kq_c[2]};
    end
    always_comb
        for (int k = 0; k < 4; k++) begin
            logic [15:0] kk;
            kk = dq_row ? k_odd[k*16 +: 16] : k_even[k*16 +: 16];
            dq_d[k] = 16'($signed(lba_qr[k*13 +: 13])) * kk;     // low 16 bits
        end
    logic [16*16-1:0] d_r;
    logic [16*12-1:0] idct_c, idct_r;
    h264_idct4x4_p u_idct (.clk(clk), .d(d_r), .r(idct_c));   // 1-cycle latency

    // ------------------------------------------------------------------ Intra4x4 engine
    logic        e_start, e_done, e_busy, e_big, e_lw_we, e_rw_we;
    logic [3:0]  e_src_y, e_rw_y, e_cbp8;
    logic [1:0]  e_src_xw, e_rw_xw;
    logic [5:0]  e_lw_addr;
    logic [51:0] e_lw_data;
    logic [31:0] e_rw_data;
    logic [16:0] e_cost;
    logic [63:0] e_modes, e_mcode;
    logic [15:0] e_nz16;
    logic [9:0]  e_lam6;
    h264_i4_engine u_i4 (
        .clk(clk), .rst_n(rst_n), .start(e_start), .qp(qp), .inter(pmb), .pred_data(me_pl_data),
        .avail_a(availA), .avail_b(availB), .avail_tr(availB && (mbx != w_mbs - 8'd1)),
        .top_y(top_y), .top_right(topr_y), .tl_y(tl_y), .left_y(left_y),
        .mode_left(mode_left), .mode_top(mode_top),
        .src_y(e_src_y), .src_xw(e_src_xw), .src_data(ly_data),
        .lw_we(e_lw_we), .lw_addr(e_lw_addr), .lw_data(e_lw_data),
        .rw_we(e_rw_we), .rw_y(e_rw_y), .rw_xw(e_rw_xw), .rw_data(e_rw_data),
        .done(e_done), .busy(e_busy), .cost(e_cost), .modes(e_modes), .mcode(e_mcode),
        .cbp8(e_cbp8), .nz16(e_nz16), .big(e_big), .lam6(e_lam6));
    assign e_start = ((st == S_DECIDE) && i4en) || ((st == S_MEW) && me_done);
    // 4x4 modes of the bottom row of every MB of the row above (I16 / I_PCM MBs: 2 = DC)
    logic [15:0] tm_mem [0:MAX_WMB-1];
    logic [15:0] tm_q, mode_bot, mode_rcol;
    assign mode_bot  = (use4 && !big) ? {e_modes[15*4 +: 4], e_modes[14*4 +: 4], e_modes[11*4 +: 4], e_modes[10*4 +: 4]}
                                      : 16'h2222;
    assign mode_rcol = (use4 && !big) ? {e_modes[15*4 +: 4], e_modes[13*4 +: 4], e_modes[7*4 +: 4], e_modes[5*4 +: 4]}
                                      : 16'h2222;
    always_ff @(posedge clk) begin
        if (st == S_DONE) tm_mem[mbx[$clog2(MAX_WMB)-1:0]] <= mode_bot;
        tm_q <= tm_mem[mbx[$clog2(MAX_WMB)-1:0]];
    end

    // ------------------------------------------------------------------ P macroblocks (Stretch 6)
    // neighbour motion: {inter, mvx[7:0], mvy[7:0]} (quarter samples); intra (I_PCM) / I-picture
    // MBs are stored with inter = 0.  Golden: pframe.mv_pred / skip_mv (8.4.1.3, 8.4.1.1).
    logic [16:0] mvl_mem [0:MAX_WMB-1];     // bottom MB row of the picture above-row MBs
    logic [16:0] mvl_q, nb_a, nb_b, nb_c, nb_d;
    logic [7:0]  mvl_ra;
    always_ff @(posedge clk) begin
        if (st == S_DONE) mvl_mem[mbx[$clog2(MAX_WMB)-1:0]] <= {pic_p && !big, me_mv_x, me_mv_y};
        mvl_q <= mvl_mem[mvl_ra[$clog2(MAX_WMB)-1:0]];
    end
    // S_MVP reads mbx (B) and mbx+1 (C).  D = (mbx-1, mby-1) is the previous MB's B: the line entry
    // itself has already been overwritten by the previous MB of this row (S_DONE writes mbx).
    assign mvl_ra = cnt[0] ? mbx + 8'd1 : mbx;
    function automatic signed [7:0] med3(input logic signed [7:0] a, input logic signed [7:0] b,
                                         input logic signed [7:0] c);
        logic signed [7:0] lo, hi;
        begin
            lo = (a < b) ? a : b;
            hi = (a < b) ? b : a;
            med3 = (c < lo) ? lo : ((c > hi) ? hi : c);
        end
    endfunction
    logic signed [7:0] mvp_xc, mvp_yc, smv_xc, smv_yc, mvp_x, mvp_y, smv_x, smv_y;
    // two stages (timing): neighbour selection registered every cycle (q_*), median / skip from q_*;
    // S_MVP2 lasts two cycles (mvp_w) so the registered selection reflects nb_c
    logic        q_rA, q_rB, q_rC, q_szero;
    logic signed [7:0] q_ax, q_ay, q_bx, q_by, q_cx, q_cy;
    logic        mvp_w;
    always_ff @(posedge clk) begin
        logic        avA, avB, avC, rA, rB, rC;      // available / refIdx == 0
        logic signed [7:0] axv, ayv, bxv, byv, cxv, cyv;
        avA = (mbx != 8'd0);
        avB = (srow != 8'd0);
        avC = (srow != 8'd0) && (mbx != w_mbs - 8'd1);
        rA = avA && nb_a[16]; axv = rA ? nb_a[15:8] : 8'sd0; ayv = rA ? nb_a[7:0] : 8'sd0;
        rB = avB && nb_b[16]; bxv = rB ? nb_b[15:8] : 8'sd0; byv = rB ? nb_b[7:0] : 8'sd0;
        if (avC) begin rC = nb_c[16]; cxv = rC ? nb_c[15:8] : 8'sd0; cyv = rC ? nb_c[7:0] : 8'sd0; end
        else begin       // D replaces C
            avC = (srow != 8'd0) && (mbx != 8'd0);
            rC = avC && nb_d[16]; cxv = rC ? nb_d[15:8] : 8'sd0; cyv = rC ? nb_d[7:0] : 8'sd0;
        end
        // P_Skip mv is zero (from the unmodified A / B)
        q_szero <= !avA || !avB || (rA && axv == 8'sd0 && ayv == 8'sd0) || (avB && nb_b[16] && nb_b[15:0] == 16'd0);
        if (!avB && !avC && avA) begin rB = rA; bxv = axv; byv = ayv; rC = rA; cxv = axv; cyv = ayv; end
        q_rA <= rA; q_rB <= rB; q_rC <= rC;
        q_ax <= axv; q_ay <= ayv; q_bx <= bxv; q_by <= byv; q_cx <= cxv; q_cy <= cyv;
    end
    always_comb begin
        if (32'(q_rA) + 32'(q_rB) + 32'(q_rC) == 1) begin
            mvp_xc = q_rA ? q_ax : (q_rB ? q_bx : q_cx);
            mvp_yc = q_rA ? q_ay : (q_rB ? q_by : q_cy);
        end else begin
            mvp_xc = med3(q_ax, q_bx, q_cx);
            mvp_yc = med3(q_ay, q_by, q_cy);
        end
        if (q_szero) begin
            smv_xc = 8'sd0; smv_yc = 8'sd0;
        end else begin
            smv_xc = mvp_xc; smv_yc = mvp_yc;
        end
    end
    // motion search / compensation
    logic        me_done;
    logic [3:0]  me_src_y;
    logic [8:0]  me_src_xw;
    logic signed [7:0] me_mv_x, me_mv_y;
    logic [63:0] me_pcd;            // MC chroma row (comp, y) addressed in the prediction address cycle
    logic        me_start, me_started;
    always_ff @(posedge clk) me_started <= (st == S_MEW);
    assign me_start = (st == S_MEW) && !me_started;
    h264_me #(.RSTR_Y(P_MAX_W / 4), .RSTR_C(P_MAX_W / 8), .RBASE_CB(P_MAX_W * P_MAX_H / 4),
              .RBASE_CR(P_MAX_W * P_MAX_H * 5 / 16), .RAW($clog2(P_MAX_W * P_MAX_H * 3 / 8))) u_me (
        .clk(clk), .rst_n(rst_n), .start(me_start), .mbx(mbx), .mby(mby), .w_mbs(w_mbs), .h_mbs(h_mbs),
        .qp(qp), .mvp_x(mvp_x), .mvp_y(mvp_y), .src_y(me_src_y), .src_xw(me_src_xw), .src_data(ly_data),
        .ref_addr(ref_addr), .ref_data(ref_data), .done(me_done), .mv_x(me_mv_x), .mv_y(me_mv_y),
        .pl_y(e_src_y), .pl_xw(e_src_xw), .pl_data(me_pl_data),
        .pc_comp(cur_comp), .pc_y(cur_y[2:0]), .pc_data(me_pcd));
    logic p_skip;
    assign p_skip = pic_p && !big && (me_mv_x == smv_x) && (me_mv_y == smv_y) && !any_cac && !any_cdc && (e_cbp8 == 4'd0);

    // ------------------------------------------------------------------ block geometry
    // luma: blk -> (bxi,byi) = ({b2,b0},{b3,b1}); chroma: blk[1:0] -> (b0,b1), comp = blk[2]
    logic [1:0] bxi, byi;
    always_comb begin
        if (!chroma_ph) begin
            bxi = {blk[2], blk[0]};
            byi = {blk[3], blk[1]};
        end else begin
            bxi = {1'b0, blk[0]};
            byi = {1'b0, blk[1]};
        end
    end
    logic [3:0] spatial;       // luma DC matrix index
    assign spatial = {byi, bxi};

    // ------------------------------------------------------------------ addresses / port muxing
    always_comb begin
        ly_bank = rbank; c_bank = rbank;
        ly_y = '0; ly_xw = 9'({mbx, 2'b00}); c_comp = 1'b0; c_y = '0; c_xw = 8'({mbx, 1'b0});
        lba_addr = '0;
        cur_x0 = '0; cur_y = '0; cur_comp = 1'b0;
        src_w = ly_data;
        case (st)
            S_LSAD: begin
                ly_y = cnt[5:2]; ly_xw = 9'({mbx, 2'b00}) + 9'(cnt[1:0]);
                cur_x0 = {cnt[1:0], 2'b00}; cur_y = cnt[5:2];
                src_w = ly_data;
            end
            S_CSAD: begin
                c_comp = cnt[4]; c_y = cnt[3:1]; c_xw = 8'({mbx, 1'b0}) + 8'(cnt[0]);
                cur_comp = cnt[4]; cur_x0 = {1'b0, cnt[0], 2'b00}; cur_y = {1'b0, cnt[3:1]};
                src_w = c_data;
            end
            S_FRD: begin
                ly_y = {byi, cnt[1:0]}; ly_xw = 9'({mbx, 2'b00}) + 9'(bxi);
                c_comp = blk[2]; c_y = {byi[0], cnt[1:0]}; c_xw = 8'({mbx, 1'b0}) + 8'(bxi[0]);
                cur_comp = blk[2]; cur_x0 = {bxi, 2'b00}; cur_y = {byi, cnt[1:0]};
                src_w = chroma_ph ? c_data : ly_data;
            end
            S_RRD: begin
                lba_addr = chroma_ph ? (7'd70 + 7'({blk[2:0], 2'b00}) + 7'(cnt[1:0])) : (7'({blk[3:0], 2'b00}) + 7'(cnt[1:0]));
            end
            S_RWR: begin
                cur_comp = blk[2]; cur_x0 = {bxi, 2'b00}; cur_y = {byi, cnt[1:0]};
            end
            S_RTX: begin
                cur_comp = blk[2]; cur_x0 = {bxi, 2'b00}; cur_y = {byi, 2'b00};
            end
            S_I4: begin
                ly_y = e_src_y; ly_xw = 9'({mbx, 2'b00}) + 9'(e_src_xw);
            end
            S_MEW: begin
                ly_y = me_src_y; ly_xw = me_src_xw;
            end
            S_PCM: begin
                ly_y = cnt[5:2]; ly_xw = 9'({mbx, 2'b00}) + 9'(cnt[1:0]);
                c_comp = cnt[4]; c_y = cnt[3:1]; c_xw = 8'({mbx, 1'b0}) + 8'(cnt[0]);
            end
            default: ;
        endcase
    end

    // residual lanes
    logic [35:0] res_row;
    always_comb
        for (int k = 0; k < 4; k++)
            res_row[k*9 +: 9] = 9'({1'b0, src_q[k*8 +: 8]}) - 9'({1'b0, pred_sel[k*8 +: 8]});

    // recon lanes (write cycle = one after the prediction coordinate)
    logic        wr_v, wr_v0;
    logic [1:0]  wr_r, wr_r0;
    always_ff @(posedge clk) begin
        wr_v0 <= rst_n && (st == S_RWR) && (cnt < 7'd4);
        wr_r0 <= cnt[1:0];
        wr_v <= rst_n && wr_v0;                           // aligned with lp_r/cp_r (2 stages)
        wr_r <= wr_r0;
    end
    logic [31:0] rec_row;
    // second write stage: recon data and its address fields registered (timing)
    logic        w2_v, w2_ch, w2_comp;
    logic [1:0]  w2_r, w2_bxi, w2_byi;
    logic [31:0] w2_d;
    always_ff @(posedge clk) begin
        w2_v <= rst_n && wr_v;
        w2_r <= wr_r; w2_bxi <= bxi; w2_byi <= byi; w2_ch <= chroma_ph; w2_comp <= blk[2];
        w2_d <= rec_row;
    end
    always_comb begin
        for (int k = 0; k < 4; k++) begin
            logic signed [19:0] s;
            logic [11:0] rr;
            rr = '0;
            for (int e = 0; e < 4; e++) if (wr_r == 2'(e)) rr = idct_r[(e*4+k)*12 +: 12];
            s = 20'($signed({1'b0, pred_sel[k*8 +: 8]})) + 20'($signed(rr));
            rec_row[k*8 +: 8] = clip8(s);
        end
    end

    // quant lane inputs
    always_comb begin
        logic signed [17:0] d0, d1, d2, d3;
        logic [19:0] hv;
        hv = '0;
        q_in_vc = 1'b0; q_isdcc = 1'b0; q_qpc = qp;
        d0 = '0; d1 = '0; d2 = '0; d3 = '0;
        for (int k = 0; k < 4; k++) begin
            q_wc[k] = '0; q_clsc[k] = pcls(qi[0], k[0]);
        end
        if (st == S_FQ && qi < 3'd4) begin
            q_in_vc = 1'b1;
            q_qpc = chroma_ph ? qpc : qp;
            for (int k = 0; k < 4; k++)
                q_wc[k] = (qi == 3'd0 && k == 0) ? 18'd0 : 18'($signed(coef_r[{qi[1:0], 2'(k)}*16 +: 16]));
        end else if (st == S_DCQ && qi < q_rows) begin
            q_in_vc = 1'b1; q_isdcc = 1'b1;
            for (int k = 0; k < 4; k++) q_clsc[k] = 2'd0;
            if (!chroma_ph) begin
                q_qpc = qp;
                for (int k = 0; k < 4; k++) begin
                    hv = '0;
                    for (int e = 0; e < 4; e++) if (qi[1:0] == 2'(e)) hv = had_r[(e*4+k)*20 +: 20];
                    q_wc[k] = 18'($signed(hv) >>> 1);
                end
            end else begin
                q_qpc = qpc;
                d0 = 18'($signed(cdcw_r[qi[0]][0*13 +: 13]));
                d1 = 18'($signed(cdcw_r[qi[0]][1*13 +: 13]));
                d2 = 18'($signed(cdcw_r[qi[0]][2*13 +: 13]));
                d3 = 18'($signed(cdcw_r[qi[0]][3*13 +: 13]));
                q_wc[0] = d0 + d1 + d2 + d3;
                q_wc[1] = d0 - d1 + d2 - d3;
                q_wc[2] = d0 + d1 - d2 - d3;
                q_wc[3] = d0 - d1 - d2 + d3;
            end
        end
    end
    // registered: K (2 register stages) is valid 2 cycles after a luma/chroma switch,
    // and the first dequantised row arrives 2 cycles after entering S_RRD
    always_ff @(posedge clk) dq_qp <= chroma_ph ? qpc : qp;
    // level-buffer read data registered before the dequantisers (timing)
    always_ff @(posedge clk) begin
        lba_qr <= lba_q;
        lq_v   <= rst_n && rd_v && (st == S_RRD);
        lq_i   <= rd_i[1:0];
        dq2_v  <= rst_n && lq_v;          // dequantised row registered before it is written (timing)
        dq2_i  <= lq_i;
        for (int k = 0; k < 4; k++) dq2_d[k*16 +: 16] <= dq_d[k];
    end
    assign dq_row = lq_i[0];

    // level lanes for writing
    logic [51:0] q_word;
    logic        q_nz;
    always_comb begin
        q_nz = 1'b0;
        for (int k = 0; k < 4; k++) begin
            q_word[k*13 +: 13] = q_lev[k][12:0];
            if (q_lev[k] != 16'd0) q_nz = 1'b1;
        end
    end

    // ------------------------------------------------------------------ main FSM
    always_ff @(posedge clk) begin
        if (!rst_n) begin
            st <= S_IDLE;
            mbx <= '0; mby <= '0; w_mbs <= '0; h_mbs <= '0; qp <= '0;
            rbank <= 1'b0; rfirst <= 1'b0; rlast <= 1'b0;
            cnt <= '0; rd_v <= 1'b0; rd_i <= '0; blk <= '0; chroma_ph <= 1'b0;
            wb <= 1'b0;
            lb_full <= '0;
            row_release <= 1'b0;
            fs <= '0;
            pic_p <= 1'b0; gpos <= '0; pw <= '0; ph <= '0; pcabf <= 1'b0; pcrop <= '0; idr_par <= 1'b0; pic_idr_id <= 1'b0; pic_fnum <= '0;
            ref_bank <= 1'b0; nb_a <= '0; nb_b <= '0; nb_c <= '0; nb_d <= '0;
            mvp_x <= '0; mvp_y <= '0; smv_x <= '0; smv_y <= '0;
            lmode <= '0; cmode <= '0; use4 <= 1'b0; i4en <= 1'b0; mode_left <= 16'h2222; mode_top <= 16'h2222;
            qi <= '0; qo <= '0; q_base <= '0; q_kind <= '0; q_rows <= 3'd4;
            any_lac <= 1'b0; any_cac <= 1'b0; any_cdc <= 1'b0; big <= 1'b0;
            meta_r0 <= '0; meta_r1 <= '0;
            sr <= '0; srow <= '0;
        end else begin
            row_release <= 1'b0;
            if (pkt_release) lb_full[pkt_rel_bank] <= 1'b0;
            case (st)
                // Rate control: picture n (fs = n) may start only when picture n-2 has left the
                // encoder (rc_fd >= n-1); its QP is then the state after exactly n-1 updates:
                // q_cur if rc_fd == n-1, q_prev if rc_fd == n  (golden/ratecontrol.py).
                // P pictures: picture n may start only when picture n-1 is completely in the
                // reference store (ref_dpc == n); the reference is bank (n-1) & 1.
                S_IDLE: if (row_valid && !row_release && (!row_first || ((!row_rc || rc_ok) && (!want_p || ref_dpc == fs)))) begin
                    w_mbs <= row_w_mbs; h_mbs <= row_h_mbs; mby <= row_mby;
                    if (row_first) begin
                        qp <= !row_rc ? row_qp : ((rc_fd == fs) ? rc_q_prev : rc_q_cur);
                        fs <= fs + 16'd1;
                        pic_p <= want_p;
                        ref_bank <= ~fs[0];
                        pw <= row_w_mbs; ph <= row_h_mbs; pcabf <= row_cab[0]; pcrop <= row_crop;
                        pic_fnum <= want_p ? gpos[3:0] : 4'd0;
                        pic_idr_id <= idr_par;
                        if (!want_p) idr_par <= ~idr_par;
                        gpos <= (row_pen && row_gop > 8'd1) ? ((want_p ? gpos : 8'd0) + 8'd1 == row_gop ? 8'd0
                                                               : (want_p ? gpos : 8'd0) + 8'd1) : 8'd0;
                    end
                    dbk <= row_dbk;
                    i4en <= row_i4; crop <= row_crop;
                    if (row_first) begin cab <= row_cab[2:0]; sr <= row_cab[10:3]; end
                    srow <= row_first ? 8'd0 : ((sr != 8'd0 && srow + 8'd1 == sr) ? 8'd0 : srow + 8'd1);
                    rbank <= row_bank; rfirst <= row_first; rlast <= row_last;
                    mbx <= '0;
                    st <= S_WAITBUF;
                end
                S_WAITBUF: if (!lb_full[wb] && !rc_full[rcw]) begin
                    cnt <= '0; rd_v <= 1'b0;
                    st <= S_TOPRD;
                end
                S_TOPRD: begin
                    // read 4 (+1 top-right) luma + 2 cb + 2 cr words (only when availB; harmless otherwise)
                    cnt <= cnt + 7'd1;
                    rd_v <= (cnt < 7'd5); rd_i <= cnt;
                    if (rd_v && rd_i == 7'd0) mode_top <= tm_q;
                    if (rd_v) begin
                        if (rd_i < 7'd4) top_y[rd_i[1:0]*32 +: 32] <= tly_q;
                        else             topr_y <= tly_q;
                        if (rd_i < 7'd2) begin
                            top_cb[rd_i[0]*32 +: 32] <= tlcb_q;
                            top_cr[rd_i[0]*32 +: 32] <= tlcr_q;
                        end
                    end
                    if (rd_v && rd_i == 7'd4) begin cnt <= '0; rd_v <= 1'b0; st <= pic_p ? S_MVP : S_SETUP; end
                end
                S_SETUP: begin
                    pa16_r <= pa16; pb16_r <= pb16; pc16_r <= pc16;
                    pa8_r[0] <= pa8cb; pb8_r[0] <= pb8cb; pc8_r[0] <= pc8cb;
                    pa8_r[1] <= pa8cr; pb8_r[1] <= pb8cr; pc8_r[1] <= pc8cr;
                    dcl_r <= dcl_c;
                    for (int c = 0; c < 2; c++)
                        for (int b = 0; b < 4; b++)
                            dcc_r[c][b*8 +: 8] <= cdc(2'(b), availA, availB, st_c[c][b & 1], sl_c[c][b >> 1]);
                    cnt <= '0; rd_v <= 1'b0;
                    st <= S_PTAB;
                end
                S_PTAB: begin          // plane tables, one entry per cycle
                    cnt <= cnt + 7'd1;
                    if (cnt == 7'd15) begin
                        cnt <= '0; rd_v <= 1'b0;
                        st <= S_LSAD;
                    end
                end
                S_LSAD: begin
                    if (cnt < 7'd64) cnt <= cnt + 7'd1;
                    rd_v <= (cnt < 7'd64); rd_i <= cnt;
                    if (rd_v2 && rd_i2 == 7'd63 && st2 == S_LSAD) begin
                        cnt <= '0; rd_v <= 1'b0; st <= S_CSAD;
                    end
                end
                S_CSAD: begin
                    if (cnt < 7'd32) cnt <= cnt + 7'd1;
                    rd_v <= (cnt < 7'd32); rd_i <= cnt;
                    if (rd_v2 && rd_i2 == 7'd31 && st2 == S_CSAD) begin
                        cnt <= '0; rd_v <= 1'b0; st <= S_SADW;
                    end
                end
                S_SADW: st <= S_DEC0;       // last registered SAD lane accumulates
                // Mode decision = min SAD over available modes, ties -> lowest mode number.
                // Luma: V(0) needs B, H(1) needs A, DC(2) always, P(3) needs A&B.
                // Chroma: DC(0) always, H(1) needs A, V(2) needs B, P(3) needs A&B.
                // Two-level tree over two cycles (pairs {0,1},{2,3}, then the winners);
                // ties keep the lower index at both levels, so it equals a sequential scan.
                S_DEC0: begin
                    // luma pair {V,H}
                    if (availB && (!availA || sad_l[0] <= sad_l[1])) begin lp01 <= 2'd0; ls01 <= sad_l[0]; lh01 <= 1'b1; end
                    else begin lp01 <= 2'd1; ls01 <= sad_l[1]; lh01 <= availA; end
                    // luma pair {DC,P}
                    if (availA && availB && sad_l[3] < sad_l[2]) begin lp23 <= 2'd3; ls23 <= sad_l[3]; end
                    else begin lp23 <= 2'd2; ls23 <= sad_l[2]; end
                    // chroma pair {DC,H}
                    if (availA && sad_c[1] < sad_c[0]) begin cp01 <= 2'd1; cs01 <= sad_c[1]; end
                    else begin cp01 <= 2'd0; cs01 <= sad_c[0]; end
                    // chroma pair {V,P}
                    if (availB && (!(availA && availB) || sad_c[2] <= sad_c[3])) begin cp23 <= 2'd2; cs23 <= sad_c[2]; ch23 <= 1'b1; end
                    else begin cp23 <= 2'd3; cs23 <= sad_c[3]; ch23 <= availA && availB; end
                    st <= S_DECIDE;
                end
                // ---------------- P macroblock: mv prediction, motion search
                S_MVP: begin           // mv line entries mbx (B) and mbx+1 (C) of the row above
                    cnt <= cnt + 7'd1;
                    rd_v <= (cnt < 7'd2); rd_i <= cnt;
                    if (rd_v) begin
                        if (rd_i == 7'd0) nb_b <= mvl_q;
                        if (rd_i == 7'd1) begin nb_c <= mvl_q; mvp_w <= 1'b0; st <= S_MVP2; end
                    end
                end
                S_MVP2: begin          // mvp / skip mv registered (2nd cycle: selection registered in the 1st)
                    mvp_w <= 1'b1;
                    if (mvp_w) begin
                        mvp_x <= mvp_xc; mvp_y <= mvp_yc; smv_x <= smv_xc; smv_y <= smv_yc;
                        st <= S_MEW;
                    end
                end
                S_MEW: if (me_done) begin   // me_start was issued in the first S_MEW cycle
                    cmode <= 2'd0; lmode <= 2'd0;
                    any_lac <= 1'b0; any_cac <= 1'b0; any_cdc <= 1'b0; big <= 1'b0;
                    blk <= '0; chroma_ph <= 1'b0; use4 <= 1'b0;
                    cnt <= '0; rd_v <= 1'b0;
                    st <= S_I4;             // e_start = (S_MEW && me_done)
                end
                S_DECIDE: begin
                    lmode <= (lh01 && ls01 <= ls23) ? lp01 : lp23;
                    bsad  <= (lh01 && ls01 <= ls23) ? ls01 : ls23;
                    cmode <= (ch23 && cs23 < cs01) ? cp23 : cp01;
                    any_lac <= 1'b0; any_cac <= 1'b0; any_cdc <= 1'b0; big <= 1'b0;
                    blk <= '0; chroma_ph <= 1'b0; use4 <= 1'b0;
                    cnt <= '0; rd_v <= 1'b0;
                    st <= i4en ? S_I4 : S_FRD;      // e_start = (S_DECIDE && i4en)
                end
                S_I4: if (e_done) st <= S_I4D;
                // golden: I_NxN if sum of block costs < SAD16 + lambda * I4_MB_PENALTY (6)
                S_I4D: begin
                    if (pmb || e_cost < bsad + 17'(e_lam6)) begin
                        use4 <= 1'b1;
                        big <= e_big;
                        chroma_ph <= 1'b1;          // luma already coded: continue with chroma
                    end
                    st <= S_FRD;
                end
                // ---------------- forward path, one 4x4 block at a time
                S_FRD: begin
                    if (cnt < 7'd4) cnt <= cnt + 7'd1;
                    rd_v <= (cnt < 7'd4); rd_i <= cnt;
                    if (rd_v2 && st2 == S_FRD) for (int e = 0; e < 4; e++) if (rd_i2[1:0] == 2'(e)) res_r[e*36 +: 36] <= res_row;
                    if (rd_v2 && st2 == S_FRD && rd_i2 == 7'd3) st <= S_FTX;
                end
                S_FTX: begin
                    coef_r <= coef_c;
                    qi <= '0; qo <= '0;
                    q_kind <= chroma_ph ? 2'd2 : 2'd0;
                    q_base <= chroma_ph ? (7'd70 + 7'({blk[2:0], 2'b00})) : 7'({blk[3:0], 2'b00});
                    st <= S_FQ;
                end
                S_FQ: begin
                    if (qi == 3'd0) begin
                        for (int e = 0; e < 16; e++)
                            if (!chroma_ph && spatial == 4'(e)) dcw_r[e*13 +: 13] <= coef_r[12:0];
                        for (int e = 0; e < 4; e++)
                            if (chroma_ph && blk[1:0] == 2'(e)) cdcw_r[blk[2]][e*13 +: 13] <= coef_r[12:0];
                    end
                    if (qi < 3'd4) qi <= qi + 3'd1;
                    if (qo == 3'd4) begin
                        cnt <= '0; rd_v <= 1'b0;
                        if (!chroma_ph && blk == 5'd15) begin
                            qi <= '0; qo <= '0; q_rows <= 3'd4; q_kind <= 2'd1; q_base <= 7'd64;
                            st <= S_DCH;
                        end else if (chroma_ph && blk == 5'd7) begin
                            qi <= '0; qo <= '0; q_rows <= 3'd2; q_kind <= 2'd3; q_base <= 7'd68;
                            st <= S_DCQ;
                        end else begin
                            blk <= blk + 5'd1;
                            st <= S_FRD;
                        end
                    end
                end
                S_DCH: st <= S_DCQ;
                S_DCQ: begin
                    if (qi < q_rows) qi <= qi + 3'd1;
                    if (qo == q_rows) begin
                        cnt <= '0; rd_v <= 1'b0;
                        if (!chroma_ph) begin
                            chroma_ph <= 1'b1; blk <= '0; st <= S_FRD;
                        end else begin
                            st <= S_RSETUP;
                        end
                    end
                end
                // ---------------- reconstruction
                S_RSETUP: begin
                    cnt <= '0; rd_v <= 1'b0;
                    blk <= '0; chroma_ph <= use4;        // I_NxN: luma recon came from the engine
                    st <= big ? S_PCM : S_DCY;
                end
                S_DCY: if (dcy_j == 3'd5) st <= S_RRD;   // the last scaled row is written this cycle
                S_RRD: begin
                    if (cnt < 7'd4) cnt <= cnt + 7'd1;
                    rd_v <= (cnt < 7'd4); rd_i <= cnt;
                    if (dq2_v) begin
                        for (int e = 0; e < 4; e++)
                            if (dq2_i == 2'(e)) d_r[e*64 +: 64] <= dq2_d;
                        if (dq2_i == 2'd0) begin
                            if (!chroma_ph) d_r[15:0] <= dcy_r[spatial*16 +: 16];
                            else d_r[15:0] <= dcc_deq_r[blk[2]][blk[1:0]*16 +: 16];
                        end
                    end
                    if (dq2_v && dq2_i == 2'd3) begin cnt <= '0; rd_v <= 1'b0; st <= S_RTX; end
                end
                S_RTX: begin           // cycle 0: row pass registered inside u_idct; cycle 1: capture r
                    cnt <= cnt + 7'd1;
                    if (cnt == 7'd1) begin
                        idct_r <= idct_c;
                        cnt <= '0;
                        st <= S_RWR;
                    end
                end
                S_RWR: begin
                    cnt <= cnt + 7'd1;
                    if (cnt == 7'd6) begin
                        cnt <= '0; rd_v <= 1'b0;
                        if (!chroma_ph && blk == 5'd15) begin
                            chroma_ph <= 1'b1; blk <= '0; st <= S_RRD;
                        end else if (chroma_ph && blk == 5'd7) begin
                            st <= S_DONE;
                        end else begin
                            blk <= blk + 5'd1; st <= S_RRD;
                        end
                    end
                end
                S_PCM: begin
                    if (cnt < 7'd96) cnt <= cnt + 7'd1;
                    rd_v <= (cnt < 7'd96); rd_i <= cnt;
                    if (p2_v && p2_i == 7'd95) st <= S_DONE;
                end
                S_DONE: begin
                    logic [152:0] m;
                    m = {(mbx == 8'd0 && srow == 8'd0),                                        // slice first MB
                         (mbx == w_mbs - 8'd1 && (rlast || (sr != 8'd0 && srow + 8'd1 == sr))),  // slice last MB
                         (srow != 8'd0),                                                         // top available
                         cab, pic_p, pic_idr_id, pic_fnum, p_skip, 8'(me_mv_x - mvp_x), 8'(me_mv_y - mvp_y),
                         crop, (use4 && !big && !pic_p) ? e_mcode : 64'd0, use4 && !big && !pic_p, use4 ? e_cbp8 : {4{any_lac}},
                         dbk, (mbx == 8'd0 && mby == 8'd0), (mbx == w_mbs - 8'd1 && rlast), big,
                         (big ? 2'd0 : (any_cac ? 2'd2 : (any_cdc ? 2'd1 : 2'd0))), (big ? 1'b0 : any_lac),
                         cmode, lmode, mbx, mby, w_mbs, h_mbs, qp};
                    if (wb) meta_r1 <= m; else meta_r0 <= m;
                    lb_full[wb] <= 1'b1;
                    wb <= ~wb;
                    left_y <= left_next_y; left_cb <= left_next_cb; left_cr <= left_next_cr;
                    mode_left <= mode_rcol;
                    nb_a <= {pic_p && !big, me_mv_x, me_mv_y};      // left neighbour of the next MB
                    nb_d <= nb_b;                                    // top-left neighbour of the next MB
                    tl_y <= top_y[127:120]; tl_cb <= top_cb[63:56]; tl_cr <= top_cr[63:56];
                    if (mbx == w_mbs - 8'd1) begin
                        row_release <= 1'b1;
                        st <= S_IDLE;
                    end else begin
                        mbx <= mbx + 8'd1;
                        st <= S_WAITBUF;
                    end
                end
                default: st <= S_IDLE;
            endcase

            // quant outputs (all four lanes are in lock-step)
            if (q_ov[0]) begin
                qo <= qo + 3'd1;
                if (q_big != 4'd0) big <= 1'b1;
                case (q_kind)
                    2'd0: if (q_nz) any_lac <= 1'b1;
                    // constant part-selects (a variable {qo,k}*16 index became an adder / mux chain)
                    2'd1: for (int j = 0; j < 4; j++)
                              if (qo[1:0] == 2'(j))
                                  for (int k = 0; k < 4; k++) dclev_r[(j*4+k)*16 +: 16] <= q_lev[k];
                    2'd2: if (q_nz) any_cac <= 1'b1;
                    default: begin
                        if (q_nz) any_cdc <= 1'b1;
                        if (qo[0]) cdclev_r[1] <= {q_lev[3], q_lev[2], q_lev[1], q_lev[0]};
                        else       cdclev_r[0] <= {q_lev[3], q_lev[2], q_lev[1], q_lev[0]};
                    end
                endcase
            end
        end
    end

    // registered SAD lanes and accumulation
    logic [43:0] lane_sad_r;
    logic        lsad_v, csad_v;
    always_ff @(posedge clk) begin
        for (int m = 0; m < 4; m++) lane_sad_r[m*11 +: 11] <= lane_sad[m];
        lsad_v <= rst_n && rd_v2 && (st2 == S_LSAD);
        csad_v <= rst_n && rd_v2 && (st2 == S_CSAD);
        if (st == S_SETUP)
            for (int m = 0; m < 4; m++) begin sad_l[m] <= '0; sad_c[m] <= '0; end
        if (lsad_v) for (int m = 0; m < 4; m++) sad_l[m] <= sad_l[m] + 17'(lane_sad_r[m*11 +: 11]);
        if (csad_v) for (int m = 0; m < 4; m++) sad_c[m] <= sad_c[m] + 17'(lane_sad_r[m*11 +: 11]);
    end

    // rc bank handshake with the streamer
    always_ff @(posedge clk) begin
        if (!rst_n) begin
            rc_full <= '0; rc_first <= '0;
        end else begin
            if (rc_clr) rc_full[rrb] <= 1'b0;
            if (st == S_DONE) begin
                rc_full[rcw] <= 1'b1;
                rc_first[rcw] <= (mbx == 8'd0 && mby == 8'd0);
                rc_meta[rcw]  <= {pic_p && !big, me_mv_x, me_mv_y, e_nz16, dbk, big ? 6'd0 : qp, mbx, mby, w_mbs, h_mbs};
            end
        end
    end
    always_ff @(posedge clk) begin
        if (!rst_n) rcw <= 1'b0;
        else if (st == S_DONE) rcw <= ~rcw;
    end

    // I_PCM copy: source word registered before it is written anywhere (timing)
    always_ff @(posedge clk) begin
        p2_v <= rst_n && (st == S_PCM) && rd_v;
        p2_i <= rd_i;
        p2_d <= (rd_i < 7'd64) ? ly_data : c_data;
    end

    // level buffer / recon / top-line writes (combinational strobes)
    always_comb begin
        lb_we = 1'b0; lb_waddr = '0; lb_wdata = '0;
        rc_we = 1'b0; rc_waddr = '0; rc_wdata = '0;
        tl_we_y = 1'b0; tl_we_c = 1'b0; tl_waddr_y = '0; tl_waddr_c = '0; tl_wcomp = 1'b0; tl_wdata = '0;
        if (q_ov[0]) begin
            lb_we = 1'b1; lb_waddr = q_base + 7'(qo); lb_wdata = q_word;
        end
        if (w2_v) begin
            rc_we = 1'b1; rc_wdata = w2_d; tl_wdata = w2_d;
            if (!w2_ch) begin
                rc_waddr = 7'({w2_byi, w2_r, w2_bxi});        // y*4 + xw
                tl_we_y = ({w2_byi, w2_r} == 4'd15);
                tl_waddr_y = 9'({mbx, 2'b00}) + 9'(w2_bxi);
            end else begin
                rc_waddr = 7'd64 + 7'({w2_comp, w2_byi[0], w2_r, w2_bxi[0]});
                tl_we_c = ({w2_byi[0], w2_r} == 3'd7);
                tl_waddr_c = 8'({mbx, 1'b0}) + 8'(w2_bxi[0]);
                tl_wcomp = w2_comp;
            end
        end
        if (e_lw_we) begin             // Intra4x4 engine (only while st == S_I4)
            lb_we = 1'b1; lb_waddr = 7'(e_lw_addr); lb_wdata = e_lw_data;
        end
        if (e_rw_we) begin
            rc_we = 1'b1; rc_waddr = 7'({e_rw_y, e_rw_xw}); rc_wdata = e_rw_data; tl_wdata = e_rw_data;
            tl_we_y = (e_rw_y == 4'd15);
            tl_waddr_y = 9'({mbx, 2'b00}) + 9'(e_rw_xw);
        end
        if (p2_v) begin
            lb_we = 1'b1; lb_waddr = p2_i;
            rc_we = 1'b1; rc_waddr = p2_i;
            rc_wdata = p2_d;
            if (p2_i < 7'd64) begin
                tl_we_y = (p2_i[5:2] == 4'd15);
                tl_waddr_y = 9'({mbx, 2'b00}) + 9'(p2_i[1:0]);
            end else begin
                tl_we_c = (p2_i[3:1] == 3'd7);
                tl_waddr_c = 8'({mbx, 1'b0}) + 8'(p2_i[0]);
                tl_wcomp = p2_i[4];
            end
            tl_wdata = rc_wdata;
            for (int k = 0; k < 4; k++) lb_wdata[k*13 +: 13] = {5'b0, rc_wdata[k*8 +: 8]};
        end
    end

    // left column capture
    always_ff @(posedge clk) begin
        if (w2_v) begin       // explicit row decode (timing)
            if (!w2_ch) begin
                for (int y = 0; y < 16; y++)
                    if (w2_bxi == 2'd3 && {w2_byi, w2_r} == 4'(y)) left_next_y[y*8 +: 8] <= w2_d[31:24];
            end else if (w2_bxi[0]) begin
                for (int y = 0; y < 8; y++)
                    if ({w2_byi[0], w2_r} == 3'(y)) begin
                        if (w2_comp) left_next_cr[y*8 +: 8] <= w2_d[31:24];
                        else         left_next_cb[y*8 +: 8] <= w2_d[31:24];
                    end
            end
        end
        if (e_rw_we && e_rw_xw == 2'd3)
            for (int y = 0; y < 16; y++) if (e_rw_y == 4'(y)) left_next_y[y*8 +: 8] <= e_rw_data[31:24];
        if (p2_v) begin
            if (p2_i < 7'd64) begin
                if (p2_i[1:0] == 2'd3) left_next_y[p2_i[5:2]*8 +: 8] <= p2_d[31:24];
            end else if (p2_i[0]) begin
                if (p2_i[4]) left_next_cr[p2_i[3:1]*8 +: 8] <= p2_d[31:24];
                else         left_next_cb[p2_i[3:1]*8 +: 8] <= p2_d[31:24];
            end
        end
    end

    // ------------------------------------------------------------------ recon streamer
    // 2-entry output FIFO fed from the 1-cycle-latency recon RAM
    logic [6:0]  rr_cnt;        // words issued from current bank
    logic        rr_inflight;
    logic [105:0] of_d0, of_d1; // {meta, tuser, tlast, data}
    logic [1:0]  of_n;
    logic        of_pop, rr_issue, rc_clr_q;
    logic [73:0] rr_tag;        // {meta, tuser, tlast} of the in-flight word
    logic [2:0]  occ;
    // rec_en (CSR) takes effect only at an MB boundary of the debug stream, so a
    // change can never drop TVALID of an unaccepted word (AXIS rule)
    logic rec_en_q;
    always_ff @(posedge clk)
        if (!rst_n) rec_en_q <= 1'b1;
        else if (of_n == 2'd0 && !rr_inflight && rr_cnt == 7'd0) rec_en_q <= rec_en;
    assign of_pop   = (of_n != 2'd0) && (rec_tready || !rec_en_q);
    assign occ      = 3'(of_n) + 3'(rr_inflight) - 3'(of_pop);
    assign rr_issue = rc_full[rrb] && !rc_clr_q && (occ < 3'd2);
    assign rr_addr  = rr_cnt;
    assign rec_tvalid = (of_n != 2'd0) && rec_en_q;
    assign rec_tdata  = of_d0[31:0];
    assign rec_tlast  = of_d0[32];
    assign rec_tuser  = of_d0[33];
    assign rec_tmeta  = of_d0[105:34];
    assign rc_clr = rc_clr_q;
    always_ff @(posedge clk) begin
        if (!rst_n) begin
            rr_cnt <= '0; rr_inflight <= 1'b0; of_n <= '0; rrb <= 1'b0; rc_clr_q <= 1'b0;
            of_d0 <= '0; of_d1 <= '0; rr_tag <= '0;
        end else begin
            rc_clr_q <= 1'b0;
            // FIFO update: pop from d0, push incoming RAM word
            case ({of_pop, rr_inflight})
                2'b10: begin of_d0 <= of_d1; end
                2'b01: begin
                    if (of_n == 2'd0) of_d0 <= {rr_tag, rc_q};
                    else of_d1 <= {rr_tag, rc_q};
                end
                2'b11: begin
                    if (of_n == 2'd1) of_d0 <= {rr_tag, rc_q};
                    else begin of_d0 <= of_d1; of_d1 <= {rr_tag, rc_q}; end
                end
                default: ;
            endcase
            of_n <= 2'(occ);
            rr_inflight <= rr_issue;
            if (rr_issue) begin
                rr_tag <= {rc_meta[rrb], (rr_cnt == 7'd0) && rc_first[rrb], rr_cnt == 7'd95};
                if (rr_cnt == 7'd95) begin
                    rr_cnt <= '0;
                    rc_clr_q <= 1'b1;
                end else rr_cnt <= rr_cnt + 7'd1;
            end
            if (rc_clr_q) rrb <= ~rrb;
        end
    end

    assign busy = (st != S_IDLE) || (rc_full != 2'b00) || (lb_full != 2'b00) || (of_n != 2'd0) || rr_inflight;

    // unused
    logic unused;
    assign unused = ^{rfirst, MAX_WMB[0], LW[0], q_ov[3:1], e_busy, e_modes, mvl_ra[7]};
endmodule
