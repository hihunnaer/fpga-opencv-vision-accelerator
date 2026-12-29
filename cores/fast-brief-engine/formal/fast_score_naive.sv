// fast_score_naive -- textbook FAST-9/16 reference for the formal miter.
// Literal transcription of docs/spec.md section 3 / model/fast_golden.py:
//   d_k = v - p_k (signed), bright_k = p_k - v > t, dark_k = p_k - v < -t,
//   corner = OR over 16 arcs of (AND of 9 bright | AND of 9 dark),
//   score  = max(t, max_arcs min(d), max_arcs min(-d)) - 1   (full width, signed).
//
// Written as explicit chains of one-element steps (a running min/AND over the 9
// pixels of each arc, a running max/OR over the 16 arcs) so the proof can be done
// inductively step by step (see score_miter.sv).  All arithmetic is 12-bit signed.
`default_nettype none

module fast_score_naive (
  input  wire [127:0]       circ,
  input  wire [7:0]         v,
  input  wire [7:0]         t,
  output wire               corner,
  output wire signed [11:0] score
);
  // per arc results
  wire [191:0] amin, bmin;      // 16 x 12-bit signed
  wire [15:0]  allb, alld;
  genvar k, j;
  for (k = 0; k < 16; k = k + 1) begin : g_arc
    // running state through the 9 pixels of arc k: {amin, bmin, allb, alld}
    wire [26*10-1:0] st;          // st[26j +: 26] = state before pixel j
    assign st[25:0] = {12'sd1000, 12'sd1000, 1'b1, 1'b1};
    for (j = 0; j < 9; j = j + 1) begin : g_s
      fast_naive_arc_step u_s (.si(st[26*j +: 26]), .p(circ[8*((k+j)%16) +: 8]), .v(v),
                               .t(t), .so(st[26*(j+1) +: 26]));
    end
    assign {amin[12*k +: 12], bmin[12*k +: 12], allb[k], alld[k]} = st[26*9 +: 26];
  end
  // running state over the 16 arcs: {amax, bmax, corner}
  wire [25*17-1:0] cs;            // cs[25k +: 25] = state before arc k
  assign cs[24:0] = {-12'sd1000, -12'sd1000, 1'b0};
  for (k = 0; k < 16; k = k + 1) begin : g_c
    fast_naive_comb_step u_c (.si(cs[25*k +: 25]), .amin(amin[12*k +: 12]),
                              .bmin(bmin[12*k +: 12]), .allb(allb[k]), .alld(alld[k]),
                              .so(cs[25*(k+1) +: 25]));
  end
  fast_naive_final u_f (.si(cs[25*16 +: 25]), .t(t), .corner(corner), .score(score));
endmodule

// one pixel of an arc: amin = min(amin, d), bmin = min(bmin, -d),
// allb &= (p - v > t), alld &= (p - v < -t)
module fast_naive_arc_step (
  input  wire [25:0] si,
  input  wire [7:0]  p,
  input  wire [7:0]  v,
  input  wire [7:0]  t,
  output wire [25:0] so
);
  wire signed [11:0] amin = si[25:14];
  wire signed [11:0] bmin = si[13:2];
  wire               allb = si[1];
  wire               alld = si[0];
  wire signed [11:0] sv = $signed({4'b0, v});
  wire signed [11:0] st = $signed({4'b0, t});
  wire signed [11:0] sp = $signed({4'b0, p});
  wire signed [11:0] d  = sv - sp;
  wire signed [11:0] nd = -d;
  assign so = {(d < amin) ? d : amin,
               (nd < bmin) ? nd : bmin,
               allb & ((sp - sv) > st),
               alld & ((sp - sv) < -st)};
endmodule

// one arc into the result: amax = max(amax, amin_k), bmax = max(bmax, bmin_k),
// corner |= allb_k | alld_k
module fast_naive_comb_step (
  input  wire [24:0]        si,
  input  wire signed [11:0] amin,
  input  wire signed [11:0] bmin,
  input  wire               allb,
  input  wire               alld,
  output wire [24:0]        so
);
  wire signed [11:0] amax = si[24:13];
  wire signed [11:0] bmax = si[12:1];
  assign so = {(amin > amax) ? amin : amax,
               (bmin > bmax) ? bmin : bmax,
               si[0] | allb | alld};
endmodule

// score = max(t, amax, bmax) - 1
module fast_naive_final (
  input  wire [24:0]        si,
  input  wire [7:0]         t,
  output wire               corner,
  output wire signed [11:0] score
);
  wire signed [11:0] amax = si[24:13];
  wire signed [11:0] bmax = si[12:1];
  wire signed [11:0] st   = $signed({4'b0, t});
  wire signed [11:0] m    = (amax > bmax) ? amax : bmax;
  wire signed [11:0] mt   = (st > m) ? st : m;
  assign corner = si[0];
  assign score  = mt - 12'sd1;
endmodule
`default_nettype wire
