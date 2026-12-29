// rle_formal: SymbiYosys harness of the run-length core path (rtl/rle/rle_runs.sv -> rtl/fwft_fifo.sv ->
// rtl/rle/cca_rle_core.sv + rtl/eof_scanner.sv) at MAX_W = 4, docs/spec_rle.md 7.
// Clocked immediate assertions (Yosys 0.33 rejects concurrent SVA); internal state through the FORMAL ports.
//
// Environment: frames of PW x PH pixels (PW <= 4, PH <= 4), two pixels per beat as rle_guard delivers them
// (b1 = 0 beyond an odd width), NFR frames back to back without reset; frame k uses the symbolic image img[k]
// (anyconst: every image is checked); MIN_AREA = 0; no aborts (abort is verified by simulation).
// Knobs: VALID_ONE (input beat offered every cycle, else anyseq bubbles), RREADY_ONE (else anyseq back-pressure),
// ML (MAX_LABELS), RUN_AW (run FIFO depth 2^RUN_AW), FRAME_MAX (completion bound after the last beat).
// Checks (group R):
//   R1 union-find: MT writes outside the scan satisfy parent <= label, parent != 0; FT writes go to roots;
//      the cached head root and the current run label are roots (shadow MT)
//   R2 per frame, at frame_done, against values computed here from the image (no shared code):
//      overflow == (run labels > ML-1); labels_used == min(run labels, ML-1); without overflow:
//      blob_count == number of 8-connected components, sum of areas == foreground pixels, sum of sum_x / sum_y ==
//      sums over the foreground; with overflow: no records
//   R3 records: 5 beats each, marker M0 tag 0xEF and frame_id, every box inside the frame with area <= w*h,
//      ymin non-decreasing in emission order (raster order of the first pixel)
//   R4 bounded completion (RREADY_ONE builds): frame_done within FRAME_MAX cycles after the frame's last beat
`default_nettype none
`ifndef PW
`define PW 4
`endif
`ifndef PH
`define PH 3
`endif
`ifndef ML
`define ML 8
`endif
`ifndef RUN_AW
`define RUN_AW 2
`endif
`ifndef NFR
`define NFR 2
`endif
`ifndef FRAME_MAX
`define FRAME_MAX 120
`endif

module rle_formal (
    input wire clk,
    input wire in_valid,
    input wire in_r_ready
);
    localparam int MAX_W = 4;
    localparam int MAX_LABELS = `ML;
    localparam int LW = $clog2(MAX_LABELS);
    localparam int XB = 2;
    localparam int EW = 5 + 6 * XB;
    localparam int W = `PW;
    localparam int H = `PH;
    localparam int P = W * H;
    localparam int WB = (W + 1) / 2;
    localparam int NFR = `NFR;
    localparam logic [4:0] S_CMP = 5'd1, S_FIN = 5'd11, S_SWAIT = 5'd16;

    reg init_done = 1'b0;
    always @(posedge clk) init_done <= 1'b1;
    wire rst = !init_done;

    // ------------------------------------------------------------------ symbolic images
    (* anyconst *) reg [P-1:0] img0;
    (* anyconst *) reg [P-1:0] img1;
    reg [1:0] fr;              // frame being fed (0 .. NFR)
    reg [1:0] fr_chk;          // frame whose results are checked next
    wire [P-1:0] img_in  = (fr == 2'd0) ? img0 : img1;
    wire [P-1:0] img_chk = (fr_chk == 2'd0) ? img0 : img1;
    function automatic bit px(input [P-1:0] m, input integer x, input integer y);
        px = (x >= 0 && x < W && y >= 0 && y < H) ? m[y * W + x] : 1'b0;
    endfunction

    // ------------------------------------------------------------------ beat source
    reg [3:0] bx, by;
`ifdef VALID_ONE
    wire i_valid = !rst && (fr < NFR);
`else
    wire i_valid = !rst && (fr < NFR) && in_valid;
`endif
    wire i_b0  = px(img_in, 2 * bx, by);
    wire i_b1  = px(img_in, 2 * bx + 1, by);
    wire i_eol = (bx == WB - 1);
    wire i_eof = i_eol && (by == H - 1);
    wire i_ready;
    wire acc = i_valid && i_ready;
    reg [7:0] since_last;      // cycles since the last beat of a frame was accepted (0 = no frame pending)
    always @(posedge clk) begin
        if (rst) begin
            bx <= 0; by <= 0; fr <= 0;
        end else if (acc) begin
            if (i_eol) begin
                bx <= 0;
                if (i_eof) begin by <= 0; fr <= fr + 1'b1; end else by <= by + 1'b1;
            end else bx <= bx + 1'b1;
        end
    end

    // ------------------------------------------------------------------ DUT
    wire          q_valid, q_ready, f_valid, f_ready;
    wire [EW-1:0] q_data, f_data;
    wire [`RUN_AW:0] f_level;
    rle_runs #(.MAX_W(MAX_W)) u_runs (
        .clk(clk), .rst(rst), .i_valid(i_valid), .i_ready(i_ready), .i_b0(i_b0), .i_b1(i_b1), .i_eol(i_eol),
        .i_eof(i_eof), .i_abort(1'b0), .o_valid(q_valid), .o_ready(q_ready), .o_data(q_data));
    fwft_fifo #(.DW(EW), .AW(`RUN_AW)) u_fifo (
        .clk(clk), .rst(rst), .s_valid(q_valid), .s_ready(q_ready), .s_data(q_data),
        .m_valid(f_valid), .m_ready(f_ready), .m_data(f_data), .level(f_level));
