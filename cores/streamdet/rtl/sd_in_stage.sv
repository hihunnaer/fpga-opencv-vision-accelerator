// sd_in_stage -- AXI4-Stream video input + protocol checker (docs/contract.md §4.2).
//
// Behaviour is bit-identical to python/streamdet/golden.py::frames_from_stream():
//   IDLE : no frame open. SOF beat -> frame starts with that pixel at (0,0).
//          Non-SOF beats are discarded; the first beat of every such run counts one error
//          (unless we are discarding after a protocol error: `dropping`).
//   RUN  : frame open, pixels are forwarded with sof/eol regenerated from the own counters.
//          early EOL / missing EOL -> the offending pixel is still forwarded, then FILL.
//          SOF in an open frame    -> the SOF beat is NOT consumed (held in the input
//                                     register), FILL, afterwards IDLE accepts it as the
//                                     start of the next frame.
//   FILL : the rest of the frame is synthesised as zero pixels. Non-SOF input beats are
//          consumed and discarded meanwhile; an SOF beat is held until the fill is done.
// Every frame end (normal or after fill) pushes one entry {dropped} to the frame-info FIFO;
// the last pixel of a frame is only emitted when the frame-info FIFO has room.
//
// Input register slice (review round 1, finding 8): the s_axis beat is first captured in a
// 2-entry skid buffer (head register d_* + skid register sk_*). s_axis_tready = !sk_valid is
// a flip-flop output: it does not depend combinationally on TVALID / TUSER / TLAST. The
// decoder above works on the head register exactly as it used to work on the s_axis port.
// Full throughput (1 beat / clock) is kept; one clock of extra latency.
// Reset (review round 2, N2): TREADY is additionally gated by the registered out-of-reset flag
// rst_done (0 during reset and in the first clock after it) and by rst_n itself (the flag is
// registered, so it only falls one clock after rst_n; the rst_n term covers that first reset
// edge, at which the synchronous reset would drop a beat handshaken there). No beat is therefore
// ever handshaken while rst_n = 0 or in the first clock after it, even if the upstream source keeps
// TVALID high (soft / watchdog reset of the core only). TREADY still does not depend on TVALID,
// TUSER, TLAST or TDATA (flip-flops and the reset input only).
//
// PXW (stretch 6, docs/pcb.md): pixel width in bits. The default 8 is the grey-scale input of every
// existing top; the PCB top uses 16 (TDATA = {test, reference}). The pixel word is carried through
// unchanged (the protocol checker only looks at TUSER / TLAST).
//
// in_busy = frame open or a beat waiting in the input register slice. Together with
// "frames started != footers sent" it forms the CSR busy flag that blocks IMG_W/IMG_H writes
// (sd_axil_csr). Any frame whose first pixel is decoded at or after the clock edge of an
// accepted size write uses the new size in every layer (wm1/hm1 lag by one clock, but the
// first decoded pixel of a frame is at column 0 and never compares against them).
`default_nettype none
module sd_in_stage #(
    parameter int PXW = 8
) (
    input  wire        clk,
    input  wire        rst_n,
    input  wire [10:0] cfg_w,
    input  wire [10:0] cfg_h,
    // AXI4-Stream video in
    input  wire [PXW-1:0] s_axis_tdata,
    input  wire        s_axis_tvalid,
    output wire        s_axis_tready,
    input  wire        s_axis_tuser,
    input  wire        s_axis_tlast,
    // internal pixel stream
    output reg         m_valid,
    input  wire        m_ready,
    output reg  [PXW-1:0] m_data,
    output reg         m_sof,
    output reg         m_eol,
    // frame-info push
    output reg         fi_valid,
    input  wire        fi_ready,
    output reg         fi_dropped,
    // statistics / CSR
    output reg  [31:0] frame_cnt,
    output reg  [31:0] err_cnt,
    output reg  [31:0] drop_cnt,
    output reg  [31:0] stall_cnt,
    output reg         err_evt,      // 1-cycle pulse per protocol error
    output wire        in_busy
);
    localparam logic [1:0] S_IDLE = 2'd0, S_RUN = 2'd1, S_FILL = 2'd2;

    reg [1:0]  state;
    reg [10:0] col, row;       // position of the next pixel to emit
    reg        in_junk;        // inside a run of out-of-frame beats (already counted)
    reg        dropping;       // discarding after a protocol error (no counting)
    reg        frame_err;      // current frame had a protocol error
    reg        inc_frame, inc_err, inc_drop, inc_stall;   // registered counter events

    // cfg_w/cfg_h are static while a frame is open (contract §4.1: CSR size changes only while
    // idle), so the derived limits are registered locally: this keeps the CSR->decode routing
    // and the subtractors out of the s_axis decode path (timing, docs/bug_log_system.md #2).
    reg [10:0] wm1, hm1;
    always @(posedge clk) begin
        wm1 <= cfg_w - 11'd1;
        hm1 <= cfg_h - 11'd1;
    end
    wire at_last_col = (col == wm1);
    wire at_last_pix = at_last_col && (row == hm1);
    wire slot_free   = !m_valid || m_ready;
    // a pixel may be emitted if the output register is free and, for the last pixel of a
    // frame, the frame-info FIFO accepts the push in the same cycle
    wire can_emit    = slot_free && (!at_last_pix || fi_ready);

    // ---------------------------------------------------------------- input register slice
    reg       d_valid, sk_valid;
    reg       rst_done;                       // 0 in reset and in the first clock after it
    reg [PXW+1:0] d_beat, sk_beat;           // {tuser, tlast, tdata}
    reg       d_take;                         // decoder consumes the head beat this clock
    wire [PXW+1:0] in_beat = {s_axis_tuser, s_axis_tlast, s_axis_tdata};
    wire       acc     = s_axis_tvalid && s_axis_tready;
    assign s_axis_tready = rst_n && rst_done && !sk_valid;
    wire       d_user = d_beat[PXW+1];
    wire       d_last = d_beat[PXW];
    wire [PXW-1:0] d_data = d_beat[PXW-1:0];
    always @(posedge clk) begin
        if (!rst_n) rst_done <= 1'b0;
        else        rst_done <= 1'b1;
        if (!rst_n) begin
            d_valid <= 1'b0; sk_valid <= 1'b0;
            d_beat <= '0; sk_beat <= '0;
        end else if (sk_valid) begin               // s_axis_tready = 0: no accept
            if (d_take) begin d_beat <= sk_beat; sk_valid <= 1'b0; end
        end else if (acc) begin
            if (!d_valid || d_take) begin d_beat <= in_beat; d_valid <= 1'b1; end
            else begin sk_beat <= in_beat; sk_valid <= 1'b1; end
        end else if (d_take) begin
            d_valid <= 1'b0;
        end
    end

    // ---------------------------------------------------------------- combinational decode
    reg       emit;            // load output register
    reg [PXW-1:0] emit_px;
    reg       bad_now;         // EOL protocol error on the accepted beat
    reg       mid_sof;         // SOF while frame open (beat not accepted)
    reg       junk_err;
    reg       start;
    always @* begin
        d_take = 1'b0;
        emit     = 1'b0;
        emit_px  = '0;
        bad_now  = 1'b0;
        mid_sof  = 1'b0;
        junk_err = 1'b0;
        start    = 1'b0;
        case (state)
            S_IDLE: if (d_valid) begin
                if (d_user) begin
                    // first pixel of a frame: position (0,0) (cannot be the last pixel)
                    d_take = slot_free;
                    emit    = slot_free;
                    start   = slot_free;
                    emit_px = d_data;
                    bad_now = slot_free && d_last;   // EOL at col 0 is always early
                end else begin
                    d_take = 1'b1;                  // discard
                    junk_err = !dropping && !in_junk;
                end
            end
            S_RUN: if (d_valid) begin
                if (d_user) begin
                    mid_sof = 1'b1;                        // hold the beat, zero-fill first
                end else begin
                    d_take = can_emit;
                    emit    = can_emit;
                    emit_px = d_data;
                    bad_now = can_emit && (d_last != at_last_col);
                end
            end
            S_FILL: begin
                d_take = d_valid && !d_user;  // discard, but hold an SOF
                emit = can_emit;
            end
            default: ;
        endcase
    end

    wire emit_last = emit && at_last_pix;           // frame closes regularly
    wire err_now   = bad_now || mid_sof;
    // after an error on any pixel except the very last one the frame continues in FILL
    wire go_fill   = (bad_now && !at_last_pix) || mid_sof;

    assign in_busy = (state != S_IDLE) || d_valid || sk_valid;

    always @(posedge clk) begin
        if (!rst_n) begin
            state <= S_IDLE;
            col <= '0; row <= '0;
            in_junk <= 1'b0; dropping <= 1'b0; frame_err <= 1'b0;
            m_valid <= 1'b0; m_data <= '0; m_sof <= 1'b0; m_eol <= 1'b0;
            fi_valid <= 1'b0; fi_dropped <= 1'b0;
            frame_cnt <= '0; err_cnt <= '0; drop_cnt <= '0; stall_cnt <= '0;
            err_evt <= 1'b0;
            inc_frame <= 1'b0; inc_err <= 1'b0; inc_drop <= 1'b0; inc_stall <= 1'b0;
        end else begin
            // output register
            if (emit) begin
                m_valid <= 1'b1;
                m_data  <= emit_px;
                m_sof   <= (state == S_IDLE);
                m_eol   <= at_last_col;
            end else if (m_ready) begin
                m_valid <= 1'b0;
            end
            // position counters
            if (emit) begin
                if (at_last_col) begin
                    col <= '0;
                    row <= at_last_pix ? 11'd0 : row + 11'd1;
                end else begin
                    col <= col + 11'd1;
                end
            end
            // frame-info push is combinational-to-register: fi_valid is a 1-cycle pulse that
            // is only raised when fi_ready was high (FIFO ready is count based -> stable)
            fi_valid   <= emit_last;
            fi_dropped <= frame_err || bad_now;

            // state machine
            case (state)
                S_IDLE: begin
                    if (start) begin
                        state     <= go_fill ? S_FILL : S_RUN;
                        frame_err <= bad_now;
                        in_junk   <= 1'b0;
                        dropping  <= 1'b0;
                    end else if (junk_err) begin
                        in_junk <= 1'b1;
                    end
                end
                S_RUN: begin
                    if (go_fill) begin
                        state     <= S_FILL;
                        frame_err <= 1'b1;
                    end else if (emit_last) begin
                        state <= S_IDLE;
                        if (bad_now) dropping <= 1'b1;   // error on the last pixel
                    end
                end
                S_FILL: begin
                    if (emit_last) state <= S_IDLE;
                end
                default: state <= S_IDLE;
            endcase
            if (err_now) dropping <= 1'b1;

            // counters: the increment events are registered first (counters lag the event by
            // one clock; keeps the 32-bit counter enables off the s_axis decode path)
            inc_frame <= start;
            inc_err   <= err_now || junk_err;
            inc_drop  <= err_now;
            inc_stall <= s_axis_tvalid && !s_axis_tready;
            if (inc_frame) frame_cnt <= frame_cnt + 32'd1;
            if (inc_err)   err_cnt   <= err_cnt + 32'd1;
            if (inc_drop)  drop_cnt  <= drop_cnt + 32'd1;
            if (inc_stall) stall_cnt <= stall_cnt + 32'd1;
            err_evt <= err_now || junk_err;
        end
    end

`ifndef SYNTHESIS
    always @(posedge clk) begin
        if (rst_n && fi_valid && !fi_ready)
            $error("sd_in_stage: frame-info push while FIFO full");
    end
`endif
endmodule
`default_nettype wire
