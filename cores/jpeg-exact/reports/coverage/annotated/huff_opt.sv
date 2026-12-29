//      // verilator_coverage annotation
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
 18154888   always_ff @(posedge clk) begin
 705299     if (cw_en) cnt_mem[cw_a] <= cw_d;
 18154888     cr_q <= cnt_mem[cr_a];
          end
        
          logic [29:0] fq_mem [0:511];
          logic        fw_en;
          logic [8:0]  fw_a, fr_a;
          logic [29:0] fw_d, fr_q;
 18154888   always_ff @(posedge clk) begin
 005450     if (fw_en) fq_mem[fw_a] <= fw_d;
 18154888     fr_q <= fq_mem[fr_a];
          end
        
          logic [23:0] nd_mem [0:511];          // {sym[8:0], codesize[5:0], others[8:0]}
          logic        nw_en;
          logic [8:0]  nw_a, nr_a;
          logic [23:0] nw_d, nr_q;
 18154888   always_ff @(posedge clk) begin
 010511     if (nw_en) nd_mem[nw_a] <= nw_d;
 18154888     nr_q <= nd_mem[nr_a];
          end
        
          logic [7:0]  hv_mem [0:2047];
          logic        hw_en;
          logic [10:0] hw_a, hr_a;
          logic [7:0]  hw_d, hr_q;
 18154888   always_ff @(posedge clk) begin
 005512     if (hw_en) hv_mem[hw_a] <= hw_d;
 18154888     hr_q <= hv_mem[hr_a];
          end
          assign hv_rdata = hr_q;
        
          logic [20:0] cd_mem [0:1023];
          logic        dw_en;
          logic [9:0]  dw_a;
          logic [20:0] dw_d;
 18154888   always_ff @(posedge clk) begin
 063352     if (dw_en) cd_mem[dw_a] <= dw_d;
 502082     if (cd_ren) cd_rdata <= cd_mem[cd_raddr];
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
 18154888   always_ff @(posedge clk) begin
 017562     if (bwe)  bits[bi]  <= bwd;
 017080     if (c0we) cnt0[c0i] <= c0wd;
 009368     if (owe)  off[oi]   <= owd;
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
 18154888   always_ff @(posedge clk) begin
 18154888     nr_q2 <= nr_q;
 18154888     fr_q2 <= fr_q;
 18154888     cr_q2 <= cr_q;
 18154888     rv2   <= rv;
 18154888     ri2   <= ri;
          end
          // node record fields of the last node read
          logic [8:0] nq_sym, nq_oth;
          logic [5:0] nq_cs;
          assign {nq_sym, nq_cs, nq_oth} = nr_q2;
        
          // per-length table ports
          logic nq_ok;
          assign nq_ok = rv2 && nq_cs != 6'd0 && nq_cs <= 6'd32;
 000519   always_comb begin
 000519     bi = bptr; c0i = ai; oi = ai;      // bptr: registered BITS index (timing), kept equal to what each state needs
 000519     bwe = 1'b0; c0we = 1'b0; owe = 1'b0;
 000519     bwd = 9'd0; c0wd = 9'd0; owd = 9'd0;
 000519     case (st)
 015424       S_CLRB: begin bwe = 1'b1; c0we = 1'b1; end
 002379       S_BITS, S_BITSW: begin
 002379         bi = nq_cs; c0i = nq_cs;
 002379         bwe = nq_ok; bwd = bq + 9'd1;
 002379         c0we = nq_ok && !nq_sym[8]; c0wd = c0q + 9'd1;
              end
              // bptr holds each step's index, set one clock earlier (timing)
