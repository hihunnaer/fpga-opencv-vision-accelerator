// rgb2ycc: libjpeg jccolor.c rgb_ycc_convert, SCALEBITS = 16.
// Input UG934 RGB: G=[7:0], B=[15:8], R=[23:16]. Output Y=[7:0], Cb=[15:8], Cr=[23:16].
// In gray mode (mode=0) the sample in [7:0] passes through unchanged.
// Two-stage stall-all pipeline; out_ready is expected to come from a skid_buf.
module rgb2ycc (
  input  logic        clk,
  input  logic        rst,
  input  logic        mode,
  input  logic [25:0] in_data,    // {eof, eol, pixel}
  input  logic        in_valid,
  output logic        in_ready,
  output logic [25:0] out_data,
  output logic        out_valid,
  input  logic        out_ready
);
  logic        v1, v2;
  logic [1:0]  f1;
  logic [7:0]  g1;
  logic        m1;
  logic signed [31:0] ry, gy, by, rb, gb, bb, rr, gr, br;
  logic [25:0] d2;
  logic ce;
  assign ce        = !v2 || out_ready;
  assign in_ready  = ce;
  assign out_valid = v2;
  assign out_data  = d2;

  logic signed [31:0] R, G, B;
  assign G = {24'd0, in_data[7:0]};
  assign B = {24'd0, in_data[15:8]};
  assign R = {24'd0, in_data[23:16]};

  logic signed [31:0] ys, cbs, crs;
  assign ys  = ry + gy + by + 32'sd32768;
  assign cbs = rb + gb + bb + 32'sd8421375;     // (128 << 16) + 32767
  assign crs = rr + gr + br + 32'sd8421375;

  always_ff @(posedge clk) begin
    if (rst) begin
      v1 <= 1'b0;
      v2 <= 1'b0;
    end else if (ce) begin
      v1 <= in_valid;
      v2 <= v1;
      if (in_valid) begin
        f1 <= in_data[25:24];
        g1 <= in_data[7:0];
        m1 <= mode;
        ry <= R * 32'sd19595;
        gy <= G * 32'sd38470;
        by <= B * 32'sd7471;
        rb <= R * -32'sd11059;
        gb <= G * -32'sd21709;
        bb <= B * 32'sd32768;
        rr <= R * 32'sd32768;
        gr <= G * -32'sd27439;
        br <= B * -32'sd5329;
      end
      if (v1) begin
        d2 <= m1 ? {f1, crs[23:16], cbs[23:16], ys[23:16]} : {f1, 16'd0, g1};
      end
    end
  end
  wire unused = &{1'b0, ys[31:24], ys[15:0], cbs[31:24], cbs[15:0], crs[31:24], crs[15:0]};
endmodule
