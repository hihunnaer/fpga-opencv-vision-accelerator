// Exact variance normalisation factor, fully pipelined (1 result / cycle).
//
//   vnf = (float)(1.0 / sqrt((double)nf))       -- what OpenCV computes
//
// computed with integers only:
//   t   = floor(2^82 / nf)              restoring division, 58 quotient bits
//   r   = isqrt(t) = floor(2^41/sqrt(nf))   digit-by-digit square root, 29 bits
//   L   = bitlen(r) (26..29); r25 = r >> (L-25); M = (r25+1) >> 1   (round to nearest;
//         ties are impossible), E = L + 85 (+1 if M overflowed to 2^24)
// which is the correctly rounded float32 of nf^-1/2.  An exhaustive search over every
// nf in [23425601, 3808124100] (scripts/vnf_exhaustive.c) found exactly five nf where
// OpenCV's double-then-float result differs from the correctly rounded value by one
// ulp; they are patched here.  Valid for 2^24 < nf < 2^32 (the variance gate
// guarantees nf > 23425600).
// SPDX-License-Identifier: MIT
module haar_rsqrt #(
  parameter integer SBW = 8
) (
  input  logic           clk,
  input  logic           rst,
  input  logic           in_valid,
  input  logic [31:0]    in_nf,
  input  logic [SBW-1:0] in_sb,
  output logic           out_valid,
  output logic [31:0]    out_vnf,
  output logic [SBW-1:0] out_sb
);
  localparam integer DST = 29;   // division stages, 2 quotient bits each
  localparam integer SST = 15;   // square-root stages, 2 root bits each (last: 1)

  // ---------------------------------------------------------------- division
  function automatic [90:0] div2;   // {rem[32:0], q[57:0]}
    input [32:0] rem;
    input [57:0] q;
    input [31:0] nf;
    reg   [32:0] r;
    reg   [33:0] d;     // one subtractor per bit: the borrow decides
    reg   [57:0] qq;
    integer i;
    begin
      r = rem;
      qq = q;
      for (i = 0; i < 2; i = i + 1) begin
        r = {r[31:0], 1'b0};
        qq = {qq[56:0], 1'b0};
        d = {1'b0, r} - {2'b00, nf};
        if (!d[33]) begin
          r = d[32:0];
          qq[0] = 1'b1;
        end
      end
      div2 = {r, qq};
    end
  endfunction

  logic           dv   [0:DST];
  logic [32:0]    drem [0:DST];
  logic [57:0]    dq   [0:DST];
  logic [31:0]    dnf  [0:DST];
  logic [SBW-1:0] dsb  [0:DST];

  always @* begin dv[0]   = in_valid;
    drem[0] = 33'd1 << 24;
    dq[0]   = 58'd0;
    dnf[0]  = in_nf;
    dsb[0]  = in_sb; end

  genvar k;
  generate
    for (k = 0; k < DST; k = k + 1) begin : g_div
      always_ff @(posedge clk) begin
        if (rst) dv[k+1] <= 1'b0;
        else dv[k+1] <= dv[k];
      end
      always_ff @(posedge clk) begin
        begin
          {drem[k+1], dq[k+1]} <= div2(drem[k], dq[k], dnf[k]);
          dnf[k+1] <= dnf[k];
          dsb[k+1] <= dsb[k];
        end
      end
    end
  endgenerate

  // ---------------------------------------------------------------- square root
  // state: rem (34b), root (29b), remaining radicand bits (58b, MSB first)
  function automatic [120:0] sqrt_it;   // {rem[33:0], root[28:0], t[57:0]}
/* verilator lint_off UNUSEDSIGNAL */
    input [33:0] rem;
/* verilator lint_on UNUSEDSIGNAL */
    input [28:0] root;
    input [57:0] t;
    reg   [33:0] r2;
    reg   [33:0] trial;
    reg   [34:0] d;
    begin
      r2 = {rem[31:0], t[57:56]};
      trial = {3'b000, root, 2'b01};
      d = {1'b0, r2} - {1'b0, trial};
      if (!d[34]) begin
        sqrt_it = {d[33:0], root[27:0], 1'b1, t[55:0], 2'b00};
      end else begin
        sqrt_it = {r2, root[27:0], 1'b0, t[55:0], 2'b00};
      end
    end
  endfunction

  logic           sv   [0:SST];
  logic [33:0]    srem [0:SST];
  logic [28:0]    sr   [0:SST];
  logic [57:0]    st   [0:SST];
  logic [31:0]    snf  [0:SST];
  logic [SBW-1:0] ssb  [0:SST];

  always @* begin sv[0]   = dv[DST];
    srem[0] = 34'd0;
    sr[0]   = 29'd0;
    st[0]   = dq[DST];
    snf[0]  = dnf[DST];
    ssb[0]  = dsb[DST]; end

  generate
    for (k = 0; k < SST; k = k + 1) begin : g_sqrt
      logic [120:0] s1, s2;
      assign s1 = sqrt_it(srem[k], sr[k], st[k]);
      assign s2 = sqrt_it(s1[120:87], s1[86:58], s1[57:0]);
      always_ff @(posedge clk) begin
        if (rst) sv[k+1] <= 1'b0;
        else sv[k+1] <= sv[k];
      end
      always_ff @(posedge clk) begin
        begin
          if (k == SST - 1) {srem[k+1], sr[k+1], st[k+1]} <= s1;   // 29th (last) root bit
          else              {srem[k+1], sr[k+1], st[k+1]} <= s2;
          snf[k+1] <= snf[k];
          ssb[k+1] <= ssb[k];
        end
      end
    end
  endgenerate

  // ---------------------------------------------------------------- normalise / round
/* verilator lint_off UNUSEDSIGNAL */
  logic [28:0] rr;
  logic [24:0] r25;
  logic [24:0] mm;
/* verilator lint_on UNUSEDSIGNAL */
  logic [7:0]  ee;
  logic [31:0] bits0;
  assign rr = sr[SST];
  always @* begin
    if (rr[28])      begin r25 = rr[28:4]; ee = 8'd114; end   // L = 29 -> E = 114
    else if (rr[27]) begin r25 = rr[27:3]; ee = 8'd113; end
    else if (rr[26]) begin r25 = rr[26:2]; ee = 8'd112; end
    else             begin r25 = rr[25:1]; ee = 8'd111; end
    mm = ({1'b0, r25[24:1]} + {24'd0, r25[0]});            // (r25 + 1) >> 1
    if (mm[24]) bits0 = {1'b0, ee + 8'd1, 23'd0};
    else        bits0 = {1'b0, ee, mm[22:0]};
  end

  logic signed [1:0] corr;
  always @* begin
    case (snf[SST])
      32'd274349613:  corr = 2'sd1;
      32'd1097398452: corr = 2'sd1;
      32'd1433373338: corr = 2'sd1;
      32'd1715443077: corr = -2'sd1;
      32'd3288334385: corr = -2'sd1;
      default:        corr = 2'sd0;
    endcase
  end

  always_ff @(posedge clk) begin
    if (rst) out_valid <= 1'b0;
    else out_valid <= sv[SST];
  end
  always_ff @(posedge clk) begin
    begin
      out_vnf <= bits0 + {{30{corr[1]}}, corr};
      out_sb  <= ssb[SST];
    end
  end
endmodule