`ifdef RREADY_ONE
    wire r_ready = 1'b1;
`else
    wire r_ready = in_r_ready;
`endif
    wire        r_valid, r_last, frame_done, st_overflow, st_abort;
    wire [31:0] r_data, st_stall;
    wire [15:0] st_blobs, st_labels;
    wire [4:0]  f_st;
    wire [LW:0] f_next_label;
    wire        f_mt_we, f_ft_we, f_hv, f_hrv, f_overflow, f_aborted;
    wire [LW-1:0] f_mt_wa, f_mt_wd, f_ft_wa, f_L, f_hroot;
    cca_rle_core #(.MAX_W(MAX_W), .MAX_LABELS(MAX_LABELS)) u_core (
        .clk(clk), .rst(rst), .f_valid(f_valid), .f_ready(f_ready), .f_data(f_data),
        .cfg_w(16'(W)), .cfg_min_area(21'd0),
        .r_valid(r_valid), .r_data(r_data), .r_last(r_last), .r_ready(r_ready),
        .frame_done(frame_done), .st_blob_count(st_blobs), .st_labels_used(st_labels),
        .st_stall_cycles(st_stall), .st_overflow(st_overflow), .st_abort(st_abort),
        .f_st(f_st), .f_next_label(f_next_label), .f_mt_we(f_mt_we), .f_mt_wa(f_mt_wa), .f_mt_wd(f_mt_wd),
        .f_ft_we(f_ft_we), .f_ft_wa(f_ft_wa), .f_L(f_L), .f_hroot(f_hroot), .f_hv(f_hv), .f_hrv(f_hrv),
        .f_overflow(f_overflow), .f_aborted(f_aborted));

    // ------------------------------------------------------------------ reference values of the images
    // ref_of(m) = {ncomp, nrun, npix, sumx, sumy}: 8-connected components (label propagation, P rounds), runs
    // without a foreground pixel in x = s-1 .. e+1 of the previous row, foreground pixels, sums of x and y.
    // Evaluated once: anyconst registers ref0 / ref1 are assumed equal to ref_of(img0 / img1) in step 0 only, so
    // the propagation network is not unrolled into every BMC step (it has no fan-out after step 0).
    function automatic [30:0] ref_of(input [P-1:0] m);
        integer it, i, x, y, dx, dy, e, k;
        reg [5*P-1:0] lab;
        reg [4:0] ncomp, nrun, npix;
        reg [7:0] sumx, sumy;
        reg ov;
        begin
            for (i = 0; i < P; i = i + 1) lab[5*i +: 5] = 5'(i);
            for (it = 0; it < P; it = it + 1)
                for (i = 0; i < P; i = i + 1)
                    if (m[i])
                        for (dy = -1; dy <= 1; dy = dy + 1)
                            for (dx = -1; dx <= 1; dx = dx + 1)
                                if (px(m, i % W + dx, i / W + dy) && lab[5*((i / W + dy) * W + i % W + dx) +: 5] < lab[5*i +: 5])
                                    lab[5*i +: 5] = lab[5*((i / W + dy) * W + i % W + dx) +: 5];
            ncomp = 0; npix = 0; sumx = 0; sumy = 0; nrun = 0;
            for (i = 0; i < P; i = i + 1)
                if (m[i]) begin
                    npix = npix + 1'b1;
                    sumx = sumx + 8'(i % W);
                    sumy = sumy + 8'(i / W);
                    if (lab[5*i +: 5] == 5'(i)) ncomp = ncomp + 1'b1;
                end
            for (y = 0; y < H; y = y + 1)
                for (x = 0; x < W; x = x + 1)
                    if (px(m, x, y) && !px(m, x - 1, y)) begin
                        e = x;
                        for (k = x + 1; k < W; k = k + 1) if (e == k - 1 && px(m, k, y)) e = k;
                        ov = 1'b0;
                        for (k = 0; k < W; k = k + 1) if (k >= x - 1 && k <= e + 1 && px(m, k, y - 1)) ov = 1'b1;
                        if (!ov) nrun = nrun + 1'b1;
                    end
            ref_of = {ncomp, nrun, npix, sumx, sumy};
        end
    endfunction
    (* anyconst *) reg [30:0] ref0;
    (* anyconst *) reg [30:0] ref1;
    always @(posedge clk) if (!init_done) assume (ref0 == ref_of(img0) && ref1 == ref_of(img1));
    wire [30:0] refc = (fr_chk == 2'd0) ? ref0 : ref1;
    wire [4:0] ncomp = refc[30:26];
    wire [4:0] nrun  = refc[25:21];
    wire [4:0] npix  = refc[20:16];
    wire [7:0] sumx  = refc[15:8];
    wire [7:0] sumy  = refc[7:0];
    wire exp_ovf = nrun > (MAX_LABELS - 1);

    // ------------------------------------------------------------------ record stream observer
    reg [2:0]  rb;             // beat index within the current 5-beat record
    reg [31:0] beat0;
    reg [7:0]  a_sum, sx_sum, sy_sum;
    reg [7:0]  nrec;
    reg [7:0]  fid;
    reg [15:0] last_ymin;
    reg        any_rec;
    reg [31:0] prev;
    wire fire = r_valid && r_ready;
    always @(posedge clk) begin
        if (rst) begin
            rb <= 0; a_sum <= 0; sx_sum <= 0; sy_sum <= 0; nrec <= 0; fid <= 0; last_ymin <= 0; any_rec <= 0;
            fr_chk <= 0;
        end else begin
            if (fire) prev <= r_data;
            if (fire && r_last) begin
                rb <= 0; fid <= fid + 1'b1;
            end else if (fire) begin
                if (rb == 0) beat0 <= r_data;
                if (rb == 1) begin nrec <= nrec + 1'b1; last_ymin <= beat0[31:16]; any_rec <= 1'b1; end
                if (rb == 2) a_sum <= a_sum + r_data[7:0];
                if (rb == 3) sx_sum <= sx_sum + r_data[7:0];
                if (rb == 4) sy_sum <= sy_sum + r_data[7:0];
                rb <= (rb == 4) ? 3'd0 : rb + 1'b1;
            end
            if (frame_done) begin
                a_sum <= 0; sx_sum <= 0; sy_sum <= 0; nrec <= 0; any_rec <= 0; last_ymin <= 0;
                fr_chk <= fr_chk + 1'b1;
            end
        end
    end
    always @(posedge clk) begin
        if (rst) since_last <= 0;
        else if (acc && i_eof) since_last <= 1;
        else if (frame_done) since_last <= 0;
        else if (since_last != 0 && since_last != 8'hFF) since_last <= since_last + 1'b1;
    end

    // shadow MT
    reg [LW-1:0] smt [0:MAX_LABELS-1];
    always @(posedge clk) if (f_mt_we) smt[f_mt_wa] <= f_mt_wd;
    wire scanning = (f_st == S_SWAIT);

    always @(posedge clk) if (init_done && !rst) begin
        // R1
        if (f_mt_we && !scanning) assert ((f_mt_wd <= f_mt_wa) && (f_mt_wd != 0));
        if (f_ft_we && !scanning) assert ((f_mt_we && f_mt_wa == f_ft_wa) ? (f_mt_wd == f_ft_wa) : (smt[f_ft_wa] == f_ft_wa));
        if (f_st == S_CMP && f_hrv) assert (smt[f_hroot] == f_hroot && f_hroot != 0);
        if ((f_st == S_CMP || f_st == S_FIN) && f_L != 0) assert (smt[f_L] == f_L && {1'b0, f_L} < f_next_label);
        // R3
        if (fire && !r_last && rb == 1) begin
            assert (r_data[15:0] >= 1 && r_data[31:16] >= 1);
            assert (beat0[15:0] + r_data[15:0] <= W && beat0[31:16] + r_data[31:16] <= H);
            assert (!any_rec || beat0[31:16] >= last_ymin);
        end
        if (fire && !r_last && rb == 2) assert (r_data >= 1 && r_data <= 16);
        if (fire && r_last) begin
            assert (rb == 1);
            assert (prev[31:24] == 8'hEF && prev[23:16] == fid && prev[15:0] == 16'(nrec));
            assert (r_data[15:2] == 0 && r_data[1] == 1'b0);
        end
        // R2
        if (frame_done) begin
            assert (fr_chk < NFR);
            assert (st_overflow == exp_ovf && !st_abort);
            assert (st_labels == (exp_ovf ? 16'(MAX_LABELS - 1) : 16'(nrun)));
            if (exp_ovf) assert (st_blobs == 0 && nrec == 0);
            else begin
                assert (st_blobs == 16'(ncomp) && nrec == 8'(ncomp));
                assert (a_sum == 8'(npix) && sx_sum == sumx && sy_sum == sumy);
            end
        end
        // R4 (only without record back-pressure: an arbitrarily long r_ready = 0 delays completion)
`ifdef RREADY_ONE
        assert (since_last < `FRAME_MAX);
`endif
    end

// covers are written as assert(!c) (abc bmc3): a violation of exactly this line = cover REACHED
`ifdef COVER_OVF
    always @(posedge clk) if (init_done) assert (!(frame_done && st_overflow));   // COVER
`endif
`ifdef COVER_UNION
    always @(posedge clk) if (init_done) assert (!(frame_done && !st_overflow && st_blobs < st_labels));   // COVER
`endif
`ifdef COVER_STALL
    always @(posedge clk) if (init_done) assert (!(q_valid && !q_ready));   // COVER
`endif
    wire unused = &{1'b0, st_stall, f_level, f_hv, f_overflow, f_aborted};
endmodule
