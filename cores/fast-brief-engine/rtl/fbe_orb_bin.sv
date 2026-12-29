// fbe_orb_bin -- integer 32-bin orientation (== model/orb_golden.angle_bin), multi-cycle.
//
//   x = m10, y = m01; x = y = 0 -> bin 0.  Half-open quadrants:
//     q0: x>0, y>=0: p=x,  r=y     q1: x<=0, y>0: p=y,  r=-x
//     q2: x<0, y<=0: p=-x, r=-y    q3: else:      p=-y, r=x
//   r <= p: s = #{T in (T1,T2,T3): (r<<16) >= p*T} + (r == p)
//   r >  p: s = 7 - #{T in (T1,T2,T3): (p<<16) > r*T}
//   bin = 8q + s
// One shared multiplier (a * T_k, a = max(p, r), k = 1..3 over 3 cycles), pipelined for timing:
// stage 1 registers the two partial products al*T_k (one MULT18X18D) and ah*T_k (a = ah:al,
// al 18 bit), stage 2 adds them into pr_k.  Latency: start -> done = 8 cycles.  |m10|, |m01| < 2^21 (guaranteed for the radius-15 disk).
`default_nettype none
module fbe_orb_bin (
  input  wire               clk,
  input  wire               rst_n,
  input  wire               clr,
  input  wire               start,
  input  wire signed [23:0] m10,
  input  wire signed [23:0] m01,
  output reg                done,
  output reg  [4:0]         bin
);
  /* verilator lint_off UNUSEDPARAM */
`include "orb_steer_rom.svh"
  /* verilator lint_on UNUSEDPARAM */

  reg [2:0]  st;
  reg [1:0]  q;
  reg        le, zero;
  reg [21:0] p, r;
  reg [21:0] a, b;
  reg [37:0] pr1, pr2, pr3;

  wire signed [23:0] x = m10;
  wire signed [23:0] y = m01;
  reg  [1:0]  q_n;
  /* verilator lint_off UNUSEDSIGNAL */
  reg  [23:0] p_n, r_n;     // magnitudes < 2^21: [23:22] always 0
  /* verilator lint_on UNUSEDSIGNAL */
  always @(*) begin
    if (x > 0 && y >= 0) begin
      q_n = 2'd0; p_n = x;  r_n = y;
    end else if (x <= 0 && y > 0) begin
      q_n = 2'd1; p_n = y;  r_n = -x;
    end else if (x < 0 && y <= 0) begin
      q_n = 2'd2; p_n = -x; r_n = -y;
    end else begin
      q_n = 2'd3; p_n = -y; r_n = x;
    end
  end

  // multiplicand T_k for state 3/4/5, registered one state early (timing: no state decode
  // in front of the multiplier)
  reg  [15:0] tk;
  always @(posedge clk) begin
    case (st)
      3'd2:    tk <= ORB_TAN1[15:0];
      3'd3:    tk <= ORB_TAN2[15:0];
      default: tk <= ORB_TAN3[15:0];
    endcase
  end
  reg  [33:0] pl;          // a[17:0]  * T_k
  reg  [19:0] ph;          // a[21:18] * T_k
  always @(posedge clk) begin
    pl <= a[17:0] * tk;
    ph <= a[21:18] * tk;
  end
  wire [37:0] prod = {4'd0, pl} + {ph, 18'd0};   // product of the previous cycle's a * T_k
  wire [37:0] bs   = {b, 16'd0};

  reg [2:0] s;
  always @(*) begin
    if (le)
      s = {2'b00, bs >= pr1} + {2'b00, bs >= pr2} + {2'b00, bs >= pr3} + {2'b00, b == a};
    else
      s = 3'd7 - {2'b00, bs > pr1} - {2'b00, bs > pr2} - {2'b00, bs > pr3};
  end

  always @(posedge clk) begin
    if (!rst_n || clr) begin
      st   <= 3'd0;
      done <= 1'b0;
    end else begin
      done <= 1'b0;
      case (st)
        3'd0: if (start) st <= 3'd1;
        3'd1: begin
          q    <= q_n;
          zero <= (x == 24'sd0) && (y == 24'sd0);
          p    <= p_n[21:0];
          r    <= r_n[21:0];
          st   <= 3'd2;
        end
        3'd2: begin
          le   <= (r <= p);
          a    <= (r <= p) ? p : r;
          b    <= (r <= p) ? r : p;
          st   <= 3'd3;
        end
        3'd3: st <= 3'd4;                              // pl/ph <= a * T1
        3'd4: begin pr1 <= prod; st <= 3'd5; end       // pl/ph <= a * T2
        3'd5: begin pr2 <= prod; st <= 3'd6; end       // pl/ph <= a * T3
        3'd6: begin pr3 <= prod; st <= 3'd7; end
        default: begin
          bin  <= zero ? 5'd0 : {q, s};
          done <= 1'b1;
          st   <= 3'd0;
        end
      endcase
    end
  end
endmodule
`default_nettype wire
