// frame_guard.sv -- AXI4-Stream pixel input guard + combinational binarize (docs/spec.md 2.1)
//
// * One frame in flight: a SOF beat (TUSER=1) starts a frame only while no frame is in flight
//   (in_flight is set when the frame is accepted and cleared by the core's frame_done pulse).
//   Otherwise TREADY=0 and the SOF beat waits.
// * Frame acceptance takes one "arm" cycle: the SOF beat is seen with TREADY=0, the live config
//   registers are latched (cfg_* outputs, threshold/polarity/mask) and frame_start_pulse is high;
//   the SOF pixel itself is consumed from the next cycle on.  Downstream therefore always sees the
//   new cfg_* values before the first pixel of the frame.
// * In frame: mid-frame SOF -> one abort beat (input not consumed), go IDLE.
//             early / late EOL -> consume the beat, emit one abort beat, go DROP.
//             otherwise forward the binarized pixel with regenerated eol/eof.
//   After the last pixel the guard is IDLE ("between frames").
// * IDLE: non-SOF beats are consumed and dropped (framing_err_pulse).  DROP: same, but without a
//   further framing_err_pulse (the abort already reported the error).
// * The pixel / abort path is combinational: o_valid follows s_axis_tvalid, s_axis_tready follows
//   o_ready.  Under back-pressure an abort beat is held stable because the offending input beat is
//   held stable by the AXI-Stream source (it is only consumed together with the abort handshake).
// * WIDTH/HEIGHT are clamped into 1..MAX_W when latched (out-of-range values are unspecified).
module frame_guard #(
    parameter int MAX_W = 1024
) (
    input  logic        clk,
    input  logic        rst,
    // AXI4-Stream slave (gray pixels)
    input  logic [7:0]  s_axis_tdata,
    input  logic        s_axis_tuser,
    input  logic        s_axis_tlast,
    input  logic        s_axis_tvalid,
    output logic        s_axis_tready,
    // live register values
    input  logic [7:0]  reg_thresh,
    input  logic        reg_polarity,
    input  logic        reg_mask_mode,
    input  logic        reg_morph_en,
    input  logic [20:0] reg_min_area,
    input  logic [15:0] reg_width,
    input  logic [15:0] reg_height,
    // config latched at SOF acceptance
    output logic [15:0] cfg_w,
    output logic [15:0] cfg_h,
    output logic        cfg_morph,
    output logic [20:0] cfg_min_area,
    // core handshake
    input  logic        frame_done,
    // internal pixel stream
    output logic        o_valid,
    input  logic        o_ready,
    output logic        o_bit,
    output logic        o_eol,
    output logic        o_eof,
    output logic        o_abort,
    // events
    output logic        framing_err_pulse,
    output logic        frame_start_pulse
);

    localparam logic [1:0] S_IDLE  = 2'd0;
    localparam logic [1:0] S_FRAME = 2'd1;
    localparam logic [1:0] S_DROP  = 2'd2;

    localparam logic [15:0] MAX_W16 = 16'(MAX_W);

    logic [1:0]  state;
    logic        in_flight;
    logic        first_px;      // next consumed beat is the (already armed) SOF beat
    logic [15:0] gx, gy;
    logic [7:0]  lat_thresh;
    logic        lat_pol, lat_mask;

    logic        start;         // accept SOF: latch config this cycle
    logic        last_x, last_y;
    logic        eol_err;
    logic        fg;
    logic [15:0] w_clamped, h_clamped;

    always_comb begin
        if (reg_width == 16'd0)       w_clamped = 16'd1;
        else if (reg_width > MAX_W16) w_clamped = MAX_W16;
        else                          w_clamped = reg_width;
        if (reg_height == 16'd0)       h_clamped = 16'd1;
        else if (reg_height > MAX_W16) h_clamped = MAX_W16;
        else                           h_clamped = reg_height;
    end

    assign last_x  = (gx == cfg_w - 16'd1);
    assign last_y  = (gy == cfg_h - 16'd1);
    assign eol_err = (last_x != s_axis_tlast);
    assign fg      = lat_mask ? s_axis_tdata[0] : ((s_axis_tdata > lat_thresh) ^ lat_pol);

    always_comb begin
        s_axis_tready     = 1'b0;
        o_valid           = 1'b0;
        o_bit             = 1'b0;
        o_eol             = 1'b0;
        o_eof             = 1'b0;
        o_abort           = 1'b0;
        framing_err_pulse = 1'b0;
        start             = 1'b0;
        case (state)
            S_FRAME: begin
                if (s_axis_tvalid) begin
                    if (s_axis_tuser && !first_px) begin
                        // mid-frame SOF: abort, do not consume
                        o_valid           = 1'b1;
                        o_abort           = 1'b1;
                        framing_err_pulse = o_ready;
                    end else if (eol_err) begin
                        // early / late EOL: consume together with the abort beat
                        o_valid           = 1'b1;
                        o_abort           = 1'b1;
                        s_axis_tready     = o_ready;
                        framing_err_pulse = o_ready;
                    end else begin
                        o_valid       = 1'b1;
                        o_bit         = fg;
                        o_eol         = last_x;
                        o_eof         = last_x && last_y;
                        s_axis_tready = o_ready;
                    end
                end
            end
            default: begin // S_IDLE, S_DROP
                if (s_axis_tvalid) begin
                    if (s_axis_tuser) begin
                        start = !in_flight;
                    end else begin
                        s_axis_tready     = 1'b1;
                        framing_err_pulse = (state == S_IDLE);
                    end
                end
            end
        endcase
    end

    assign frame_start_pulse = start;

    always_ff @(posedge clk) begin
        if (rst) begin
            state        <= S_IDLE;
            in_flight    <= 1'b0;
            first_px     <= 1'b0;
            gx           <= 16'd0;
            gy           <= 16'd0;
            cfg_w        <= 16'd64;
            cfg_h        <= 16'd64;
            cfg_morph    <= 1'b0;
            cfg_min_area <= 21'd0;
            lat_thresh   <= 8'd127;
            lat_pol      <= 1'b0;
            lat_mask     <= 1'b0;
        end else begin
            if (start)           in_flight <= 1'b1;
            else if (frame_done) in_flight <= 1'b0;

            if (start) begin
                state        <= S_FRAME;
                first_px     <= 1'b1;
                gx           <= 16'd0;
                gy           <= 16'd0;
                cfg_w        <= w_clamped;
                cfg_h        <= h_clamped;
                cfg_morph    <= reg_morph_en;
                cfg_min_area <= reg_min_area;
                lat_thresh   <= reg_thresh;
                lat_pol      <= reg_polarity;
                lat_mask     <= reg_mask_mode;
            end else if (state == S_FRAME && s_axis_tvalid && o_ready) begin
                if (s_axis_tuser && !first_px) begin
                    state <= S_IDLE;
                end else if (eol_err) begin
                    state <= S_DROP;
                end else begin
                    first_px <= 1'b0;
                    if (last_x) begin
                        gx <= 16'd0;
                        if (last_y) begin
                            gy    <= 16'd0;
                            state <= S_IDLE;
                        end else begin
                            gy <= gy + 16'd1;
                        end
                    end else begin
                        gx <= gx + 16'd1;
                    end
                end
            end
        end
    end

endmodule
