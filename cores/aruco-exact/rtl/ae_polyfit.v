// ae_polyfit -- contour -> ArUco quad candidate filter (one per threshold window).
//
// Bit-exact port of golden/aexact/approx.py quad_from_contour(c, qp, early_exit=True)
// (= the per-contour body of OpenCV 5.1.0 aruco _findMarkerContours, approxPolyDP closed,
// isContourConvex, min corner distance).
//
// Structure
//   * receiver : point stream -> ping-pong point RAM (2 x 2^IW entries, one simple-dual-port
//                RAM, address = {side, index}). Per side a snapshot of the frame config,
//                point count, contour seq and the reject flags (size / overflow) is taken on
//                p_last, so the next contour (even of the next frame) can be received while
//                the previous one is analysed.
//   * engine   : 1 item/clock pipelined geometry pipeline. An item stream is
//                START s, [END e], points p...; per point it forms a = p-s, d = e-s and
//                  proj = a.d, cc = a x d (ay*dx-ax*dy), ra = |a|^2, seg = |d|^2 (from END),
//                  rb = |p-e|^2 = ra - 2 proj + seg,
//                  d2 = ra*seg (proj<0) | rb*seg (proj>seg) | cc^2 (else)   [DP mode]
//                and tracks the maximum d2 (first index wins, strict >). The same pipeline
//                does the farthest-point passes (d2 = ra), and, fed with injected register
//                points, the clean-up products and isContourConvex / side lengths.
//   * analyser : FSM: perimeter test -> 3 farthest-point passes -> DP slice stack (<= 10)
//                with early exit (written+stacked > 8) -> clean-up -> count==4 -> convex ->
//                corner distance -> candidate output register.
//   * fp       : one ae_fp64mul (sequential) + ae_i2d. eps = fl(n*acc), E = fl(eps^2),
//                Eh = E/2, per DP slice fl(E*seg), per clean-up step fl(Eh*L),
//                c = fl(n*corner), cd = fl(c^2), msq = fl(m*m) (exact). Every int-vs-double
//                comparison is i2d(int) vs double as unsigned 64-bit.
//
// Integer widths (CW = coordinate bits, coords < 2^CW; default 11 -> coords <= 2047):
//   DW = CW+1   signed coordinate difference, |.| <= 2^CW-1
//   PW = 2CW+2  signed product of two differences, |.| <= (2^CW-1)^2 < 2^(2CW)
//   SW = 2CW+3  signed sum/difference of two such products (proj, cc, ra, rb, sip)
//   UW = 2CW+1  magnitudes ra, rb, seg, |cc|: each <= 2(2^CW-1)^2 < 2^(2CW+1)
//               (|cc| <= |a||d| <= max(|a|^2,|d|^2))
//   QW = 2UW    d2 / dist^2 < 2^(4CW+2) = 2^46 for CW=11; must be <= 53 (i2d exact) -> CW <= 12
//   farthest-point distance = ra < 2^UW.
//
// Assumptions/contract: coordinates < 2^CW, cfg_w/cfg_h <= 2^CW, frame_end is pulsed after
// the p_last of the last contour of a frame (never inside a contour), frame_start before the
// first point of a frame (never inside a contour).
module ae_polyfit #(
    parameter        MAX_PTS = 2048,   // points per ping-pong side
    parameter        CW      = 11,     // coordinate width used internally
    parameter        WIN     = 0,      // window index (0..3) reported with candidates
    parameter        FE_LOG2 = 2       // frame_end marker FIFO depth = 2^FE_LOG2
) (
    input  wire        clk,
    input  wire        rst_n,
    // per-frame configuration, latched on frame_start
    input  wire        frame_start,
    input  wire [15:0] cfg_w,
    input  wire [15:0] cfg_h,
    input  wire [31:0] cfg_min_pix,
    input  wire [31:0] cfg_max_pix,
    input  wire [63:0] cfg_acc_rate,      // IEEE double
    input  wire [63:0] cfg_corner_rate,   // IEEE double
    input  wire [15:0] cfg_border,        // minDistanceToBorder (near_border flag only)
    // contour point stream
    input  wire        p_valid,
    output wire        p_ready,
    input  wire [15:0] p_x,
    input  wire [15:0] p_y,
    input  wire        p_last,
    input  wire        frame_end,         // pulse: all contours of the frame delivered
    // candidate stream
    output reg         c_valid,
    input  wire        c_ready,
    output reg  [15:0] c_x0, output reg [15:0] c_y0,
    output reg  [15:0] c_x1, output reg [15:0] c_y1,
    output reg  [15:0] c_x2, output reg [15:0] c_y2,
    output reg  [15:0] c_x3, output reg [15:0] c_y3,
    output reg  [15:0] c_npts,
    output reg  [15:0] c_seq,
    output reg         c_near_border,
    output wire [1:0]  c_win,
    // frame status
    output reg         frame_done,        // pulse, frame_contours/frame_ovf_points valid
    output reg  [15:0] frame_contours,    // contours of the finished frame (held)
    output reg         frame_ovf_points,  // some contour of that frame had > MAX_PTS points
    output wire [15:0] n_contours,        // contours received so far in the current frame
    output wire        ovf_points,        // sticky (current receiving frame)
    output wire        busy,
    // per-contour result (debug/verification): pulse when a contour is finished
    output reg         r_valid,
    output reg  [2:0]  r_reason,          // 0 ok, 1 size, 2 poly, 3 corner, 4 >MAX_PTS
    output reg  [15:0] r_seq,
    output reg  [23:0] r_cycles           // analyser cycles spent on that contour
);
    localparam IW = (MAX_PTS <= 2) ? 1 : $clog2(MAX_PTS);  // point index width
    localparam NW = IW + 1;                                // stored contour length (<= MAX_PTS)
    localparam DW = CW + 1;
    localparam PW = 2*CW + 2;
    localparam SW = 2*CW + 3;
    localparam UW = 2*CW + 1;
    localparam QW = 2*UW;
    localparam XW = 2*CW;                                  // RAM word {y, x}

    localparam [2:0] R_OK = 3'd0, R_SIZE = 3'd1, R_POLY = 3'd2, R_CORNER = 3'd3, R_OVF = 3'd4;

    localparam [1:0] WIN2 = WIN[1:0];
    assign c_win = WIN2;

    // =====================================================================
    // Receiver
    // =====================================================================
    reg  [15:0] rx_w, rx_h, rx_border;
    reg  [31:0] rx_min, rx_max;
    reg  [63:0] rx_acc, rx_corner;
    reg         wside;
    reg  [31:0] wcnt;                 // points of the contour being received (any length)
    reg  [15:0] rx_seq;               // contours received in current frame
    reg         rx_ovf;
    reg  [15:0] rx_total;             // contours received (all frames, wraps)
    reg  [1:0]  full;
    reg         rside;                // side the analyser works on

    // per-side snapshot
    reg  [15:0] sn_w [0:1], sn_h [0:1], sn_border [0:1], sn_seq [0:1];
    reg  [63:0] sn_acc [0:1], sn_corner [0:1];
    reg  [NW-1:0] sn_n [0:1];
    reg  [2:0]  sn_rej [0:1];         // reject reason (R_OK = analyse)

    wire        p_fire  = p_valid && p_ready;
    assign p_ready = !full[wside];
    wire        wr_en   = p_fire && (wcnt < MAX_PTS);
    wire [31:0] n_new   = wcnt + 32'd1;
    wire        last_f  = p_fire && p_last;
    wire        ovf_new = (n_new > MAX_PTS);
    // frame flag only for contours that pass the size filter (a too-long contour is rejected
    // by OpenCV anyway, so dropping its points loses nothing)
    wire        ovf_keep = last_f && ovf_new && (n_new >= rx_min) && (n_new <= rx_max);

    reg  [XW-1:0] mem [0:(2<<IW)-1];
    always @(posedge clk)
        if (wr_en) mem[{wside, wcnt[IW-1:0]}] <= {p_y[CW-1:0], p_x[CW-1:0]};

    wire        fe_hold;              // a finished frame waits for its frame_done (see below)
    reg         ana_release;          // analyser frees side rel_side (from FSM)
    reg         rel_side;

    always @(posedge clk) begin
        if (!rst_n) begin
            wside <= 1'b0; wcnt <= 32'd0; rx_seq <= 16'd0; rx_ovf <= 1'b0; rx_total <= 16'd0;
            full <= 2'b00;
            rx_w <= 16'd0; rx_h <= 16'd0; rx_border <= 16'd0; rx_min <= 32'd0; rx_max <= 32'd0;
            rx_acc <= 64'd0; rx_corner <= 64'd0;
        end else begin
            if (frame_start) begin
                rx_w <= cfg_w; rx_h <= cfg_h; rx_border <= cfg_border;
                rx_min <= cfg_min_pix; rx_max <= cfg_max_pix;
                rx_acc <= cfg_acc_rate; rx_corner <= cfg_corner_rate;
                rx_seq <= 16'd0; rx_ovf <= 1'b0;
            end
            if (p_fire) begin
                if (ovf_keep) rx_ovf <= 1'b1;
                if (p_last) begin
                    wcnt     <= 32'd0;
                    wside    <= ~wside;
                    rx_seq   <= rx_seq + 16'd1;
                    rx_total <= rx_total + 16'd1;
                end else begin
                    wcnt <= n_new;
                end
            end
            if (last_f) full[wside] <= 1'b1;
            if (ana_release) full[rel_side] <= 1'b0;
        end
    end

    always @(posedge clk) begin
        if (last_f) begin
            sn_w[wside] <= rx_w; sn_h[wside] <= rx_h; sn_border[wside] <= rx_border;
            sn_acc[wside] <= rx_acc; sn_corner[wside] <= rx_corner;
            sn_seq[wside] <= rx_seq;
            sn_n[wside]   <= n_new[NW-1:0];
            sn_rej[wside] <= ((n_new < rx_min) || (n_new > rx_max)) ? R_SIZE :
                             ovf_new ? R_OVF : R_OK;
        end
    end

    // =====================================================================
    // fp unit (shared)
    // =====================================================================
    reg         fp_go;
    reg  [63:0] fp_a, fp_b;
    wire        fp_done;
    wire [63:0] fp_y;
    wire        fp_busy_unused;
    reg         fp_pend;

    ae_fp64mul u_fp (
        .clk(clk), .rst_n(rst_n), .start(fp_go), .a(fp_a), .b(fp_b),
        .done(fp_done), .busy(fp_busy_unused), .y(fp_y)
    );

    // int -> double for fp operands (n, m, seg) and for comparisons (any int < 2^QW)
    // fp operands n, m, seg: one 2-stage pipelined converter per source register (no mux in
    // front: timing). Each result is valid 3 clocks after its source register changed:
    //   cnt   : set in A_CHK, used >= 3 clocks later (fsq_dly / corner phase)
    //   seg_r : DP kick waits for seg_vld delayed by 2; clean-up uses it after the drain
    //   m_r   : registered max(w,h) of the snapshot, constant during a contour
    reg  [15:0] m_r;
    wire [63:0] i2d_n, i2d_m, i2d_seg;
    ae_i2d #(.IW(NW), .LAT(2)) u_i2n (.clk(clk), .v(cnt),   .d(i2d_n));
    ae_i2d #(.IW(16), .LAT(2)) u_i2m (.clk(clk), .v(m_r),   .d(i2d_m));
    ae_i2d #(.IW(UW), .LAT(2)) u_i2s (.clk(clk), .v(seg_r), .d(i2d_seg));

    reg  [QW-1:0] cmp_val;
    wire [63:0]   i2c_d;
    ae_i2d #(.IW(QW), .LAT(2)) u_i2c (.clk(clk), .v(cmp_val), .d(i2c_d));   // 2-clock pipeline

    // =====================================================================
    // Engine: issue sequencers
    // =====================================================================
    localparam [1:0] K_START = 2'd0, K_END = 2'd1, K_PT = 2'd2;
    localparam [1:0] M_FAR = 2'd0, M_DP = 2'd1, M_CLEAN = 2'd2, M_CONV = 2'd3;

    reg  [1:0]    emode;
    reg  [NW-1:0] cnt;                // n of the contour being analysed
    // RAM item sequencer
    reg  [1:0]    is_st;              // 0 idle, 1 START, 2 END, 3 stream
    reg           is_hasend;
    reg  [IW-1:0] is_sidx, is_eidx, is_nidx, is_j;
    reg  [NW-1:0] is_rem;
    // injected item sequencer
    reg           inj_act;
    reg  [1:0]    inj_r;              // item within triplet (= kind)
    reg  [1:0]    inj_q;              // triplet number
    reg  [1:0]    inj_last;           // last triplet number

    // clean-up / dst registers
    // DP output: early exit at written+stacked > 9 -> at most 9 written points
    reg  [CW-1:0] dst_x [0:8];
    reg  [CW-1:0] dst_y [0:8];
    reg  [3:0]    dst_cnt;
    reg  [XW-1:0] cl_start, cl_end, cl_pt;

    function [NW-1:0] incm;           // (i+1) mod c
        input [NW-1:0] i;
        input [NW-1:0] c;
        begin
            incm = (i + 1'b1 == c) ? {NW{1'b0}} : i + 1'b1;
        end
    endfunction

    wire [NW-1:0] is_nidx_x = {1'b0, is_nidx};
    wire [NW-1:0] nidx_inc  = incm(is_nidx_x, cnt);

    // injected point select
    reg  [XW-1:0] inj_xy;
    reg  [2:0]    cv_i;
    always @* begin
        cv_i = 3'd0;
        case (inj_r)
            K_START: cv_i = {1'b0, inj_q + 2'd3};
            K_END:   cv_i = {1'b0, inj_q + 2'd2};
            default: cv_i = {1'b0, inj_q};
        endcase
        if (emode == M_CONV)
            inj_xy = {dst_y[{1'b0, cv_i}], dst_x[{1'b0, cv_i}]};
        else
            inj_xy = (inj_r == K_START) ? cl_start : (inj_r == K_END) ? cl_end : cl_pt;
    end

    // issue (cycle 0)
    reg           iss_v, iss_inj;
    reg  [1:0]    iss_k;
    reg  [IW-1:0] iss_t, raddr;
    always @* begin
        iss_v = 1'b0; iss_inj = 1'b0; iss_k = K_PT; iss_t = {IW{1'b0}}; raddr = is_nidx;
        if (inj_act) begin
            iss_v = 1'b1; iss_inj = 1'b1; iss_k = inj_r;
        end else begin
            case (is_st)
                2'd1: begin iss_v = 1'b1; iss_k = K_START; raddr = is_sidx; end
                2'd2: begin iss_v = 1'b1; iss_k = K_END;   raddr = is_eidx; end
                2'd3: begin iss_v = 1'b1; iss_k = K_PT;    raddr = is_nidx;
                            iss_t = (emode == M_FAR) ? is_j : is_nidx; end
                default: ;
            endcase
        end
    end

    reg  [XW-1:0] ram_q;
    always @(posedge clk) ram_q <= mem[{rside, raddr}];

    // =====================================================================
    // Engine pipeline
    // =====================================================================
    reg           v1, v2, v3, v4, v5, v6;
    reg  [1:0]    k1, k2, k3, k4, k5, k6;
    reg  [IW-1:0] t1, t2, t3, t4, t5, t6;
    reg           i1;
    reg  [XW-1:0] xy1;
    reg  [CW-1:0] sx, sy;             // START point
    reg  signed [DW-1:0] dxr, dyr;    // END - START
    reg  signed [DW-1:0] ax2, ay2;
    reg  signed [PW-1:0] m_axdx, m_aydy, m_aydx, m_axdy, m_axax, m_ayay;
    reg  signed [SW-1:0] proj4, cc4, ra4;
    reg  [UW-1:0] seg_r;
    reg  [UW-1:0] opa5, opb5;
    reg  [QW-1:0] prod6;
    reg  [QW-1:0] pp_lo, pp_hi;       // opa[17:0]*opb, opa[UW-1:18]*opb (not shifted)
    reg           v7;
    reg  [1:0]    k7;
    reg  [IW-1:0] t7;
    reg  [QW-1:0] mx;
    reg  [IW-1:0] best;
    reg  [QW-1:0] dist2_r;
    reg           sip_neg;
    reg  [UW-1:0] minside;
    reg  [1:0]    orient;
    reg           seg_vld;
    reg           eng_clr;            // pulse from FSM: mx<=0, seg_vld<=0, minside/orient init

    wire [XW-1:0] d1 = i1 ? xy1 : ram_q;
    wire [CW-1:0] x1 = d1[CW-1:0];
    wire [CW-1:0] y1 = d1[XW-1:CW];
    wire signed [DW-1:0] ax1 = $signed({1'b0, x1}) - $signed({1'b0, sx});
    wire signed [DW-1:0] ay1 = $signed({1'b0, y1}) - $signed({1'b0, sy});

    // S4 combinational
    wire signed [SW-1:0] seg_s  = $signed({{(SW-UW){1'b0}}, seg_r});
    wire signed [SW-1:0] rb4    = ra4 - (proj4 <<< 1) + seg_s;
    wire signed [SW-1:0] ccabs  = cc4[SW-1] ? -cc4 : cc4;
    wire                 pneg   = proj4[SW-1];
    wire                 pgt    = proj4 > seg_s;
    wire signed [SW-1:0] sip4   = proj4 - ra4;

    always @(posedge clk) begin
        if (!rst_n) begin
            v1 <= 1'b0; v2 <= 1'b0; v3 <= 1'b0; v4 <= 1'b0; v5 <= 1'b0; v6 <= 1'b0; v7 <= 1'b0;
        end else begin
            v1 <= iss_v; v2 <= v1; v3 <= v2; v4 <= v3; v5 <= v4; v6 <= v5; v7 <= v6;
        end
        // S0 -> S1
        k1 <= iss_k; t1 <= iss_t; i1 <= iss_inj; xy1 <= inj_xy;
        // S1 -> S2
        if (v1 && k1 == K_START) begin sx <= x1; sy <= y1; end
        if (v1 && k1 == K_END)   begin dxr <= ax1; dyr <= ay1; end
        ax2 <= ax1; ay2 <= ay1; k2 <= k1; t2 <= t1;
        // S2 -> S3 : six DW x DW signed products
        m_axdx <= ax2 * dxr;
        m_aydy <= ay2 * dyr;
        m_aydx <= ay2 * dxr;
        m_axdy <= ax2 * dyr;
        m_axax <= ax2 * ax2;
        m_ayay <= ay2 * ay2;
        k3 <= k2; t3 <= t2;
        // S3 -> S4
        proj4 <= {m_axdx[PW-1], m_axdx} + {m_aydy[PW-1], m_aydy};
        cc4   <= {m_aydx[PW-1], m_aydx} - {m_axdy[PW-1], m_axdy};
        ra4   <= {m_axax[PW-1], m_axax} + {m_ayay[PW-1], m_ayay};
        k4 <= k3; t4 <= t3;
        // S4 -> S5 : operand select
        case (emode)
            M_FAR: begin opa5 <= ra4[UW-1:0]; opb5 <= {{(UW-1){1'b0}}, 1'b1}; end
            M_DP: begin
                if (pneg) begin
                    opa5 <= ra4[UW-1:0]; opb5 <= seg_r;
                end else if (pgt) begin
                    opa5 <= rb4[UW-1:0]; opb5 <= seg_r;
                end else begin
                    opa5 <= ccabs[UW-1:0]; opb5 <= ccabs[UW-1:0];
                end
            end
            default: begin opa5 <= ccabs[UW-1:0]; opb5 <= ccabs[UW-1:0]; end
        endcase
        k5 <= k4; t5 <= t4;
        // S5 -> S6 : UW x UW unsigned product
        // S5 -> S6 -> S7 : UW x UW unsigned product in two stages (timing)
        pp_lo <= {{(QW-18){1'b0}}, opa5[17:0]} * {{(QW-UW){1'b0}}, opb5};        // < 2^(18+UW)
        pp_hi <= {{(QW-UW+18){1'b0}}, opa5[UW-1:18]} * {{(QW-UW){1'b0}}, opb5};  // < 2^(2UW-18)
        k6 <= k5; t6 <= t5;
        prod6 <= pp_lo + (pp_hi << 18);
        k7 <= k6; t7 <= t6;

        // ---- side results ----
        if (eng_clr) begin
            mx <= {QW{1'b0}};
            seg_vld <= 1'b0;
            minside <= {UW{1'b1}};
            orient <= 2'd0;
        end else begin
            if (v4 && k4 == K_END) begin
                seg_r <= ra4[UW-1:0];
                seg_vld <= 1'b1;
                if (emode == M_CONV && ra4[UW-1:0] < minside) minside <= ra4[UW-1:0];
            end
            if (v4 && k4 == K_PT) begin
                if (emode == M_CLEAN) sip_neg <= sip4[SW-1];
                if (emode == M_CONV)
                    orient <= orient | (cc4[SW-1] ? 2'd1 : (cc4 != {SW{1'b0}}) ? 2'd2 : 2'd3);
            end
            if (v7 && k7 == K_PT) begin
                if (emode == M_CLEAN) dist2_r <= prod6;
                else if (prod6 > mx) begin mx <= prod6; best <= t7; end
            end
        end
        if (best_clr) best <= {IW{1'b0}};
    end

    wire pipe_empty = !(iss_v | v1 | v2 | v3 | v4 | v5 | v6 | v7);

    // =====================================================================
    // fp background sequencer: eps = fl(n*acc), E = fl(eps*eps), Eh = E/2
    // =====================================================================
    reg  [2:0]  fsq;                  // 0 idle 1 go-eps 2 wait 3 go-E 4 wait 5 done
    reg  [63:0] eps_r, E_r, Eh_r;
    reg         best_clr;
    reg  [1:0]  fsq_dly;

    // =====================================================================
    // Analyser FSM
    // =====================================================================
    localparam [5:0]
        A_IDLE = 6'd0,  A_CHK = 6'd1,  A_FAR_GO = 6'd2, A_FAR_RUN = 6'd3, A_FAR_END = 6'd4,
        A_FAR_LE = 6'd5, A_DP_POP = 6'd6, A_DP_RUN = 6'd7, A_DP_LE = 6'd8,
        A_CL_INIT = 6'd9, A_CL_ITER = 6'd10, A_CL_GO = 6'd11, A_CL_WAIT = 6'd12,
        A_CL_FP = 6'd13, A_CL_DEC = 6'd14, A_CL_NO = 6'd15, A_CL_END = 6'd16,
        A_CV_GO = 6'd17, A_CV_WAIT = 6'd18, A_CN_1 = 6'd19, A_CN_1W = 6'd20,
        A_CN_2W = 6'd21, A_CN_3W = 6'd22, A_CN_DEC = 6'd24,
        A_OUT = 6'd25, A_FIN = 6'd26, A_CMP1 = 6'd27, A_CMP2 = 6'd28,
        A_CMP1B = 6'd29, A_DP_SET = 6'd30;

    reg  [5:0]    st, ret_st;
    reg  [1:0]    pass;
    reg  [IW-1:0] fst;                // start index of the current farthest pass
    reg  [IW-1:0] s3;                 // start index of pass 3
    reg  [63:0]   cmp_ref;
    reg           cmp_le, cmp_lt;
    // DP stack
    // stack: before a pop written+stacked <= 9, so after the pop+2 pushes <= 10 entries
    reg  [IW-1:0] stk0 [0:10];
    reg  [IW-1:0] stk1 [0:10];
    reg  [3:0]    sp;
    reg  [IW-1:0] cs0, cs1;
    reg  [NW-1:0] crem;
    reg           fp_kicked;
    // clean-up
    reg  [3:0]    cl_cnt, cl_newc, cl_i;
    reg  [3:0]    cl_pos, cl_wpos;
    // corner
    reg  [63:0]   cn_cd, cn_msq;
    reg  [2:0]    reason;
    reg  [23:0]   cyc;

    wire [15:0] a_w      = sn_w[rside];
    wire [15:0] a_h      = sn_h[rside];
    wire [15:0] a_m      = (a_w > a_h) ? a_w : a_h;
    reg  [1:0] seg_vld_d;             // seg_vld delayed (i2d(seg_r) latency); cleared with eng_clr
    always @(posedge clk) begin
        seg_vld_d <= eng_clr ? 2'b00 : {seg_vld_d[0], seg_vld};
        m_r <= a_m;
    end

    wire [15:0] a_border = sn_border[rside];

    function [3:0] inc8;              // (i+1) mod c, c <= 9
        input [3:0] i;
        input [3:0] c;
        begin
            inc8 = (i + 4'd1 == c) ? 4'd0 : i + 4'd1;
        end
    endfunction


    // stack pop / slice length
    wire [IW-1:0] pop0 = stk0[sp - 4'd1];
    wire [IW-1:0] pop1 = stk1[sp - 4'd1];
    // slice arithmetic from the registered popped slice (cs0, cs1): A_DP_SET
    wire [NW-1:0] pop0x = {1'b0, cs0};
    wire [NW-1:0] pop1x = {1'b0, cs1};
    wire [NW-1:0] pop0_inc = incm(pop0x, cnt);
    wire [NW-1:0] fst_inc  = incm({1'b0, fst}, cnt);
    wire [NW-1:0] pop_rem = (pop1x > pop0x) ? (pop1x - pop0x - 1'b1) : (pop1x + cnt - pop0x - 1'b1);
    // farthest-pass next start = (fst + best) mod cnt
    wire [NW:0]   fsum  = {2'b0, fst} + {2'b0, best};
    wire [NW-1:0] fnext = (fsum >= {1'b0, cnt}) ? (fsum[NW-1:0] - cnt) : fsum[NW-1:0];

    // near border
    reg nb;
    // per-contour registered near-border limits (set in A_CHK; timing)
    reg  [15:0]        nb_d;
    reg  signed [17:0] nb_xl, nb_yl;
    always @(posedge clk) begin
        nb_d  <= a_border;
        nb_xl <= $signed({2'b00, a_w}) - $signed({2'b00, a_border});
        nb_yl <= $signed({2'b00, a_h}) - $signed({2'b00, a_border});
    end
    integer q;
    always @* begin
        nb = 1'b0;
        for (q = 0; q < 4; q = q + 1) begin
            // x < d  or  x > W-1-d  <=>  x + d >= W  <=>  x >= W - d (signed, 18 bit)
            if ({{(16-CW){1'b0}}, dst_x[q]} < nb_d || {{(16-CW){1'b0}}, dst_y[q]} < nb_d) nb = 1'b1;
            if ($signed({{(18-CW){1'b0}}, dst_x[q]}) >= nb_xl) nb = 1'b1;
            if ($signed({{(18-CW){1'b0}}, dst_y[q]}) >= nb_yl) nb = 1'b1;
        end
    end

    // near_border registered (timing): dst[0..3] are final >= 40 clocks before A_OUT
    reg nb_r;
    always @(posedge clk) nb_r <= nb;

    always @(posedge clk) begin
        if (!rst_n) begin
            st <= A_IDLE; ret_st <= A_IDLE; rside <= 1'b0; ana_release <= 1'b0;
            is_st <= 2'd0; inj_act <= 1'b0; eng_clr <= 1'b0;
            fsq <= 3'd0; best_clr <= 1'b0; fp_go <= 1'b0; fp_pend <= 1'b0;
            c_valid <= 1'b0; r_valid <= 1'b0; sp <= 4'd0; dst_cnt <= 4'd0;
            cyc <= 24'd0; emode <= M_FAR;
        end else begin
            ana_release <= 1'b0;
            eng_clr     <= 1'b0;
            fp_go       <= 1'b0;
            best_clr    <= 1'b0;
            r_valid     <= 1'b0;
            if (c_valid && c_ready) c_valid <= 1'b0;
            if (fp_done) fp_pend <= 1'b0;
            if (st != A_IDLE) cyc <= cyc + 24'd1;

            // ---------------- RAM issue sequencer ----------------
            case (is_st)
                2'd1: is_st <= is_hasend ? 2'd2 : (is_rem != {NW{1'b0}}) ? 2'd3 : 2'd0;
                2'd2: is_st <= (is_rem != {NW{1'b0}}) ? 2'd3 : 2'd0;
                2'd3: begin
                    is_nidx <= nidx_inc[IW-1:0];
                    is_j    <= is_j + 1'b1;
                    is_rem  <= is_rem - 1'b1;
                    if (is_rem == {{(NW-1){1'b0}}, 1'b1}) is_st <= 2'd0;
                end
                default: ;
            endcase
            // ---------------- injection sequencer ----------------
            if (inj_act) begin
                if (inj_r == K_PT) begin
                    inj_r <= K_START;
                    inj_q <= inj_q + 2'd1;
                    if (inj_q == inj_last) inj_act <= 1'b0;
                end else begin
                    inj_r <= inj_r + 2'd1;
                end
            end

            // ---------------- fp background sequencer ----------------
            case (fsq)
                3'd1: if (fsq_dly == 2'd0) begin
                          fp_go <= 1'b1; fp_pend <= 1'b1; fp_a <= i2d_n; fp_b <= sn_acc[rside]; fsq <= 3'd2;
                      end else fsq_dly <= fsq_dly - 2'd1;
                3'd2: if (fp_done) begin eps_r <= fp_y; fsq <= 3'd3; end
                3'd3: begin fp_go <= 1'b1; fp_pend <= 1'b1; fp_a <= eps_r; fp_b <= eps_r; fsq <= 3'd4; end
                3'd4: if (fp_done) begin
                          E_r  <= fp_y;
                          Eh_r <= (fp_y == 64'd0) ? 64'd0 : fp_y - (64'd1 << 52);
                          fsq  <= 3'd5;
                      end
                default: ;
            endcase

            // ---------------- main FSM ----------------
            case (st)
            A_IDLE: begin
                cyc <= 24'd0;
                if (full[rside]) st <= A_CHK;
            end
            A_CHK: begin
                cnt <= sn_n[rside];
                if (sn_rej[rside] != R_OK) begin
                    reason <= sn_rej[rside];
                    st <= A_FIN;
                end else begin
                    fst <= {IW{1'b0}};
                    best_clr <= 1'b1;           // rs_start = 0
                    pass <= 2'd0;
                    fsq <= 3'd1;
                    fsq_dly <= 2'd2;            // i2d(cnt) latency
                    emode <= M_FAR;
                    st <= A_FAR_GO;
                end
            end
            A_FAR_GO: begin
                eng_clr   <= 1'b1;
                is_st     <= 2'd1;
                is_hasend <= 1'b0;
                is_sidx   <= fst;
                is_nidx   <= fst_inc[IW-1:0];
                is_rem    <= cnt - 1'b1;
                is_j      <= {{(IW-1){1'b0}}, 1'b1};
                st <= A_FAR_RUN;
            end
            A_FAR_RUN: begin
                if (pipe_empty && is_st == 2'd0) begin
                    fst  <= fnext[IW-1:0];
                    pass <= pass + 2'd1;
                    if (pass == 2'd2) begin
                        s3 <= fst;
                        st <= A_FAR_END;
                    end else begin
                        st <= A_FAR_GO;
                    end
                end
            end
            A_FAR_END: begin
                // fst now = far = (s3 + rs_start) mod n ; mx = max_dist of pass 3
                if (fsq == 3'd5) begin
                    cmp_val <= mx;
                    cmp_ref <= E_r;
                    ret_st  <= A_FAR_LE;
                    st      <= A_CMP1;
                end
            end
            A_FAR_LE: begin
                if (cmp_le) begin
                    reason <= R_POLY;           // single point
                    st <= A_FIN;
                end else begin
                    stk0[0] <= fst; stk1[0] <= s3;    // right slice (far, start)
                    stk0[1] <= s3;  stk1[1] <= fst;   // slice (start, far)
                    sp <= 4'd2;
                    dst_cnt <= 4'd0;
                    emode <= M_DP;
                    st <= A_DP_POP;
                end
            end
            A_DP_POP: begin
                if (sp == 4'd0) begin
                    st <= A_CL_INIT;
                end else if (({1'b0, dst_cnt} + {1'b0, sp}) > 5'd9) begin
                    // early exit: clean-up keeps >= floor(cnt/2) points, so > 9 never gives 4
                    reason <= R_POLY;
                    st <= A_FIN;
                end else begin
                    cs0 <= pop0; cs1 <= pop1;
                    sp <= sp - 4'd1;
                    st <= A_DP_SET;
                end
            end
            A_DP_SET: begin
                crem <= pop_rem;
                eng_clr <= 1'b1;
                fp_kicked <= 1'b0;
                is_st <= 2'd1; is_hasend <= 1'b1;
                is_sidx <= cs0; is_eidx <= cs1;
                is_nidx <= pop0_inc[IW-1:0];
                is_rem <= pop_rem;
                st <= A_DP_RUN;
            end
            A_DP_RUN: begin
                if (seg_vld_d[1] && !eng_clr && crem != {NW{1'b0}} && !fp_kicked) begin
                    fp_go <= 1'b1; fp_pend <= 1'b1; fp_kicked <= 1'b1;
                    fp_a <= E_r; fp_b <= i2d_seg;
                end
                if (pipe_empty && is_st == 2'd0 && !eng_clr) begin
                    if (crem == {NW{1'b0}}) begin
                        dst_x[dst_cnt] <= sx; dst_y[dst_cnt] <= sy;
                        dst_cnt <= dst_cnt + 4'd1;
                        st <= A_DP_POP;
                    end else if (fp_kicked && !fp_pend) begin
                        cmp_val <= mx;
                        cmp_ref <= fp_y;
                        ret_st  <= A_DP_LE;
                        st      <= A_CMP1;
                    end
                end
            end
            A_DP_LE: begin
                if (cmp_le) begin
                    dst_x[dst_cnt] <= sx; dst_y[dst_cnt] <= sy;
                    dst_cnt <= dst_cnt + 4'd1;
                end else begin
                    stk0[sp] <= best;       stk1[sp] <= cs1;
                    stk0[sp + 4'd1] <= cs0; stk1[sp + 4'd1] <= best;
                    sp <= sp + 4'd2;
                end
                st <= A_DP_POP;
            end
            // ---------------- clean-up (approxPolyDP last stage) ----------------
            A_CL_INIT: begin
                if (dst_cnt < 4'd4) begin        // clean-up only removes points
                    reason <= R_POLY;
                    st <= A_FIN;
                end else begin
                    cl_cnt  <= dst_cnt;
                    cl_newc <= dst_cnt;
                    cl_start <= {dst_y[dst_cnt - 4'd1], dst_x[dst_cnt - 4'd1]};
                    cl_pt    <= {dst_y[0], dst_x[0]};
                    cl_pos  <= 4'd1;
                    cl_wpos <= 4'd0;
                    cl_i    <= 4'd0;
                    emode   <= M_CLEAN;
                    st <= A_CL_ITER;
                end
            end
            A_CL_ITER: begin
                if (cl_i < cl_cnt && cl_newc > 4'd2) begin
                    cl_end <= {dst_y[cl_pos], dst_x[cl_pos]};
                    cl_pos <= inc8(cl_pos, cl_cnt);
                    st <= A_CL_GO;
                end else begin
                    st <= A_CL_END;
                end
            end
            A_CL_GO: begin
                inj_act <= 1'b1; inj_r <= K_START; inj_q <= 2'd0; inj_last <= 2'd0;
                st <= A_CL_WAIT;
            end
            A_CL_WAIT: begin
                if (pipe_empty && !inj_act) begin
                    if (dxr != {DW{1'b0}} && dyr != {DW{1'b0}} && !sip_neg) begin
                        fp_go <= 1'b1; fp_pend <= 1'b1;
                        fp_a <= Eh_r; fp_b <= i2d_seg;
                        st <= A_CL_FP;
                    end else begin
                        st <= A_CL_NO;
                    end
                end
            end
            A_CL_FP: begin
                if (!fp_pend && !fp_go) begin
                    cmp_val <= dist2_r;
                    cmp_ref <= fp_y;
                    ret_st  <= A_CL_DEC;
                    st      <= A_CMP1;
                end
            end
            A_CL_DEC: begin
                if (cmp_le) begin
                    // remove pt: dst[wpos] = start = end; pt = dst[pos] (after the write)
                    cl_newc <= cl_newc - 4'd1;
                    dst_x[cl_wpos] <= cl_end[CW-1:0]; dst_y[cl_wpos] <= cl_end[XW-1:CW];
                    cl_start <= cl_end;
                    cl_wpos <= inc8(cl_wpos, cl_cnt);
                    cl_pt <= (cl_wpos == cl_pos) ? cl_end : {dst_y[cl_pos], dst_x[cl_pos]};
                    cl_pos <= inc8(cl_pos, cl_cnt);
                    cl_i <= cl_i + 4'd2;
                    st <= A_CL_ITER;
                end else begin
                    st <= A_CL_NO;
                end
            end
            A_CL_NO: begin
                dst_x[cl_wpos] <= cl_pt[CW-1:0]; dst_y[cl_wpos] <= cl_pt[XW-1:CW];
                cl_start <= cl_pt;
                cl_wpos <= inc8(cl_wpos, cl_cnt);
                cl_pt <= cl_end;
                cl_i <= cl_i + 4'd1;
                st <= A_CL_ITER;
            end
            A_CL_END: begin
                if (cl_newc != 4'd4) begin
                    reason <= R_POLY;
                    st <= A_FIN;
                end else begin
                    st <= A_CV_GO;
                end
            end
            // ---------------- isContourConvex + side lengths ----------------
            A_CV_GO: begin
                emode <= M_CONV;
                eng_clr <= 1'b1;
                inj_act <= 1'b1; inj_r <= K_START; inj_q <= 2'd0; inj_last <= 2'd3;
                st <= A_CV_WAIT;
            end
            A_CV_WAIT: begin
                if (pipe_empty && !inj_act && !eng_clr) begin
                    if (orient == 2'd3) begin
                        reason <= R_POLY;
                        st <= A_FIN;
                    end else begin
                        st <= A_CN_1;
                    end
                end
            end
            // ---------------- min corner distance ----------------
            A_CN_1: begin                       // c = fl(n * corner_rate)
                fp_go <= 1'b1; fp_pend <= 1'b1;
                fp_a <= i2d_n; fp_b <= sn_corner[rside];
                st <= A_CN_1W;
            end
            A_CN_1W: begin                      // cd = fl(c * c)
                if (!fp_pend && !fp_go) begin
                    fp_go <= 1'b1; fp_pend <= 1'b1;
                    fp_a <= fp_y; fp_b <= fp_y;
                    st <= A_CN_2W;
                end
            end
            A_CN_2W: begin                      // msq = fl(m * m)  (exact)
                if (!fp_pend && !fp_go) begin
                    cn_cd <= fp_y;
                    fp_go <= 1'b1; fp_pend <= 1'b1;
                    fp_a <= i2d_m; fp_b <= i2d_m;
                    st <= A_CN_3W;
                end
            end
            A_CN_3W: begin
                if (!fp_pend && !fp_go) begin
                    cn_msq  <= fp_y;
                    cmp_val <= {{(QW-UW){1'b0}}, minside};
                    cmp_ref <= cn_cd;
                    ret_st  <= A_CN_DEC;
                    st      <= A_CMP1;
                end
            end
            A_CN_DEC: begin
                // min(m*m, sides) < cd  <=>  i2d(minside) < cd  or  fl(m*m) < cd
                if (cmp_lt || cn_msq < cn_cd) begin
                    reason <= R_CORNER;
                    st <= A_FIN;
                end else begin
                    reason <= R_OK;
                    st <= A_OUT;
                end
            end
            A_OUT: begin
                if (!c_valid && !fe_hold) begin
                    c_valid <= 1'b1;
                    c_x0 <= {{(16-CW){1'b0}}, dst_x[0]}; c_y0 <= {{(16-CW){1'b0}}, dst_y[0]};
                    c_x1 <= {{(16-CW){1'b0}}, dst_x[1]}; c_y1 <= {{(16-CW){1'b0}}, dst_y[1]};
                    c_x2 <= {{(16-CW){1'b0}}, dst_x[2]}; c_y2 <= {{(16-CW){1'b0}}, dst_y[2]};
                    c_x3 <= {{(16-CW){1'b0}}, dst_x[3]}; c_y3 <= {{(16-CW){1'b0}}, dst_y[3]};
                    c_npts <= {{(16-NW){1'b0}}, cnt};
                    c_seq <= sn_seq[rside];
                    c_near_border <= nb_r;
                    st <= A_FIN;
                end
            end
            A_FIN: begin
                if (!fe_hold) begin
                    ana_release <= 1'b1;
                    rel_side <= rside;
                    rside <= ~rside;
                    r_valid <= 1'b1;
                    r_reason <= reason;
                    r_seq <= sn_seq[rside];
                    r_cycles <= cyc;
                    st <= A_IDLE;
                end
            end
            // ---------------- shared int-vs-double compare ----------------
            A_CMP1:  st <= A_CMP1B;            // i2d(cmp_val): 2-stage pipeline
            A_CMP1B: st <= A_CMP2;
            A_CMP2: begin
                cmp_le <= (i2c_d <= cmp_ref);
                cmp_lt <= (i2c_d <  cmp_ref);
                st <= ret_st;
            end
            default: st <= A_IDLE;
            endcase
        end
    end

    // =====================================================================
    // frame_end markers -> frame_done
    // =====================================================================
    localparam FD = 1 << FE_LOG2;
    localparam [FE_LOG2:0] FD_N = FD;
    reg  [15:0] fin_total;
    reg  [15:0] fe_mark [0:FD-1];
    reg  [15:0] fe_cnt  [0:FD-1];
    reg         fe_ovf  [0:FD-1];
    reg  [FE_LOG2-1:0] fe_wp, fe_rp;
    reg  [FE_LOG2:0]   fe_n;
    wire fe_push = frame_end;
    // fe_hold: the oldest pending frame is complete (fin_total reached its mark). The analyser
    // must not finish (or output) a contour of a later frame until frame_done was sent, else
    // fin_total would run past the mark (bug found by polyfit-test seed 5: deadlock).
    assign fe_hold = (fe_n != 0) && (fe_mark[fe_rp] == fin_total);
    wire fe_pop  = fe_hold && !c_valid;

    always @(posedge clk) begin
        if (!rst_n) begin
            fin_total <= 16'd0; fe_wp <= {FE_LOG2{1'b0}}; fe_rp <= {FE_LOG2{1'b0}};
            fe_n <= {(FE_LOG2+1){1'b0}}; frame_done <= 1'b0;
            frame_contours <= 16'd0; frame_ovf_points <= 1'b0;
        end else begin
            frame_done <= 1'b0;
            if (st == A_FIN && !fe_hold) fin_total <= fin_total + 16'd1;
            if (fe_push) begin
                fe_mark[fe_wp] <= rx_total + {15'd0, last_f};
                fe_cnt[fe_wp]  <= rx_seq + {15'd0, last_f};
                fe_ovf[fe_wp]  <= rx_ovf | ovf_keep;
                fe_wp <= fe_wp + 1'b1;
            end
            if (fe_pop) begin
                frame_done <= 1'b1;
                frame_contours <= fe_cnt[fe_rp];
                frame_ovf_points <= fe_ovf[fe_rp];
                fe_rp <= fe_rp + 1'b1;
            end
            fe_n <= fe_n + {{FE_LOG2{1'b0}}, fe_push} - {{FE_LOG2{1'b0}}, fe_pop};
        end
    end

    assign n_contours = rx_seq;
    assign ovf_points = rx_ovf;
    assign busy = (wcnt != 32'd0) || (full != 2'b00) || (st != A_IDLE) || c_valid || (fe_n != 0);

`ifndef SYNTHESIS
    always @(posedge clk) if (rst_n) begin
        if (fe_push && fe_n == FD_N && !fe_pop) $display("ERROR: ae_polyfit: frame_end FIFO overflow");
        if (st == A_DP_LE && !cmp_le && sp > 4'd9) $display("ERROR: ae_polyfit: DP stack overflow");
    end
`endif

    // Upper coordinate bits are ignored by contract (coords < 2^CW); fp busy is redundant
    // with done/fp_pend. Unused by design:
    /* verilator lint_off UNUSEDSIGNAL */
    wire unused_ok = &{1'b0, p_x[15:CW], p_y[15:CW], fp_busy_unused, n_new[31:NW],
                       nidx_inc[NW-1], pop0_inc[NW-1], fst_inc[NW-1], fnext[NW-1], rb4[SW-1:UW], ccabs[SW-1:UW]};
    /* verilator lint_on UNUSEDSIGNAL */
endmodule
