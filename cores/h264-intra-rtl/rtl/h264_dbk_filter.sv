// h264_dbk_filter.sv -- one deblocking "line" (H.264 8.7.2.3 / 8.7.2.4), combinational.
// Luma: p[0..3], q[0..3]; chroma (chroma=1): p[0..1], q[0..1] used, p2/p3/q2/q3 passed through.
// Bit-exact with golden/deblock.py filter_line(). bS 0 => unchanged.
module h264_dbk_filter (
    input  logic [31:0] p,          // p0 at [7:0], p1 [15:8], p2 [23:16], p3 [31:24]
    input  logic [31:0] q,          // q0 at [7:0] ...
    input  logic [2:0]  bs,         // 0..4
    input  logic        chroma,
    input  logic [7:0]  alpha,
    input  logic [4:0]  beta,
    input  logic [4:0]  tc0,
    output logic [31:0] po,
    output logic [31:0] qo
);
    function automatic [7:0] clip1(input logic signed [11:0] v);
        begin
            if (v < 0) clip1 = 8'd0;
            else if (v > 12'sd255) clip1 = 8'd255;
            else clip1 = v[7:0];
        end
    endfunction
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

    always_comb begin
        logic [7:0] p0, p1, p2, p3, q0, q1, q2, q3;
        logic       fl, apb, aqb, strongp, strongq;
        logic signed [11:0] sp0, sp1, sp2, sp3, sq0, sq1, sq2, sq3, tc, tcl, delta, d1, avg;
        {p3, p2, p1, p0} = p;
        {q3, q2, q1, q0} = q;
        sp0 = 12'(p0); sp1 = 12'(p1); sp2 = 12'(p2); sp3 = 12'(p3);
        sq0 = 12'(q0); sq1 = 12'(q1); sq2 = 12'(q2); sq3 = 12'(q3);
        po = p; qo = q; d1 = 12'sd0;
        fl  = (bs != 3'd0) && (absd(p0, q0) < alpha) && (absd(p1, p0) < {3'b0, beta}) && (absd(q1, q0) < {3'b0, beta});
        apb = absd(p2, p0) < {3'b0, beta};
        aqb = absd(q2, q0) < {3'b0, beta};
        tcl = 12'(tc0);
        tc  = chroma ? (tcl + 12'sd1) : (tcl + (apb ? 12'sd1 : 12'sd0) + (aqb ? 12'sd1 : 12'sd0));
        delta = clip3s(-tc, tc, ((((sq0 - sp0) <<< 2) + (sp1 - sq1) + 12'sd4) >>> 3));
        avg = (sp0 + sq0 + 12'sd1) >>> 1;
        strongp = apb && (absd(p0, q0) < ((alpha >> 2) + 8'd2));
        strongq = aqb && (absd(p0, q0) < ((alpha >> 2) + 8'd2));
        if (fl) begin
            if (bs != 3'd4) begin
                po[7:0] = clip1(sp0 + delta);
                qo[7:0] = clip1(sq0 - delta);
                if (!chroma) begin
                    if (apb) begin
                        d1 = clip3s(-tcl, tcl, (sp2 + avg - (sp1 <<< 1)) >>> 1);
                        po[15:8] = 8'(sp1 + d1);
                    end
                    if (aqb) begin
                        d1 = clip3s(-tcl, tcl, (sq2 + avg - (sq1 <<< 1)) >>> 1);
                        qo[15:8] = 8'(sq1 + d1);
                    end
                end
            end else if (chroma) begin
                po[7:0] = 8'((12'sd2 * sp1 + sp0 + sq1 + 12'sd2) >>> 2);
                qo[7:0] = 8'((12'sd2 * sq1 + sq0 + sp1 + 12'sd2) >>> 2);
            end else begin
                if (strongp) begin
                    po[7:0]   = 8'((sp2 + 12'sd2 * sp1 + 12'sd2 * sp0 + 12'sd2 * sq0 + sq1 + 12'sd4) >>> 3);
                    po[15:8]  = 8'((sp2 + sp1 + sp0 + sq0 + 12'sd2) >>> 2);
                    po[23:16] = 8'((12'sd2 * sp3 + 12'sd3 * sp2 + sp1 + sp0 + sq0 + 12'sd4) >>> 3);
                end else begin
                    po[7:0]   = 8'((12'sd2 * sp1 + sp0 + sq1 + 12'sd2) >>> 2);
                end
                if (strongq) begin
                    qo[7:0]   = 8'((sp1 + 12'sd2 * sp0 + 12'sd2 * sq0 + 12'sd2 * sq1 + sq2 + 12'sd4) >>> 3);
                    qo[15:8]  = 8'((sp0 + sq0 + sq1 + sq2 + 12'sd2) >>> 2);
                    qo[23:16] = 8'((12'sd2 * sq3 + 12'sd3 * sq2 + sq1 + sq0 + sp0 + 12'sd4) >>> 3);
                end else begin
                    qo[7:0]   = 8'((12'sd2 * sq1 + sq0 + sp1 + 12'sd2) >>> 2);
                end
            end
        end
    end
endmodule
