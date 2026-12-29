//      // verilator_coverage annotation
        // dec_huff: baseline entropy decoder (T.81 Annex F).
        //   * 64-bit MSB-aligned bit window, refilled with one scan byte per clock; after the scan
        //     ends it is padded with zero bytes (as libjpeg does) and any bit taken from the padding
        //     flags a truncated scan;
        //   * canonical Huffman decoding with per-length mincode / maxcode / valptr (built from
        //     BITS by a 16-cycle table builder after each DHT): the 16 length candidates are
        //     compared in parallel. A symbol takes two clocks (v3.0 timing, bug B29):
        //       phase A: registered table select -> 16 comparators -> code length + value index
        //                (vidx = code + voff[L], voff = valptr - mincode precomputed by the builder);
        //       phase B: HUFFVAL read || window << len, then << size, magnitude, sequencing;
        //   * DC prediction per component, AC run-length; emits one coefficient record per symbol.
        // Output record {end, wr, comp[1:0], k[5:0], val[15:0]} (k in zig-zag order).
        // On any scan error the remaining blocks are emitted as empty blocks (end-only records).
        module dec_huff (
          input  logic        clk,
          input  logic        rst,
          // table writes (from dec_parser)
          input  logic        hb_we,
          input  logic [1:0]  hb_sel,       // {class, id}
          input  logic [3:0]  hb_idx,
          input  logic [7:0]  hb_data,
          input  logic        hv_we,
          input  logic [7:0]  hv_idx,
          input  logic [7:0]  hv_data,
          input  logic        h_build,
          // scan configuration
          input  logic        start,
          input  logic [1:0]  mode,         // 0 gray, 1 4:4:4, 2 4:2:0
          input  logic [2:0]  td,
          input  logic [2:0]  ta,
          input  logic [21:0] nmcu,         // MCUs in the scan
          // scan bytes
          input  logic [7:0]  sb_data,
          input  logic        sb_valid,
          output logic        sb_ready,
          input  logic        scan_end,
          // restart intervals (DRI / RSTn, T.81 F.2.1.3; libjpeg-turbo jdhuff.c process_restart)
          input  logic [15:0] ri,           // MCUs per interval, 0 = none
          input  logic        scan_rst,     // the parser reached RST<rst_idx> and paused
          input  logic [2:0]  rst_idx,
          output logic        rst_ack,
          // coefficient records
          output logic [25:0] c_data,
          output logic        c_valid,
          input  logic        c_ready,
          // status
          output logic        done,
          output logic        err_pulse,
          output logic [2:0]  err_code,     // 5 truncated
          output logic        warn_pulse,   // a code matched no length: decoded as symbol 0 (libjpeg)
          output logic [31:0] symbols
        );
          // ---------------- tables ----------------
          // HUFFVAL entries with flags precomputed at DHT time (B31): {eobl, zrl, RS}
          //   zrl: AC 0xF0;
          //   eobl: AC size 0 and run != 15 (EOB; libjpeg also ends the block for runs 1..14)
          logic [9:0]  hval   [0:1023];     // {sel, index}
          logic [1:0]  hsel_q;              // table of the current DHT (from the BITS writes)
 8891937   always_ff @(posedge clk) begin
 401413     if (hv_we) hval[{hsel_q, hv_idx}] <= {hsel_q[1] && hv_data[3:0] == 4'd0 && hv_data[7:4] != 4'd15,
 401413                                           hsel_q[1] && hv_data == 8'hF0,
 401413                                           hv_data};
          end
          // canonical tables (BITS -> maxcode / valptr - mincode) and the 16-length parallel lookup
          // live in dec_huff_lut (formally checked against a per-symbol decoder: formal/fv_huff_lut.sv)
          logic [4:0]  len_a;
          logic        found_a;
          logic [7:0]  vidx_a;
          logic [15:0] w16;
          logic        lut_busy;        // table builder running (only the formal harness looks at it)
          wire unused_lut = &{1'b0, lut_busy};
          dec_huff_lut u_lut (
            .clk(clk), .rst(rst), .hb_we(hb_we), .hb_sel(hb_sel), .hb_idx(hb_idx), .hb_data(hb_data),
            .h_build(h_build), .hsel_q(hsel_q), .building(lut_busy),
            .sel(sel), .w16(w16), .len(len_a), .found(found_a), .vidx(vidx_a));
        
          // ---------------- bit window ----------------
          logic [63:0] win;
          logic [6:0]  n;                   // valid bits
          logic [6:0]  nreal;               // bits that came from real scan bytes
          logic        refill;
          logic        active, filling;
          assign refill   = (n <= 7'd48);   // n + 8 <= 56: the byte always fits below the valid bits
          logic        rst_wait;          // interval finished: drop bits up to the RSTn marker
          assign sb_ready = (refill || rst_wait) && active;
        
          // ---------------- block / MCU sequencing ----------------
          logic [2:0]  blk, nblk_m1;
          logic [21:0] mcu;
          logic [6:0]  k;                   // next coefficient index (0 = DC)
          logic [1:0]  comp;
          logic [15:0] pred0, pred1, pred2;
          assign nblk_m1 = (mode == 2'd2) ? 3'd5 : (mode == 2'd3 ? 3'd3 : (mode == 2'd1 ? 3'd2 : 3'd0));
 001500   always_comb begin
 2686965     if (mode == 2'd2)      comp = (blk < 3'd4) ? 2'd0 : 2'(blk - 3'd3);
 277005     else if (mode == 2'd3) comp = (blk < 3'd2) ? 2'd0 : 2'(blk - 3'd1);     // 4:2:2: Y0 Y1 Cb Cr
 5929467     else                   comp = 2'(blk);
          end
          logic [1:0] sel;                  // {AC, table id}: registered, follows k / comp
          logic [1:0] comp_nx_sel;
        
          // ---------------- phase A: code length + value index ----------------
          logic        ph_b;                // 0: phase A, 1: phase B (symbol in flight)
          assign w16 = win[63 -: 16];
          logic ocan;
          assign ocan = !c_valid || c_ready;
          logic go_a;                       // start a symbol: >= 32 valid bits (code 16 + size 11)
          assign go_a = active && !filling && !ph_b && !rst_wait && (n >= 7'd32);
          logic [4:0]  len;
          logic        found;
          logic [7:0]  rs;                  // HUFFVAL[sel][vidx]: LUT-RAM read in phase B
          logic [7:0]  vidx;
          logic        fast;                // no truncation possible for this symbol (see below)
          // HUFFVAL as distributed RAM read from registered {sel, vidx}: a DP16KD read at the end of
          // phase A cost ~10 ns (clock-to-out + routing) at the start of phase B (B31)
          logic        f_eobl, f_zrl, h_eobl, h_zrl;
          logic [7:0]  h_rs;
          assign {h_eobl, h_zrl, h_rs} = hval[{sel, vidx}];
          // a code that matches no length is symbol 0 after 17 bits, as libjpeg-turbo does
          // (decode_mcu_fast: silently, jpeg_huff_decode: with a warning); B37
          assign rs     = found ? h_rs : 8'd0;
          assign f_eobl = found ? h_eobl : sel[1];        // AC symbol 0 = EOB, DC symbol 0 = size 0
          assign f_zrl  = found && h_zrl;
          logic        slow1;               // exact truncation check: second phase-B cycle
          logic        trunc_q;
          // Truncation: before scan_end every bit in the window is real and n >= 32, so nreal >= 32 >=
          // len + 16 >= len + size; after scan_end nreal is frozen. So `fast` (nreal >= 32), decided
          // in phase A, is exact when true; otherwise (the last symbols of a scan) phase B spends one
          // extra clock on the exact used > nreal check.
          logic [6:0]  kr;                  // 63 - k (k >= 1)
          logic        k48, kgt48, kz;
 8891937   always_ff @(posedge clk) begin
 168222     if (go_a) begin
 168222       kr    <= 7'd63 - k;
 168222       k48   <= (k == 7'd48);
 168222       kz    <= (k == 7'd0);
 168222       kgt48 <= (k > 7'd48);
 168222       len   <= found_a ? len_a : 5'd17;
 168222       found <= found_a;
 168222       vidx  <= vidx_a;
 168222       fast  <= (nreal >= 7'd32);                       // >= len + 16 for any len (no len_a)
            end
          end
        
          // ---------------- phase B: value, magnitude, window shift ----------------
          logic [3:0]  run, size;
          // DC tables hold symbols <= 15 only (the parser rejects others, B30), so rs[7:4] = 0 for DC
          assign run  = rs[7:4];
          assign size = rs[3:0];
          logic        nz;
          assign nz = (size != 4'd0);
          // refill byte inserted below the valid bits (independent of this cycle's consumption)
          logic        app;
          // zero padding after the scan or before an RSTn (bits from it are a truncation error); the
          // parser drops scan_rst one clock after rst_ack
          assign app = active && refill && !rst_wait && (sb_valid || scan_end || (scan_rst && !rst_ack));
          // The refill byte lands at bit 56-n (n >= 32 in phase B, so never in the top 32 bits).
          //   no symbol this cycle:  win | byte << (56 - n)
          //   symbol (len + size):   ((win << len) | byte << (56 - n + len)) << size
          // Both terms of the second form depend on registers only; the HUFFVAL read feeds just the
          // final << size (bug B31: n -> insert -> << len -> << size was one serial chain).
          logic [63:0] rbyte;
          assign rbyte = app ? {56'd0, (sb_valid ? sb_data : 8'h00)} : 64'd0;
          logic [63:0] w_ins;
          assign w_ins = win | (rbyte << (7'd56 - n));
          logic [63:0] w_len0, w_len;       // window after the code bits (len is registered)
          assign w_len0 = win << len;
          assign w_len  = w_len0 | (rbyte << (7'd56 - n + {2'd0, len}));
          logic [15:0] after;               // the 16 bits that follow the code (above any refill byte)
          assign after = w_len0[63 -: 16];
          logic [5:0]  used;
          assign used = 6'(len + {1'b0, size});
          logic [6:0]  knew;
          assign knew = k + {3'd0, run};
          logic ev_trunc, any_err;
          // knew == 63 / knew > 63 / k + 16 vs 64 from phase-A helpers (only a 4-bit compare after rs)
          logic run_eq, run_gt;
          assign run_eq = (kr[6:4] == 3'd0) && (run == kr[3:0]);
          assign run_gt = (kr[6:4] == 3'd0) && (run > kr[3:0]);
        
          assign ev_trunc    = !fast && trunc_q;
          assign any_err     = ev_trunc;                        // known from registers at phase B start
          // The only scan errors are a code that matches no length (4) and bits taken from the padding
          // after the scan (5); both are known from registers at the start of phase B.
          logic fire_b, take;
          assign fire_b = ph_b && ocan && (fast || slow1);   // the symbol completes (or fails) this cycle
          assign take   = fire_b && !any_err;
          logic last_blk;
          logic [21:0] nmcu_m1;
 8891937   always_ff @(posedge clk) nmcu_m1 <= nmcu - 22'd1;     // nmcu is constant during a scan
          assign last_blk = (blk == nblk_m1) && (mcu == nmcu_m1);
          logic blk_end;
          // libjpeg (jdhuff.c decode_mcu): k + r > 63 writes position 63 (jpeg_natural_order has 16
          // extra entries of 63) and the block ends; a ZRL that reaches k >= 64 ends the block; sizes
          // up to 15 are decoded. None of these is a warning in libjpeg-turbo, so none is an error here
          // (review finding, bug B33).
          logic k_end;                      // this AC coefficient lands on k >= 63
          assign k_end   = run_eq || run_gt;
          assign blk_end = !kz && ((nz && k_end) || (f_zrl && (k48 || kgt48)) || f_eobl);
          // next window / counts
          logic [63:0] w_nx;
          logic [6:0]  n_add, n_nx, r_add, r_nx;
          assign w_nx  = take ? (w_len << size) : w_ins;
          assign n_add = app ? n + 7'd8 : n;
          assign n_nx  = take ? n_add - {1'b0, used} : n_add;
          assign r_add = (app && sb_valid) ? nreal + 7'd8 : nreal;
          assign r_nx  = take ? r_add - {1'b0, used} : r_add;   // take implies used <= nreal
        
          logic [21:0] mcu_nx;
          logic [2:0]  blk_nx;
          assign blk_nx = (blk == nblk_m1) ? 3'd0 : blk + 3'd1;
          assign mcu_nx = (blk == nblk_m1) ? mcu + 22'd1 : mcu;
          // component of the next block, for the table select of its DC symbol
 001500   always_comb begin
 2686965     if (mode == 2'd2)      comp_nx_sel = (blk_nx < 3'd4) ? 2'd0 : 2'(blk_nx - 3'd3);
 277005     else if (mode == 2'd3) comp_nx_sel = (blk_nx < 3'd2) ? 2'd0 : 2'(blk_nx - 3'd1);
 5929467     else                   comp_nx_sel = 2'(blk_nx);
          end
        
          // ---------------- output stage: DC prediction, record ----------------
          // phase B registers {kind, comp, k, val}; the DC predictor add happens one clock later
          // (the next DC of the same component is >= 4 clocks away)
          logic        o_v, o_dc, o_end, o_wr;
          logic [1:0]  o_comp;
          logic [5:0]  o_k;
          logic [15:0] o_val;               // the 16 bits after the code; magnitude + EXTEND here
          logic [3:0]  o_size;
          logic [15:0] pred_o;
 001500   always_comb begin
 001500     case (o_comp)
 258474       2'd1:    pred_o = pred1;
 4117129       2'd2:    pred_o = pred2;
 4517834       default: pred_o = pred0;
            endcase
          end
          logic [15:0] o_mag, ext, dcv;     // magnitude bits, T.81 F.2.2.1 EXTEND, then the DC predictor
          assign o_mag = (o_size == 4'd0) ? 16'd0 : 16'(o_val >> (5'd16 - {1'b0, o_size}));
          assign ext = (o_size != 4'd0 && !o_mag[o_size - 4'd1]) ? o_mag - (16'd1 << o_size) + 16'd1 : o_mag;
          assign dcv = pred_o + ext;
        
          logic [15:0] rcnt;                // MCUs completed in the current interval
          logic        rlast;               // the next MCU end finishes an interval (registered compare)
          logic [2:0]  nrst;                // expected RSTn index
 8891937   always_ff @(posedge clk) rlast <= (rcnt == ri - 16'd1);
 8891937   always_ff @(posedge clk) begin
 8891937     err_pulse  <= 1'b0;
 8891937     warn_pulse <= 1'b0;
 8891937     rst_ack    <= 1'b0;
 167205     if (c_valid && c_ready) c_valid <= 1'b0;
            // stage 2 -> record (o_v only rises when the record register is free: ocan)
 167205     if (o_v) begin
 167205       c_valid <= 1'b1;
 167205       c_data  <= {o_end, o_wr, o_comp, o_k, o_dc ? dcv : ext};
 022892       if (o_dc) begin
 022892         case (o_comp)
 004566           2'd1:    pred1 <= dcv;
 004565           2'd2:    pred2 <= dcv;
 013761           default: pred0 <= dcv;
                endcase
              end
            end
 8891937     o_v <= 1'b0;
 025504     if (rst) begin
 025504       active  <= 1'b0;
 025504       filling <= 1'b0;
 025504       done    <= 1'b0;
 025504       c_valid <= 1'b0;
 025504       o_v     <= 1'b0;
 025504       ph_b    <= 1'b0;
 025504       rst_wait <= 1'b0;
 025504       n       <= 7'd0;
 025504       nreal   <= 7'd0;
 025504       win     <= 64'd0;
 001640     end else if (start) begin
 001640       rst_wait <= 1'b0;
 001640       rcnt    <= 16'd0;
 001640       nrst    <= 3'd0;
 001640       active  <= 1'b1;
 001640       filling <= 1'b0;
 001640       done    <= 1'b0;
 001640       ph_b    <= 1'b0;
 001640       o_v     <= 1'b0;
 001640       blk     <= 3'd0;
 001640       mcu     <= 22'd0;
 001640       k       <= 7'd0;
 001640       sel     <= {1'b0, td[0]};
 001640       pred0   <= 16'd0;
 001640       pred1   <= 16'd0;
 001640       pred2   <= 16'd0;
 001640       n       <= 7'd0;
 001640       nreal   <= 7'd0;
 001640       win     <= 64'd0;
 001640       symbols <= 32'd0;
 8864793     end else begin
 8864793       win   <= w_nx;
 8864793       n     <= n_nx;
 8864793       nreal <= r_nx;
 168222       if (go_a) ph_b <= 1'b1;
 168222       if (fire_b) ph_b <= 1'b0;
 8864793       slow1   <= ph_b && !fast && !fire_b;               // nreal is frozen here (after scan_end)
 8864793       trunc_q <= ({1'b0, used} > nreal);
              // a record leaves stage 2 only into a free record register: o_v is set only when
              // ocan holds, and the record register then accepts it the next clock
 000039       if (fire_b && any_err) begin
 000039         err_pulse <= 1'b1;
 000039         err_code  <= 3'd5;
 000039         filling   <= 1'b1;
 000039         o_v <= 1'b1; o_dc <= 1'b0; o_end <= 1'b1; o_wr <= 1'b0; o_comp <= comp; o_k <= 6'd0; o_val <= 16'd0; o_size <= 4'd0;
 000039         k   <= 7'd0;
 000039         sel <= {1'b0, td[comp_nx_sel]};
 000007         if (last_blk) begin active <= 1'b0; done <= 1'b1; end
 000039         blk <= blk_nx;
 000039         mcu <= mcu_nx;
 168183       end else if (take) begin
 168183         symbols <= symbols + 32'd1;
 000013         if (!found) warn_pulse <= 1'b1;
 168183         o_comp <= comp;
 022892         if (kz) begin
 022892           o_v <= 1'b1; o_dc <= 1'b1; o_end <= 1'b0; o_wr <= 1'b1; o_k <= 6'd0; o_val <= after; o_size <= size;
 022892           k   <= 7'd1;
 022892           sel <= {1'b1, ta[comp]};
 145291         end else begin
 145291           o_dc <= 1'b0;
 122329           if (nz) begin
 122329             o_v <= 1'b1; o_end <= k_end; o_wr <= 1'b1; o_k <= k_end ? 6'd63 : knew[5:0]; o_val <= after; o_size <= size;
 122329             k <= knew + 7'd1;
 001489           end else if (f_zrl) begin
 001489             k <= k + 7'd16;                                 // ZRL
 000004             if (blk_end) begin o_v <= 1'b1; o_end <= 1'b1; o_wr <= 1'b0; o_k <= 6'd0; o_val <= 16'd0; o_size <= 4'd0; end
 021473           end else begin
 021473             o_v <= 1'b1; o_end <= 1'b1; o_wr <= 1'b0; o_k <= 6'd0; o_val <= 16'd0; o_size <= 4'd0;   // EOB
                  end
 022860           if (blk_end) begin
 022860             k   <= 7'd0;
 022860             sel <= {1'b0, td[comp_nx_sel]};
 022860             blk <= blk_nx;
 022860             mcu <= mcu_nx;
 001595             if (last_blk) begin active <= 1'b0; done <= 1'b1; end
 000133             else if (blk == nblk_m1 && ri != 16'd0) begin   // MCU end inside a restart interval
 000066               if (rlast) begin rst_wait <= 1'b1; rcnt <= 16'd0; end
 000067               else rcnt <= rcnt + 16'd1;
                    end
                  end
                end
 000112       end else if (rst_wait) begin
                // drop everything up to the marker, then restart: DC predictors 0, empty bit window
 000112         win   <= 64'd0;
 000112         n     <= 7'd0;
 000112         nreal <= 7'd0;
 000064         if (scan_rst && !rst_ack) begin
 000064           rst_wait <= 1'b0;
 000004           if (rst_idx == nrst) begin
 000060             rst_ack <= 1'b1;
 000060             nrst    <= nrst + 3'd1;
 000060             pred0   <= 16'd0;
 000060             pred1   <= 16'd0;
 000060             pred2   <= 16'd0;
 000004           end else begin                                    // wrong RSTn: error 5, fill
 000004             err_pulse <= 1'b1; err_code <= 3'd5; filling <= 1'b1;
                  end
 000002         end else if (scan_end) begin                        // EOI / other marker / TLAST instead of RSTn
 000002           rst_wait  <= 1'b0;
 000002           err_pulse <= 1'b1; err_code <= 3'd5; filling <= 1'b1;
                end
 000468       end else if (active && filling && ocan && !o_v) begin
 000468         o_v <= 1'b1; o_dc <= 1'b0; o_end <= 1'b1; o_wr <= 1'b0; o_comp <= comp; o_k <= 6'd0; o_val <= 16'd0; o_size <= 4'd0;
 000468         blk <= blk_nx;                                      // error fill: empty blocks
 000468         mcu <= mcu_nx;
 000038         if (last_blk) begin active <= 1'b0; done <= 1'b1; end
              end
            end
          end
        endmodule
        
