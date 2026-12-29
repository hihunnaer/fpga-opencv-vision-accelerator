/* verilator lint_off DECLFILENAME */
// Small DVI transmitter: TMDS 8b/10b encoder (DVI 1.0 section 3.2.2 algorithm) and a 10:1
// serializer that produces 2 bits per 125 MHz cycle for an ODDRX1F (DDR -> 250 Mbit/s per lane
// at a 25 MHz pixel clock).
// SPDX-License-Identifier: MIT

// One TMDS lane, one pixel per clock, registered output.
module tmds_enc (
  input  logic       clk,
  input  logic       rst,
  input  logic       de,       // 1: video data, 0: control period
  input  logic [1:0] c,        // control bits {C1, C0} (blue lane: {VSYNC, HSYNC})
  input  logic [7:0] d,
  output logic [9:0] q         // q[0] is transmitted first
);
  function automatic [3:0] pop8(input [7:0] v);
    integer i;
    begin
      pop8 = 4'd0;
      for (i = 0; i < 8; i = i + 1) pop8 = pop8 + {3'd0, v[i]};
    end
  endfunction

  logic [3:0] n1d, n1q;
  logic       xn;
  logic [8:0] qm;
  logic signed [5:0] cnt, diff;   // running disparity (|cnt| <= 10), N1(qm)-N0(qm)
  // transition-minimizing stage: XOR (qm[8]=1) or XNOR (qm[8]=0) chain
  function automatic [8:0] stage1(input [7:0] v, input x);
    integer i;
    begin
      stage1[0] = v[0];
      for (i = 1; i < 8; i = i + 1) stage1[i] = x ? ~(stage1[i-1] ^ v[i]) : (stage1[i-1] ^ v[i]);
      stage1[8] = !x;
    end
  endfunction
  assign n1d  = pop8(d);
  assign xn   = (n1d > 4'd4) || (n1d == 4'd4 && !d[0]);
  assign qm   = stage1(d, xn);
  assign n1q  = pop8(qm[7:0]);
  assign diff = $signed({1'b0, n1q, 1'b0}) - 6'sd8;

  always_ff @(posedge clk) begin
    if (rst || !de) begin
      cnt <= 6'sd0;
      case (c)
        2'b00:   q <= 10'b1101010100;
        2'b01:   q <= 10'b0010101011;
        2'b10:   q <= 10'b0101010100;
        default: q <= 10'b1010101011;
      endcase
    end else if (cnt == 6'sd0 || n1q == 4'd4) begin
      q   <= {~qm[8], qm[8], qm[8] ? qm[7:0] : ~qm[7:0]};
      cnt <= qm[8] ? (cnt + diff) : (cnt - diff);
    end else if ((cnt > 6'sd0 && n1q > 4'd4) || (cnt < 6'sd0 && n1q < 4'd4)) begin
      q   <= {1'b1, qm[8], ~qm[7:0]};
      cnt <= cnt + (qm[8] ? 6'sd2 : 6'sd0) - diff;
    end else begin
      q   <= {1'b0, qm[8], qm[7:0]};
      cnt <= cnt - (qm[8] ? 6'sd0 : 6'sd2) + diff;
    end
  end
endmodule

// 10:1 serializer in the 5x clock domain (125 MHz).
// Clock-domain crossing 25 -> 125 MHz: the pixel domain registers the three TMDS words and
// toggles `tgl` in the same cycle.  Here `tgl` passes a 2-flop synchronizer; one cycle after
// a toggle is seen (2..3 fast cycles = 16..24 ns after the pixel edge) the words are copied into
// `hold`.  They change only every 40 ns, so they are stable at that point whatever the phase
// relation of the two clocks (toggle/mux-recirculation synchronizer, no multi-bit metastability).
// A free-running mod-5 counter loads `hold` into the shift registers; both are in this domain.
// The TMDS clock lane sends 0000011111 (rising edge in the middle of the word).
module tmds_serializer (
  input  logic        clk5,        // 5x pixel clock
  input  logic [29:0] words,       // {red, green, blue} TMDS words, pixel-clock domain
  input  logic        tgl,         // toggles with every new word, pixel-clock domain
  output logic [3:0]  d0,          // first bit of each pair (ODDRX1F D0), lanes {clk, r, g, b}
  output logic [3:0]  d1           // second bit (ODDRX1F D1)
);
  (* ASYNC_REG = "TRUE" *) logic s1, s2;
  logic s3;
  logic [29:0] hold;
  logic [2:0]  cnt;
  logic [9:0]  sh_b, sh_g, sh_r, sh_c;
  initial begin
    s1 = 1'b0; s2 = 1'b0; s3 = 1'b0; cnt = 3'd0;
  end
  always_ff @(posedge clk5) begin
    s1 <= tgl;
    s2 <= s1;
    s3 <= s2;
    if (s2 != s3) hold <= words;
    cnt <= (cnt == 3'd4) ? 3'd0 : cnt + 3'd1;
    if (cnt == 3'd4) begin
      sh_b <= hold[9:0];
      sh_g <= hold[19:10];
      sh_r <= hold[29:20];
      sh_c <= 10'b0000011111;
    end else begin
      sh_b <= {2'b00, sh_b[9:2]};
      sh_g <= {2'b00, sh_g[9:2]};
      sh_r <= {2'b00, sh_r[9:2]};
      sh_c <= {2'b00, sh_c[9:2]};
    end
  end
  assign d0 = {sh_c[0], sh_r[0], sh_g[0], sh_b[0]};
  assign d1 = {sh_c[1], sh_r[1], sh_g[1], sh_b[1]};
endmodule
