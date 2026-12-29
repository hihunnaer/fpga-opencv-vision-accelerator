// pipe_track -- pipeline-occupancy tracker of isp_top (spec §2).
// inflight = pixels between the frame_guard output register and the CSC
// output register (exact counter: +1 when the guard emits a pixel, -1 when a
// pixel leaves CSC on ce); pipe_empty = no such pixel and neither window
// generator busy.  frame_guard accepts the SOF of a new frame (and isp_top
// latches the shadow register set) only when pipe_empty = 1.
// Separate module so that the formal check formal/shadow_top.sby composes the
// real RTL of frame_guard + pipe_track + shadow_regs (review round 2, F15).
module pipe_track #(
    parameter IFW = 14
) (
    input  logic           clk,
    input  logic           rst,            // datapath reset (flush: every pixel is discarded)
    input  logic           ce,
    input  logic           emit,           // frame_guard loads a pixel into its output register
    input  logic           out_valid,      // CSC output register holds a pixel (it leaves on ce)
    input  logic           w1_busy,
    input  logic           w2_busy,
    output logic [IFW-1:0] inflight,
    output logic           pipe_empty
);
    always_ff @(posedge clk) begin
        if (rst) inflight <= '0;
        else if (emit && !(ce && out_valid)) inflight <= inflight + 1'b1;
        else if (!emit && (ce && out_valid)) inflight <= inflight - 1'b1;
    end
    assign pipe_empty = (inflight == '0) && !w1_busy && !w2_busy;
endmodule
