// fbe_bfm_popcnt -- pipelined Hamming distance popcount(a ^ b) of two 256-bit vectors (v3 matcher).
//
// Free-running (no enable): cnt is popcount(a ^ b) of the operands presented LAT = 4 clocks earlier.
//   stage 1: 64 nibble counts of a^b (3 bit each; one 8-input function per output bit)
//   stage 2: 16 sums of 4 nibbles      (5 bit, 0..16)
//   stage 3:  4 sums of 4              (7 bit, 0..64)
//   stage 4:  1 sum of 4               (9 bit, 0..256)
`default_nettype none

module fbe_bfm_popcnt (
  input  wire         clk,
  input  wire [255:0] a,
  input  wire [255:0] b,
  output wire [8:0]   cnt
);
  function [2:0] pc4;
    input [3:0] v;
    begin
      case (v)
        4'h0:                               pc4 = 3'd0;
        4'h1, 4'h2, 4'h4, 4'h8:             pc4 = 3'd1;
        4'h3, 4'h5, 4'h6, 4'h9, 4'hA, 4'hC: pc4 = 3'd2;
        4'h7, 4'hB, 4'hD, 4'hE:             pc4 = 3'd3;
        default:                            pc4 = 3'd4;
      endcase
    end
  endfunction

  wire [255:0] x = a ^ b;

  reg [191:0] s1;   // 64 x 3
  reg [79:0]  s2;   // 16 x 5
  reg [27:0]  s3;   //  4 x 7
  reg [8:0]   s4;

  integer i;
  always @(posedge clk) begin
    for (i = 0; i < 64; i = i + 1)
      s1[3*i +: 3] <= pc4(x[4*i +: 4]);
    for (i = 0; i < 16; i = i + 1)
      s2[5*i +: 5] <= {2'b00, s1[12*i +: 3]} + {2'b00, s1[12*i + 3 +: 3]}
                    + {2'b00, s1[12*i + 6 +: 3]} + {2'b00, s1[12*i + 9 +: 3]};
    for (i = 0; i < 4; i = i + 1)
      s3[7*i +: 7] <= {2'b00, s2[20*i +: 5]} + {2'b00, s2[20*i + 5 +: 5]}
                    + {2'b00, s2[20*i + 10 +: 5]} + {2'b00, s2[20*i + 15 +: 5]};
    s4 <= {2'b00, s3[0 +: 7]} + {2'b00, s3[7 +: 7]} + {2'b00, s3[14 +: 7]} + {2'b00, s3[21 +: 7]};
  end

  assign cnt = s4;
endmodule

`default_nettype wire
