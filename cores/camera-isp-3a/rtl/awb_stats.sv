// AWB statistics (post-DPC, pre-WB).  Per colour R, G (=Gr+Gb), B: 36-bit sum
// and 22-bit count of pixels with DARK < v < SAT.  Double-buffered.
//
// Statistics belong to the *delivered* frame (spec §3.4, review round 2 N1):
//  * at the last pixel of a non-aborted frame (no pixel with drop=1) the
//    accumulating bank is complete and `pend` is set;
//  * they are published when the frame's last pixel enters the output skid
//    buffer (`commit` = isp_top eof_push: from then on the frame is delivered
//    and counted in FRAMES_OUT).  `done` = commit && pend pulses in that cycle;
//    the accumulating bank is copied to the visible bank only if `accept` is
//    high then (axil_regs: stats_ready == 0 or the firmware ack lands in the
//    same cycle); otherwise the visible bank stays frozen and the frame's
//    statistics are discarded (axil_regs sets stats_overrun);
//  * a soft reset (rst = datapath reset) between the two clears `pend`: the
//    frame is counted as aborted (soft_abort) and its statistics are never
//    published (no stats_ready / irq / overrun for it).
// The accumulating bank is stable between its last pixel and `commit`: the
// next frame cannot start before the pipeline is empty, i.e. after commit.
// The visible bank is reset by the hard reset only (vis_rst), so a soft reset
// never changes AWB_* (in particular not while stats_ready = 1).
// 2 pipeline stages, advance on ce.
module awb_stats (
    input  logic         clk,
    input  logic         rst,           // datapath reset (hard or soft)
    input  logic         vis_rst,       // hard reset only: visible bank
    input  logic         ce,
    input  logic         in_valid,
    input  logic [11:0]  in_pix,
    input  logic         in_xin,        // column inside the statistics window (STATS_X0..X1)
    input  logic         in_drop,
    input  logic         in_xodd,
    input  logic         in_yodd,
    input  logic         in_sof,
    input  logic         in_eof,
    input  logic [1:0]   cfa_phase,
    input  logic [11:0]  dark_thr,
    input  logic [11:0]  sat_thr,
    input  logic         commit,        // the frame's last pixel enters the output buffer (isp_top eof_push)
    output logic         done,          // statistics of a delivered frame are ready to publish (combinational)
    input  logic         accept,        // copy this frame's statistics to the visible bank
    output logic [107:0] sum_vis,       // {B, G, R} x 36
    output logic [65:0]  cnt_vis        // {B, G, R} x 22
);
    // stage 1: classify
    logic        v1, sof1, eof1, drop1;
    logic [2:0]  hit1;                  // one-hot colour if in range
    logic [11:0] pix1;

    logic       ry, rx, inr;
    logic [2:0] colhot;
    assign ry  = in_yodd ^ cfa_phase[1];
    assign rx  = in_xodd ^ cfa_phase[0];
    assign colhot = ({ry, rx} == 2'b00) ? 3'b001 : (({ry, rx} == 2'b11) ? 3'b100 : 3'b010);
    assign inr = in_xin && (in_pix > dark_thr) && (in_pix < sat_thr);

    always_ff @(posedge clk) begin
        if (rst)     v1 <= 1'b0;
        else if (ce) v1 <= in_valid;
    end
    always_ff @(posedge clk) begin
        if (ce) begin
            hit1  <= inr ? colhot : 3'b000;
            pix1  <= in_pix;
            sof1  <= in_sof;
            eof1  <= in_eof;
            drop1 <= in_drop;
        end
    end

    // stage 2: accumulate
    logic [107:0] acc_sum, nsum;
    logic [65:0]  acc_cnt, ncnt;
    logic         fdrop;                // the frame being accumulated saw a drop pixel

    integer c;
    always_comb begin
        for (c = 0; c < 3; c = c + 1) begin
            nsum[c*36 +: 36] = (sof1 ? 36'd0 : acc_sum[c*36 +: 36]) + (hit1[c] ? {24'd0, pix1} : 36'd0);
            ncnt[c*22 +: 22] = (sof1 ? 22'd0 : acc_cnt[c*22 +: 22]) + (hit1[c] ? 22'd1 : 22'd0);
        end
    end

    logic last, pend;
    assign last = ce && v1 && eof1 && !(drop1 || (fdrop && !sof1));   // last pixel of a non-aborted frame
    assign done = commit && pend;

    always_ff @(posedge clk) begin
        if (rst) begin
            fdrop <= 1'b0;
            pend  <= 1'b0;
        end else begin
            if (ce && v1) begin
                fdrop <= drop1 | (fdrop & ~sof1);
            end
            if (last)        pend <= 1'b1;
            else if (commit) pend <= 1'b0;
        end
    end
    always_ff @(posedge clk) begin
        if (vis_rst) begin
            sum_vis <= '0;
            cnt_vis <= '0;
        end else if (done && accept) begin
            sum_vis <= acc_sum;
            cnt_vis <= acc_cnt;
        end
    end
    always_ff @(posedge clk) begin
        if (ce && v1) begin
            acc_sum <= nsum;
            acc_cnt <= ncnt;
        end
    end

`ifndef SYNTHESIS
    // publication point: every delivered frame has complete statistics; the bank is not
    // updated between its last pixel and the commit
    always_ff @(posedge clk) if (!rst) begin
        assert (!(last && commit));
        if (commit) assert (pend);
        if (pend) assert (!(ce && v1));
    end
`endif
endmodule
