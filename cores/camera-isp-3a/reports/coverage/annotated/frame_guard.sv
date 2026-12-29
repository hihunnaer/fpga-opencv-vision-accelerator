//      // verilator_coverage annotation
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
        
 000100     always_comb begin
 000100         case (state)
 1378049             S_ACTIVE:       s_ready = ce;
 6415176             S_IDLE, S_DROP: s_ready = ce & can_start;
 008480             default:        s_ready = 1'b0;
                endcase
            end
        
            logic acc;
            assign acc = s_valid & s_ready;
        
            // combinational event decode
            logic ev_start_in, ev_start_hold, ev_missing, ev_mid, ev_early, ev_late, ev_pix, ev_fill;
 000100     always_comb begin
 000100         ev_start_in   = 1'b0;
 000100         ev_start_hold = 1'b0;
 000100         ev_missing    = 1'b0;
 000100         ev_mid        = 1'b0;
 000100         ev_early      = 1'b0;
 000100         ev_late       = 1'b0;
 000100         ev_pix        = 1'b0;
 000100         ev_fill       = 1'b0;
 000100         case (state)
 012985             S_IDLE, S_DROP: if (acc) begin
 000736                 if (s_sof)                ev_start_in = 1'b1;
 000005                 else if (state == S_IDLE) ev_missing  = 1'b1;
                    end
 000005             S_HOLD: if (ce && can_start) ev_start_hold = 1'b1;
 1378049             S_ACTIVE: if (acc) begin
 000306                 if (s_sof)                ev_mid   = 1'b1;
 006563                 else if (s_eol && !x_last) ev_early = 1'b1;
 006722                 else if (!s_eol && x_last) ev_late  = 1'b1;
 1590604                 else                      ev_pix   = 1'b1;
                    end
 000378             S_FILL: if (ce) ev_fill = 1'b1;
%000000             default: ;
                endcase
            end
        
            assign start  = ev_start_in | ev_start_hold;
            assign abort  = ev_mid | ev_early | ev_late;
            assign err    = {ev_mid, ev_missing, ev_late, ev_early};
            assign emit   = start | ev_pix | ev_fill;
            assign in_frame = (state == S_ACTIVE) || (state == S_FILL) || (state == S_HOLD);
        
 7801605     always_ff @(posedge clk) begin
 003531         if (rst) begin
 003531             state      <= S_IDLE;
 003531             x          <= '0;
 003531             y          <= '0;
 003531             wm1        <= 12'd1;
 003531             hm1        <= 12'd1;
 003531             hold_after <= 1'b0;
 003531             o_valid    <= 1'b0;
 003531             o_drop     <= 1'b0;
 7798074         end else begin
 855683             if (ce) o_valid <= emit;
 000301             if (start) begin
 000301                 wm1    <= cfg_width - 12'd1;
 000301                 hm1    <= cfg_height - 12'd1;
 000301                 o_drop <= 1'b0;
                        // pixel (0,0) is emitted now; next position is (1,0) (W >= 2)
 000301                 x      <= {{(XW-1){1'b0}}, 1'b1};
 000301                 y      <= '0;
 000301                 state  <= S_ACTIVE;
 541315             end else if (ev_pix || ev_fill) begin
 541315                 o_drop <= ev_fill;
 008608                 if (x_last) begin
 008608                     x <= '0;
 008608                     y <= y + 1'b1;
 532707                 end else begin
 532707                     x <= x + 1'b1;
                        end
 000301                 if (x_last && y_last) begin
 000301                     y     <= '0;
 000301                     state <= ev_fill ? (hold_after ? S_HOLD : S_DROP) : S_IDLE;
                        end
 000013             end else if (abort) begin
 000013                 state      <= S_FILL;
 000013                 hold_after <= ev_mid;
 000002             end else if (ev_missing) begin
 000002                 state <= S_DROP;
                    end
                end
            end
        
 7801605     always_ff @(posedge clk) begin
 000400         if (sticky_rst) err_sticky <= 4'd0;
 7801205         else            err_sticky <= (err_sticky & ~err_clr) | err;
            end
        
            // data path registers (no reset)
 7801605     always_ff @(posedge clk) begin
 000005         if (ev_mid) hold_data <= s_data;
 541616         if (emit) begin
 541616             o_data <= ev_fill ? 12'd0 : (ev_start_hold ? hold_data : s_data);
 541616             o_xodd <= start ? 1'b0 : x[0];
 541616             o_yodd <= start ? 1'b0 : y[0];
                end
            end
        
        `ifndef SYNTHESIS
 003531     always_ff @(posedge clk) if (!rst) begin
 7798074         assert ($onehot0({ev_start_in, ev_start_hold, ev_missing, ev_mid, ev_early, ev_late, ev_pix, ev_fill}));
 7798074         assert (!(emit && !ce));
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
            reg        f_pv, f_psrst;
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
                assert ($onehot0(err));
            end
            // sticky bits
            always @(posedge clk) if (f_pv && !rst && !f_psrst) begin
                assert (err_sticky == ((f_psticky & ~f_pclr) | f_perr));
                if (f_perr != 4'd0) assert ((err_sticky & f_perr) == f_perr);
            end
        `endif
        endmodule
        
