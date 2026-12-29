// frame_guard -- input framing checker (docs/spec.md §3.1; Python model:
// golden/isp_ref.py::guard_stream).
//
// States
//   IDLE   : waiting for SOF.  Beats are accepted only when the pipeline is
//            empty and enable=1.  SOF starts a frame (start pulse = shadow
//            latch strobe, FRAMES_IN++).  A non-SOF beat -> missing_sof, DROP.
//   ACTIVE : x/y counters vs WIDTH/HEIGHT (latched at the start).  Errors:
//            SOF beat -> mid_sof (the beat is *held*); EOL at x != W-1 ->
//            early_eol; no EOL at x == W-1 -> late_eol (beat discarded).
//            The frame is aborted (abort pulse, FRAMES_DROPPED++) -> FILL.
//   FILL   : emit zero pixels with drop=1 (one per ce, s_ready=0) for the
//            remaining positions of the frame, then HOLD (mid_sof) or DROP.
//   HOLD   : held SOF beat starts the next frame once the pipeline is empty
//            and enable=1.
//   DROP   : discard beats until an SOF beat (accepted when the pipeline is
//            empty and enable=1), which starts a frame.
// All state changes happen on ce.  The output beat register advances on ce.
module frame_guard #(
    parameter MAX_W = 2048,
    parameter MAX_H = 2048
) (
    input  logic        clk,
    input  logic        rst,            // datapath reset
    input  logic        sticky_rst,     // resets the sticky error bits (hard reset only)
    input  logic        ce,
    input  logic        enable,
    input  logic        pipe_empty,
    input  logic [11:0] cfg_width,      // live register values, latched at start
    input  logic [11:0] cfg_height,
    // input stream
    input  logic        s_valid,
    input  logic [11:0] s_data,
    input  logic        s_sof,
    input  logic        s_eol,
    output logic        s_ready,
    // pixel stream into the datapath
    output logic        emit,           // a pixel is loaded into the o_* register this cycle
    output logic        o_valid,
    output logic [11:0] o_data,
    output logic        o_drop,
    output logic        o_xodd,
    output logic        o_yodd,
    // events / status
    output logic        start,          // frame start (shadow latch strobe)
    output logic        abort,          // frame aborted
    output logic [3:0]  err,            // one-hot error event {mid_sof, missing_sof, late_eol, early_eol}
    output logic [3:0]  err_sticky,     // sticky error bits
    input  logic [3:0]  err_clr,        // W1C
    output logic        in_frame
);
    localparam XW = (MAX_W > 2) ? $clog2(MAX_W) : 1;
    localparam YW = (MAX_H > 2) ? $clog2(MAX_H) : 1;

    localparam [2:0] S_IDLE = 3'd0, S_ACTIVE = 3'd1, S_FILL = 3'd2, S_HOLD = 3'd3, S_DROP = 3'd4;

    logic [2:0]    state;
    logic [XW-1:0] x;
    logic [YW-1:0] y;
    logic [11:0]   wm1, hm1;           // W-1, H-1 of the current frame
    logic          hold_after;         // FILL ends in HOLD (mid_sof) instead of DROP
    logic [11:0]   hold_data;

    logic          x_last, y_last;
    assign x_last = ({{(12-XW){1'b0}}, x} == wm1);
    assign y_last = ({{(12-YW){1'b0}}, y} == hm1);

    logic can_start;
    assign can_start = enable & pipe_empty;

    // run = ce outside reset: no beat is accepted and no event is raised while
    // the datapath reset (soft_reset stretch) is active (formal finding, bug_log).
    logic run;
    assign run = ce & ~rst;

    // Frame size actually used: WIDTH/HEIGHT clamped to 2..MAX (out-of-range
    // register values would otherwise wrap the counters and hang FILL).
    localparam [11:0] MAXW12 = MAX_W;
    localparam [11:0] MAXH12 = MAX_H;
    logic [11:0] w_c, h_c;
    assign w_c = (cfg_width  < 12'd2) ? 12'd2 : (cfg_width  > MAXW12) ? MAXW12 : cfg_width;
    assign h_c = (cfg_height < 12'd2) ? 12'd2 : (cfg_height > MAXH12) ? MAXH12 : cfg_height;

    always_comb begin
        case (state)
            S_ACTIVE:       s_ready = run;
            S_IDLE, S_DROP: s_ready = run & can_start;
            default:        s_ready = 1'b0;
        endcase
    end

    logic acc;
    assign acc = s_valid & s_ready;

    // combinational event decode
    logic ev_start_in, ev_start_hold, ev_missing, ev_mid, ev_early, ev_late, ev_pix, ev_fill;
    always_comb begin
        ev_start_in   = 1'b0;
        ev_start_hold = 1'b0;
        ev_missing    = 1'b0;
        ev_mid        = 1'b0;
        ev_early      = 1'b0;
        ev_late       = 1'b0;
        ev_pix        = 1'b0;
        ev_fill       = 1'b0;
        case (state)
            S_IDLE, S_DROP: if (acc) begin
                if (s_sof)                ev_start_in = 1'b1;
                else if (state == S_IDLE) ev_missing  = 1'b1;
            end
            S_HOLD: if (run && can_start) ev_start_hold = 1'b1;
            S_ACTIVE: if (acc) begin
                if (s_sof)                ev_mid   = 1'b1;
                else if (s_eol && !x_last) ev_early = 1'b1;
                else if (!s_eol && x_last) ev_late  = 1'b1;
                else                      ev_pix   = 1'b1;
            end
            S_FILL: if (run) ev_fill = 1'b1;
            // verilator coverage_off
            default: ;                     // unreachable (states 5..7)
            // verilator coverage_on
        endcase
    end

    assign start  = ev_start_in | ev_start_hold;
    assign abort  = ev_mid | ev_early | ev_late;
    assign err    = {ev_mid, ev_missing, ev_late, ev_early};
    assign emit   = start | ev_pix | ev_fill;
    assign in_frame = (state == S_ACTIVE) || (state == S_FILL) || (state == S_HOLD);

    always_ff @(posedge clk) begin
        if (rst) begin
            state      <= S_IDLE;
            x          <= '0;
            y          <= '0;
            wm1        <= 12'd1;
            hm1        <= 12'd1;
            hold_after <= 1'b0;
            o_valid    <= 1'b0;
            o_drop     <= 1'b0;
        end else begin
            if (ce) o_valid <= emit;
            if (start) begin
                wm1    <= w_c - 12'd1;
                hm1    <= h_c - 12'd1;
                o_drop <= 1'b0;
                // pixel (0,0) is emitted now; next position is (1,0) (W >= 2)
                x      <= {{(XW-1){1'b0}}, 1'b1};
                y      <= '0;
                state  <= S_ACTIVE;
            end else if (ev_pix || ev_fill) begin
                o_drop <= ev_fill;
                if (x_last) begin
                    x <= '0;
                    y <= y + 1'b1;
                end else begin
                    x <= x + 1'b1;
                end
                if (x_last && y_last) begin
                    y     <= '0;
                    state <= ev_fill ? (hold_after ? S_HOLD : S_DROP) : S_IDLE;
                end
            end else if (abort) begin
                state      <= S_FILL;
                hold_after <= ev_mid;
            end else if (ev_missing) begin
                state <= S_DROP;
            end
        end
    end

    always_ff @(posedge clk) begin
        if (sticky_rst) err_sticky <= 4'd0;
        else            err_sticky <= (err_sticky & ~err_clr) | err;
    end

    // data path registers (no reset)
    always_ff @(posedge clk) begin
        if (ev_mid) hold_data <= s_data;
        if (emit) begin
            o_data <= ev_fill ? 12'd0 : (ev_start_hold ? hold_data : s_data);
            o_xodd <= start ? 1'b0 : x[0];
            o_yodd <= start ? 1'b0 : y[0];
        end
    end

`ifndef SYNTHESIS
    // (no $onehot0 on a concatenation: Icarus 12 evaluates it wrongly)
    logic [7:0] sim_ev;
    assign sim_ev = {ev_start_in, ev_start_hold, ev_missing, ev_mid, ev_early, ev_late, ev_pix, ev_fill};
    always_ff @(posedge clk) if (!rst) begin
        assert ((sim_ev & (sim_ev - 8'd1)) == 8'd0);
        assert (!(emit && !ce));
    end
`endif

`ifdef FORMAL
    // ---------------------------------------------------------------------
    // Properties (check with MAX_W=MAX_H=8):
    //  * counters in range, state legal;
    //  * every frame handed to the datapath is complete and well formed:
    //    exactly W*H pixels between starts, positions in raster order,
    //    drop pixels form a suffix of an aborted frame, starts only when
    //    the pipeline is empty;
    //  * an error event sets its sticky bit, which stays set until W1C.
    // ---------------------------------------------------------------------
    reg f_init = 1'b1;
    always @(posedge clk) f_init <= 1'b0;
    always @(*) if (f_init) assume (rst && sticky_rst);
    // legal configuration
    always @(*) begin
        assume (cfg_width  >= 12'd2 && cfg_width  <= MAX_W);
        assume (cfg_height >= 12'd2 && cfg_height <= MAX_H);
    end

    reg [11:0] f_fx, f_fy;       // position of the next pixel of the frame being emitted
    reg        f_open;           // a frame is open (started, not all W*H pixels emitted)
    reg        f_aborted;        // the open frame has been aborted (fill phase)
    reg [3:0]  f_perr, f_pclr, f_psticky;
    reg        f_pv = 1'b0, f_psrst = 1'b1;
    always @(posedge clk) f_psrst <= sticky_rst;
    wire [11:0] f_wm1 = start ? (cfg_width - 12'd1) : wm1;
    wire [11:0] f_hm1 = start ? (cfg_height - 12'd1) : hm1;
    wire [11:0] f_cx  = start ? 12'd0 : f_fx;     // position of the pixel emitted now
    wire [11:0] f_cy  = start ? 12'd0 : f_fy;
    always @(posedge clk) begin
        f_pv      <= !f_init && !rst;
        f_perr    <= err;
        f_pclr    <= err_clr;
        f_psticky <= err_sticky;
        if (rst) begin
            f_open <= 1'b0; f_aborted <= 1'b0; f_fx <= 12'd0; f_fy <= 12'd0;
        end else begin
            if (abort) f_aborted <= 1'b1;
            if (start) f_aborted <= 1'b0;
            if (emit) begin
                if (f_cx == f_wm1 && f_cy == f_hm1) begin
                    f_open <= 1'b0; f_fx <= 12'd0; f_fy <= 12'd0;
                end else begin
                    f_open <= 1'b1;
                    if (f_cx == f_wm1) begin f_fx <= 12'd0; f_fy <= f_cy + 12'd1; end
                    else begin f_fx <= f_cx + 12'd1; f_fy <= f_cy; end
                end
            end
        end
    end

    always @(posedge clk) if (!rst && !f_init) begin
        assert (state <= S_DROP);
        // counters in range
        if (state == S_ACTIVE || state == S_FILL) begin
            assert ({{(12-XW){1'b0}}, x} <= wm1);
            assert ({{(12-YW){1'b0}}, y} <= hm1);
            assert (wm1 >= 12'd1 && wm1 < MAX_W);
            assert (hm1 >= 12'd1 && hm1 < MAX_H);
            // guard position == model position of the open frame
            assert (f_open);
            assert ({{(12-XW){1'b0}}, x} == f_fx);
            assert ({{(12-YW){1'b0}}, y} == f_fy);
        end else begin
            // frames are never left incomplete outside ACTIVE/FILL
            assert (!f_open);
        end
        // a new frame starts only when the previous one is complete and the pipeline empty
        if (start) begin
            assert (!f_open);
            assert (pipe_empty && enable && ce);
        end
        // FILL only after an abort; drop pixels only in FILL
        if (state == S_FILL) assert (f_aborted);
        if (ev_fill) assert (f_aborted);
        if (ev_pix || start) assert (!(state == S_FILL));
        // tready low during fill / hold
        if (state == S_FILL || state == S_HOLD) assert (!s_ready);
        // at most one event, emit only with ce
        if (emit) assert (ce);
        assert ((err & (err - 4'd1)) == 4'd0);
    end
    // sticky bits
    always @(posedge clk) if (f_pv && !rst && !f_psrst) begin
        assert (err_sticky == ((f_psticky & ~f_pclr) | f_perr));
        if (f_perr != 4'd0) assert ((err_sticky & f_perr) == f_perr);
    end
`endif
endmodule
