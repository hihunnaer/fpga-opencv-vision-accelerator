// h264_dbk_filter_p.sv -- pipelined version of h264_dbk_filter (same arithmetic, H.264 8.7.2.3/4).
// Latency 2: inputs at cycle t, outputs (combinational from the stage-B registers) at t+2.
// Stage 1 (registered): filterSamplesFlag, ap/aq < beta, strong-filter conditions, tC,
//                       raw delta and p1/q1 deltas, all strong-filter sums.
// Stage B (registered): Clip3 of the deltas. Output (combinational): final add / clip1 / select.
// Equivalence with golden filter_line: tb/unit/dbk/test_dbk_filter.py (runs both modules).
module h264_dbk_filter_p (
    input  logic        clk,
    input  logic [31:0] p,          // p0 at [7:0], p1 [15:8], p2 [23:16], p3 [31:24]
    input  logic [31:0] q,
    input  logic [2:0]  bs,
    input  logic        chroma,
    input  logic [7:0]  alpha,
    input  logic [4:0]  beta,
    input  logic [4:0]  tc0,
    output logic [31:0] po,
    output logic [31:0] qo
);
    function automatic [7:0] absd(input logic [7:0] a, input logic [7:0] b);
        begin
            absd = (a > b) ? (a - b) : (b - a);
        end
    endfunction
    function automatic signed [11:0] clip3s(input logic signed [11:0] lo, input logic signed [11:0] hi,
                                            input logic signed [11:0] v);
        begin
            if (v < lo) clip3s = lo;
            else if (v > hi) clip3s = hi;
            else clip3s = v;
        end
    endfunction
    function automatic [7:0] clip1(input logic signed [11:0] v);
        begin
            if (v < 0) clip1 = 8'd0;
            else if (v > 12'sd255) clip1 = 8'd255;
            else clip1 = v[7:0];
        end
    endfunction

    // ---------------- stage 1
    logic [31:0] r_p, r_q;
    logic        r_fl, r_bs4, r_chroma, r_apb, r_aqb, r_sp, r_sq;
    logic signed [11:0] r_delta, r_d1p, r_d1q, r_tc, r_tc0;   // raw (unclipped) deltas
    logic [7:0]  r_sp0, r_sp1, r_sp2, r_wp0, r_sq0, r_sq1, r_sq2, r_wq0;   // bS=4 results
    always_ff @(posedge clk) begin
        logic [7:0] p0, p1, p2, p3, q0, q1, q2, q3;
        logic signed [11:0] sp0, sp1, sp2, sp3, sq0, sq1, sq2, sq3, tc, tcl, avg;
        {p3, p2, p1, p0} = p;
        {q3, q2, q1, q0} = q;
        sp0 = 12'(p0); sp1 = 12'(p1); sp2 = 12'(p2); sp3 = 12'(p3);
        sq0 = 12'(q0); sq1 = 12'(q1); sq2 = 12'(q2); sq3 = 12'(q3);
        r_p <= p; r_q <= q; r_chroma <= chroma; r_bs4 <= (bs == 3'd4);
        r_fl  <= (bs != 3'd0) && (absd(p0, q0) < alpha) && (absd(p1, p0) < {3'b0, beta}) && (absd(q1, q0) < {3'b0, beta});
        r_apb <= absd(p2, p0) < {3'b0, beta};
        r_aqb <= absd(q2, q0) < {3'b0, beta};
        r_sp  <= (absd(p2, p0) < {3'b0, beta}) && (absd(p0, q0) < ((alpha >> 2) + 8'd2));
        r_sq  <= (absd(q2, q0) < {3'b0, beta}) && (absd(p0, q0) < ((alpha >> 2) + 8'd2));
        tcl = 12'(tc0);
        tc  = chroma ? (tcl + 12'sd1)
                     : (tcl + ((absd(p2, p0) < {3'b0, beta}) ? 12'sd1 : 12'sd0) + ((absd(q2, q0) < {3'b0, beta}) ? 12'sd1 : 12'sd0));
        r_tc  <= tc;
        r_tc0 <= tcl;
        r_delta <= ((((sq0 - sp0) <<< 2) + (sp1 - sq1) + 12'sd4) >>> 3);
        avg = (sp0 + sq0 + 12'sd1) >>> 1;
        r_d1p <= (sp2 + avg - (sp1 <<< 1)) >>> 1;
        r_d1q <= (sq2 + avg - (sq1 <<< 1)) >>> 1;
        r_sp0 <= 8'((sp2 + 12'sd2 * sp1 + 12'sd2 * sp0 + 12'sd2 * sq0 + sq1 + 12'sd4) >>> 3);
        r_sp1 <= 8'((sp2 + sp1 + sp0 + sq0 + 12'sd2) >>> 2);
        r_sp2 <= 8'((12'sd2 * sp3 + 12'sd3 * sp2 + sp1 + sp0 + sq0 + 12'sd4) >>> 3);
        r_wp0 <= 8'((12'sd2 * sp1 + sp0 + sq1 + 12'sd2) >>> 2);
        r_sq0 <= 8'((sp1 + 12'sd2 * sp0 + 12'sd2 * sq0 + 12'sd2 * sq1 + sq2 + 12'sd4) >>> 3);
        r_sq1 <= 8'((sp0 + sq0 + sq1 + sq2 + 12'sd2) >>> 2);
        r_sq2 <= 8'((12'sd2 * sq3 + 12'sd3 * sq2 + sq1 + sq0 + sp0 + 12'sd4) >>> 3);
        r_wq0 <= 8'((12'sd2 * sq1 + sq0 + sp1 + 12'sd2) >>> 2);
    end

    // ---------------- stage B: Clip3 of the deltas (registered), everything else carried
    logic [31:0] b_p, b_q;
    logic        b_fl, b_bs4, b_chroma, b_apb, b_aqb, b_sp, b_sq;
    logic signed [11:0] b_delta, b_d1p, b_d1q;
    logic [7:0]  b_sp0, b_sp1, b_sp2, b_wp0, b_sq0, b_sq1, b_sq2, b_wq0;
    always_ff @(posedge clk) begin
        b_p <= r_p; b_q <= r_q; b_fl <= r_fl; b_bs4 <= r_bs4; b_chroma <= r_chroma;
        b_apb <= r_apb; b_aqb <= r_aqb; b_sp <= r_sp; b_sq <= r_sq;
        b_delta <= clip3s(-r_tc, r_tc, r_delta);
        b_d1p <= clip3s(-r_tc0, r_tc0, r_d1p);
        b_d1q <= clip3s(-r_tc0, r_tc0, r_d1q);
        b_sp0 <= r_sp0; b_sp1 <= r_sp1; b_sp2 <= r_sp2; b_wp0 <= r_wp0;
        b_sq0 <= r_sq0; b_sq1 <= r_sq1; b_sq2 <= r_sq2; b_wq0 <= r_wq0;
    end

    // ---------------- output: final add / clip1 / select
    always_comb begin
        po = b_p; qo = b_q;
        if (b_fl) begin
            if (!b_bs4) begin
                po[7:0] = clip1(12'(b_p[7:0]) + b_delta);
                qo[7:0] = clip1(12'(b_q[7:0]) - b_delta);
                if (!b_chroma) begin
                    if (b_apb) po[15:8] = 8'(12'(b_p[15:8]) + b_d1p);
                    if (b_aqb) qo[15:8] = 8'(12'(b_q[15:8]) + b_d1q);
                end
            end else if (b_chroma) begin
                po[7:0] = b_wp0;
                qo[7:0] = b_wq0;
            end else begin
                if (b_sp) begin po[7:0] = b_sp0; po[15:8] = b_sp1; po[23:16] = b_sp2; end
                else           po[7:0] = b_wp0;
                if (b_sq) begin qo[7:0] = b_sq0; qo[15:8] = b_sq1; qo[23:16] = b_sq2; end
                else           qo[7:0] = b_wq0;
            end
        end
    end
endmodule
