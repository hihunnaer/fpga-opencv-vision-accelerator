// Shared SGM recurrence step, included inside path modules.
// L = C + min(Lq[d], Lq[d-1]+P1, Lq[d+1]+P1, m+P2) - m, computed in 8 bits.
// Bound: min(...) - m is in [0, P2], so L <= 24 + P2 <= 63 for P2 <= 39 (6 bits).
// The 8-bit result lets formal/simulation assert that bits [7:6] are zero.
function [7:0] sgm_step;
    input [4:0] c;
    input [5:0] lq;      // L(q, d)
    input [5:0] lq_lo;   // L(q, d-1)
    input       has_lo;
    input [5:0] lq_hi;   // L(q, d+1)
    input       has_hi;
    input [5:0] mq;      // min_d L(q, .)
    input [5:0] fp1;
    input [5:0] fp2;
    reg   [7:0] t, a, b;
    begin
        t = {2'b00, lq};
        a = {2'b00, mq} + {2'b00, fp2};
        if (a < t) t = a;
        if (has_lo) begin
            b = {2'b00, lq_lo} + {2'b00, fp1};
            if (b < t) t = b;
        end
        if (has_hi) begin
            b = {2'b00, lq_hi} + {2'b00, fp1};
            if (b < t) t = b;
        end
        sgm_step = {3'b000, c} + t - {2'b00, mq};
    end
endfunction
