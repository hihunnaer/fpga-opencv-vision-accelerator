// Formal-only composition (review round 2, F15): the real RTL of frame_guard,
// pipe_track and shadow_regs, wired exactly as in rtl/isp_top.sv
//   latch = frame_guard.start, pipe_empty = pipe_track.pipe_empty,
//   pipe_track.emit = frame_guard.emit, guard/tracker reset = datapath reset,
//   shadow reset = hard reset.
// The rest of the datapath is abstracted: the window generators' busy flags,
// the CSC output valid (a pixel leaving the pipeline, in order), ce, the
// datapath reset (soft reset) and the live register values (AXI writes) are
// free inputs, constrained only by "a pixel cannot leave an empty pipeline
// (no underflow) nor the cycle it enters" and "the hard reset implies the
// datapath reset".  MAX_W = MAX_H = 4, a W-bit stand-in for the register set.
//
// Properties (abc pdr, unbounded; smtbmc BMC depth 24):
//   P1  the shadow set changes only at an edge where frame_guard started a
//       frame with an empty pipeline: no pixel between the guard output and
//       the CSC output (inflight == 0) and both window generators idle;
//   P2  every pixel handed to the datapath sees ONE configuration: a pixel is
//       picked non-deterministically when the guard emits it, the shadow
//       value it is processed with is recorded (the value after that edge: the
//       first pixel of a frame is emitted with the strobe), and the shadow set
//       must keep that value until the pixel leaves the pipeline (its
//       position in the in-order pipeline counts down on every departure) or
//       the datapath is flushed;
//   P3  inflight never underflows / wraps (sanity of the tracker).
// Macro SHADOW_TOP_COVER: reachability (a pixel tracked across a later strobe
// attempt, back-to-back frames).
module shadow_top_props #(
    parameter MAX_W = 4,
    parameter MAX_H = 4,
    parameter W     = 6,
    parameter [W-1:0] RST = 6'h2B,
    parameter IFW   = 6
) (
    input  logic         clk,
    input  logic         rst,            // hard reset
    input  logic         dp_rst,         // datapath reset (hard or stretched soft reset)
    input  logic         ce,
    input  logic         enable,
    input  logic [11:0]  cfg_width,
    input  logic [11:0]  cfg_height,
    input  logic         s_valid,
    input  logic [11:0]  s_data,
    input  logic         s_sof,
    input  logic         s_eol,
    input  logic         w1_busy,
    input  logic         w2_busy,
    input  logic         out_valid,      // CSC output register valid (leaves on ce)
    input  logic [W-1:0] live,
    input  logic         pick            // track the pixel emitted in this cycle
);
    logic        s_ready, emit, o_valid, o_drop, o_xodd, o_yodd, start, abort, in_frame;
    logic [11:0] o_data;
    logic [3:0]  err, err_sticky;
    logic [IFW-1:0] inflight;
    logic        pipe_empty;
    logic [W-1:0] shadow;

    frame_guard #(.MAX_W(MAX_W), .MAX_H(MAX_H)) u_guard (
        .clk(clk), .rst(dp_rst), .sticky_rst(rst), .ce(ce), .enable(enable), .pipe_empty(pipe_empty),
        .cfg_width(cfg_width), .cfg_height(cfg_height),
        .s_valid(s_valid), .s_data(s_data), .s_sof(s_sof), .s_eol(s_eol), .s_ready(s_ready),
        .emit(emit), .o_valid(o_valid), .o_data(o_data), .o_drop(o_drop), .o_xodd(o_xodd), .o_yodd(o_yodd),
        .start(start), .abort(abort), .err(err), .err_sticky(err_sticky), .err_clr(4'd0), .in_frame(in_frame)
    );
    pipe_track #(.IFW(IFW)) u_track (
        .clk(clk), .rst(dp_rst), .ce(ce), .emit(emit), .out_valid(out_valid), .w1_busy(w1_busy),
        .w2_busy(w2_busy), .inflight(inflight), .pipe_empty(pipe_empty)
    );
    shadow_regs #(.W(W), .RST(RST)) u_shadow (
        .clk(clk), .rst(rst), .latch(start), .live(live), .shadow(shadow)
    );

    // ---------------- environment ----------------
    reg f_pv = 1'b0;
    always @(posedge clk) f_pv <= 1'b1;
    wire leave = ce && out_valid;
    always @(*) begin
        if (!f_pv) assume (rst);
        if (rst) assume (dp_rst);
        // a pixel can only leave a non-empty pipeline, and not in the cycle it enters
        if (inflight == '0) assume (!leave);
        // bounded pipeline depth of the abstraction (the counter cannot wrap)
        assume (inflight < {IFW{1'b1}});
        assume (cfg_width >= 12'd2 && cfg_width <= MAX_W);
        assume (cfg_height >= 12'd2 && cfg_height <= MAX_H);
    end

    // ---------------- tracked pixel ----------------
    reg           t_on;              // a pixel is tracked
    reg [IFW-1:0] t_pos;             // pixels ahead of it + 1 (it leaves when this reaches 0)
    reg [W-1:0]   t_cfg;             // configuration it is processed with
    wire [W-1:0]  shadow_next = rst ? RST : (start ? live : shadow);
    always @(posedge clk) begin
        if (dp_rst) begin
            t_on <= 1'b0;
        end else if (t_on) begin
            if (leave) begin
                t_pos <= t_pos - 1'b1;
                if (t_pos == 1) t_on <= 1'b0;
            end
        end else if (emit && pick) begin
            t_on  <= 1'b1;
            t_pos <= inflight + 1'b1 - (leave ? 1'b1 : 1'b0);
            t_cfg <= shadow_next;
        end
    end

    reg         p_start, p_pe, p_rst, p_ifz, p_busy;
    reg [W-1:0] p_shadow;
    always @(posedge clk) begin
        p_start  <= start;
        p_pe     <= pipe_empty;
        p_ifz    <= (inflight == '0);
        p_busy   <= w1_busy || w2_busy;
        p_rst    <= rst;
        p_shadow <= shadow;
    end

`ifndef SHADOW_TOP_COVER
    always @(posedge clk) if (f_pv && !rst) begin
        // P1: the shadow set changes only on a frame start with an empty pipeline
        if (!p_rst && shadow != p_shadow) assert (p_start && p_pe && p_ifz && !p_busy);
        // P2: a tracked pixel sees one configuration until it leaves (or the datapath is flushed)
        if (t_on && !dp_rst) assert (shadow == t_cfg);
        // P3: tracker sanity: the tracked pixel is inside the counted occupancy
        if (t_on) assert (t_pos != '0 && t_pos <= inflight);
    end
`else
    always @(posedge clk) if (f_pv && !rst && !dp_rst) begin
        cover (t_on && t_pos == 1 && leave);                    // a tracked pixel leaves normally
        cover (t_on && start == 1'b0 && s_valid && s_sof && in_frame == 1'b0 && enable);  // SOF waits
        cover (p_start && shadow != p_shadow);                  // a strobe changes the set
    end
`endif
endmodule
