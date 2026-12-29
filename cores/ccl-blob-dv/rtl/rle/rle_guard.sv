// rle_guard.sv -- 2-pixel-per-beat AXI4-Stream input guard + combinational binarize (docs/spec_rle.md 2).
// Derived from rtl/frame_guard.sv (v1, unchanged); same frame / abort / one-frame-in-flight rules, but one beat
// carries two pixels: TDATA[7:0] = pixel x = 2k, TDATA[15:8] = pixel x = 2k+1. A row of width W is
// ceil(W/2) beats; for odd W the high pixel of the last beat of every row lies outside the image and is forced
// to background (its value is ignored). TLAST marks the last beat of a row.
// * One frame in flight: a SOF beat starts a frame only while no frame is in flight (cleared by frame_done).
// * Arm cycle: the SOF beat is first seen with TREADY=0, the live registers are latched, the beat is consumed
//   from the next cycle on (as in v1).
// * In frame: mid-frame SOF -> one abort beat (input not consumed), go IDLE; early / late TLAST -> consume
//   the beat together with one abort beat, go DROP; otherwise forward both binarized pixels with eol / eof.
// * IDLE: non-SOF beats are consumed and dropped (framing_err_pulse); DROP: same without the pulse.
// * WIDTH / HEIGHT are clamped into 1..MAX_W when latched. MORPH_EN is not used (no morphology at 2 px/clk).
module rle_guard #(
    parameter int MAX_W = 1024
) (
    input  logic        clk,
    input  logic        rst,
    input  logic [15:0] s_axis_tdata,
    input  logic        s_axis_tuser,
    input  logic        s_axis_tlast,
    input  logic        s_axis_tvalid,
    output logic        s_axis_tready,
    input  logic [7:0]  reg_thresh,
    input  logic        reg_polarity,
    input  logic        reg_mask_mode,
    input  logic [20:0] reg_min_area,
    input  logic [15:0] reg_width,
    input  logic [15:0] reg_height,
    output logic [15:0] cfg_w,
    output logic [20:0] cfg_min_area,
    input  logic        frame_done,
    output logic        o_valid,
    input  logic        o_ready,
    output logic        o_b0,
    output logic        o_b1,
    output logic        o_eol,
    output logic        o_eof,
    output logic        o_abort,
    output logic        framing_err_pulse
);
    localparam logic [1:0] S_IDLE = 2'd0, S_FRAME = 2'd1, S_DROP = 2'd2;
    localparam logic [15:0] MAX_W16 = 16'(MAX_W);

    logic [1:0]  state;
    logic        in_flight, first_px;
    logic [15:0] gx, gy, cfg_h, cfg_wb1;   // cfg_wb1 = beats per row - 1 = (W-1)/2
    logic [7:0]  lat_thresh;
    logic        lat_pol, lat_mask, lat_odd;
    logic        start, last_x, last_y, eol_err, fg0, fg1;
    logic [15:0] w_clamped, h_clamped;

    always_comb begin
        if (reg_width == 16'd0)       w_clamped = 16'd1;
        else if (reg_width > MAX_W16) w_clamped = MAX_W16;
        else                          w_clamped = reg_width;
        if (reg_height == 16'd0)       h_clamped = 16'd1;
        else if (reg_height > MAX_W16) h_clamped = MAX_W16;
        else                           h_clamped = reg_height;
    end

    assign last_x  = (gx == cfg_wb1);
    assign last_y  = (gy == cfg_h - 16'd1);
    assign eol_err = (last_x != s_axis_tlast);
    assign fg0     = lat_mask ? s_axis_tdata[0] : ((s_axis_tdata[7:0] > lat_thresh) ^ lat_pol);
    assign fg1     = lat_mask ? s_axis_tdata[8] : ((s_axis_tdata[15:8] > lat_thresh) ^ lat_pol);

    always_comb begin
        s_axis_tready = 1'b0; o_valid = 1'b0; o_b0 = 1'b0; o_b1 = 1'b0; o_eol = 1'b0; o_eof = 1'b0;
        o_abort = 1'b0; framing_err_pulse = 1'b0; start = 1'b0;
        case (state)
            S_FRAME: begin
                if (s_axis_tvalid) begin
                    if (s_axis_tuser && !first_px) begin
                        o_valid = 1'b1; o_abort = 1'b1; framing_err_pulse = o_ready;
                    end else if (eol_err) begin
                        o_valid = 1'b1; o_abort = 1'b1; s_axis_tready = o_ready; framing_err_pulse = o_ready;
                    end else begin
                        o_valid = 1'b1;
                        o_b0 = fg0;
                        o_b1 = fg1 && !(last_x && lat_odd);   // odd width: high pixel of the last beat is padding
                        o_eol = last_x;
                        o_eof = last_x && last_y;
                        s_axis_tready = o_ready;
                    end
                end
            end
            default: begin
                if (s_axis_tvalid) begin
                    if (s_axis_tuser) start = !in_flight;
                    else begin
                        s_axis_tready = 1'b1;
                        framing_err_pulse = (state == S_IDLE);
                    end
                end
            end
        endcase
    end

    always_ff @(posedge clk) begin
        if (rst) begin
            state <= S_IDLE; in_flight <= 1'b0; first_px <= 1'b0; gx <= '0; gy <= '0;
            cfg_w <= 16'd64; cfg_h <= 16'd64; cfg_wb1 <= 16'd31; cfg_min_area <= '0;
            lat_thresh <= 8'd127; lat_pol <= 1'b0; lat_mask <= 1'b0; lat_odd <= 1'b0;
        end else begin
            if (start)           in_flight <= 1'b1;
            else if (frame_done) in_flight <= 1'b0;
            if (start) begin
                state <= S_FRAME; first_px <= 1'b1; gx <= '0; gy <= '0;
                cfg_w <= w_clamped; cfg_h <= h_clamped; cfg_wb1 <= (w_clamped - 16'd1) >> 1;
                cfg_min_area <= reg_min_area;
                lat_thresh <= reg_thresh; lat_pol <= reg_polarity; lat_mask <= reg_mask_mode;
                lat_odd <= w_clamped[0];
            end else if (state == S_FRAME && s_axis_tvalid && o_ready) begin
                if (s_axis_tuser && !first_px) state <= S_IDLE;
                else if (eol_err) state <= S_DROP;
                else begin
                    first_px <= 1'b0;
                    if (last_x) begin
                        gx <= '0;
                        if (last_y) begin gy <= '0; state <= S_IDLE; end
                        else gy <= gy + 16'd1;
                    end else gx <= gx + 16'd1;
                end
            end
        end
    end
endmodule
