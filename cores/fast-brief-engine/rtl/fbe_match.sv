// fbe_match -- streaming brute-force Hamming 2-NN matcher (stretch block).
//
// Matches every desc-valid keypoint of frame N (query) against the desc-valid keypoints of
// frame N-1 (references) and emits one match record per query. Bit-exact contract:
// scripts/knn_golden.py (knn2 / knn2_stream), which in turn equals
// cv2.BFMatcher(NORM_HAMMING).knnMatch(k=2) in both distances.
//
// ---------------------------------------------------------------------------------------------
// INPUT  s_axis (64-bit): the fbe_top output stream with DESC_EN = 1 (docs/spec.md 5.1)
//   * header beat (tlast=0, [63:60]=4'h1): [59] = desc_valid; x/y/score are ignored
//   * 4 descriptor words w0..w3 (descriptor bits [64w+63:64w])
//   * footer: ANY beat with tlast=1 ([63:60] = 4'hF normal / 4'hE aborted)
//   Keypoints with desc_valid = 0 are consumed and ignored (neither query nor reference;
//   their descriptor words are don't-care). Each desc-valid keypoint is
//     - a QUERY of the current frame (query_idx = 0,1,2,... in stream order among
//       desc-valid keypoints of the frame), and
//     - a REFERENCE for the next frame if fewer than MAX_REF (512) references were stored
//       in this frame already; further ones are not stored and counted (ref_ovf).
//   Every footer (F or E) ends the frame: the reference banks swap, the references stored
//   during this frame become the reference set of the next frame (an aborted frame's
//   prefix is used as is). The first frame after reset has 0 references.
//   Format errors (both are non-fatal, flagged in the footer, tag forced to 4'hE when the
//   footer arrives inside a keypoint record):
//     - beat with tlast=0 and [63:60] != 1 where a header is expected: ignored
//     - tlast=1 inside a keypoint record (header or words 0..3 seen): the partial keypoint is
//       dropped and the beat is taken as the frame footer.
//   DESC_EN = 0 streams are not supported (would be parsed as 5-beat records).
//
// OUTPUT m_axis (64-bit), tlast on the per-frame footer only
//   match record (one per query, in query order):
//     [63:60] 4'h2
//     [59]    accept      5*best < 4*second   (Lowe ratio 0.8, integer form)
//     [58]    0
//     [57:48] idx2        index of the second-best reference (0x3FF if none)
//     [47:38] idx1        index of the best reference         (0x3FF if none)
//     [37:29] second      second-best distance (511 if < 2 references)
//     [28:20] best        best distance (511 if no reference)
//     [19:0]  query_idx   (mod 2^20)
//     best/idx1 = minimum distance, lowest reference index on ties; second/idx2 = minimum
//     over the other references, lowest index on ties (may equal best). Reference index =
//     arrival order among the stored desc-valid keypoints of the previous frame.
//     0 references: best = second = 511, idx = 0x3FF, accept = 0.
//     1 reference : second = 511, idx2 = 0x3FF, accept = 1 (5*best <= 1280 < 2044).
//   frame footer (tlast = 1):
//     [63:60] input footer tag (4'hF / 4'hE; 4'hE also when the footer cut a record)
//     [59:40] ref_ovf     desc-valid keypoints of this frame NOT stored as references
//                         (beyond MAX_REF), 20-bit saturating
//     [39:30] n_ref       number of references this frame's queries were matched against
//     [29]    fmt_err     a format error (see above) occurred in this frame
//     [28:20] 0
//     [19:0]  n_query     number of match records of this frame (mod 2^20)
//
// THROUGHPUT / LATENCY
//   * LANES (8) references are compared per clock: a query costs G = max(1, ceil(n_ref/8))
//     clocks of issue (64 for 512 references); queries are issued back to back with no
//     bubble. The input needs 5 beats per keypoint, so the matcher stalls the input
//     (s_axis_tready = 0 on the last descriptor word) only when G > 5 (n_ref > 40);
//     sustained rate = max(5, G) clocks per desc-valid keypoint, 5 per invalid one.
//   * issue -> record latency: 1 (RAM) + 4 (popcount) + log2(LANES) (top-2 tree) + 2 clocks.
//   * a footer waits until every record of its frame is in the output FIFO (pipeline drain,
//     ~10 clocks) and then swaps the banks in one clock; header/word beats of the next frame
//     are accepted meanwhile, its first query waits for the swap.
//   * m_axis_tready back-pressure: records go to a OFIFO_DEPTH-entry output FIFO; a query is
//     only issued while FIFO occupancy + queries in flight < OFIFO_DEPTH, so nothing is ever
//     dropped and the datapath pipeline itself never stalls (no global enable).
//
// STORAGE: 2 banks (ping-pong) x MAX_REF x 256 bit, organised as LANES SDP RAMs of
//   2*MAX_REF/LANES x 256 (bank bit = MSB of the address); reference j lives in lane j%LANES,
//   row j/LANES. Writes (current frame, bank wbank) and reads (previous frame, ~wbank) never
//   touch the same bank.
`default_nettype none

module fbe_match #(
  parameter MAX_REF     = 512,   // references per frame (<= 512, multiple of 2*LANES)
  parameter LANES       = 8,     // references compared per clock (power of 2, >= 2)
  parameter OFIFO_DEPTH = 16     // output FIFO entries (power of 2)
) (
  input  wire        clk,
  input  wire        rst_n,
  input  wire [63:0] s_axis_tdata,
  input  wire        s_axis_tvalid,
  output wire        s_axis_tready,
  input  wire        s_axis_tlast,
  output wire [63:0] m_axis_tdata,
  output wire        m_axis_tvalid,
  input  wire        m_axis_tready,
  output wire        m_axis_tlast
);
  localparam DEPTH = MAX_REF / LANES;        // rows per bank per lane
  localparam LW    = $clog2(LANES);
  localparam GW    = $clog2(DEPTH);          // group (row) index width
  localparam AW    = GW + 1;                 // + bank bit
  localparam CW    = 10;                     // counts 0..512
  localparam PL    = 4;                      // fbe_match_popcnt latency
  localparam TL    = LW;                     // top-2 tree latency
  localparam NS    = PL + TL;                // sideband delay from RAM output to tree root
  localparam OW    = $clog2(OFIFO_DEPTH);
  localparam [8:0] SENT  = 9'd511;
  localparam [9:0] NOIDX = 10'h3FF;
  localparam [37:0] T2_EMPTY = {SENT, NOIDX, SENT, NOIDX};
  localparam SBW   = 3 + GW + LANES;         // {v, first, last, g, mask}
  localparam [CW-1:0] OFD = OFIFO_DEPTH;

  // top-2 entry: {d1[8:0], i1[9:0], d2[8:0], i2[9:0]}, sorted by (distance, index).
  // Merge of lo (all indices lower) and hi: lowest index wins ties.
  function [37:0] t2_merge;
    input [37:0] lo;
    input [37:0] hi;
    begin
      if (hi[37:29] < lo[37:29]) begin
        if (hi[18:10] < lo[37:29]) t2_merge = {hi[37:19], hi[18:0]};
        else                       t2_merge = {hi[37:19], lo[37:19]};
      end else begin
        if (hi[37:29] < lo[18:10]) t2_merge = {lo[37:19], hi[37:19]};
        else                       t2_merge = {lo[37:19], lo[18:0]};
      end
    end
  endfunction

  // ------------------------------------------------------------------ input parser
  reg  [2:0]   in_st;            // 0: expect header, 1..4: expect descriptor word in_st-1
  reg          hdr_valid;
  reg  [191:0] asm_w;            // words 0..2
  reg          fmt_err;

  reg          pend_v;           // pending token: query or footer
  reg          pend_ftr;
  reg  [255:0] pend_q;
  reg  [3:0]   pend_tag;
  reg          pend_err;

  reg          wbank;            // bank being written (current frame); matcher reads ~wbank
  reg  [CW-1:0] wr_cnt;          // references stored in this frame (0..MAX_REF)
  reg  [19:0]  ref_ovf;

  wire in_hdr    = (in_st == 3'd0);
  wire in_w3     = (in_st == 3'd4);
  wire in_ftr    = s_axis_tlast;
  wire in_query  = in_w3 & hdr_valid & ~s_axis_tlast;
  wire need_slot = in_ftr | in_query;
  assign s_axis_tready = ~need_slot | ~pend_v;
  wire in_acc    = s_axis_tvalid & s_axis_tready;

  wire [255:0] in_desc  = {s_axis_tdata, asm_w};
  wire         ref_wr   = in_acc & in_query & (wr_cnt < MAX_REF);
  wire [3:0]   in_tag   = s_axis_tdata[63:60];
  wire         tag_ok   = in_hdr & ((in_tag == 4'hF) | (in_tag == 4'hE));

  // ------------------------------------------------------------------ issue stage
  reg          busy;
  reg  [255:0] q_iss;
  reg  [GW-1:0] g;
  reg  [CW-1:0] n_ref;           // references of the previous frame (read bank)
  reg  [CW-1:0] pend_out;        // queries issued whose record is not yet in the FIFO
  reg  [OW:0]   of_cnt;
  reg  [OW:0]   free;            // OFIFO_DEPTH - of_cnt - pend_out (output credits), registered
  reg  [GW-1:0] g_last;          // last group of a scan, registered from n_ref
  reg  [19:0]   out_cnt;         // records pushed in this frame

  /* verilator lint_off UNUSEDSIGNAL */
  wire [CW-1:0] n_ref_m1 = n_ref - 1'b1;
  /* verilator lint_on UNUSEDSIGNAL */
  // g_last lags n_ref by one clock: n_ref only changes at a footer (do_ftr), and the first
  // query of the next frame cannot be loaded earlier than 2 clocks later (it has to enter the
  // pending slot freed by do_ftr first), so the lag is never visible.
  wire [GW-1:0] g_last_d = (n_ref == 0) ? {GW{1'b0}} : n_ref_m1[LW +: GW];
  wire          iss_last = busy & (g == g_last);
  wire          free_nz  = (free != 0);
  wire          load_q   = pend_v & ~pend_ftr & free_nz & (~busy | iss_last);
  wire          do_ftr   = pend_v & pend_ftr & ~busy & (pend_out == 0) & free_nz;

  // lane k of group g holds reference g*LANES + k: valid iff < n_ref
  wire [LANES-1:0] iss_mask;
  genvar mk;
  generate
    for (mk = 0; mk < LANES; mk = mk + 1) begin : g_mask
      localparam [LW-1:0] MK = mk;
      assign iss_mask[mk] = ({{(CW-GW-LW){1'b0}}, g, MK} < n_ref);
    end
  endgenerate

  // ------------------------------------------------------------------ reference RAM lanes
  wire [256*LANES-1:0] rdata;
  wire [AW-1:0]        waddr = {wbank, wr_cnt[LW +: GW]};
  wire [AW-1:0]        raddr = {~wbank, g};

  // sideband pipeline: sb[0] aligned with RAM output, sb[PL] with distances, sb[NS] with root
  reg  [(NS+1)*SBW-1:0] sb;
  reg  [255:0]          q_s1;
  wire [9*LANES-1:0]    hd;     // per-lane Hamming distances

  genvar l;
  generate
    for (l = 0; l < LANES; l = l + 1) begin : g_lane
      fbe_match_ram #(.W(256), .AW(AW)) u_ram (
        .clk(clk), .we(ref_wr && (wr_cnt[LW-1:0] == l)), .waddr(waddr), .wdata(in_desc),
        .re(busy), .raddr(raddr), .rdata(rdata[256*l +: 256]));
      fbe_match_popcnt u_pc (
        .clk(clk), .a(rdata[256*l +: 256]), .b(q_s1), .cnt(hd[9*l +: 9]));
    end
  endgenerate

  always @(posedge clk) begin
    q_s1 <= q_iss;
    sb   <= {sb[NS*SBW-1:0], busy, (g == {GW{1'b0}}), iss_last, g, iss_mask};
    if (!rst_n) sb <= {((NS+1)*SBW){1'b0}};
  end

  // ------------------------------------------------------------------ top-2 tree
  // heap layout: node n has children 2n+1 (lower lanes) and 2n+2; leaves LANES-1+lane.
  /* verilator lint_off UNUSEDSIGNAL */
  wire [SBW-1:0]          sb_leaf = sb[PL*SBW +: SBW];
  /* verilator lint_on UNUSEDSIGNAL */
  wire [SBW-1:0]          sb_root = sb[NS*SBW +: SBW];
  wire [(2*LANES-1)*38-1:0] tn;

  genvar n;
  generate
    for (n = 0; n < LANES; n = n + 1) begin : g_leaf
      localparam [LW-1:0] LN = n;
      wire [9:0] idx = {{(10-GW-LW){1'b0}}, sb_leaf[LANES +: GW], LN};
      assign tn[(LANES-1+n)*38 +: 38] = sb_leaf[n] ? {hd[9*n +: 9], idx, SENT, NOIDX} : T2_EMPTY;
    end
    for (n = 0; n < LANES - 1; n = n + 1) begin : g_node
      reg [37:0] r;
      always @(posedge clk) r <= t2_merge(tn[(2*n+1)*38 +: 38], tn[(2*n+2)*38 +: 38]);
      assign tn[n*38 +: 38] = r;
    end
  endgenerate

  wire        rt_v     = sb_root[SBW-1];
  wire        rt_first = sb_root[SBW-2];
  wire        rt_last  = sb_root[SBW-3];

  // running top-2 over the groups of one query (earlier groups = lower indices)
  reg  [37:0] acc;
  reg         res_v;
  always @(posedge clk) begin
    if (rt_v) acc <= rt_first ? tn[37:0] : t2_merge(acc, tn[37:0]);
    res_v <= rt_v & rt_last;
    if (!rst_n) res_v <= 1'b0;
  end

  wire [8:0]  r_best = acc[37:29];
  wire [9:0]  r_i1   = acc[28:19];
  wire [8:0]  r_sec  = acc[18:10];
  wire [9:0]  r_i2   = acc[9:0];
  wire [11:0] best5  = {1'b0, r_best, 2'b00} + {3'b000, r_best};
  wire [11:0] sec4   = {1'b0, r_sec, 2'b00};
  wire        accept = best5 < sec4;
  wire [63:0] rec    = {4'h2, accept, 1'b0, r_i2, r_i1, r_sec, r_best, out_cnt};
  wire [63:0] ftr    = {pend_tag, ref_ovf, n_ref, pend_err, 9'd0, out_cnt};

  // ------------------------------------------------------------------ output FIFO
  reg  [64:0] ofm [0:OFIFO_DEPTH-1];
  reg  [OW-1:0] o_wp, o_rp;
  wire        o_push = res_v | do_ftr;
  wire [64:0] o_din  = do_ftr ? {1'b1, ftr} : {1'b0, rec};
  wire        o_pop  = m_axis_tvalid & m_axis_tready;
  wire [64:0] o_head = ofm[o_rp];
  assign m_axis_tvalid = (of_cnt != 0);
  assign m_axis_tdata  = o_head[63:0];
  assign m_axis_tlast  = o_head[64];

  always @(posedge clk) begin
    if (o_push) ofm[o_wp] <= o_din;
  end

  // ------------------------------------------------------------------ control
  always @(posedge clk) begin
    // input parser
    if (in_acc) begin
      if (in_ftr) begin
        in_st    <= 3'd0;
        pend_v   <= 1'b1;
        pend_ftr <= 1'b1;
        pend_tag <= tag_ok ? in_tag : 4'hE;
        pend_err <= fmt_err | ~in_hdr;
        fmt_err  <= 1'b0;
      end else begin
        case (in_st)
          3'd0: begin
            if (in_tag == 4'h1) begin
              hdr_valid <= s_axis_tdata[59];
              in_st     <= 3'd1;
            end else begin
              fmt_err   <= 1'b1;
            end
          end
          3'd1: begin asm_w[63:0]    <= s_axis_tdata; in_st <= 3'd2; end
          3'd2: begin asm_w[127:64]  <= s_axis_tdata; in_st <= 3'd3; end
          3'd3: begin asm_w[191:128] <= s_axis_tdata; in_st <= 3'd4; end
          default: begin
            in_st <= 3'd0;
            if (hdr_valid) begin
              pend_v   <= 1'b1;
              pend_ftr <= 1'b0;
              pend_q   <= in_desc;
              if (wr_cnt < MAX_REF) wr_cnt <= wr_cnt + 1'b1;
              else if (ref_ovf != 20'hFFFFF) ref_ovf <= ref_ovf + 1'b1;
            end
          end
        endcase
      end
    end

    // issue
    if (load_q) begin
      q_iss  <= pend_q;
      busy   <= 1'b1;
      g      <= {GW{1'b0}};
      pend_v <= 1'b0;
    end else if (busy) begin
      if (iss_last) busy <= 1'b0;
      else          g    <= g + 1'b1;
    end

    pend_out <= pend_out + {{(CW-1){1'b0}}, load_q} - {{(CW-1){1'b0}}, res_v};

    // footer: bank swap
    if (do_ftr) begin
      pend_v  <= 1'b0;
      wbank   <= ~wbank;
      n_ref   <= wr_cnt;
      wr_cnt  <= {CW{1'b0}};
      ref_ovf <= 20'd0;
      out_cnt <= 20'd0;
    end else if (res_v) begin
      out_cnt <= out_cnt + 1'b1;
    end

    // output FIFO pointers
    if (o_push) o_wp <= o_wp + 1'b1;
    if (o_pop)  o_rp <= o_rp + 1'b1;
    of_cnt <= of_cnt + {{OW{1'b0}}, o_push} - {{OW{1'b0}}, o_pop};
    free   <= free - {{OW{1'b0}}, (load_q | do_ftr)} + {{OW{1'b0}}, o_pop};
    g_last <= g_last_d;

    if (!rst_n) begin
      in_st    <= 3'd0;
      hdr_valid <= 1'b0;
      fmt_err  <= 1'b0;
      pend_v   <= 1'b0;
      pend_ftr <= 1'b0;
      wbank    <= 1'b0;
      wr_cnt   <= {CW{1'b0}};
      ref_ovf  <= 20'd0;
      busy     <= 1'b0;
      g        <= {GW{1'b0}};
      n_ref    <= {CW{1'b0}};
      pend_out <= {CW{1'b0}};
      out_cnt  <= 20'd0;
      o_wp     <= {OW{1'b0}};
      o_rp     <= {OW{1'b0}};
      of_cnt   <= {(OW+1){1'b0}};
      free     <= OFIFO_DEPTH[OW:0];
      g_last   <= {GW{1'b0}};
    end
  end

`ifndef SYNTHESIS
  initial begin
    if (MAX_REF > 512 || MAX_REF % (2 * LANES) != 0 || (1 << LW) != LANES || LANES < 2 ||
        (1 << GW) != DEPTH || (1 << OW) != OFIFO_DEPTH) begin
      $display("fbe_match: unsupported parameters MAX_REF=%0d LANES=%0d OFIFO_DEPTH=%0d",
               MAX_REF, LANES, OFIFO_DEPTH);
      $finish;
    end
  end
  always @(posedge clk) begin
    if (rst_n) begin
      assert (!(res_v && do_ftr)) else $error("fbe_match: record and footer pushed together");
      assert (!(o_push && of_cnt == OFIFO_DEPTH && !o_pop)) else $error("fbe_match: output FIFO overflow");
      assert (!(load_q && pend_out == 10'd1023)) else $error("fbe_match: pend_out overflow");
      assert ({{(CW-OW-1){1'b0}}, free} + {{(CW-OW-1){1'b0}}, of_cnt} + pend_out == OFD)
        else $error("fbe_match: credit bookkeeping");
      assert (!(busy && g_last != g_last_d)) else $error("fbe_match: g_last stale during a scan");
      assert (!(ref_wr && wr_cnt >= MAX_REF)) else $error("fbe_match: reference overflow write");
    end
  end
`endif
endmodule

`default_nettype wire
