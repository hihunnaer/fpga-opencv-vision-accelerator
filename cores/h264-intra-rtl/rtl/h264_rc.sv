// h264_rc.sv -- frame-level rate control (Stretch 4), bit-exact with golden/ratecontrol.py.
//   After every picture leaves the encoder (frame_done, last byte accepted) the QP state is
//   updated from that picture's byte count b and the target T:
//     b >= 2T: +3   2b >= 3T: +2   8b >= 9T: +1   4b <= T: -3   2b <= T: -2   8b <= 7T: -1
//   clamped to [qp_min, qp_max].  q_prev keeps the value before the last update and fd counts
//   finished pictures; stage A picks the QP of picture n from (q_cur, q_prev, fd) so that it is
//   always the value after exactly n-1 updates (see h264_mb_core S_IDLE).  While rate control
//   is disabled both registers follow the CSR QP.
module h264_rc (
    input  logic        clk,
    input  logic        rst_n,
    input  logic        rc_en,
    input  logic [5:0]  cfg_qp,
    input  logic [31:0] target,
    input  logic [5:0]  qp_min,
    input  logic [5:0]  qp_max,
    input  logic        byte_pulse,
    input  logic        frame_done,       // coincides with the last byte_pulse of the picture
    output logic [5:0]  q_cur,
    output logic [5:0]  q_prev,
    output logic [15:0] fd                // pictures finished (wraps)
);
    // timing: target multiples registered (static), the six comparisons registered, then the small
    // add/clamp; q_cur, q_prev and fd still change together (3 cycles after the frame_done cycle)
    logic [31:0] cnt, b_r;
    logic        upd, upd2, upd3;
    logic signed [7:0] d_r;
    logic [35:0] t1x, t2x, t3x, t7x, t9x;
    logic [5:0]  cmp;          // {b>=2T, 2b>=3T, 8b>=9T, 4b<=T, 2b<=T, 8b<=7T}
    always_ff @(posedge clk) begin
        t1x <= 36'(target);
        t2x <= 36'(target) << 1;
        t3x <= (36'(target) << 1) + 36'(target);
        t7x <= (36'(target) << 3) - 36'(target);
        t9x <= (36'(target) << 3) + 36'(target);
    end
    // clamp(q_cur + d) for d = -3..3, registered every cycle (timing: upd3 only selects; q_cur and the
    // limits are stable for many cycles before an update, which comes at most once per picture)
    logic [5:0] qc [7];
    always_ff @(posedge clk) begin
        for (int i = 0; i < 7; i++) begin
            logic signed [7:0] q;
            q = $signed({2'b00, q_cur}) + $signed(8'(i - 3));
            if (q < $signed({2'b00, qp_min})) q = $signed({2'b00, qp_min});
            if (q > $signed({2'b00, qp_max})) q = $signed({2'b00, qp_max});
            qc[i] <= 6'(q);
        end
    end
    always_ff @(posedge clk) begin
        if (!rst_n) begin
            cnt <= '0; b_r <= '0; upd <= 1'b0; upd2 <= 1'b0; upd3 <= 1'b0; fd <= '0; cmp <= '0; d_r <= '0;
            q_cur <= 6'd28; q_prev <= 6'd28;
        end else begin
            upd  <= 1'b0;
            upd2 <= upd;
            upd3 <= upd2;
            if (frame_done) begin
                b_r <= cnt + 32'd1;
                cnt <= '0;
                upd <= 1'b1;
            end else if (byte_pulse) cnt <= cnt + 32'd1;
            if (upd) begin
                logic [35:0] b;
                b = 36'(b_r);
                cmp <= {b >= t2x, (b << 1) >= t3x, (b << 3) >= t9x, (b << 2) <= t1x, (b << 1) <= t1x, (b << 3) <= t7x};
            end
            if (upd2) begin
                if (cmp[5])      d_r <= 8'sd3;
                else if (cmp[4]) d_r <= 8'sd2;
                else if (cmp[3]) d_r <= 8'sd1;
                else if (cmp[2]) d_r <= -8'sd3;
                else if (cmp[1]) d_r <= -8'sd2;
                else if (cmp[0]) d_r <= -8'sd1;
                else             d_r <= 8'sd0;
            end
            if (upd3) begin
                q_prev <= q_cur;
                if (rc_en) q_cur <= qc[3'(d_r + 8'sd3)];
                fd <= fd + 16'd1;
            end
            if (!rc_en) begin q_cur <= cfg_qp; q_prev <= cfg_qp; end
        end
    end
endmodule
