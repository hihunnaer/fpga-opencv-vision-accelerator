// Formal harness: bit_packer -> byte_stuffer with an unconstrained symbol
// source and arbitrary output stalls. Properties (immediate assertions):
//   P1 bits in == bits out: (bits_in + pad_bits) == 8*bytes_out + n (mod 256)
//   P2 accumulator never overflows (n <= 63)
//   P3 every 0xFF leaving the stuffer is followed by 0x00
//   P4 no loss/duplication: the de-stuffed output equals the packer bytes, in order
//   P5 AXI4-Stream payload stable while TVALID && !TREADY (packer and stuffer outputs)
module fv_packer_stuffer (
  input logic        clk,
  input logic [32:0] in_data,
  input logic        in_valid,
  input logic        out_ready
);
  logic init = 1'b1;
  logic rst;
  assign rst = init;
  logic past_ok = 1'b0;           // shadow registers hold post-reset values
  always_ff @(posedge clk) begin
    init    <= 1'b0;
    past_ok <= !init;
  end

  logic        in_ready;
  logic [6:0]  dbg_n;
  logic        dbg_emit, dbg_pad;
  logic [7:0]  dbg_byte;
  logic [7:0]  p_byte, s_byte;
  logic        p_last, p_valid, p_ready, s_last, s_valid;

  // (v4.2 restart tokens, len 31, are outside the assumed legal codes below; the restart path is
  // covered by simulation: scripts/run_dri_cases.py)
  logic        p_raw;
  bit_packer   u_p (.clk(clk), .rst(rst), .in_data(in_data), .in_valid(in_valid), .in_ready(in_ready),
                    .out_byte(p_byte), .out_last(p_last), .out_raw(p_raw), .out_valid(p_valid), .out_ready(p_ready),
                    .dbg_n(dbg_n), .dbg_emit(dbg_emit), .dbg_pad(dbg_pad), .dbg_byte(dbg_byte));
  byte_stuffer u_s (.clk(clk), .rst(rst), .in_byte(p_byte), .in_last(p_last), .in_raw(p_raw), .in_valid(p_valid),
                    .in_ready(p_ready), .out_byte(s_byte), .out_last(s_last), .out_valid(s_valid),
                    .out_ready(out_ready));

  // ---- source assumptions: legal codes, AXI-style hold while stalled ----
  logic [4:0]  len;
  logic [26:0] bits;
  assign len  = in_data[31:27];
  assign bits = in_data[26:0];
  always_comb begin
    if (in_valid) begin
      assume (len >= 5'd1 && len <= 5'd27);
      assume ((bits >> len) == 27'd0);
    end
  end
  logic        pv_in;
  logic [32:0] pd_in;
  logic        pr_in;
  always_ff @(posedge clk) begin
    pv_in <= in_valid; pd_in <= in_data; pr_in <= in_ready;
  end
  always_comb begin
    if (past_ok && pv_in && !pr_in) assume (in_valid && in_data == pd_in);
  end

  // ---- P1 / P2: bit conservation (modular counters keep the state finite) ----
  logic [7:0] bits_in, pad_bits, bytes8;
  logic p_fire, in_fire;
  assign in_fire = in_valid && in_ready;
  assign p_fire  = p_valid && p_ready;
  // pad bits are added when the packer emits its padded final byte
  always_ff @(posedge clk) begin
    if (rst) begin
      bits_in <= 8'd0; pad_bits <= 8'd0; bytes8 <= 8'd0;
    end else begin
      if (in_fire) bits_in <= bits_in + {3'd0, len};
      if (dbg_emit) begin
        bytes8 <= bytes8 + 8'd8;
        if (dbg_pad) pad_bits <= pad_bits + 8'(7'd8 - dbg_n);
      end
    end
  end
  // the byte held in the packer output register is already counted in bytes8
  always_comb begin
    if (!init) begin
      assert (8'(bits_in + pad_bits) == 8'(bytes8 + {1'b0, dbg_n}));
      assert (dbg_n <= 7'd63);
    end
  end

  // ---- P6: bit values, without absolute counters (finite state, pdr-friendly).
  // At an arbitrary accepted code (anyseq `pick`) one arbitrary bit of it is
  // tracked by its position inside the accumulator; the byte that finally emits
  // it must carry the same value, and the bit may never be dropped.
  // P7: every padding bit of the final byte is 1.
  (* anyseq *) logic       pick;
  (* anyseq *) logic [4:0] pick_off;
  logic       kset, kdone, kv;
  logic [6:0] kpos;               // index from the LSB of the valid accumulator bits
  always_comb begin
    if (in_valid && pick) assume (pick_off < len);
  end
  always_ff @(posedge clk) begin
    if (rst) begin
      kset <= 1'b0; kdone <= 1'b0;
    end else begin
      if (dbg_emit && kset && !kdone && (dbg_pad || kpos + 7'd8 >= dbg_n)) kdone <= 1'b1;
      if (in_fire && kset && !kdone) kpos <= kpos + {2'd0, len};
      if (in_fire && pick && !kset) begin
        kset <= 1'b1;
        kv   <= bits[5'(len - 5'd1 - pick_off)];
        kpos <= {2'd0, 5'(len - 5'd1 - pick_off)};
      end
    end
  end
  logic [7:0] padmask;
  assign padmask = 8'((9'd1 << (4'd8 - dbg_n[3:0])) - 9'd1);
  always_comb begin
    if (!init && kset && !kdone) begin
      assert (kpos < dbg_n);                         // never lost
      if (dbg_emit && !dbg_pad && kpos + 7'd8 >= dbg_n)
        assert (dbg_byte[3'(kpos + 7'd8 - dbg_n)] == kv);
      if (dbg_emit && dbg_pad)
        assert (dbg_byte[3'(kpos + 7'd8 - dbg_n)] == kv);
    end
    if (!init && dbg_emit && dbg_pad) assert ((dbg_byte & padmask) == padmask);   // P7
  end

  // ---- P3: 0xFF followed by 0x00 ----
  logic s_fire, prev_ff;
  assign s_fire = s_valid && out_ready;
  always_ff @(posedge clk) begin
    if (rst) prev_ff <= 1'b0;
    else if (s_fire) prev_ff <= (s_byte == 8'hFF) && !prev_ff;
  end
  always_comb begin
    if (!init && s_fire && prev_ff) assert (s_byte == 8'h00);
  end

  // ---- P4: de-stuffed output == packer output (shadow queue, depth 4) ----
  logic [8:0] q [0:3];
  logic [1:0] qw, qr;
  logic [2:0] qc;
  logic       is_stuff;
  assign is_stuff = prev_ff;      // the byte after an emitted 0xFF is the stuffed 0x00
  logic pop;
  assign pop = s_fire && !is_stuff;
  always_ff @(posedge clk) begin
    if (rst) begin
      qw <= 2'd0; qr <= 2'd0; qc <= 3'd0;
    end else begin
      if (p_fire) begin q[qw] <= {p_last, p_byte}; qw <= qw + 2'd1; end
      if (pop) qr <= qr + 2'd1;
      qc <= qc + {2'd0, p_fire} - {2'd0, pop};
    end
  end
  always_comb begin
    if (!init) begin
      assert (qc <= 3'd2);
      if (pop) begin
        assert (qc != 3'd0);
        assert (s_byte == q[qr][7:0]);
        // last flag moves to the stuffed 0x00 when the final byte is 0xFF
        if (s_byte != 8'hFF) assert (s_last == q[qr][8]);
        else assert (!s_last);
      end
      if (s_fire && is_stuff) assert (s_last == q[qr - 2'd1][8]);
    end
  end

  // ---- P5: payload stability ----
  logic       ppv, ppr, psv, psr, ppl, psl;
  logic [7:0] ppb, psb;
  always_ff @(posedge clk) begin
    ppv <= p_valid; ppr <= p_ready; ppb <= p_byte; ppl <= p_last;
    psv <= s_valid; psr <= out_ready; psb <= s_byte; psl <= s_last;
  end
  always_comb begin
    if (past_ok && ppv && !ppr) assert (p_valid && p_byte == ppb && p_last == ppl);
    if (past_ok && psv && !psr) assert (s_valid && s_byte == psb && s_last == psl);
  end
endmodule
