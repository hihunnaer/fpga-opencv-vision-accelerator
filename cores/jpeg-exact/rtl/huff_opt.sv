// huff_opt: v4.0 optimized Huffman tables (libjpeg-turbo optimize_coding) in hardware.
//
//  * pass 1: one saturating 30-bit counter per (table, symbol): 4 tables x 256 symbols in one
//    1024 x 30 RAM (2 DP16KD), read-modify-write at 1 symbol/clk with 1-deep forwarding.
//    Table index t = {th, tc}: 0 = DC0, 1 = AC0, 2 = DC1, 3 = AC1 (also the DHT order).
//    A table holds < 2^29 symbols (W <= 2048, H <= 65535), far below libjpeg's 10^9 limit.
//  * gen_start: for each table in gen_mask, a sequential unit runs jchuff.c
//    jpeg_gen_optimal_table() exactly (golden/huff_opt.py, gate G2):
//      LD    counts of the table's 256 symbols -> compact node list (+ pseudo-symbol 256);
//            the counters and the table's code-RAM entries are cleared on the way
//      SCAN  one pass over the n nodes finds the two smallest non-zero counts (ties -> larger
//            index, as libjpeg's two <= scans); MERGE + chain walks update code sizes
//      BITS  code-length histogram, ADJ (Annex K.2 for lengths > 16), TRIM (pseudo-symbol)
//      OFF/HV  HUFFVAL by counting sort on the unadjusted length (stable in symbol order)
//      CODE  canonical codes (jpeg_make_c_derived_tbl) -> code RAM {len, code} per symbol
//    About n^2 + 6n cycles per table (n = used symbols + 1); see reports/opt_rtl.md.
//  * outputs: DHT bytes per table in hv RAM (t*512 + 0..15 = BITS, + 16.. = HUFFVAL), the
//    value count per table, and the code RAM read by huff_enc in pass 2 (len 0 = no code).
module huff_opt (
  input  logic        clk,
  input  logic        rst,
  // pass-1 counting (ignored while busy)
  input  logic        cnt_valid,
  input  logic [9:0]  cnt_addr,        // {t[1:0], symbol}
  // direct counter load (test harness; tie off in the encoder)
  input  logic        ld_we,
  input  logic [9:0]  ld_addr,
  input  logic [29:0] ld_data,
  // generation
  input  logic        gen_start,
  input  logic [3:0]  gen_mask,
  output logic        busy,            // clearing after reset or generating
  output logic        gen_done,        // 1-clock pulse
  output logic        gen_err,         // a code length above 32 (libjpeg: JERR_HUFF_CLEN_OVERFLOW)
  output logic [31:0] gen_cycles,      // cycles of the last generation
  output logic [35:0] nvals,           // HUFFVAL count per table, 9 bits each (table t at 9*t)
  // DHT byte read port (sync, 1 clk)
  input  logic [10:0] hv_raddr,
  output logic [7:0]  hv_rdata,
  // code read port for huff_enc (sync, with enable)
  input  logic        cd_ren,
  input  logic [9:0]  cd_raddr,
  output logic [20:0] cd_rdata         // {len[4:0], code[15:0]}
);
  localparam logic [29:0] V_INIT = 30'd1000000000;
  localparam logic [8:0]  NIL    = 9'h1FF;

  // ---------------- memories ----------------
  logic [29:0] cnt_mem [0:1023];
  logic        cw_en;
  logic [9:0]  cw_a, cr_a;
  logic [29:0] cw_d, cr_q;
  always_ff @(posedge clk) begin
    if (cw_en) cnt_mem[cw_a] <= cw_d;
    cr_q <= cnt_mem[cr_a];
  end

  logic [29:0] fq_mem [0:511];
  logic        fw_en;
  logic [8:0]  fw_a, fr_a;
  logic [29:0] fw_d, fr_q;
  always_ff @(posedge clk) begin
    if (fw_en) fq_mem[fw_a] <= fw_d;
    fr_q <= fq_mem[fr_a];
  end

  logic [23:0] nd_mem [0:511];          // {sym[8:0], codesize[5:0], others[8:0]}
  logic        nw_en;
  logic [8:0]  nw_a, nr_a;
  logic [23:0] nw_d, nr_q;
  always_ff @(posedge clk) begin
    if (nw_en) nd_mem[nw_a] <= nw_d;
    nr_q <= nd_mem[nr_a];
  end

  logic [7:0]  hv_mem [0:2047];
  logic        hw_en;
  logic [10:0] hw_a, hr_a;
  logic [7:0]  hw_d, hr_q;
  always_ff @(posedge clk) begin
    if (hw_en) hv_mem[hw_a] <= hw_d;
    hr_q <= hv_mem[hr_a];
  end
  assign hv_rdata = hr_q;

  logic [20:0] cd_mem [0:1023];
  logic        dw_en;
  logic [9:0]  dw_a;
  logic [20:0] dw_d;
  always_ff @(posedge clk) begin
    if (dw_en) cd_mem[dw_a] <= dw_d;
    if (cd_ren) cd_rdata <= cd_mem[cd_raddr];
  end

  // ---------------- state ----------------
  localparam logic [4:0] S_CLR = 5'd0, S_IDLE = 5'd1, S_NEXT = 5'd2, S_LD = 5'd3, S_LDW = 5'd4,
    S_PSEUDO = 5'd5, S_SCAN = 5'd6, S_SCANW = 5'd7, S_M1 = 5'd8, S_M2 = 5'd9, S_WRD = 5'd10,
    S_WWR = 5'd11, S_BITS = 5'd12, S_BITSW = 5'd13, S_ADJI = 5'd14, S_ADJJ = 5'd15, S_TRIM = 5'd16,
    S_OFF = 5'd17, S_HV = 5'd18, S_HVW = 5'd19, S_BOUT = 5'd20, S_CODE = 5'd21, S_CODEW = 5'd22,
    S_DONE = 5'd23, S_CLRB = 5'd24, S_A1 = 5'd25, S_A2 = 5'd26, S_A3 = 5'd27, S_A4 = 5'd28,
    S_WWT = 5'd29;
  logic [4:0] st;

  logic [1:0]  t;                // current table
  logic [3:0]  mask;
  logic [9:0]  clr;
  logic [8:0]  i, n, ld_i;       // node index / node count
  logic        rv;               // a read issued last cycle (pipelines)
  logic [8:0]  ri;               // index of that read
  logic [29:0] v1, v2;
  logic [8:0]  c1, c2;
  logic        c1v, c2v;
  logic [8:0]  cur;
  logic        phase;
  // per-length tables (index = code length, 1..32 used): one read and one write index per
  // table per clock (small LUT RAMs); a register file read at many indices cost ~8k LUT4
  logic [8:0]  bits [0:63];      // length histogram (all nodes), then adjusted BITS
  logic [8:0]  cnt0 [0:63];      // histogram of real symbols (unadjusted lengths)
  logic [8:0]  off  [0:63];      // HUFFVAL write offsets per unadjusted length
  logic [5:0]  bi, c0i, oi;      // read = write index
  logic [8:0]  bq, c0q, oq;
  logic        bwe, c0we, owe;
  logic [8:0]  bwd, c0wd, owd;
  assign bq  = bits[bi];
  assign c0q = cnt0[c0i];
  assign oq  = off[oi];
  always_ff @(posedge clk) begin
    if (bwe)  bits[bi]  <= bwd;
    if (c0we) cnt0[c0i] <= c0wd;
    if (owe)  off[oi]   <= owd;
  end
  logic [8:0]  acc;
  logic [5:0]  ai, aj, bptr;
  logic [4:0]  cl;               // code length in CODE
  logic [15:0] code;
  logic [8:0]  ck, cp;
  logic        cwv;              // CODE: write pending
  logic [4:0]  cwl;
  logic [15:0] cwc;
  logic [31:0] cyc;

  // counting pipeline, 1 symbol / clk: read issued at k, RAM output registered (cr_q2) at k + 2,
  // write at k + 2; the two writes still in flight are forwarded (most recent first)
  logic        k1v, k2v;
  logic [9:0]  k1a, k2a;
  logic [29:0] cr_q2;
  logic        fwv, fwv2;
  logic [9:0]  fwa, fwa2;
  logic [29:0] fwd, fwd2, kcur, knew;
  assign kcur = (fwv && fwa == k2a) ? fwd : (fwv2 && fwa2 == k2a) ? fwd2 : cr_q2;
  assign knew = (kcur == 30'h3FFFFFFF) ? kcur : kcur + 30'd1;

  assign busy = (st != S_IDLE);

  // RAM outputs are registered once more before use (timing: EBR clock-to-out is ~5.6 ns), so
  // reads issued at clock k are processed at k + 2 (rv2 / ri2)
  logic [23:0] nr_q2;
  logic [29:0] fr_q2;
  logic        rv2;
  logic [8:0]  ri2;
  always_ff @(posedge clk) begin
    nr_q2 <= nr_q;
    fr_q2 <= fr_q;
    cr_q2 <= cr_q;
    rv2   <= rv;
    ri2   <= ri;
  end
  // node record fields of the last node read
  logic [8:0] nq_sym, nq_oth;
  logic [5:0] nq_cs;
  assign {nq_sym, nq_cs, nq_oth} = nr_q2;

  // per-length table ports
  logic nq_ok;
  assign nq_ok = rv2 && nq_cs != 6'd0 && nq_cs <= 6'd32;
  always_comb begin
    bi = bptr; c0i = ai; oi = ai;      // bptr: registered BITS index (timing), kept equal to what each state needs
    bwe = 1'b0; c0we = 1'b0; owe = 1'b0;
    bwd = 9'd0; c0wd = 9'd0; owd = 9'd0;
    case (st)
      S_CLRB: begin bwe = 1'b1; c0we = 1'b1; end
      S_BITS, S_BITSW: begin
        bi = nq_cs; c0i = nq_cs;
        bwe = nq_ok; bwd = bq + 9'd1;
        c0we = nq_ok && !nq_sym[8]; c0wd = c0q + 9'd1;
      end
      // bptr holds each step's index, set one clock earlier (timing)
      S_A1: begin bwe = 1'b1; bwd = bq - 9'd2; end              // bits[i] -= 2
      S_A2: begin bwe = 1'b1; bwd = bq + 9'd1; end              // bits[i-1]++
      S_A3: begin bwe = 1'b1; bwd = bq + 9'd2; end              // bits[j+1] += 2
      S_A4: begin bwe = 1'b1; bwd = bq - 9'd1; end              // bits[j]--
      S_TRIM: begin bwe = (bq != 9'd0); bwd = bq - 9'd1; end
      S_OFF: begin owe = (ai != 6'd0); owd = acc; end
      S_HV, S_HVW: begin oi = nq_cs; owe = rv2 && !nq_sym[8]; owd = oq + 9'd1; end
      default: ;
    endcase
  end

  // write-port muxes
  always_comb begin
    cw_en = 1'b0; cw_a = 10'd0; cw_d = 30'd0;
    cr_a  = cnt_addr;
    fw_en = 1'b0; fw_a = 9'd0; fw_d = 30'd0;
    fr_a  = i;
    nw_en = 1'b0; nw_a = 9'd0; nw_d = 24'd0;
    nr_a  = i;
    hw_en = 1'b0; hw_a = 11'd0; hw_d = 8'd0;
    hr_a  = hv_raddr;
    dw_en = 1'b0; dw_a = 10'd0; dw_d = 21'd0;
    case (st)
      S_CLR: begin cw_en = 1'b1; cw_a = clr; end
      S_IDLE: begin
        if (ld_we) begin cw_en = 1'b1; cw_a = ld_addr; cw_d = ld_data; end
        else if (k2v) begin cw_en = 1'b1; cw_a = k2a; cw_d = knew; end
      end
      S_LD, S_LDW: begin
        cr_a = {t, ld_i[7:0]};
        if (rv2) begin                        // clear the counter just read, and the code entry
          cw_en = 1'b1; cw_a = {t, ri2[7:0]};
          dw_en = 1'b1; dw_a = {t, ri2[7:0]};
          if (cr_q2 != 30'd0) begin
            fw_en = 1'b1; fw_a = n; fw_d = cr_q2;
            nw_en = 1'b1; nw_a = n; nw_d = {1'b0, ri2[7:0], 6'd0, NIL};
          end
        end
      end
      S_PSEUDO: begin
        fw_en = 1'b1; fw_a = n; fw_d = 30'd1;
        nw_en = 1'b1; nw_a = n; nw_d = {9'd256, 6'd0, NIL};
      end
      S_M1: begin fw_en = 1'b1; fw_a = c1; fw_d = ({1'b0, v1} + {1'b0, v2} > 31'h3FFFFFFF) ? 30'h3FFFFFFF : v1 + v2; end
      S_M2: begin fw_en = 1'b1; fw_a = c2; fw_d = 30'd0; end
      S_WRD: nr_a = cur;
      S_WWR: begin
        nr_a  = cur;
        nw_en = 1'b1; nw_a = cur;
        nw_d  = {nq_sym, (nq_cs == 6'd63) ? nq_cs : nq_cs + 6'd1, (nq_oth == NIL && !phase) ? c2 : nq_oth};   // saturates: > 32 is an error anyway
      end
      S_HV, S_HVW: if (rv2 && nq_sym[8] == 1'b0) begin
        hw_en = 1'b1; hw_a = {t, 9'd16 + oq}; hw_d = nq_sym[7:0];
      end
      S_BOUT: begin hw_en = 1'b1; hw_a = {t, 5'd0, ai[3:0]}; hw_d = bq[7:0]; end
      S_CODE, S_CODEW: begin
        hr_a = {t, 9'd16 + cp};
        if (cwv) begin dw_en = 1'b1; dw_a = {t, hr_q}; dw_d = {cwl, cwc}; end
      end
      default: ;
    endcase
  end

  always_ff @(posedge clk) begin
    gen_done <= 1'b0;
    if (rst) begin
      st <= S_CLR; clr <= 10'd0; k1v <= 1'b0; k2v <= 1'b0; fwv <= 1'b0; fwv2 <= 1'b0; gen_err <= 1'b0; gen_cycles <= 32'd0;
      nvals <= 36'd0;
    end else begin
      if (st != S_IDLE) cyc <= cyc + 32'd1;
      // counting pipeline
      k1v <= (st == S_IDLE) && cnt_valid && !ld_we;
      k1a <= cnt_addr;
      k2v <= k1v && (st == S_IDLE) && !ld_we;
      k2a <= k1a;
      fwv2 <= fwv; fwa2 <= fwa; fwd2 <= fwd;
      if (st == S_IDLE && k2v && !ld_we) begin fwv <= 1'b1; fwa <= k2a; fwd <= knew; end
      else fwv <= 1'b0;
      case (st)
        S_CLR: begin
          clr <= clr + 10'd1;
          if (clr == 10'd1023) st <= S_IDLE;
        end
        S_IDLE: if (gen_start) begin
          mask <= gen_mask; t <= 2'd0; gen_err <= 1'b0; cyc <= 32'd1;
          st <= S_NEXT;
        end
        S_NEXT: begin
          if (mask[t]) begin
            n <= 9'd0; ld_i <= 9'd0; rv <= 1'b0; st <= S_LD;
          end else if (t == 2'd3) st <= S_DONE;
          else t <= t + 2'd1;
        end
        // ---- load the table's counts (read pipeline: issue ld_i, data next clock) ----
        S_LD: begin
          rv <= 1'b1; ri <= ld_i;
          if (rv2 && cr_q2 != 30'd0) n <= n + 9'd1;
          if (ld_i == 9'd255) st <= S_LDW;
          ld_i <= ld_i + 9'd1;
        end
        S_LDW: begin                         // two reads still in flight
          if (rv2 && cr_q2 != 30'd0) n <= n + 9'd1;
          rv <= 1'b0;
          if (!rv) st <= S_PSEUDO;
        end
        S_PSEUDO: begin
          n <= n + 9'd1;
          i <= 9'd0; rv <= 1'b0;
          v1 <= V_INIT; v2 <= V_INIT; c1v <= 1'b0; c2v <= 1'b0;
          st <= S_SCAN;
        end
        // ---- find the two smallest non-zero counts ----
        S_SCAN, S_SCANW: begin
          if (rv2 && fr_q2 != 30'd0) begin
            if (fr_q2 <= v1) begin
              v2 <= v1; c2 <= c1; c2v <= c1v; v1 <= fr_q2; c1 <= ri2; c1v <= 1'b1;
            end else if (fr_q2 <= v2) begin
              v2 <= fr_q2; c2 <= ri2; c2v <= 1'b1;
            end
          end
          if (st == S_SCAN) begin
            rv <= 1'b1; ri <= i; i <= i + 9'd1;
            if (i == n - 9'd1) st <= S_SCANW;
          end else if (rv) rv <= 1'b0;      // last read still in flight: one more clock
          else st <= S_M1;
        end
        S_M1: begin
          if (c2v) st <= S_M2;
          else begin ai <= 6'd0; bptr <= 6'd0; st <= S_CLRB; end
        end
        S_CLRB: begin                        // clear the per-length tables (64 clocks)
          ai <= ai + 6'd1; bptr <= ai + 6'd1;
          if (ai == 6'd63) begin i <= 9'd0; rv <= 1'b0; st <= S_BITS; end
        end
        S_M2: begin cur <= c1; phase <= 1'b0; st <= S_WRD; end
        S_WRD: st <= S_WWT;
        S_WWT: st <= S_WWR;
        S_WWR: begin
          if (nq_oth != NIL) begin cur <= nq_oth; st <= S_WRD; end
          else if (!phase) begin cur <= c2; phase <= 1'b1; st <= S_WRD; end
          else begin
            i <= 9'd0; rv <= 1'b0;
            v1 <= V_INIT; v2 <= V_INIT; c1v <= 1'b0; c2v <= 1'b0;
            st <= S_SCAN;
          end
        end
        // ---- code-length histogram (bits: all nodes; cnt0: real symbols only) ----
        S_BITS, S_BITSW: begin
          if (rv2 && nq_cs > 6'd32) gen_err <= 1'b1;
          if (st == S_BITS) begin
            rv <= 1'b1; ri <= i; i <= i + 9'd1;
            if (i == n - 9'd1) st <= S_BITSW;
          end else if (rv) rv <= 1'b0;
          else begin
            rv <= 1'b0; ai <= 6'd32; bptr <= 6'd32;
            st <= gen_err ? S_CODEW : S_ADJI;      // libjpeg ERREXITs here; the table is left as is
          end
        end
        // ---- Annex K.2 adjust_BITS: no code longer than 16 ----
        S_ADJI: begin
          if (ai == 6'd16) st <= S_TRIM;
          else if (bq == 9'd0) begin ai <= ai - 6'd1; bptr <= ai - 6'd1; end
          else begin aj <= ai - 6'd2; bptr <= ai - 6'd2; st <= S_ADJJ; end
        end
        S_ADJJ: begin
          if (aj == 6'd0) begin gen_err <= 1'b1; st <= S_CODEW; end   // not reachable for a valid tree
          else if (bq == 9'd0) begin aj <= aj - 6'd1; bptr <= aj - 6'd1; end
          else begin bptr <= ai; st <= S_A1; end
        end
        // the four updates of C's loop body, one per clock, in C's order (so j + 1 == i - 1
        // accumulates +1 then +2, as in C)
        S_A1: begin bptr <= ai - 6'd1; st <= S_A2; end
        S_A2: begin bptr <= aj + 6'd1; st <= S_A3; end
        S_A3: begin bptr <= aj; st <= S_A4; end
        S_A4: begin bptr <= ai; st <= S_ADJI; end
        // ---- remove the pseudo-symbol from the longest length ----
        S_TRIM: begin
          if (bq != 9'd0 || ai == 6'd1) begin
            ai <= 6'd1; acc <= 9'd0; st <= S_OFF;
          end else begin ai <= ai - 6'd1; bptr <= ai - 6'd1; end
        end
        // ---- HUFFVAL offsets by unadjusted length: off[L] = sum of cnt0[1 .. L-1] ----
        S_OFF: begin
          acc <= acc + c0q;
          if (ai == 6'd32) begin i <= 9'd0; rv <= 1'b0; st <= S_HV; end
          else ai <= ai + 6'd1;
        end
        S_HV, S_HVW: begin
          if (st == S_HV) begin
            rv <= 1'b1; ri <= i; i <= i + 9'd1;
            if (i == n - 9'd1) st <= S_HVW;
          end else if (rv) rv <= 1'b0;
          else begin
            rv <= 1'b0; ai <= 6'd0; bptr <= 6'd1; st <= S_BOUT;
          end
        end
        S_BOUT: begin
          if (ai == 6'd15) begin
            case (t)                         // not nvals[9*t +: 9]: Yosys builds a multiplier for 9*t
              2'd0: nvals[8:0]   <= n - 9'd1;
              2'd1: nvals[17:9]  <= n - 9'd1;
              2'd2: nvals[26:18] <= n - 9'd1;
              default: nvals[35:27] <= n - 9'd1;
            endcase
            cl <= 5'd1; code <= 16'd0; ck <= 9'd0; cp <= 9'd0; cwv <= 1'b0; st <= S_CODE;
          end
          ai <= ai + 6'd1;
          bptr <= (ai == 6'd15) ? 6'd1 : ai + 6'd2;
        end
        // ---- canonical codes: HUFFVAL[cp] gets (cl, code); write lands one clock later ----
        S_CODE: begin
          cwv <= 1'b0;
          if (cl == 5'd17) st <= S_CODEW;
          else if (ck == bq) begin
            cl <= cl + 5'd1; bptr <= {1'b0, cl} + 6'd1; ck <= 9'd0; code <= code << 1;
          end else begin
            cwv <= 1'b1; cwl <= cl; cwc <= code;
            cp <= cp + 9'd1; ck <= ck + 9'd1; code <= code + 16'd1;
          end
        end
        S_CODEW: begin
          cwv <= 1'b0;
          if (t == 2'd3) st <= S_DONE;
          else begin t <= t + 2'd1; st <= S_NEXT; end
        end
        S_DONE: begin
          gen_done <= 1'b1; gen_cycles <= cyc; st <= S_IDLE;
        end
        default: st <= S_IDLE;
      endcase
    end
  end
endmodule
