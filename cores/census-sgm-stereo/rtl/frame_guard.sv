// Input framing guard + virtual-raster tick generator.
//
// Every clock-enable tick (ce) advances the whole datapath by one raster position.
// RUN   : one tick per accepted input pixel (x, y).
// FLUSH : after the last pixel (or after a framing error) the guard keeps ticking
//         with s_axis_tready low and pixel 0 at positions (x, y >= ...), which drains
//         2 census lines + 1 median line + the fixed pipeline latency, until the
//         output stage reports that the frame's last pixel (W-1, H-1) was pushed.
//         An aborted frame is therefore padded to a full W x H output frame.
//         Frames never overlap in the pipeline, so one latched config is enough.
// Errors (sticky in STATUS, resync at the next SOF):
//   early SOF  : TUSER inside a frame. The SOF pixel is held, the current frame is
//                padded, then the held pixel starts the next frame (no data lost).
//   short line : TLAST before x = W-1  -> pad, then discard input until SOF.
//   long line  : no TLAST at x = W-1   -> pad, then discard input until SOF.
//   no SOF     : pixel without TUSER while idle -> dropped.
module frame_guard #(
    parameter CENSUS_R = 2           // census radius: the last needed tick row is H + CENSUS_R
) (
    input  wire        clk,
    input  wire        rst,
    input  wire        enable,
    input  wire [10:0] w_cfg,        // register values, latched at SOF
    input  wire [11:0] h_cfg,
    input  wire [15:0] s_tdata,
    input  wire        s_tvalid,
    output wire        s_tready,
    input  wire        s_tuser,
    input  wire        s_tlast,
    input  wire        ce_ok,        // output skid has room
    input  wire        eof_push,     // last pixel of the frame pushed this tick
    output wire        ce,
    output wire        start,        // first tick of a frame (latch config)
    output wire [15:0] t_pix,
    output wire [10:0] t_x,
    output wire signed [12:0] t_y,
    output wire        t_live,       // 0 for flush ticks at y >= H+CENSUS_R+1 (never needed)
    output reg  [10:0] W,            // latched frame geometry
    output reg  [11:0] H,
    output wire [3:0]  err_set,
    output wire        busy
);
    localparam S_IDLE = 3'd0, S_RUN = 3'd1, S_FLUSH = 3'd2, S_DISCARD = 3'd3, S_HELD = 3'd4;
    reg [2:0]  st;
    reg [10:0] xi;
    reg signed [12:0] yi;
    reg        hold_v;
    reg [15:0] hold_d;
    reg        disc_after;

    wire acc_state = (st == S_IDLE) || (st == S_RUN) || (st == S_DISCARD);
    assign s_tready = ce_ok && enable && acc_state;
    wire fire = s_tvalid && s_tready;

    wire sof_start = fire && s_tuser && ((st == S_IDLE) || (st == S_DISCARD));
    wire held_start = (st == S_HELD) && ce_ok;
    assign start = sof_start || held_start;
    wire run_tick = fire && !s_tuser && (st == S_RUN);
    wire flush_tick = (st == S_FLUSH) && ce_ok;
    assign ce = start || run_tick || flush_tick;

    assign t_pix = (st == S_HELD) ? hold_d : (st == S_FLUSH) ? 16'd0 : s_tdata;
    assign t_x = start ? 11'd0 : xi;
    assign t_y = start ? 13'sd0 : yi;
    // The last output (W-1,H-1) only depends on ticks with y <= H+R: its census
    // centre column is gathered at y = H+R-1, its median column at y = H+R (R = CENSUS_R,
    // 2 for 5x5, 3 for 7x7). Ticks at y >= H+R+1 only push data out; marking them dead guarantees that stale flush
    // entries left in the pipeline can never look valid to the next frame.
    localparam [12:0] LIVE_ROWS = CENSUS_R[12:0] + 13'd1;
    assign t_live = !((st == S_FLUSH) && (yi >= $signed({1'b0, H}) + $signed(LIVE_ROWS)));

    // geometry used for the checks of this tick (the first tick sees the new config)
    wire [10:0] w_now = start ? w_cfg : W;
    wire [11:0] h_now = start ? h_cfg : H;
    wire last_col = (t_x == w_now - 11'd1);
    wire last_row = (t_y == $signed({1'b0, h_now}) - 13'sd1);
    wire pix_tick = start || run_tick;
    wire tlast_now = (st == S_HELD) ? 1'b0 : s_tlast;   // a held SOF pixel never carries TLAST (W >= 16)
    wire e_short = pix_tick && tlast_now && !last_col;
    wire e_long  = pix_tick && !tlast_now && last_col;
    wire e_sof   = fire && s_tuser && (st == S_RUN);
    wire e_nosof = fire && !s_tuser && (st == S_IDLE);
    assign err_set = {e_nosof, e_long, e_short, e_sof};
    assign busy = (st != S_IDLE);

    always @(posedge clk) begin
        if (rst) begin
            st <= S_IDLE; xi <= 11'd0; yi <= 13'sd0; hold_v <= 1'b0; hold_d <= 16'd0;
            disc_after <= 1'b0; W <= 11'd16; H <= 12'd1;
        end else begin
            if (start) begin
                W <= w_cfg;
                H <= h_cfg;
                hold_v <= 1'b0;
                disc_after <= 1'b0;
            end
            if (ce) begin
                if (last_col) begin xi <= 11'd0; yi <= t_y + 13'sd1; end
                else begin xi <= t_x + 11'd1; yi <= t_y; end
            end
            case (st)
                S_IDLE, S_DISCARD: if (sof_start) begin
                    if (e_short || e_long) begin st <= S_FLUSH; disc_after <= 1'b1; end
                    else st <= S_RUN;
                end
                S_HELD: if (held_start) st <= S_RUN;
                S_RUN: begin
                    if (e_sof) begin
                        st <= S_FLUSH; hold_v <= 1'b1; hold_d <= s_tdata;
                    end else if (run_tick) begin
                        if (e_short || e_long) begin st <= S_FLUSH; disc_after <= 1'b1; end
                        else if (last_col && last_row) st <= S_FLUSH;
                    end
                end
                S_FLUSH: if (eof_push) st <= hold_v ? S_HELD : (disc_after ? S_DISCARD : S_IDLE);
                default: st <= S_IDLE;
            endcase
        end
    end
endmodule
