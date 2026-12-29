// bit_packer: 64-bit accumulator. Accepts one {len <= 27, bits} code per clock
// while it holds <= 36 bits, emits one byte per clock (MSB first). After the
// code flagged `last` it pads the final partial byte with 1-bits and marks the
// final byte with out_last. Registered output (stable under back-pressure).
// v4.2 restart token (len = 31, bits[2:0] = m; real codes are <= 27 bits): pad the partial
// byte with 1-bits like the end of a scan, then emit the marker FF D0+m flagged out_raw (not
// stuffed) and continue.
module bit_packer (
  input  logic        clk,
  input  logic        rst,
  input  logic [32:0] in_data,    // {last, len[4:0], bits[26:0]}
  input  logic        in_valid,
  output logic        in_ready,
  output logic [7:0]  out_byte,
  output logic        out_last,
  output logic        out_raw,
  output logic        out_valid,
  input  logic        out_ready
`ifdef FORMAL
  ,
  output logic [6:0]  dbg_n,
  output logic        dbg_emit,
  output logic        dbg_pad,
  output logic [7:0]  dbg_byte
`endif
);
  logic [63:0] acc;               // valid bits are acc[n-1:0]
  logic [6:0]  n;
  logic        flushing;
  logic        ov;

  logic        last_in;
  logic [4:0]  len_in;
  logic [26:0] bits_in;
  assign {last_in, len_in, bits_in} = in_data;

  logic ocan;
  logic       rf;                 // restart: padding the partial byte
  logic [1:0] mk;                 // restart: 1 = emit FF, 2 = emit D0+m
  logic [2:0] mm;
  assign ocan      = !ov || out_ready;
  assign out_valid = ov;
  assign in_ready  = !flushing && !rf && (mk == 2'd0) && (n <= 7'd36);

  // byte to emit this cycle (if any)
  logic       have_byte, pad_byte, mark, emit;
  logic [7:0] top8;
  logic [6:0] n_after_emit;
  assign have_byte = (n >= 7'd8);
  assign pad_byte  = (flushing || rf) && (n != 7'd0) && (n < 7'd8);
  assign mark      = (mk != 2'd0) && (n == 7'd0);
  assign emit      = ocan && (have_byte || pad_byte || mark);
  always_comb begin
    if (have_byte) top8 = 8'(acc >> (n - 7'd8));
    else if (mark) top8 = (mk == 2'd1) ? 8'hFF : {5'b11010, mm};
    else           top8 = 8'((acc << (7'd8 - n)) | ((64'd1 << (7'd8 - n)) - 64'd1));
  end
  assign n_after_emit = emit ? (have_byte ? n - 7'd8 : 7'd0) : n;

  logic in_fire;
  assign in_fire = in_valid && in_ready;

  always_ff @(posedge clk) begin
    if (rst) begin
      acc      <= 64'd0;
      n        <= 7'd0;
      flushing <= 1'b0;
      ov       <= 1'b0;
      out_last <= 1'b0;
      out_raw  <= 1'b0;
      rf       <= 1'b0;
      mk       <= 2'd0;
    end else begin
      if (ocan) begin
        ov <= emit;
        if (emit) begin
          out_byte <= top8;
          out_last <= flushing && !mark && (n <= 7'd8);
          out_raw  <= mark;
        end
      end
      if (emit && mark) mk <= (mk == 2'd1) ? 2'd2 : 2'd0;
      if (in_fire && len_in == 5'd31) begin           // restart token
        rf <= 1'b1;
        mm <= bits_in[2:0];
        n  <= n_after_emit;
      end else if (in_fire) begin
        acc <= (acc << len_in) | {37'd0, bits_in};
        n   <= n_after_emit + {2'd0, len_in};
        if (last_in) flushing <= 1'b1;
      end else begin
        n <= n_after_emit;
        if (emit && flushing && n <= 7'd8) flushing <= 1'b0;
        if (rf && n_after_emit == 7'd0) begin rf <= 1'b0; mk <= 2'd1; end
      end
    end
  end

`ifdef FORMAL
  assign dbg_n    = n;
  assign dbg_emit = emit;
  assign dbg_pad  = pad_byte && !have_byte;
  assign dbg_byte = top8;
  always_ff @(posedge clk) begin
    if (!rst) assert (n <= 7'd63);
  end
`endif
endmodule
