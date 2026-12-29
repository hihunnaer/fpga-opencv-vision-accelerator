// ae_fp64mul -- sequential IEEE-754 binary64 multiplier, round-to-nearest-even.
//
// Reference: golden/aexact/fp64.py fmul(). Operands are non-negative doubles that are
// either +0 or normal. Results outside the normal range saturate (underflow -> min normal,
// overflow -> max finite), exactly like golden fmul(). Sign bits are ignored (treated as 0). Denormals/Inf/NaN unsupported.
//
// Datapath: the 53-bit significands are split into three 18-bit limbs (top limb 17 bits
// + 1 zero), the 9 limb products are formed one per clock on a single 18x18 unsigned
// multiplier with registered inputs and output (-> one ECP5 MULT18X18D), and accumulated
// column by column (column k = sum of a_i*b_j with i+j = k, plus the carry of column k-1):
// each finished column emits 18 product bits. Column sums are < 3*2^36 + 2^22 < 2^38.
// Then two normalise/round cycles.
//
// Protocol: pulse `start` with a/b valid (only when !busy). `done` pulses with y valid
// (y holds until the next start). Latency: done is high 14 clocks after the start clock.
module ae_fp64mul (
    input  wire        clk,
    input  wire        rst_n,
    input  wire        start,
    input  wire [63:0] a,
    input  wire [63:0] b,
    output reg         done,
    output wire        busy,
    output reg  [63:0] y
);
    // ---------------- operand latch ----------------
    reg  [53:0] ma, mb;                // {0, 1.mant}
    reg  [12:0] eab;                   // ea + eb (unbiased later)
    reg         zero;
    reg  [3:0]  step;                  // 0..8 limb-pair issue, 9.. drain
    reg         run;

    // issue schedule: step -> (i, j, last-of-column, final)
    reg  [1:0]  si, sj;
    reg         slast, sfin;
    always @* begin
        si = 2'd0; sj = 2'd0; slast = 1'b0; sfin = 1'b0;
        case (step)
            4'd0: begin si = 2'd0; sj = 2'd0; slast = 1'b1; end
            4'd1: begin si = 2'd0; sj = 2'd1; end
            4'd2: begin si = 2'd1; sj = 2'd0; slast = 1'b1; end
            4'd3: begin si = 2'd0; sj = 2'd2; end
            4'd4: begin si = 2'd1; sj = 2'd1; end
            4'd5: begin si = 2'd2; sj = 2'd0; slast = 1'b1; end
            4'd6: begin si = 2'd1; sj = 2'd2; end
            4'd7: begin si = 2'd2; sj = 2'd1; slast = 1'b1; end
            4'd8: begin si = 2'd2; sj = 2'd2; slast = 1'b1; sfin = 1'b1; end
            default: ;
        endcase
    end
    wire        issue = run && (step <= 4'd8) && !zero;
    wire [17:0] la = (si == 2'd0) ? ma[17:0] : (si == 2'd1) ? ma[35:18] : ma[53:36];
    wire [17:0] lb = (sj == 2'd0) ? mb[17:0] : (sj == 2'd1) ? mb[35:18] : mb[53:36];

    // ---------------- 18x18 multiplier, 2 register stages ----------------
    reg  [17:0] mul_a, mul_b;
    reg  [35:0] mul_p;
    reg  [2:0]  tg1, tg2;              // {valid, last, final}
    always @(posedge clk) begin
        mul_a <= la;
        mul_b <= lb;
        mul_p <= mul_a * mul_b;
    end

    // ---------------- column accumulator ----------------
    reg  [39:0]  col;                  // running column sum (carry-in included)
    reg  [71:0]  plo;                  // product bits [71:0], filled 18 bits per column
    reg  [33:0]  phi;                  // product bits [105:72]
    reg          rnd;                  // round stage pending
    wire [39:0]  csum = col + {4'd0, mul_p};

    // ---------------- normalise + round (from {phi, plo}), two stages ----------------
    // R1: select q / guard / sticky, round-up decision, carry-out (q all ones & round up)
    //     and both exponent candidates. R2: mantissa increment and exponent select.
    // (single-cycle version: sticky OR + 54-bit increment + exponent add = 69 MHz on ECP5)
    wire [105:0] p    = {phi, plo};
    wire         top  = p[105];
    wire [52:0]  q    = top ? p[105:53] : p[104:52];
    wire         g    = top ? p[52] : p[51];
    wire         st   = top ? (|p[51:0]) : (|p[50:0]);
    wire         rup  = g & (st | q[0]);
    wire [12:0]  ex0  = eab - 13'd1023 + {12'd0, top};
    reg  [51:0]  r_q;
    reg          r_rup, r_cy, rnd2;
    reg  [10:0]  r_ex0, r_ex1;
    reg          r_lo0, r_lo1, r_hi0, r_hi1;   // exponent under/overflow without / with carry
    wire [51:0]  mant = r_cy ? 52'd0 : r_q + {51'd0, r_rup};   // carry: q2 = 2^53, mantissa 0

    assign busy = run | rnd | rnd2;

    always @(posedge clk) begin
        if (!rst_n) begin
            run <= 1'b0; rnd <= 1'b0; rnd2 <= 1'b0; done <= 1'b0; step <= 4'd0;
            tg1 <= 3'd0; tg2 <= 3'd0; col <= 40'd0; plo <= 72'd0; phi <= 34'd0;
            y <= 64'd0; ma <= 54'd0; mb <= 54'd0; eab <= 13'd0; zero <= 1'b0;
        end else begin
            done <= 1'b0;
            tg1  <= {issue, slast, sfin};
            tg2  <= tg1;
            if (start) begin
                ma   <= {1'b0, 1'b1, a[51:0]};
                mb   <= {1'b0, 1'b1, b[51:0]};
                eab  <= {2'd0, a[62:52]} + {2'd0, b[62:52]};
                zero <= (a[62:52] == 11'd0) || (b[62:52] == 11'd0);
                run  <= 1'b1;
                step <= 4'd0;
                col  <= 40'd0;
            end else if (run) begin
                if (zero) begin
                    run <= 1'b0; done <= 1'b1; y <= 64'd0;
                end else begin
                    step <= step + 4'd1;
                    if (step == 4'd10) run <= 1'b0;     // last product accumulated at step 10
                end
            end
            // accumulate arriving products
            if (tg2[2]) begin
                if (tg2[0]) begin
                    phi <= csum[33:0];
                    rnd <= 1'b1;
                end else if (tg2[1]) begin
                    plo <= {csum[17:0], plo[71:18]};
                    col <= {18'd0, csum[39:18]};
                end else begin
                    col <= csum;
                end
            end
            rnd2 <= 1'b0;
            if (rnd) begin
                rnd   <= 1'b0;
                rnd2  <= 1'b1;
                r_q   <= q[51:0];
                r_rup <= rup;
                r_cy  <= rup & (&q);
                r_ex0 <= ex0[10:0];
                r_ex1 <= ex0[10:0] + 11'd1;
                r_lo0 <= ex0[12] || (ex0 == 13'd0);
                r_lo1 <= ex0[12];
                r_hi0 <= !ex0[12] && (ex0[11:0] >= 12'd2047);
                r_hi1 <= !ex0[12] && (ex0[11:0] >= 12'd2046);
            end
            if (rnd2) begin
                done <= 1'b1;
                // saturate (golden fp64.fmul): overflow -> max finite, underflow -> min normal
                if (r_cy ? r_hi1 : r_hi0)
                    y <= 64'h7FEF_FFFF_FFFF_FFFF;
                else if (r_cy ? r_lo1 : r_lo0)
                    y <= 64'h0010_0000_0000_0000;
                else
                    y <= {1'b0, r_cy ? r_ex1 : r_ex0, mant};
            end
        end
    end

    // sign bits are ignored (operands are non-negative); ex[12:11] are 0 for in-range results
    /* verilator lint_off UNUSEDSIGNAL */
    wire unused_ok = &{1'b0, a[63], b[63], q[52]};
    /* verilator lint_on UNUSEDSIGNAL */

`ifndef SYNTHESIS
    // the final column sum must fit (product < 2^106)
    always @(posedge clk) if (rst_n && tg2[2] && tg2[0] && csum[39:34] != 6'd0)
        $display("ERROR: ae_fp64mul: column overflow");
`endif
endmodule
