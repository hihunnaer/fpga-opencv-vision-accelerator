// Optional post-WTA stage (stretch): left-right consistency check, uniqueness ratio and
// Q4 parabola sub-pixel refinement. All three use the aggregated cost S that the WTA saw.
//
//   LR check : right view by diagonal search, dR(xr) = argmin_{d: xr+d<W} S(xr+d, d), lowest d
//              on ties; the left pixel is invalid if x-dL < 0 or |dL - dR(x-dL)| > LR_THR.
//              Streaming: a D-entry accumulator array acc[k] (k = 0..D-1) holds the partial
//              (min S, argmin) of right pixel xr = x - k. Every tick it shifts by one and entry k
//              takes the candidate (S(x,k), k) only if k <= x (same row), so entries of the
//              previous row finish untouched. acc[D-1] is then final; a D-deep shift register of
//              final values gives dR(x - j) for the left pixel that is D ticks old.
//   uniqueness: invalid if some d with |d - dL| > 1 has S[d]*(100-U) < S[dL]*100 (OpenCV rule).
//   sub-pixel : Q4 = dL*16 + floor((32*(a-b) + den) / (2*den)), den = 2*(a+b-2c),
//              a,c,b = S[dL-1], S[dL], S[dL+1]; offset 0 at the borders or when den = 0.
// Output latency K ticks after the WTA result (stage e): K = D - WTA_LAT + 1 with LRU, 3 with
// only SUBPIX, 0 with neither. The mask travels as a flag to the median and is applied after it.
module post_wta #(
    parameter D = 64,
    parameter LRU = 0,
    parameter SUBPIX = 0,
    parameter WTA_LAT = 3
) (
    input  wire                   clk,
    input  wire                   ce,
    input  wire                   rst,
    // stage d (S register) and its column
    input  wire [D*8-1:0]         S_d,
    input  wire [10:0]            x_d,
    // stage e (WTA result)
    input  wire [$clog2(D)-1:0]   disp_e,
    input  wire                   live_e,
    input  wire [10:0]            x_e,
    input  wire signed [12:0]     y_e,
    // configuration (latched per frame)
    input  wire                   lr_en,
    input  wire [2:0]             lr_thr,
    input  wire [6:0]             uniq,
    // output
    output wire [$clog2(D)+4*SUBPIX-1:0] dval,
    output wire                   bad,
    output wire                   live_o,
    output wire [10:0]            x_o,
    output wire signed [12:0]     y_o
);
    localparam DB = $clog2(D);
    localparam OW = DB + 4 * SUBPIX;
    localparam K  = (LRU != 0) ? (D - WTA_LAT + 1) : ((SUBPIX != 0) ? 3 : 0);
    localparam SW = 25;                                  // sideband {live, x, y}
    localparam LVL = $clog2(D);
    localparam TL = (LVL + 1) / 2;                       // masked min tree latency (REG_EVERY=2)
    localparam ULAT = 2 + TL;

    initial begin
        if (LRU != 0 && (ULAT > K || 3 > K)) begin
            $display("post_wta: latency %0d too short for uniqueness (%0d) / sub-pixel (3)", K, ULAT);
            $finish;
        end
    end

    // ---------------- S aligned with the WTA result (stage e) ----------------
    wire [D*8-1:0] S_e;
    generate
        if (LRU != 0 || SUBPIX != 0) begin : sdly
            reg [D*8-1:0] sd [0:WTA_LAT-1];
            integer i;
            always @(posedge clk) if (ce) begin
                sd[0] <= S_d;
                for (i = 1; i < WTA_LAT; i = i + 1) sd[i] <= sd[i-1];
            end
            assign S_e = sd[WTA_LAT-1];
        end else begin : nosdly
            assign S_e = S_d;
        end
    endgenerate

    // ---------------- generic K-tick delay of the stage-e sideband and disparity ----------------
    function [OW-1:0] zext;
        input [DB-1:0] v;
        begin
            zext = {{(OW-DB){1'b0}}, v};
        end
    endfunction

    generate
        if (K == 0) begin : passthru
            assign dval   = zext(disp_e);
            assign bad    = 1'b0;
            assign live_o = live_e;
            assign x_o    = x_e;
            assign y_o    = y_e;
        end else begin : proc
            // sideband + raw disparity delayed by K ticks (sbk[K-1] is the output); the live bit
            // has its own reset shift register
            reg [SW+DB-1:0] sbk [0:K-1];
            reg [K-1:0]     lv;
            integer i;
            always @(posedge clk) begin
                if (ce) begin
                    sbk[0] <= {live_e, x_e, y_e, disp_e};
                    for (i = 1; i < K; i = i + 1) sbk[i] <= sbk[i-1];
                end
                if (rst) lv <= {K{1'b0}};
                else if (ce) begin
                    lv[0] <= live_e;
                    for (i = 1; i < K; i = i + 1) lv[i] <= lv[i-1];
                end
            end
            wire [SW+DB-1:0] o = sbk[K-1];
            assign live_o = lv[K-1];
            assign x_o    = o[DB+13 +: 11];
            assign y_o    = o[DB +: 13];
            wire [DB-1:0] dl_o = o[DB-1:0];

            // ---------- uniqueness (latency ULAT, then delayed to K) ----------
            wire ubad_k;
            if (LRU != 0) begin : u
                reg [D*8-1:0] m1;
                reg [7:0]     s1_1;
                reg [DB-1:0]  dl_1;
                integer d;
                always @(posedge clk) if (ce) begin
                    for (d = 0; d < D; d = d + 1)
                        m1[d*8 +: 8] <= ((d > disp_e + 1) || (d + 1 < disp_e)) ? S_e[d*8 +: 8] : 8'hFF;
                    s1_1 <= S_e[disp_e*8 +: 8];
                    dl_1 <= disp_e;
                end
                wire [7:0] s2;
                min_tree #(.N(D), .W(8), .REG_EVERY(2)) u_min (.clk(clk), .ce(ce), .din(m1), .dmin(s2));
                // s1 delayed by the tree latency
                reg [7:0] s1d [0:TL];
                always @(posedge clk) if (ce) begin
                    s1d[0] <= s1_1;
                    for (d = 1; d <= TL; d = d + 1) s1d[d] <= s1d[d-1];
                end
                wire [7:0] s1t = (TL == 0) ? s1_1 : s1d[TL-1];
                // all lanes with |d - dL| > 1 are real S values (<= 252); 8'hFF marks the excluded
                // lanes. With D >= 4 at least one lane is always far, so s2 <= 252 is a real value.
                wire [15:0] lhs = {8'd0, s2} * {9'd0, (7'd100 - uniq)};
                wire [15:0] rhs = {8'd0, s1t} * 16'd100;
                reg [K:0] ubd;
                always @(posedge clk) if (ce) begin
                    ubd[0] <= (uniq != 7'd0) && (lhs < rhs);
                    for (d = 1; d <= K; d = d + 1) ubd[d] <= ubd[d-1];
                end
                // ubd[0] is valid ULAT ticks after stage e; take it K ticks after stage e
                assign ubad_k = ubd[K - ULAT];
                wire unused_u = ^dl_1;
            end else begin : nou
                assign ubad_k = 1'b0;
            end

            // ---------- LR check ----------
            wire lrbad_k;
            if (LRU != 0) begin : lr
                reg [8+DB-1:0] acc [0:D-1];      // {min S, argmin d}
                reg [DB-1:0]   fin [0:D-1];      // fin[j] = final dR(x - j) for the left pixel being checked
                integer k;
                always @(posedge clk) if (ce) begin
                    acc[0] <= {S_d[7:0], {DB{1'b0}}};
                    for (k = 1; k < D; k = k + 1) begin
                        if ((k <= x_d) && (S_d[k*8 +: 8] < acc[k-1][DB +: 8]))
                            acc[k] <= {S_d[k*8 +: 8], k[DB-1:0]};
                        else
                            acc[k] <= acc[k-1];
                    end
                    fin[0] <= acc[D-1][DB-1:0];
                    for (k = 1; k < D; k = k + 1) fin[k] <= fin[k-1];
                end
                // During tick T_e(x)+K-1 = T_d(x)+D: acc[D-1] holds dR(x) and fin[j] holds dR(x-1-j).
                wire [SW+DB-1:0] p = (K >= 2) ? sbk[K-2] : {live_e, x_e, y_e, disp_e};
                wire [DB-1:0] dl = p[DB-1:0];
                wire [10:0]   xl = p[DB+13 +: 11];
                reg  [DB-1:0] dr;
                always @* begin
                    dr = acc[D-1][DB-1:0];
                    for (k = 1; k < D; k = k + 1) if (dl == k) dr = fin[k-1];
                end
                wire [DB:0] diff = (dl > dr) ? ({1'b0, dl} - {1'b0, dr}) : ({1'b0, dr} - {1'b0, dl});
                reg lrb;
                always @(posedge clk) if (ce) lrb <= lr_en && (({{(11-DB){1'b0}}, dl} > xl) || ({8'd0, diff} > {{(DB+6){1'b0}}, lr_thr}));
                assign lrbad_k = lrb;
            end else begin : nolr
                assign lrbad_k = 1'b0;
            end
            assign bad = lrbad_k | ubad_k;

            // ---------- sub-pixel (latency 3, then delayed to K) ----------
            if (SUBPIX != 0) begin : sp
                reg [7:0] a1, b1, c1;
                reg       in1;
                reg [DB-1:0] dl1, dl2;
                always @(posedge clk) if (ce) begin
                    a1  <= (disp_e == 0)       ? 8'd0 : S_e[(disp_e - 1)*8 +: 8];
                    b1  <= (disp_e == D - 1)   ? 8'd0 : S_e[(disp_e + 1)*8 +: 8];
                    c1  <= S_e[disp_e*8 +: 8];
                    in1 <= (disp_e != 0) && (disp_e != D - 1);
                    dl1 <= disp_e;
                end
                reg signed [15:0] num32;     // 32*(a-b) + den
                reg        [11:0] den2;      // 2*den
                reg               ok2;
                wire [10:0] den = {2'd0, a1, 1'b0} + {2'd0, b1, 1'b0} - {1'b0, c1, 2'b0};   // 2*(a+b-2c) >= 0
                always @(posedge clk) if (ce) begin
                    num32 <= $signed({3'd0, a1, 5'd0}) - $signed({3'd0, b1, 5'd0}) + $signed({5'd0, den});
                    den2  <= {den, 1'b0};
                    ok2   <= in1 && (den != 11'd0);
                    dl2   <= dl1;
                end
                // q = floor(num32 / den2) in [-8, 8]: the largest k with k*den2 <= num32
                reg signed [4:0] q;
                integer kk;
                always @* begin
                    q = -5'sd8;
                    for (kk = -7; kk <= 8; kk = kk + 1)
                        if ($signed(kk[15:0]) * $signed({4'd0, den2}) <= num32) q = kk[4:0];
                end
                reg [OW-1:0] q4;
                always @(posedge clk) if (ce)
                    q4 <= {dl2, 4'b0000} + (ok2 ? {{(OW-5){q[4]}}, q} : {OW{1'b0}});
                // q4 is valid 3 ticks after stage e; delay to K
                if (K == 3) begin : k3
                    assign dval = q4;
                end else begin : kd
                    reg [OW-1:0] qd [0:K-4];
                    integer j;
                    always @(posedge clk) if (ce) begin
                        qd[0] <= q4;
                        for (j = 1; j <= K - 4; j = j + 1) qd[j] <= qd[j-1];
                    end
                    assign dval = qd[K-4];
                end
            end else begin : nosp
                assign dval = zext(dl_o);
            end
        end
    endgenerate
endmodule
