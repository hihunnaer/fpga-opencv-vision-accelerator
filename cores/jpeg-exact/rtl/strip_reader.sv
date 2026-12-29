// strip_reader: ping-pong strip buffer (2 banks x 16 lines x 2048 x 24b, simple
// dual-port EBR) + block reader. The reader emits samples in MCU order and clamps
// coordinates to (WIDTH-1, last row of the frame): libjpeg's edge replication.
//   gray : MCU = 1 block (8 wide),            1 read / sample, 8-line strips
//   4:4:4: MCU = Y, Cb, Cr (8 wide),          1 read / sample, 8-line strips
//   4:2:0: MCU = Y00 Y01 Y10 Y11 Cb Cr (16x16), 16-line strips; Y: 1 read / sample;
//          Cb and Cr are averaged in the same pass (4 reads / sample, both bytes of each
//          word); Cr samples wait in a 64-entry buffer and are replayed as the Cr block
//          (2 clk/px instead of 3). (a+b+c+d+bias)>>2 with bias 1,2 alternating by
//          column (libjpeg h2v2_downsample); full-resolution rows clamp to the frame,
//          downsampled rows replicate the last chroma row of the frame (jcprepct).
//          Y blocks outside ceil(W/8) x ceil(H/8) are dummy blocks: tagged comp = 3,
//          coded downstream as DC diff 0 + EOB (libjpeg jccoefct).
module strip_reader (
  input  logic        clk,
  input  logic        rst,
  input  logic        frame_start,
  input  logic [1:0]  mode,         // 0 gray, 1 4:4:4, 2 4:2:0
  input  logic [11:0] width,
  // pixel stream in {eof, eol, Cr, Cb, Y}
  input  logic [25:0] in_data,
  input  logic        in_valid,
  output logic        in_ready,
  // sample stream out {last_blk, comp[1:0], sample[7:0]} (comp 3 = dummy Y block)
  output logic [10:0] out_data,
  output logic        out_valid,
  input  logic        out_ready
);
  logic is420;
  assign is420 = (mode == 2'd2);

  // ---------------- storage ----------------
  logic [23:0] mem [0:65535];
  logic [15:0] waddr, raddr;
  logic        we;
  logic [23:0] rdata;

  always_ff @(posedge clk) begin
    if (we) mem[waddr] <= in_data[23:0];
  end
  logic [15:0] raddr_q;          // registered read address (timing, bug_log B22)
  always_ff @(posedge clk) begin
    rdata <= mem[raddr_q];
  end

  // ---------------- strip handshake ----------------
  logic [1:0] full;
  logic [3:0] nrm1_0, nrm1_1;    // rows in the strip - 1, per bank (registered at set_full)
  logic [1:0] last_strip;
  logic       set_full, clr_full;

  // ---------------- writer ----------------
  logic        wb;
  logic [3:0]  wl;
  logic [10:0] wx;
  assign in_ready = !full[wb];
  assign we       = in_valid && in_ready;
  assign waddr    = {wb, wl, wx};
  assign set_full = we && in_data[24] && (wl == (is420 ? 4'd15 : 4'd7) || in_data[25]);

  always_ff @(posedge clk) begin
    if (rst || frame_start) begin
      wb <= 1'b0;
      wl <= 4'd0;
      wx <= 11'd0;
    end else if (we) begin
      if (in_data[24]) begin
        wx <= 11'd0;
        if (set_full) begin
          wl <= 4'd0;
          wb <= !wb;
        end else begin
          wl <= wl + 4'd1;
        end
      end else begin
        wx <= wx + 11'd1;
      end
    end
  end

  // ---------------- reader ----------------
  logic        rb;
  logic [8:0]  mcu;             // MCU column
  logic [2:0]  blk;             // block inside the MCU
  logic [2:0]  r, c;
  logic [1:0]  sub;             // 4:2:0 chroma: which of the 4 full-resolution pixels
  logic [8:0]  nmcu_m1, ybw_m1;
  logic [2:0]  nblk_m1;
  logic [3:0]  nr_m1;           // rows in the current strip - 1
  // derived from the (frame-constant) width one cycle later: off the critical path;
  // the reader cannot start before a strip of >= 8 pixels has been written
  logic [11:0] w_m1;
  always_ff @(posedge clk) begin
    ybw_m1  <= 9'((({1'b0, width} + 13'd7) >> 3) - 13'd1);
    nmcu_m1 <= is420 ? 9'((({1'b0, width} + 13'd15) >> 4) - 13'd1)
                     : 9'((({1'b0, width} + 13'd7) >> 3) - 13'd1);
    w_m1    <= width - 12'd1;
  end
  assign nblk_m1 = is420 ? 3'd5 : (mode == 2'd1 ? 3'd2 : 3'd0);
  assign nr_m1   = rb ? nrm1_1 : nrm1_0;

  logic chroma420, cbpass, crrep, last_sub;
  assign chroma420 = is420 && blk[2];                    // blocks 4 (Cb), 5 (Cr)
  assign cbpass    = chroma420 && !blk[0];               // reads 2x2, averages Cb and Cr
  assign crrep     = chroma420 && blk[0];                // replays the buffered Cr block
  assign last_sub  = !cbpass || (sub == 2'd3);

  // small output FIFO (8 entries) gives the 3-cycle read pipeline a credit scheme
  logic [10:0] fq [0:7];
  logic [2:0]  fq_wp, fq_rp;
  logic [3:0]  fq_cnt;
  logic        a_v, ta_rep;         // address stage
  logic [7:0]  ta_tag;
  logic [5:0]  ta_rc;
  logic        rd_v;            // read issued last cycle
  logic [7:0]  rd_tag;          // {cbpass, sub[1:0], bias2, last_blk, comp[1:0], emit}
  logic        rd_rep;          // Cr replay beat
  logic [5:0]  rd_rc;           // {r, c} of the beat (Cr buffer address)
  // second stage: the 32-deep EBR cascade output (rdata) is registered before the
  // byte select / 4:2:0 accumulation (timing, bug_log B22)
  logic        rd_v2, rd_rep2;
  logic [7:0]  rd_tag2;
  logic [5:0]  rd_rc2;
  logic [23:0] rdq;
  logic        issue;
  logic        last_elem, last_blk_now;

  assign last_elem    = last_sub && (r == 3'd7) && (c == 3'd7) && (blk == nblk_m1) && (mcu == nmcu_m1);
  assign last_blk_now = last_strip[rb] && (blk == nblk_m1) && (mcu == nmcu_m1);
  assign issue        = full[rb] && (fq_cnt + {3'd0, a_v} + {3'd0, rd_v} + {3'd0, rd_v2} < 4'd8);
  assign clr_full     = issue && last_elem;

  // component / dummy tag
  logic [1:0] comp;
  logic       dummy;
  logic [8:0] ybx;              // Y block column of a 4:2:0 Y block
  assign ybx   = {mcu[7:0], blk[0]};
  assign dummy = is420 && !blk[2] && ((ybx > ybw_m1) || (blk[1] && !nr_m1[3]));
  always_comb begin
    if (is420) comp = blk[2] ? (blk[0] ? 2'd2 : 2'd1) : (dummy ? 2'd3 : 2'd0);
    else       comp = blk[1:0];
  end

  // address generation
  logic [3:0]  yline, cl_last, crow, cline, line_u, line_c;
  logic [11:0] xs, xc;
  assign yline   = is420 ? {blk[1], r} : {1'b0, r};
  assign cl_last = {1'b0, nr_m1[3:1]};                   // last chroma row of the strip
  assign crow    = ({1'b0, r} > cl_last) ? cl_last : {1'b0, r};
  assign cline   = {crow[2:0], sub[1]};
  assign line_u  = chroma420 ? cline : yline;
  assign line_c  = (line_u > nr_m1) ? nr_m1 : line_u;
  always_comb begin
    if (chroma420)  xs = {mcu[7:0], c, sub[0]};          // 16*mcu + 2c + sub
    else if (is420) xs = {mcu[7:0], blk[0], c};           // 16*mcu + 8*xx + c
    else            xs = {mcu, c};                        // 8*mcu + c
  end
  assign xc    = (xs > w_m1) ? w_m1 : xs;
  assign raddr = {rb, line_c, xc[10:0]};

  always_ff @(posedge clk) begin
    if (rst || frame_start) begin
      rb   <= 1'b0;
      mcu  <= 9'd0;
      blk  <= 3'd0;
      r    <= 3'd0;
      c    <= 3'd0;
      sub  <= 2'd0;
      a_v   <= 1'b0;
      rd_v  <= 1'b0;
      rd_v2 <= 1'b0;
    end else begin
      a_v   <= issue;
      rd_v  <= a_v;
      rd_v2 <= rd_v;
      if (issue) begin
        ta_tag <= {cbpass, sub, c[0], last_blk_now, comp, last_sub};
        ta_rep <= crrep;
        ta_rc  <= {r, c};
        if (!last_sub) begin
          sub <= sub + 2'd1;
        end else begin
          sub <= 2'd0;
          c   <= c + 3'd1;
          if (c == 3'd7) begin
            r <= r + 3'd1;
            if (r == 3'd7) begin
              if (blk == nblk_m1) begin
                blk <= 3'd0;
                if (mcu == nmcu_m1) begin
                  mcu <= 9'd0;
                  rb  <= !rb;
                end else begin
                  mcu <= mcu + 9'd1;
                end
              end else begin
                blk <= blk + 3'd1;
              end
            end
          end
        end
      end
    end
  end

  // strip full flags
  always_ff @(posedge clk) begin
    if (rst || frame_start) begin
      full       <= 2'b00;
      last_strip <= 2'b00;
    end else begin
      if (set_full) begin
        full[wb]       <= 1'b1;
        last_strip[wb] <= in_data[25];
        if (wb) nrm1_1 <= wl;
        else    nrm1_0 <= wl;
      end
      if (clr_full) full[rb] <= 1'b0;
    end
  end

  // byte select + 4:2:0 chroma accumulation (on the registered read data), then the FIFO
  logic [7:0] crq, crq2;
  always_ff @(posedge clk) begin
    raddr_q <= raddr;
    rd_tag  <= ta_tag;
    rd_rep  <= ta_rep;
    rd_rc   <= ta_rc;
    rdq     <= rdata;
    rd_tag2 <= rd_tag;
    rd_rep2 <= rd_rep;
    rd_rc2  <= rd_rc;
    crq2    <= crq;
  end
  logic [7:0] sel;
  always_comb begin
    case (rd_tag2[2:1])
      2'd1:    sel = rdq[15:8];
      2'd2:    sel = rdq[23:16];
      default: sel = rdq[7:0];
    endcase
  end
  logic [9:0] acc, acr, sum, sumr;
  assign sum  = acc + {2'd0, rdq[15:8]} + (rd_tag2[4] ? 10'd2 : 10'd1);
  assign sumr = acr + {2'd0, rdq[23:16]} + (rd_tag2[4] ? 10'd2 : 10'd1);
  logic [7:0] crbuf [0:63];
  always_ff @(posedge clk) begin
    if (a_v) crq <= crbuf[ta_rc];                         // replay read (aligned with rdata)
    if (rd_v2 && rd_tag2[7] && rd_tag2[0]) crbuf[rd_rc2] <= sumr[9:2];
  end
  logic [7:0] sample;
  assign sample = rd_rep2 ? crq2 : (rd_tag2[7] ? sum[9:2] : sel);
  logic push;
  assign push = rd_v2 && rd_tag2[0];
  always_ff @(posedge clk) begin
    if (rd_v2 && rd_tag2[7]) begin
      acc <= rd_tag2[0] ? 10'd0 : (rd_tag2[6:5] == 2'd0 ? {2'd0, rdq[15:8]}  : acc + {2'd0, rdq[15:8]});
      acr <= rd_tag2[0] ? 10'd0 : (rd_tag2[6:5] == 2'd0 ? {2'd0, rdq[23:16]} : acr + {2'd0, rdq[23:16]});
    end
  end

  logic pop;
  assign out_valid = (fq_cnt != 4'd0);
  assign out_data  = fq[fq_rp];
  assign pop       = out_valid && out_ready;
  always_ff @(posedge clk) begin
    if (rst || frame_start) begin
      fq_wp  <= 3'd0;
      fq_rp  <= 3'd0;
      fq_cnt <= 4'd0;
    end else begin
      if (push) begin
        fq[fq_wp] <= {rd_tag2[3:1], sample};
        fq_wp     <= fq_wp + 3'd1;
      end
      if (pop) fq_rp <= fq_rp + 3'd1;
      fq_cnt <= fq_cnt + {3'd0, push} - {3'd0, pop};
    end
  end
  wire unused = &{1'b0, xc[11], cl_last[3], crow[3], sum[1:0], sumr[1:0]};
endmodule