%000000       S_A1: begin bwe = 1'b1; bwd = bq - 9'd2; end              // bits[i] -= 2
%000000       S_A2: begin bwe = 1'b1; bwd = bq + 9'd1; end              // bits[i-1]++
%000000       S_A3: begin bwe = 1'b1; bwd = bq + 9'd2; end              // bits[j+1] += 2
%000000       S_A4: begin bwe = 1'b1; bwd = bq - 9'd1; end              // bits[j]--
 003076       S_TRIM: begin bwe = (bq != 9'd0); bwd = bq - 9'd1; end
 007712       S_OFF: begin owe = (ai != 6'd0); owd = acc; end
 002379       S_HV, S_HVW: begin oi = nq_cs; owe = rv2 && !nq_sym[8]; owd = oq + 9'd1; end
 18124437       default: ;
            endcase
          end
        
          // write-port muxes
 000519   always_comb begin
 000519     cw_en = 1'b0; cw_a = 10'd0; cw_d = 30'd0;
 000519     cr_a  = cnt_addr;
 000519     fw_en = 1'b0; fw_a = 9'd0; fw_d = 30'd0;
 000519     fr_a  = i;
 000519     nw_en = 1'b0; nw_a = 9'd0; nw_d = 24'd0;
 000519     nr_a  = i;
 000519     hw_en = 1'b0; hw_a = 11'd0; hw_d = 8'd0;
 000519     hr_a  = hv_raddr;
 000519     dw_en = 1'b0; dw_a = 10'd0; dw_d = 21'd0;
 000519     case (st)
 547018       S_CLR: begin cw_en = 1'b1; cw_a = clr; end
 17438891       S_IDLE: begin
%000000         if (ld_we) begin cw_en = 1'b1; cw_a = ld_addr; cw_d = ld_data; end
 096585         else if (k2v) begin cw_en = 1'b1; cw_a = k2a; cw_d = knew; end
              end
 062178       S_LD, S_LDW: begin
 062178         cr_a = {t, ld_i[7:0]};
 000482         if (rv2) begin                        // clear the counter just read, and the code entry
 061696           cw_en = 1'b1; cw_a = {t, ri2[7:0]};
 061696           dw_en = 1'b1; dw_a = {t, ri2[7:0]};
 001656           if (cr_q2 != 30'd0) begin
 001656             fw_en = 1'b1; fw_a = n; fw_d = cr_q2;
 001656             nw_en = 1'b1; nw_a = n; nw_d = {1'b0, ri2[7:0], 6'd0, NIL};
                  end
                end
              end
 000241       S_PSEUDO: begin
 000241         fw_en = 1'b1; fw_a = n; fw_d = 30'd1;
 000241         nw_en = 1'b1; nw_a = n; nw_d = {9'd256, 6'd0, NIL};
              end
 001897       S_M1: begin fw_en = 1'b1; fw_a = c1; fw_d = ({1'b0, v1} + {1'b0, v2} > 31'h3FFFFFFF) ? 30'h3FFFFFFF : v1 + v2; end
 001656       S_M2: begin fw_en = 1'b1; fw_a = c2; fw_d = 30'd0; end
 008614       S_WRD: nr_a = cur;
 008614       S_WWR: begin
 008614         nr_a  = cur;
 008614         nw_en = 1'b1; nw_a = cur;
 008614         nw_d  = {nq_sym, (nq_cs == 6'd63) ? nq_cs : nq_cs + 6'd1, (nq_oth == NIL && !phase) ? c2 : nq_oth};   // saturates: > 32 is an error anyway
              end
 000723       S_HV, S_HVW: if (rv2 && nq_sym[8] == 1'b0) begin
 001656         hw_en = 1'b1; hw_a = {t, 9'd16 + oq}; hw_d = nq_sym[7:0];
              end
 003856       S_BOUT: begin hw_en = 1'b1; hw_a = {t, 5'd0, ai[3:0]}; hw_d = bq[7:0]; end
 005994       S_CODE, S_CODEW: begin
 005994         hr_a = {t, 9'd16 + cp};
 001656         if (cwv) begin dw_en = 1'b1; dw_a = {t, hr_q}; dw_d = {cwl, cwc}; end
              end
 074069       default: ;
            endcase
          end
        
 18154888   always_ff @(posedge clk) begin
 18154888     gen_done <= 1'b0;
 008826     if (rst) begin
 008826       st <= S_CLR; clr <= 10'd0; k1v <= 1'b0; k2v <= 1'b0; fwv <= 1'b0; fwv2 <= 1'b0; gen_err <= 1'b0; gen_cycles <= 32'd0;
 008826       nvals <= 36'd0;
 18146062     end else begin
 707693       if (st != S_IDLE) cyc <= cyc + 32'd1;
              // counting pipeline
 18146062       k1v <= (st == S_IDLE) && cnt_valid && !ld_we;
 18146062       k1a <= cnt_addr;
 18146062       k2v <= k1v && (st == S_IDLE) && !ld_we;
 18146062       k2a <= k1a;
 18146062       fwv2 <= fwv; fwa2 <= fwa; fwd2 <= fwd;
 096585       if (st == S_IDLE && k2v && !ld_we) begin fwv <= 1'b1; fwa <= k2a; fwd <= knew; end
 18049477       else fwv <= 1'b0;
 18146062       case (st)
 538195         S_CLR: begin
 538195           clr <= clr + 10'd1;
 000522           if (clr == 10'd1023) st <= S_IDLE;
                end
 000154         S_IDLE: if (gen_start) begin
 000154           mask <= gen_mask; t <= 2'd0; gen_err <= 1'b0; cyc <= 32'd1;
 000154           st <= S_NEXT;
                end
 000616         S_NEXT: begin
 000241           if (mask[t]) begin
 000241             n <= 9'd0; ld_i <= 9'd0; rv <= 1'b0; st <= S_LD;
 000087           end else if (t == 2'd3) st <= S_DONE;
 000288           else t <= t + 2'd1;
                end
                // ---- load the table's counts (read pipeline: issue ld_i, data next clock) ----
 061696         S_LD: begin
 061696           rv <= 1'b1; ri <= ld_i;
 001656           if (rv2 && cr_q2 != 30'd0) n <= n + 9'd1;
 000241           if (ld_i == 9'd255) st <= S_LDW;
 061696           ld_i <= ld_i + 9'd1;
                end
 000482         S_LDW: begin                         // two reads still in flight
 000482           if (rv2 && cr_q2 != 30'd0) n <= n + 9'd1;
 000482           rv <= 1'b0;
 000241           if (!rv) st <= S_PSEUDO;
                end
 000241         S_PSEUDO: begin
 000241           n <= n + 9'd1;
 000241           i <= 9'd0; rv <= 1'b0;
 000241           v1 <= V_INIT; v2 <= V_INIT; c1v <= 1'b0; c2v <= 1'b0;
 000241           st <= S_SCAN;
                end
                // ---- find the two smallest non-zero counts ----
 031997         S_SCAN, S_SCANW: begin
 015050           if (rv2 && fr_q2 != 30'd0) begin
 007001             if (fr_q2 <= v1) begin
 007001               v2 <= v1; c2 <= c1; c2v <= c1v; v1 <= fr_q2; c1 <= ri2; c1v <= 1'b1;
 003783             end else if (fr_q2 <= v2) begin
 003783               v2 <= fr_q2; c2 <= ri2; c2v <= 1'b1;
                    end
                  end
 028203           if (st == S_SCAN) begin
 028203             rv <= 1'b1; ri <= i; i <= i + 9'd1;
 001897             if (i == n - 9'd1) st <= S_SCANW;
 001897           end else if (rv) rv <= 1'b0;      // last read still in flight: one more clock
 001897           else st <= S_M1;
                end
 001897         S_M1: begin
 000241           if (c2v) st <= S_M2;
 000241           else begin ai <= 6'd0; bptr <= 6'd0; st <= S_CLRB; end
                end
 015424         S_CLRB: begin                        // clear the per-length tables (64 clocks)
 015424           ai <= ai + 6'd1; bptr <= ai + 6'd1;
 000241           if (ai == 6'd63) begin i <= 9'd0; rv <= 1'b0; st <= S_BITS; end
                end
 001656         S_M2: begin cur <= c1; phase <= 1'b0; st <= S_WRD; end
 008614         S_WRD: st <= S_WWT;
 008614         S_WWT: st <= S_WWR;
 008614         S_WWR: begin
 005302           if (nq_oth != NIL) begin cur <= nq_oth; st <= S_WRD; end
 001656           else if (!phase) begin cur <= c2; phase <= 1'b1; st <= S_WRD; end
 001656           else begin
 001656             i <= 9'd0; rv <= 1'b0;
 001656             v1 <= V_INIT; v2 <= V_INIT; c1v <= 1'b0; c2v <= 1'b0;
 001656             st <= S_SCAN;
                  end
                end
                // ---- code-length histogram (bits: all nodes; cnt0: real symbols only) ----
 002379         S_BITS, S_BITSW: begin
 002379           if (rv2 && nq_cs > 6'd32) gen_err <= 1'b1;
 001897           if (st == S_BITS) begin
 001897             rv <= 1'b1; ri <= i; i <= i + 9'd1;
 000241             if (i == n - 9'd1) st <= S_BITSW;
 000241           end else if (rv) rv <= 1'b0;
 000241           else begin
 000241             rv <= 1'b0; ai <= 6'd32; bptr <= 6'd32;
 000241             st <= gen_err ? S_CODEW : S_ADJI;      // libjpeg ERREXITs here; the table is left as is
                  end
                end
                // ---- Annex K.2 adjust_BITS: no code longer than 16 ----
 004097         S_ADJI: begin
 000241           if (ai == 6'd16) st <= S_TRIM;
%000000           else if (bq == 9'd0) begin ai <= ai - 6'd1; bptr <= ai - 6'd1; end
%000000           else begin aj <= ai - 6'd2; bptr <= ai - 6'd2; st <= S_ADJJ; end
                end
%000000         S_ADJJ: begin
%000000           if (aj == 6'd0) begin gen_err <= 1'b1; st <= S_CODEW; end   // not reachable for a valid tree
%000000           else if (bq == 9'd0) begin aj <= aj - 6'd1; bptr <= aj - 6'd1; end
%000000           else begin bptr <= ai; st <= S_A1; end
                end
                // the four updates of C's loop body, one per clock, in C's order (so j + 1 == i - 1
                // accumulates +1 then +2, as in C)
%000000         S_A1: begin bptr <= ai - 6'd1; st <= S_A2; end
%000000         S_A2: begin bptr <= aj + 6'd1; st <= S_A3; end
%000000         S_A3: begin bptr <= aj; st <= S_A4; end
%000000         S_A4: begin bptr <= ai; st <= S_ADJI; end
                // ---- remove the pseudo-symbol from the longest length ----
 003076         S_TRIM: begin
 000241           if (bq != 9'd0 || ai == 6'd1) begin
 000241             ai <= 6'd1; acc <= 9'd0; st <= S_OFF;
 002835           end else begin ai <= ai - 6'd1; bptr <= ai - 6'd1; end
                end
                // ---- HUFFVAL offsets by unadjusted length: off[L] = sum of cnt0[1 .. L-1] ----
 007712         S_OFF: begin
 007712           acc <= acc + c0q;
 000241           if (ai == 6'd32) begin i <= 9'd0; rv <= 1'b0; st <= S_HV; end
 007471           else ai <= ai + 6'd1;
                end
 002379         S_HV, S_HVW: begin
 001897           if (st == S_HV) begin
 001897             rv <= 1'b1; ri <= i; i <= i + 9'd1;
 000241             if (i == n - 9'd1) st <= S_HVW;
 000241           end else if (rv) rv <= 1'b0;
 000241           else begin
 000241             rv <= 1'b0; ai <= 6'd0; bptr <= 6'd1; st <= S_BOUT;
                  end
                end
 003856         S_BOUT: begin
 000241           if (ai == 6'd15) begin
 000241             case (t)                         // not nvals[9*t +: 9]: Yosys builds a multiplier for 9*t
 000046               2'd0: nvals[8:0]   <= n - 9'd1;
 000094               2'd1: nvals[17:9]  <= n - 9'd1;
 000034               2'd2: nvals[26:18] <= n - 9'd1;
 000067               default: nvals[35:27] <= n - 9'd1;
                    endcase
 000241             cl <= 5'd1; code <= 16'd0; ck <= 9'd0; cp <= 9'd0; cwv <= 1'b0; st <= S_CODE;
                  end
 003856           ai <= ai + 6'd1;
 003856           bptr <= (ai == 6'd15) ? 6'd1 : ai + 6'd2;
                end
                // ---- canonical codes: HUFFVAL[cp] gets (cl, code); write lands one clock later ----
 005753         S_CODE: begin
 005753           cwv <= 1'b0;
 000241           if (cl == 5'd17) st <= S_CODEW;
 001656           else if (ck == bq) begin
 003856             cl <= cl + 5'd1; bptr <= {1'b0, cl} + 6'd1; ck <= 9'd0; code <= code << 1;
 001656           end else begin
 001656             cwv <= 1'b1; cwl <= cl; cwc <= code;
 001656             cp <= cp + 9'd1; ck <= ck + 9'd1; code <= code + 16'd1;
                  end
                end
 000241         S_CODEW: begin
 000241           cwv <= 1'b0;
 000067           if (t == 2'd3) st <= S_DONE;
 000174           else begin t <= t + 2'd1; st <= S_NEXT; end
                end
 000154         S_DONE: begin
 000154           gen_done <= 1'b1; gen_cycles <= cyc; st <= S_IDLE;
                end
%000000         default: st <= S_IDLE;
              endcase
            end
          end
        endmodule
        
