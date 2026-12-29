// fv_in_stage -- formal harness for rtl/sd_in_stage.sv against a beat-level reference of contract §4.2
// (SymbiYosys, docs/formal.md, v2.3 proof P1; motivated by the PCB top, which instantiates
// sd_in_stage #(PXW = 16) with TDATA = {test, ref}).
//
// DUT: sd_in_stage #(PXW). Frame size cfg_w x cfg_h anyconst (2..3 x 1..3, or fixed by FIX_W / FIX_H):
// the RTL does not depend on the contract's 16-pixel minimum. The AXI4-Stream source is completely free
// (TVALID, TUSER, TLAST and all PXW data bits chosen every clock; no hold assumption, so every protocol
// error -- early / missing EOL, SOF inside a frame, junk outside a frame -- is possible at any position).
// m_ready free; fi_ready free except that it only falls after a push (a count-based FIFO ready).
// rst_n is low in the first clock and free afterwards (the reference resets with the DUT).
//
// Reference (written from contract §4.2 / golden.frames_from_stream, not from the RTL): every accepted
// beat enters a queue; the reference consumes it lazily, in order:
//   * when it is idle (no frame open) or zero-filling, a non-SOF beat at the head is discarded at once;
//     a discarded run outside a frame counts one error unless the reference is "dropping" (after an error);
//   * on each load of the DUT pixel output register (observed at the ports: m_valid rises, or stays high
//     after a handshake) the reference produces the expected pixel: IDLE -- the head beat must be
//     an SOF beat, it opens a frame at (0, 0); RUN -- an SOF beat at the head is not consumed (protocol
//     error, the frame is zero-filled), otherwise the beat is the next pixel; an EOL flag that does not
//     match the last column is an error (the pixel itself is still stored, then zero fill); FILL -- 0.
//     sof / eol follow the reference raster counters. During zero fill a non-SOF head beat is discarded in
//     the same clock.
//   * the frame-info push of the DUT comes exactly with the load of the frame's last pixel and carries
//     dropped = (any error in the frame).
// Asserted: every DUT pixel equals the reference pixel (data, sof, eol); the DUT never emits a pixel the
// queue cannot justify; frame-info pushes exactly at the reference frame ends with the reference dropped flag; FRAME / ERR / DROP
// counters equal the reference counts whenever the DUT and the reference have been idle for 3 clocks;
// AXI-stream rules on the pixel output; no input handshake while rst_n = 0 or in the first clock after it;
// the queue never holds more than 3 beats (the 2-entry slice + output register: no unbounded buffering).
`default_nettype none
module fv_in_stage #(
    parameter int PXW   = 8,
    parameter int FIX_W = 0,          // 0: cfg_w free in 2..3
    parameter int FIX_H = 0,          // 0: cfg_h free in 1..3
    parameter int REACH = 0           // FV_REACH: index of the cover searched as a witness
) (
    input wire           clk,
    input wire           rst_n,
    input wire [PXW-1:0] s_axis_tdata,
    input wire           s_axis_tvalid,
    input wire           s_axis_tuser,
    input wire           s_axis_tlast,
    input wire           m_ready,
    input wire           fi_ready
);
    (* anyconst *) reg [10:0] cfg_w;
    (* anyconst *) reg [10:0] cfg_h;

    wire           s_axis_tready;
    wire           m_valid, m_sof, m_eol, fi_valid, fi_dropped, err_evt, in_busy;
    wire [PXW-1:0] m_data;
    wire [31:0]    frame_cnt, err_cnt, drop_cnt, stall_cnt;

    sd_in_stage #(.PXW(PXW)) dut (
        .clk(clk), .rst_n(rst_n), .cfg_w(cfg_w), .cfg_h(cfg_h),
        .s_axis_tdata(s_axis_tdata), .s_axis_tvalid(s_axis_tvalid), .s_axis_tready(s_axis_tready),
        .s_axis_tuser(s_axis_tuser), .s_axis_tlast(s_axis_tlast),
        .m_valid(m_valid), .m_ready(m_ready), .m_data(m_data), .m_sof(m_sof), .m_eol(m_eol),
        .fi_valid(fi_valid), .fi_ready(fi_ready), .fi_dropped(fi_dropped),
        .frame_cnt(frame_cnt), .err_cnt(err_cnt), .drop_cnt(drop_cnt), .stall_cnt(stall_cnt),
        .err_evt(err_evt), .in_busy(in_busy));

`ifdef FORMAL
    reg f_past = 1'b0;
    always @(posedge clk) f_past <= 1'b1;
    always @* begin
        if (!f_past) assume (!rst_n);
        if (FIX_W != 0) assume (cfg_w == 11'(FIX_W));
        else            assume (cfg_w == 11'd2 || cfg_w == 11'd3);
        if (FIX_H != 0) assume (cfg_h == 11'(FIX_H));
        else            assume (cfg_h >= 11'd1 && cfg_h <= 11'd3);
    end
    // frame-info FIFO ready is count based: it only falls after a push
    always @(posedge clk)
        if (f_past && $past(rst_n) && rst_n && $past(fi_ready) && !$past(fi_valid)) assume (fi_ready);

    localparam logic [1:0] R_IDLE = 2'd0, R_RUN = 2'd1, R_FILL = 2'd2;
    localparam int BW = PXW + 2;                     // queued beat {user, last, data}

    // ------------------------------------------------------------ accepted-beat queue
    reg [BW-1:0] q0, q1, q2, q3;
    reg [2:0]    qn;
    wire         acc = s_axis_tvalid && s_axis_tready;
    wire [BW-1:0] beat = {s_axis_tuser, s_axis_tlast, s_axis_tdata};

    // ------------------------------------------------------------ reference state
    reg [1:0]  rs;
    reg [1:0]  rc, rr;                               // raster position of the next pixel
    reg        rdrop, rjunk, rferr;
    reg [3:0]  n_frame, n_err, n_drop;
    reg [1:0]  quiet;
    reg        hold;                                 // previous clock: m_valid && !m_ready

    wire       r_lastc = (11'(rc) == cfg_w - 11'd1);
    wire       r_lastp = r_lastc && (11'(rr) == cfg_h - 11'd1);
    // the output register was (re)loaded in the previous clock: m_valid now, and it was not just holding
    wire       ld = m_valid && !hold;

    // head of the queue and the first SOF beat in it (IDLE: junk ahead of it is discarded)
    wire       h_user = q0[BW-1], h_last = q0[BW-2];
    wire [PXW-1:0] h_data = q0[PXW-1:0];
    reg  [2:0] sof_pos;                              // index of the first SOF beat (4 = none)
    always @* begin
        sof_pos = 3'd4;
        if (qn > 3'd3 && q3[BW-1]) sof_pos = 3'd3;
        if (qn > 3'd2 && q2[BW-1]) sof_pos = 3'd2;
        if (qn > 3'd1 && q1[BW-1]) sof_pos = 3'd1;
        if (qn > 3'd0 && q0[BW-1]) sof_pos = 3'd0;
    end
    reg  [BW-1:0] sof_beat;
    always @* case (sof_pos)
        3'd0: sof_beat = q0;  3'd1: sof_beat = q1;  3'd2: sof_beat = q2;  default: sof_beat = q3;
    endcase

    // what the reference does this clock
    reg            e_ok;                             // DUT output justified
    reg [PXW-1:0]  e_px;
    reg [2:0]      pop;                              // beats removed from the head
    reg            e_bad, e_mid, e_start, e_junk;
    always @* begin
        e_ok = 1'b1; e_px = '0; pop = 3'd0;
        e_bad = 1'b0; e_mid = 1'b0; e_start = 1'b0; e_junk = 1'b0;
        if (ld) begin
            case (rs)
                R_IDLE: begin
                    if (sof_pos == 3'd4) e_ok = 1'b0;
                    else begin
                        e_px    = sof_beat[PXW-1:0];
                        pop     = sof_pos + 3'd1;
                        e_start = 1'b1;
                        e_bad   = sof_beat[BW-2];      // EOL on column 0 is always early (cfg_w >= 2)
                        e_junk  = (sof_pos != 3'd0);   // junk ahead of the SOF beat
                    end
                end
                R_RUN: begin
                    if (qn == 3'd0) e_ok = 1'b0;
                    else if (h_user) e_mid = 1'b1;     // SOF inside the frame: not consumed, zero fill
                    else begin
                        e_px  = h_data;
                        pop   = 3'd1;
                        e_bad = (h_last != r_lastc);
                    end
                end
                default: if (qn != 3'd0 && !h_user) pop = 3'd1;   // FILL: zero pixel, junk discarded
            endcase
        end else if (qn != 3'd0 && !h_user && (rs == R_IDLE || rs == R_FILL)) begin
            pop    = 3'd1;                             // discard (junk outside a frame / during fill)
            e_junk = (rs == R_IDLE);
        end
    end
    wire e_err = e_bad || e_mid;
    wire e_end = ld && r_lastp;                        // the frame closes with this pixel
    // junk run counted once, not while dropping after an error
    wire c_junk = e_junk && !rdrop && !rjunk;

    // queue update: pop from the head, then push the accepted beat
    reg [BW-1:0] n0, n1, n2, n3;
    reg [2:0]    nn;
    always @* begin
        case (pop)                                     // explicit mux (a variable shift slowed the z3 replay)
            3'd0:    begin n0 = q0; n1 = q1; n2 = q2; n3 = q3; end
            3'd1:    begin n0 = q1; n1 = q2; n2 = q3; n3 = q3; end
            3'd2:    begin n0 = q2; n1 = q3; n2 = q3; n3 = q3; end
            3'd3:    begin n0 = q3; n1 = q3; n2 = q3; n3 = q3; end
            default: begin n0 = q3; n1 = q3; n2 = q3; n3 = q3; end
        endcase
        nn = qn - pop;
        if (acc) begin
            case (nn)
                3'd0: n0 = beat;  3'd1: n1 = beat;  3'd2: n2 = beat;  default: n3 = beat;
            endcase
            nn = nn + 3'd1;
        end
    end

    always @(posedge clk) begin
        if (!rst_n) begin
            qn <= '0; rs <= R_IDLE; rc <= '0; rr <= '0;
            rdrop <= 1'b0; rjunk <= 1'b0; rferr <= 1'b0;
            n_frame <= '0; n_err <= '0; n_drop <= '0;
            quiet <= '0; hold <= 1'b0;
        end else begin
            q0 <= n0; q1 <= n1; q2 <= n2; q3 <= n3; qn <= nn;
            hold <= m_valid && !m_ready;
            if (ld) begin
                rc <= r_lastc ? 2'd0 : rc + 2'd1;
                if (r_lastc) rr <= r_lastp ? 2'd0 : rr + 2'd1;
            end
            // counters (reference)
            n_frame <= n_frame + 4'(e_start);
            n_err   <= n_err + 4'(e_err) + 4'(c_junk);
            n_drop  <= n_drop + 4'(e_err);
            if (c_junk) rjunk <= 1'b1;
            // state
            if (e_start) begin
                rs    <= (e_bad && !r_lastp) ? R_FILL : R_RUN;
                rferr <= e_bad;
                rjunk <= 1'b0;
                rdrop <= 1'b0;
            end else if (ld && rs == R_RUN) begin
                if (e_err && !r_lastp) begin rs <= R_FILL; rferr <= 1'b1; end
                else if (r_lastp) rs <= R_IDLE;
            end else if (ld && rs == R_FILL && r_lastp) begin
                rs <= R_IDLE;
            end
            if (e_err) rdrop <= 1'b1;
            // quiet: nothing queued, no output pending, reference and DUT idle
            if (qn == 3'd0 && !m_valid && rs == R_IDLE && !in_busy && !s_axis_tvalid)
                quiet <= (quiet == 2'd3) ? quiet : quiet + 2'd1;
            else
                quiet <= '0;
        end
    end
    wire f_ref  = rferr || e_err;

`ifndef FV_REACH
    always @(posedge clk) begin
        if (f_past && rst_n) begin
            assert (qn <= 3'd3);
            if (ld) begin
                assert (e_ok);
                assert (m_data == e_px);
                assert (m_sof == (rc == 2'd0 && rr == 2'd0));
                assert (m_eol == r_lastc);
            end
            assert (fi_valid == e_end);
            if (fi_valid) assert (fi_dropped == f_ref && fi_ready);
            if (quiet == 2'd3) begin
                assert (frame_cnt[3:0] == n_frame);
                assert (err_cnt[3:0] == n_err);
                assert (drop_cnt[3:0] == n_drop);
            end
        end
        // no input handshake in reset or in the first clock after it (contract §4.1)
        if (f_past && (!rst_n || !$past(rst_n))) assert (!s_axis_tready);
        // AXI-stream rule on the pixel output
        if (f_past && $past(rst_n) && rst_n && $past(m_valid) && !$past(m_ready)) begin
            assert (m_valid);
            assert ({m_data, m_sof, m_eol} == $past({m_data, m_sof, m_eol}));
        end
    end
`endif

    // reachability (non-vacuity). As in proof B the witnesses are searched with abc bmc3: with `define
    // FV_REACH and parameter REACH = k the checks above are left out and the ONLY assertion is "cover k is
    // never reached"; a counterexample is the witness trace.
    wire [3:0] cv;
    assign cv[0] = e_end && f_ref && cfg_w == 11'd3 && cfg_h == 11'd2;   // a dropped 3x2 frame closes
    assign cv[1] = e_end && !f_ref && n_frame == 4'd2;                   // second clean frame closes
    assign cv[2] = ld && e_mid;                                          // SOF inside an open frame
    assign cv[3] = quiet == 2'd3 && n_err == 4'd3 && n_frame != 4'd0;    // counters checked after 3 errors
    always @(posedge clk) begin
        if (f_past && rst_n) begin
            cover (cv[0]);
            cover (cv[1]);
            cover (cv[2]);
            cover (cv[3]);
        end
    end
`ifdef FV_REACH
    always @(posedge clk) begin
        if (f_past && rst_n) assert (!cv[REACH]);   // FV_REACH_ASSERT
    end
`endif
`endif
endmodule
`default_nettype wire
