// h264_bit_packer -- packs variable-length bit commands (0..32 bits, MSB first)
// into bytes, with optional zero padding to the next byte boundary.
//
// Area-oriented structure: a command is consumed in chunks of at most 8 bits
// per cycle (the output can only drain 8 bits/cycle anyway, so this never
// limits sustained throughput; commands of <= 8 bits are accepted every cycle).
//   * the first chunk is taken directly from the input; if bits remain, the
//     command is parked in a hold register and in_ready stays low until done;
//   * the first chunk is the top ((len-1) % 8) + 1 bits, every following
//     chunk is a whole byte of in_bits, so a chunk is just a 4:1 byte select
//     plus a 0..7 left shift (no wide barrel shifter);
//   * accumulator `acc` is 16 bits, left-aligned, `cnt` valid bits; a chunk is
//     inserted only when cnt (after this cycle's byte extraction) is < 8, so
//     cnt <= 15, or 16 after alignment; padding zeros are free because bits
//     below the valid region are kept zero;
//   * completed bytes go one per cycle into the output register (out_ready).
// All completed bytes in `acc` belong to the command of the most recent chunk,
// so one acc_ep/acc_last pair suffices; acc_last is set only by the *final*
// chunk of an in_last command, and the byte flagged is the one extracted when
// cnt == 8 (the last complete byte).
module h264_bit_packer (
  input  logic        clk,
  input  logic        rst_n,
  input  logic        in_valid,
  output logic        in_ready,
  input  logic [5:0]  in_len,     // 0..32
  input  logic [31:0] in_bits,    // right-aligned, bits above in_len ignored
  input  logic        in_align,
  input  logic        in_ep,
  input  logic        in_last,
  output logic        out_valid,
  input  logic        out_ready,
  output logic [7:0]  out_data,
  output logic        out_ep,
  output logic        out_last,
  output logic        idle        // no bits held (all accepted commands are out as bytes)
);

  // accumulator
  logic [15:0] acc;
  logic [4:0]  cnt;            // 0..16
  logic        acc_ep, acc_last;
  // parked command (remaining bits of a > 8-bit command)
  logic        hold_v;
  logic [23:0] hold_bits;      // after the first chunk at most 24 bits (3 bytes) remain
  logic [5:0]  hold_rem;
  logic        hold_align, hold_ep, hold_last;

  logic        out_load, take, room;
  logic [15:0] acc_b;
  logic [4:0]  cnt_b;
  logic        src_v;
  logic [31:0] src_bits;
  logic [5:0]  src_rem;
  logic        src_align, src_ep, src_last;
  logic [3:0]  k;              // chunk size 0..8
  logic [5:0]  rem_n;
  /* verilator lint_off UNUSEDSIGNAL */
  logic [5:0]  rm1;            // rem - 1 (bit 5 unused: rem <= 32)
  /* verilator lint_on UNUSEDSIGNAL */
  logic [7:0]  sel_byte;
  logic [7:0]  chunk;
  logic [15:0] ins;
  logic [4:0]  cnt_sum;
  logic        step;           // a chunk is consumed this cycle

  assign idle     = (cnt == 5'd0) && !hold_v && !out_valid;
  assign out_load = !out_valid || out_ready;
  assign take     = out_load && (cnt >= 5'd8);
  assign acc_b    = take ? {acc[7:0], 8'd0} : acc;
  assign cnt_b    = take ? (cnt - 5'd8) : cnt;
  assign room     = (cnt_b < 5'd8);
  assign in_ready = room && !hold_v;

  always_comb begin
    if (hold_v) begin
      src_v = 1'b1;      src_bits = {8'd0, hold_bits}; src_rem = hold_rem;
      src_align = hold_align; src_ep = hold_ep; src_last = hold_last;
    end else begin
      src_v = in_valid;  src_bits = in_bits;   src_rem = in_len;
      src_align = in_align;   src_ep = in_ep;   src_last = in_last;
    end
    step    = src_v && room;
    // Chunking: the first chunk is the top ((rem-1) % 8) + 1 bits, after which
    // rem is a multiple of 8 and every further chunk is a whole byte of
    // bits[]. So chunk = byte ((rem-1) >> 3) of bits, shifted left by
    // 7 - (rem-1)%8 (garbage above rem falls off the top).
    rm1      = src_rem - 6'd1;
    k        = (src_rem == 6'd0) ? 4'd0 : ({1'b0, rm1[2:0]} + 4'd1);
    rem_n    = src_rem - {2'd0, k};
    case (rm1[4:3])
      2'd0:    sel_byte = src_bits[7:0];
      2'd1:    sel_byte = src_bits[15:8];
      2'd2:    sel_byte = src_bits[23:16];
      default: sel_byte = src_bits[31:24];
    endcase
    chunk    = (src_rem == 6'd0) ? 8'd0 : (sel_byte << (~rm1[2:0]));   // len 0: nothing
    // (cnt_b[2:0] == cnt[2:0]: extraction removes exactly 8 bits; cnt_b < 8 when used)
    ins     = {chunk, 8'd0} >> cnt[2:0];
    cnt_sum = cnt_b + {1'b0, k};
    if (src_align && rem_n == 6'd0) cnt_sum = (cnt_sum + 5'd7) & 5'h18;
  end

  always_ff @(posedge clk) begin
    if (!rst_n) begin
      acc        <= 16'd0;
      cnt        <= 5'd0;
      acc_ep     <= 1'b0;
      acc_last   <= 1'b0;
      hold_v     <= 1'b0;
      hold_bits  <= 24'd0;
      hold_rem   <= 6'd0;
      hold_align <= 1'b0;
      hold_ep    <= 1'b0;
      hold_last  <= 1'b0;
      out_valid  <= 1'b0;
      out_data   <= 8'd0;
      out_ep     <= 1'b0;
      out_last   <= 1'b0;
    end else begin
      if (out_valid && out_ready) out_valid <= 1'b0;
      if (take) begin
        out_valid <= 1'b1;
        out_data  <= acc[15:8];
        out_ep    <= acc_ep;
        out_last  <= acc_last && (cnt == 5'd8);
      end
      if (step) begin
        acc      <= acc_b | ins;
        cnt      <= cnt_sum;
        acc_ep   <= src_ep;
        acc_last <= src_last && (rem_n == 6'd0);
        hold_v   <= (rem_n != 6'd0);
        hold_rem <= rem_n;
        if (!hold_v) begin
          hold_bits  <= in_bits[23:0];
          hold_align <= in_align;
          hold_ep    <= in_ep;
          hold_last  <= in_last;
        end
      end else begin
        acc <= acc_b;
        cnt <= cnt_b;
      end
    end
  end

endmodule
