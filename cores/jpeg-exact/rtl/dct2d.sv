// dct2d: 8x8 2-D islow FDCT at 1 sample/clk.
//   row collector (8 samples, level shift) -> dct1d PASS1 -> transpose bank
//   (ping-pong 2 x 8 x 8 x s16) -> dct1d PASS2 per column -> 2 result slots ->
//   serializer (1 coef/clk, natural index u*8+k in column order).
module dct2d (
  input  logic        clk,
  input  logic        rst,
  // samples {last_blk, comp[1:0], sample[7:0]}
  input  logic [10:0] in_data,
  input  logic        in_valid,
  output logic        in_ready,
  // coefs {last_blk, comp[1:0], nat[5:0], coef[15:0]}
  output logic [24:0] out_data,
  output logic        out_valid,
  input  logic        out_ready
);
  // ---------------- row collector ----------------
  logic [127:0] col_vec;          // collected row, level-shifted s16
  logic [3:0]   cnt;
  logic [2:0]   tag_in;           // tag of the most recent sample
  logic         in_fire, launch_r;
  logic         wbl;              // bank for row launches
  logic [2:0]   rrow;             // row index of the next launch
  logic [1:0]   tfull;

  assign launch_r = (cnt == 4'd8) && !tfull[wbl];
  assign in_ready = (cnt != 4'd8) || launch_r;
  assign in_fire  = in_valid && in_ready;

  logic [15:0] shifted;
  // sample - 128 == two's complement with the MSB inverted (no adder), sign-extended
  assign shifted = {{9{~in_data[7]}}, in_data[6:0]};

  always_ff @(posedge clk) begin
    if (rst) begin
      cnt  <= 4'd0;
      rrow <= 3'd0;
      wbl  <= 1'b0;
    end else begin
      if (launch_r) begin
        rrow <= rrow + 3'd1;
        if (rrow == 3'd7) wbl <= !wbl;
      end
      if (in_fire) tag_in <= in_data[10:8];
      cnt <= launch_r ? (in_fire ? 4'd1 : 4'd0) : (in_fire ? cnt + 4'd1 : cnt);
    end
  end

  // collector lanes: explicit one-hot write enables (a dynamic part-select
  // became a long carry-chain comparator in Yosys, see bug_log B16)
  logic [2:0] widx;
  assign widx = launch_r ? 3'd0 : cnt[2:0];
  genvar gl;
  generate
    for (gl = 0; gl < 8; gl++) begin : g_lane
      always_ff @(posedge clk) begin
        if (in_fire && widx == 3'(gl)) col_vec[16*gl +: 16] <= shifted;
      end
    end
  endgenerate

  // ---------------- row DCT ----------------
  logic         rv;
  logic [127:0] rvec;
  logic         rl_b0, rl_bm, rl_b1;   // bank pipe (dct1d latency 3)
  logic [2:0]   rl_r0, rl_rm, rl_r1;
  logic [2:0]   rl_t0, rl_tm, rl_t1;
  dct1d #(.PASS(1)) u_row (.clk(clk), .in_valid(launch_r), .in_vec(col_vec),
                           .out_valid(rv), .out_vec(rvec));
  always_ff @(posedge clk) begin
    rl_b0 <= wbl;    rl_bm <= rl_b0; rl_b1 <= rl_bm;
    rl_r0 <= rrow;   rl_rm <= rl_r0; rl_r1 <= rl_rm;
    rl_t0 <= tag_in; rl_tm <= rl_t0; rl_t1 <= rl_tm;
  end

  // ---------------- transpose banks ----------------
  logic [127:0] trow [0:15];
  logic [2:0]   btag0, btag1;
  logic         cb;               // bank being read by the column side
  logic [2:0]   kcol;
  logic         launch_c;
  logic         set_t, clr_t;
  assign set_t = rv && (rl_r1 == 3'd7);
  assign clr_t = launch_c && (kcol == 3'd7);

  always_ff @(posedge clk) begin
    if (rv) trow[{rl_b1, rl_r1}] <= rvec;
  end
  always_ff @(posedge clk) begin
    if (rst) begin
      tfull <= 2'b00;
    end else begin
      if (set_t) tfull[rl_b1] <= 1'b1;
      if (clr_t) tfull[cb] <= 1'b0;
    end
    if (set_t) begin
      if (rl_b1) btag1 <= rl_t1;
      else       btag0 <= rl_t1;
    end
  end

  // column vector: element r = trow[cb*8 + r][16*kcol +: 16]
  logic [127:0] cvec;
  always_comb begin
    for (int i = 0; i < 8; i++) cvec[16*i +: 16] = trow[{cb, 3'(i)}][16*kcol +: 16];
  end

  // ---------------- column DCT + result slots ----------------
  logic [1:0]   slot_busy, slot_valid;
  logic         lsel, ssel;
  logic [127:0] slot0, slot1;
  logic [5:0]   sinfo0, sinfo1;   // {tag[2:0], k[2:0]}
  assign launch_c = tfull[cb] && !slot_busy[lsel];

  logic         cv;
  logic [127:0] cres;
  logic         cl_s0, cl_sx, cl_sm, cl_s1;
  logic [5:0]   cl_i0, cl_ix, cl_im, cl_i1;
  // the transpose read (8-port LUTRAM + column mux) is registered before the column DCT
  logic         lc_q;
  logic [127:0] cvec_q;
  always_ff @(posedge clk) begin
    lc_q   <= launch_c && !rst;
    cvec_q <= cvec;
  end
  dct1d #(.PASS(2)) u_col (.clk(clk), .in_valid(lc_q), .in_vec(cvec_q),
                           .out_valid(cv), .out_vec(cres));

  logic [2:0] u;
  logic       ofire;
  assign out_valid = slot_valid[ssel];
  assign ofire     = out_valid && out_ready;
  logic [127:0] cur_slot;
  logic [5:0]   cur_info;
  assign cur_slot = ssel ? slot1 : slot0;
  assign cur_info = ssel ? sinfo1 : sinfo0;
  assign out_data = {cur_info[5:3], u, cur_info[2:0], cur_slot[16*u +: 16]};

  always_ff @(posedge clk) begin
    cl_s0 <= lsel;  cl_sx <= cl_s0; cl_sm <= cl_sx; cl_s1 <= cl_sm;
    cl_i0 <= {cb ? btag1 : btag0, kcol};
    cl_ix <= cl_i0; cl_im <= cl_ix; cl_i1 <= cl_im;
    if (cv) begin
      if (cl_s1) begin slot1 <= cres; sinfo1 <= cl_i1; end
      else       begin slot0 <= cres; sinfo0 <= cl_i1; end
    end
    if (rst) begin
      slot_busy  <= 2'b00;
      slot_valid <= 2'b00;
      lsel <= 1'b0;
      ssel <= 1'b0;
      cb   <= 1'b0;
      kcol <= 3'd0;
      u    <= 3'd0;
    end else begin
      if (launch_c) begin
        slot_busy[lsel] <= 1'b1;
        lsel <= !lsel;
        kcol <= kcol + 3'd1;
        if (kcol == 3'd7) cb <= !cb;
      end
      if (cv) slot_valid[cl_s1] <= 1'b1;
      if (ofire) begin
        u <= u + 3'd1;
        if (u == 3'd7) begin
          slot_valid[ssel] <= 1'b0;
          slot_busy[ssel]  <= 1'b0;
          ssel <= !ssel;
        end
      end
    end
  end
endmodule
