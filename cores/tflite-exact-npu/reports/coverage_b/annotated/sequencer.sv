//      // verilator_coverage annotation
        // Sequencer: inference control, descriptor fetch, CONV/FC loop nest with im2col,
        // MAXPOOL address generation, perf counters; v2.0: VPU / WCOPY layer sequencing.
        //
        // Timing contract (mirrored by compiler/cycle_model.py and compiler/vit_compile.py, see LAT dicts there):
        //   F_FETCH  = 4   fetch cycles per layer (DESC read, latch, decode, W*CGi)
        //   P_PRO    = 8   block prologue: tile-0 weight rows + 8 PSRAM entries
        //   KT_MIN   = 8   min cycles of every non-last K-tile (hides the 8-row shadow load)
        //   last K-tile: exactly Mc issue cycles, then TAIL until the block's last write,
        //   WRITE_LAT= 17  issue -> dst write of an activation of the last K-tile (B: 29)
        //   POOL: 4 issue cycles per output word, PTAIL until last write (POOL_LAT = 4)
        //   v2.0 (COLS = 8): LUT 1 read / word, write 5 cycles after the issue; MEAN 1 PSRAM prologue cycle, 1 read /
        //   word, write 12 cycles after the last issue; SOFTMAX per segment of S words: S max reads, 1 gap, S exp-sum
        //   reads, 31 cycles (pipelined reciprocal), 8*S output-lane reads, last write 11 cycles after the last issue;
        //   WCOPY 1 template cycle, per N-tile and K-tile 8 reads + 2 waits + 8 WSRAM writes, then KT*8 constant
        //   tile writes and 8 PSRAM bias writes per N-tile.
        //
        // Descriptor (docs/spec.md §3, §8): 256 bits = {hi, lo}. The hi half is honoured only when lo bit 15 (EXT,
        // reserved = 0 in every v1.4 descriptor) is set, so CNN programs never depend on the hi half.
        //
        // Activation issue at cycle i: the src address is computed at i and registered in npu_top's
        // issue stage (stage I, i+1), which drives the ASRAM read address; the word reaches the array
        // at i+3 (D = 3). Every output below goes through that same register, so a weight swap issued
        // at i reaches the array at i+3 as well and weight-row loads keep their offset to it. The shadow load of
        // tile kt+1 starts in the first cycle of tile kt (allowed: the shadow write and the swap of
        // tile kt hit the same edge, non-blocking).
        module sequencer #(
            parameter int COLS = 8     // output channels per N-tile (design-space sweep: 4 / 8 / 16)
        ) (
            input  logic         clk,
            input  logic         rst,
            input  logic         ce,
            // control
            input  logic         run,
            input  logic         oneshot,
            input  logic [10:0]  num_layers,   // v2.1: 1..1024
            output logic         busy,
            output logic         done_pulse,
            // descriptor RAM
            output logic         desc_re,
            output logic [9:0]   desc_raddr,
            /* verilator lint_off UNUSEDSIGNAL */
            input  logic [255:0] desc_rdata,   // reserved / informational bits are ignored
            /* verilator lint_on UNUSEDSIGNAL */
            // weight RAM
            output logic         ws_re,
            output logic [12:0]  ws_raddr,
            output logic [2:0]   ws_row,
            // parameter RAM
            output logic         ps_re,
            output logic [10:0]  ps_raddr,
            output logic [2:0]   ps_lane,
            output logic         ps_hi,       // ADD prologue: entries 8..15 (input parameters)
            output logic         ps_bc,       // v2.0 MEAN: load the entry into every PPU lane
            output logic         ps_tmpl,     // v2.0 WCOPY: template entry {B0, M, rs}
            // source activation read
            output logic         src_re,
            output logic [10:0]  src_raddr,
            output logic         src_bank,
            // CONV/FC issue sideband
            output logic         act_issue,
            output logic         act_zero,
            output logic [7:0]   pad_byte,     // v2.2: activation byte of an out-of-bounds tap (a = zp_in + 128)
            output logic         act_first,
            output logic         act_last,
            output logic         act_blast,
            output logic [9:0]   act_acc_addr,
            output logic [10:0]  act_dst_addr,
            output logic         w_swap_issue,
            // POOL issue sideband
            output logic         pool_issue,
            output logic         pool_first,
            output logic         pool_last,
            output logic         pool_blast,
            output logic [10:0]  pool_dst_addr,
            // ADD / BIN issue sideband (v1.4 / v2.0): two reads per output word, pool_blast / pool_dst_addr reused
            output logic         add_issue,
            output logic         add_sec,
            output logic         add_bc,      // v2.0: operand 2 lane 0 broadcast (one value per row)
            output logic [1:0]   alu_op,      // v2.0: 0 ADD, 1 SUB, 2 MUL
            // v2.0 VPU issue sideband (kind 1 LUT, 2 MEAN, 3 SMAX max, 4 SMAX exp-sum, 5 SMAX out, 6 WCOPY capture)
            output logic         v_issue,
            output logic [2:0]   v_kind,
            output logic         v_first,
            output logic         v_last,
            output logic         v_blast,
            output logic [2:0]   v_lane,
            output logic [3:0]   v_nl,
            output logic [10:0]  v_dst,
            // v2.0 WCOPY write commands
            output logic         wc_wr,       // WSRAM data-tile word wc_r
            output logic         wc_cw,       // WSRAM constant-tile word
            output logic [2:0]   wc_r,
            output logic [12:0]  wc_waddr,
            output logic         wc_pw,       // PSRAM bias entry of column wc_r
            output logic [10:0]  wc_paddr,
            // v2.0 layer constants
            output logic [4:0]   lut_slot,     // v2.2: 32 slots
            output logic [1:0]   exp_slot,
            output logic         mean_axis,
            output logic         wc_trans,
            output logic [8:0]   wc_zpa,
            output logic [7:0]   wc_negzw,
            // last write of a block / pool layer happens this cycle
            input  logic         wr_last,
            // N-tile placement in the HWC8 output (constant during a block):
            //   COLS = 4 : dst_half = the tile is the high half (lanes 4..7) of its word
            //   COLS = 16: dst_two  = the tile's second word (channel group 2nt+1) exists
            output logic         dst_half,
            output logic         dst_two,
            // layer constants for the datapath
            output logic [1:0]   dst_sel,
            output logic         rmode,
            output logic [7:0]   zp_out,
            output logic [7:0]   act_min,
            output logic [4:0]   n_classes,
            // image loader
            output logic         img_active,
            output logic [7:0]   img_h,
            output logic [7:0]   img_w,
            output logic         img_packed,
            output logic         img_pad,
            output logic         img_patch,
            output logic [3:0]   img_psz,
            input  logic         img_started,
            input  logic         img_done,
            // result path
            output logic         res_start,
            input  logic         res_done,
            // perf
            output logic [31:0]  perf_total,
            output logic [31:0]  perf_mac,
            output logic [31:0]  perf_wload,
            output logic [31:0]  perf_ppu,
            output logic [31:0]  perf_pool,
            output logic [31:0]  img_count,
            output logic [511:0] perf_layer,
            output logic         plr_we,      // v2.0: per-layer cycle count of every layer -> perf RAM
            output logic [9:0]   plr_waddr,
            output logic [31:0]  plr_wdata,
            // v2.1 DMA command queue (rtl/dma_engine.sv)
            output logic         dma_push,
            output logic [53:0]  dma_cmd,     // {dir, mem, sram, dram, len}
            input  logic         dma_full,
            input  logic [2:0]   dma_cnt,
            // debug (for PE-activity dumps)
            output logic [3:0]   dbg_layer,
            output logic         dbg_tile0
        );
            localparam logic [4:0] S_IDLE  = 5'd0,  S_F0A  = 5'd1,  S_F0B   = 5'd2,  S_WIMG = 5'd3,
                                   S_LF0   = 5'd4,  S_LF1  = 5'd5,  S_LF2   = 5'd6,  S_LF3  = 5'd7,
                                   S_PRO   = 5'd8,  S_TILE = 5'd9,  S_TAIL  = 5'd10, S_POOL = 5'd11,
                                   S_PTAIL = 5'd12, S_RES  = 5'd13, S_DONE  = 5'd14, S_ADD  = 5'd15,
                                   S_LUT   = 5'd16, S_MPRO = 5'd17, S_MEAN  = 5'd18, S_SMPRO = 5'd19,
                                   S_SM1   = 5'd20, S_SMW1 = 5'd21, S_SM2   = 5'd22, S_SMW2 = 5'd23,
                                   S_SM3   = 5'd24, S_WPRO = 5'd25, S_WRD   = 5'd26, S_WWT  = 5'd27,
                                   S_WWR   = 5'd28, S_WCT  = 5'd29, S_WPS   = 5'd30;
            localparam logic [2:0] K_LUT = 3'd1, K_MEAN = 3'd2, K_SM1 = 3'd3, K_SM2 = 3'd4, K_SM3 = 3'd5, K_WC = 3'd6;
        
            logic [4:0] state;
            logic [9:0] l;
            logic [10:0] nl;
            logic       run_mode;
        
            // descriptor fields
            logic [3:0]  d_op;
            logic        d_pad, d_src, d_pk;
            logic [1:0]  d_dst;
            logic        d_rmode;
            logic [7:0]  d_h, d_w;
            logic [11:0] d_cin;
            logic [10:0] d_cout;      // v2.1: 11 bits (lo[54:44]; earlier programs never set bits 52..54)
            logic [7:0]  d_zp, d_amin;
            logic [12:0] d_wbase;
            logic [10:0] d_pbase;
            logic [4:0]  d_ncls;
            logic [10:0] d_soff, d_doff, d_s2off;   // v1.4 base-address offsets (src, dst, ADD input2)
            logic        d_s2bank;
            // v2.0 extension fields (0 unless EXT)
            logic [3:0]  d_sstr, d_dstr, d_ktmod, d_segw;
            logic [1:0]  d_s2mode, d_subop;
            /* verilator lint_off UNUSEDSIGNAL */
            logic [7:0]  d_wck, d_wcn;   // K and N are multiples of 8 (compiler): only [7:3] are used
            /* verilator lint_on UNUSEDSIGNAL */
            logic [10:0] d_ptmpl;
            // v2.1 fields (lo[126:120], lo[14:11], hi dst_stride8 / DMA command)
            logic        d_v21, d_s2, d_pt, d_pb, d_pl, d_pr, d_wen;
            // v2.2: 5x5 depthwise (hi[250]) and the high bit of each per-side pad (hi[254:251]): pad = 0..2
            logic        d_k5, d_pt2, d_pb2, d_pl2, d_pr2;
            logic [7:0]  d_padv;
            logic [7:0]  d_sstr8;     // v2.2: wide source pixel stride (depthwise channel chunks; 0 = default)
            logic        k5;
            logic [2:0]  kmax;
            logic [3:0]  d_wn;
            logic [7:0]  d_dstr8;
            logic        is_dmad, s2;
            logic [1:0]  ptop, plft;
            // derived
            logic        is_fc, is_pool, empty, is_pk, is_dw, is_add;
            logic [10:0] kx_step, ky_step, koff_base;
            logic [8:0]  cgi, pstr;
            /* verilator lint_off UNUSEDSIGNAL */
            logic [8:0]  cgo;         // output channel groups of 8 (COLS = 16: second word of an N-tile)
            /* verilator lint_on UNUSEDSIGNAL */
            logic [8:0]  dstr;        // HWC8 word stride per output pixel (v2.0: dst_stride, v2.1: dst_stride8, else CGo)
            localparam int NTW = (COLS == 4) ? 10 : 9;   // v2.1: Cout up to 2047
            logic [NTW-1:0] ntn;      // N-tiles = ceil(Cout / COLS) (== cgo for COLS = 8)
            logic [NTW-1:0] ntn_c;
            /* verilator lint_off WIDTHTRUNC */
            localparam logic [10:0] PSTEP = COLS;   // PSRAM entries per N-tile
            /* verilator lint_on WIDTHTRUNC */
            logic [7:0]  hh, ww, ho, wo;
            logic [10:0] wc;          // W*stride mod 2048
            logic [10:0] wcs;         // v2.1: source words per output row (wc << stride2)
            logic [8:0]  pstrs;       // v2.1: source words per output pixel (pstr << stride2)
        
            // walker (CONV/FC: output pixel cursor; POOL: reused)
            logic [7:0]  oy, ox;
            logic [10:0] roy, pixb, dptr;
            logic [9:0]  macc;
            logic        wdone;
            // chunk start
            logic [7:0]  c_oy, c_ox;
            logic [10:0] c_roy, c_pixb, c_dptr;
            logic        c_first;
            // next chunk start
            logic [7:0]  n_oy, n_ox;
            logic [10:0] n_roy, n_pixb, n_dptr;
            logic        n_last;
            // kernel position
            logic [2:0]  ky, kx;      // v2.2: 0..4 (5x5 depthwise)
            logic [1:0]  pd;
            logic [8:0]  cg;
            logic [10:0] koff;
            logic [3:0]  j;
            // blocks
            logic [NTW-1:0] nt;
            logic [10:0] nt_w1;       // HWC8 word offset of N-tile nt+1
            logic [10:0] pnt;
            logic [12:0] wnt, wptr;
            // v2.0 walkers
            logic [10:0] nwords;      // SOFTMAX: words of the tensor
            logic [4:0]  wcnt;        // SOFTMAX reciprocal wait (SMAX_RECIP_WAIT = 23 cycles)
            logic [7:0]  ktc;         // WCOPY K-tile
            logic [10:0] tbk, tbn, rp;// WCOPY row bases (K-tile, N-tile) and r * stride
            logic [7:0]  wkt, wnt8;   // WCOPY KT, NT
        
            // perf
            logic [31:0] pl [0:15];
            logic [31:0] plc;         // cycles of the current layer
        
            // ------------------------------------------------------------------ combinational
            logic last_ox, last_oy, last_pix, chunk_end;
            logic [7:0]  ox_s, oy_s;
            logic [10:0] roy_s, pixb_s;
            logic cg_last, klast, kfirst;
            logic [9:0] ty, tx;
            logic go;                 // v2.1: S_LF3 may proceed (DMA wait satisfied, command queue not full)
            logic inb;
            logic [10:0] koff_init;
            logic in_layer;
            logic pool_final;
            logic [8:0] cgi_c;
            logic [8:0] cgo_c;
            logic sm_wlast, sm_seglast;
            logic [9:0] hv_c, wv_c;    // v2.1: padded band height / width
            logic [8:0] pxs;           // words per source pixel of a CONV / DW tap walk
            /* verilator lint_off UNUSEDSIGNAL */
            logic [9:0] hk_c, wk_c;    // v2.2: padded size minus the kernel size (bit 9 only marks an empty band)
            /* verilator lint_on UNUSEDSIGNAL */
            logic [7:0] ho_c, wo_c;
        
 000003     always_comb begin
 000003         last_ox   = (ox == wo - 8'd1);
 000003         last_oy   = (oy == ho - 8'd1);
 000003         last_pix  = last_ox && last_oy;
 000003         chunk_end = last_pix || (macc == 10'h3FF);
 000003         ox_s   = last_ox ? 8'd0 : ox + 8'd1;
 000003         oy_s   = last_ox ? oy + 8'd1 : oy;
 000003         roy_s  = last_ox ? roy + wcs : roy;
 000003         pixb_s = last_ox ? roy + wcs : pixb + {2'b0, pstrs};
 000003         cg_last = (cg == cgi - 9'd1) || is_dw;   // DW: the input group is fixed (cg = nt)
 000003         kmax    = k5 ? 3'd4 : 3'd2;
 000003         pxs     = is_dw ? pstr : cgi;
 000003         klast   = cg_last && (is_fc || is_pk || (ky == kmax && kx == kmax));
 000003         kfirst  = (cg == 9'd0) && (ky == 3'd0) && (kx == 3'd0);
 000003         ty = (s2 ? {1'b0, oy, 1'b0} : {2'b0, oy}) + {7'd0, ky};
 000003         tx = (s2 ? {1'b0, ox, 1'b0} : {2'b0, ox}) + {7'd0, kx};
 000003         inb = (ty >= {8'd0, ptop}) && (ty - {8'd0, ptop} < {2'b0, hh}) &&
 000003               (tx >= {8'd0, plft}) && (tx - {8'd0, plft} < {2'b0, ww});
 000003         go = !(d_wen && ({1'b0, dma_cnt} > d_wn)) && !(is_dmad && dma_full);
 000003         koff_init = koff_base + (is_dw ? {{(11-NTW){1'b0}}, nt} : 11'd0);
 000003         in_layer = (state == S_LF0) || (state == S_LF1) || (state == S_LF2) || (state == S_LF3) ||
 000003                    (state == S_PRO) || (state == S_TILE) || (state == S_TAIL) ||
 000003                    (state == S_POOL) || (state == S_PTAIL) || (state == S_ADD) || (state >= S_LUT);
 000003         pool_final = is_add ? (pd[0] && cg_last && last_pix) : ((pd == 2'd3) && cg_last && last_pix);
 000003         cgi_c = d_cin[11:3] + {8'd0, (d_cin[2:0] != 3'd0)};
 000003         cgo_c = {1'b0, d_cout[10:3]} + {8'd0, (d_cout[2:0] != 3'd0)};
 000003         sm_wlast   = (cg[3:0] == d_segw - 4'd1);
 000003         hv_c = {2'd0, d_h} + {8'd0, d_pt2, d_pt} + {8'd0, d_pb2, d_pb};
 000003         wv_c = {2'd0, d_w} + {8'd0, d_pl2, d_pl} + {8'd0, d_pr2, d_pr};
                // Ho = (H + pt + pb - k) >> s + 1, k = 3 or 5 (v2.2); hk_c / wk_c wrap when the band is too small (empty)
 000003         hk_c = hv_c - (d_k5 ? 10'd5 : 10'd3);
 000003         wk_c = wv_c - (d_k5 ? 10'd5 : 10'd3);
 000003         ho_c = d_s2 ? hk_c[8:1] + 8'd1 : hk_c[7:0] + 8'd1;
 000003         wo_c = d_s2 ? wk_c[8:1] + 8'd1 : wk_c[7:0] + 8'd1;
 000003         sm_seglast = (pixb + {7'd0, d_segw} == nwords);
            end
            generate
                if (COLS == 4) begin : g_nt4
                    assign ntn_c = {1'b0, d_cout[10:2]} + {9'd0, (d_cout[1:0] != 2'd0)};
                    assign nt_w1 = {2'd0, nt[9:1] + {8'd0, nt[0]}};        // (nt+1) >> 1
                    assign dst_half = nt[0];
                    assign dst_two  = 1'b0;
                end else if (COLS == 16) begin : g_nt16
                    assign ntn_c = {2'd0, d_cout[10:4]} + {8'd0, (d_cout[3:0] != 4'd0)};
                    assign nt_w1 = {1'b0, nt + 9'd1, 1'b0};                // 2*(nt+1)
                    assign dst_half = 1'b0;
                    assign dst_two  = ({nt, 1'b1} < {1'b0, cgo});
                end else begin : g_nt8
                    assign ntn_c = {1'b0, d_cout[10:3]} + {8'd0, (d_cout[2:0] != 3'd0)};
                    assign nt_w1 = {2'd0, nt + 9'd1};
                    assign dst_half = 1'b0;
                    assign dst_two  = 1'b0;
                end
            endgenerate
        
            // outputs
 000003     always_comb begin
 000003         desc_re = 1'b0; desc_raddr = 10'd0;
 000003         ws_re = 1'b0; ws_raddr = wptr + {9'd0, j}; ws_row = j[2:0];
 000003         ps_re = 1'b0; ps_lane = j[2:0]; ps_hi = j[3]; ps_bc = 1'b0; ps_tmpl = 1'b0;
                // COLS = 16: two PSRAM banks (even / odd entry), ps_raddr = entry-pair index
 000003         ps_raddr = (COLS == 16) ? ({1'b0, pnt[10:1]} + {8'd0, j[2:0]}) : (pnt + {7'd0, j});
 000003         src_re = 1'b0; src_raddr = pixb + koff; src_bank = d_src;
 000003         act_issue = 1'b0; act_zero = !inb; act_first = kfirst; act_last = klast;
 000003         act_blast = klast && chunk_end; act_acc_addr = macc; act_dst_addr = dptr;
 000003         w_swap_issue = 1'b0;
 000003         pool_issue = 1'b0; pool_first = (pd == 2'd0); pool_last = (pd == 2'd3);
 000003         pool_blast = pool_final; pool_dst_addr = dptr;
 000003         add_issue = 1'b0; add_sec = pd[0]; add_bc = pd[0] && (d_s2mode == 2'd1);
 000003         v_issue = 1'b0; v_kind = 3'd0; v_first = 1'b0; v_last = 1'b0; v_blast = 1'b0;
 000003         v_lane = j[2:0]; v_nl = 4'd8; v_dst = dptr;
 000003         wc_wr = 1'b0; wc_cw = 1'b0; wc_r = j[2:0]; wc_waddr = wptr + {9'd0, j}; wc_pw = 1'b0;
 000003         wc_paddr = pnt + {7'd0, j};
 000003         img_active = (state == S_WIMG);
 000003         done_pulse = 1'b0;
 000003         case (state)
 001007             S_F0A: begin desc_re = 1'b1; desc_raddr = 10'd0; end
 012272             S_LF0: begin desc_re = 1'b1; desc_raddr = l; end
 195744             S_PRO: begin
 195744                 ws_re = !is_add; ps_re = 1'b1;
 020130                 if (j[2:0] == 3'd7 && !is_add) w_swap_issue = 1'b1;
                    end
 4658606             S_TILE: begin
 322996                 if (!wdone) begin act_issue = 1'b1; src_re = 1'b1; end
 1376104                 if (!klast && !j[3]) ws_re = 1'b1;
 172013                 if (!klast && (wdone || chunk_end) && j >= 4'd7) w_swap_issue = 1'b1;
                    end
 180864             S_POOL: begin
 180864                 pool_issue = 1'b1; src_re = 1'b1;
 180864                 src_raddr = roy + pixb + {2'b0, cg} + (pd[1] ? wc : 11'd0) + (pd[0] ? {2'b0, cgi} : 11'd0);
                    end
 467934             S_ADD: begin
 467934                 add_issue = 1'b1; src_re = 1'b1;
 467934                 src_bank = pd[0] ? d_s2bank : d_src;
 467934                 src_raddr = pd[0] ? (d_s2off + ((d_s2mode == 2'd1) ? {3'd0, oy} :
 467934                                                 ((d_s2mode == 2'd2) ? {2'd0, cg} : pixb)))
 467934                                   : (pixb + d_soff);
                    end
 093566             S_LUT: begin
 093566                 v_issue = 1'b1; v_kind = K_LUT; src_re = 1'b1; src_raddr = pixb + d_soff;
 093566                 v_blast = cg_last && last_pix;
                    end
 001045             S_MPRO: begin ps_re = 1'b1; ps_bc = 1'b1; ps_raddr = d_pbase; end
 114456             S_MEAN: begin
 114456                 v_issue = 1'b1; v_kind = K_MEAN; src_re = 1'b1;
 019416                 if (!mean_axis) begin
 095040                     src_raddr = pixb + d_soff;
 095040                     v_first = (cg == 9'd0); v_last = cg_last; v_blast = cg_last && last_pix;
 095040                     v_nl = (cg_last && d_cin[2:0] != 3'd0) ? {1'b0, d_cin[2:0]} : 4'd8;
 095040                     v_dst = dptr;
 019416                 end else begin
                            // v2.2: rows = H x W pixels (W = 1 for every earlier program, where last_ox is always 1)
 019416                     src_raddr = roy + {2'd0, cg} + d_soff;
 019416                     v_first = (oy == 8'd0) && (ox == 8'd0); v_last = last_pix; v_blast = last_pix && cg_last;
 019416                     v_dst = d_doff + {2'd0, cg};
                        end
                    end
 139520             S_SM1, S_SM2, S_SM3: begin
 139520                 v_issue = 1'b1; src_re = 1'b1;
 139520                 v_kind = (state == S_SM1) ? K_SM1 : ((state == S_SM2) ? K_SM2 : K_SM3);
 139520                 src_raddr = d_soff + pixb + {2'd0, cg};
 139520                 v_first = (cg == 9'd0); v_last = sm_wlast;
 139520                 v_dst = d_doff + pixb + {2'd0, cg};
 139520                 v_blast = (state == S_SM3) && sm_wlast && (j[2:0] == 3'd7) && sm_seglast;
                    end
 000872             S_WPRO: begin ps_re = 1'b1; ps_tmpl = 1'b1; ps_raddr = d_ptmpl; end
 041856             S_WRD: begin
 041856                 v_issue = 1'b1; v_kind = K_WC; src_re = 1'b1;
 041856                 src_raddr = d_soff + (wc_trans ? tbn : tbk) + rp + (wc_trans ? {3'd0, ktc} : {{(11-NTW){1'b0}}, nt});
 041856                 v_first = (ktc == 8'd0) && (j == 4'd0);
                    end
 041856             S_WWR: wc_wr = 1'b1;
 041856             S_WCT: begin wc_cw = 1'b1; wc_waddr = wptr; end
 017312             S_WPS: wc_pw = 1'b1;
 000965             S_DONE: done_pulse = 1'b1;
 4618164             default: ;
                endcase
            end
        
            assign busy      = (state != S_IDLE) || run;
            assign dst_sel   = d_dst;
            assign rmode     = d_rmode;
            assign zp_out    = d_zp;
            assign act_min   = d_amin;
            assign n_classes = d_ncls;
            assign dbg_layer = l[3:0];
            assign dma_push  = (state == S_LF3) && is_dmad && go;
            assign pad_byte  = d_padv;
            assign dbg_tile0 = (state == S_TILE) && (nt == '0) && c_first && kfirst;
            assign alu_op    = (d_op == 4'd6) ? d_subop : 2'd0;
        
            logic res_go;   // one-cycle pulse into the result unit
            /* verilator lint_off UNUSEDSIGNAL */
            logic [16:0] wc_full;   // only W*stride mod 2048 is needed (address arithmetic is mod 2048)
            logic [18:0] nw_full;
            /* verilator lint_on UNUSEDSIGNAL */
            assign wc_full = ww * pstr;
            assign nw_full = hh * wc;
        
            // ------------------------------------------------------------------ FSM
            logic layer_end;
 000003     always_comb begin
 000003         layer_end = 1'b0;
 000003         case (state)
 967660             S_LF3:   layer_end = empty && go;
 583770             S_TAIL:  layer_end = wr_last && n_last && (nt == ntn - 1'b1);
 060101             S_PTAIL: layer_end = wr_last;
 017312             S_WPS:   layer_end = (j == 4'd7) && (nt == NTW'({1'b0, wnt8} - 9'd1));
 8999052             default: ;
                endcase
            end
            assign plr_we    = ce && layer_end;
            assign plr_waddr = l;
            assign plr_wdata = plc + 32'd1;
        
 10627892     always_ff @(posedge clk) begin
 000066         if (rst) begin
 000066             state <= S_IDLE;
 000066             l <= 10'd0; nl <= 11'd1; run_mode <= 1'b0;
 000066             img_h <= 8'd0; img_w <= 8'd0; img_packed <= 1'b0; img_pad <= 1'b0;
 000066             img_patch <= 1'b0; img_psz <= 4'd0;
 000066             res_go <= 1'b0;
 000066             img_count <= 32'd0;
 000066             perf_total <= 32'd0; perf_mac <= 32'd0; perf_wload <= 32'd0;
 000066             perf_ppu <= 32'd0; perf_pool <= 32'd0;
 000066             for (int i = 0; i < 16; i++) pl[i] <= 32'd0;
 000066             plc <= 32'd0;
 000066             wdone <= 1'b0; j <= 4'd0;
 000528         end else if (ce) begin
 10627298             res_go <= 1'b0;
                    // ---------------- perf counters
 2749550             if (in_layer) begin
 7877748                 perf_total <= perf_total + 32'd1;
 2741983                 if (l < 10'd16) pl[l[3:0]] <= pl[l[3:0]] + 32'd1;
 7877748                 plc <= layer_end ? 32'd0 : plc + 32'd1;
 3542138                 if (act_issue) perf_mac <= perf_mac + 32'd1;
 518740                 if (state == S_PRO || (state == S_TILE && wdone)) perf_wload <= perf_wload + 32'd1;
 706720                 if (act_issue && klast) perf_ppu <= perf_ppu + 32'd1;
 182224                 if ((state == S_POOL || state == S_PTAIL) && is_pool) perf_pool <= perf_pool + 32'd1;
                    end
        
 10627298             case (state)
 2280148                 S_IDLE: begin
 000462                     if (run) begin
 000462                         run_mode <= 1'b1;
 000462                         state <= S_F0A;
 000417                     end else if (oneshot) begin
 000417                         run_mode <= 1'b0;
 000417                         state <= S_LF0;
 000417                         l <= 10'd0;
 000417                         nl <= (num_layers == 11'd0) ? 11'd1 : ((num_layers > 11'd1024) ? 11'd1024 : num_layers);
 000417                         perf_total <= 32'd0; perf_mac <= 32'd0; perf_wload <= 32'd0;
 000417                         perf_ppu <= 32'd0; perf_pool <= 32'd0;
 000417                         for (int i = 0; i < 16; i++) pl[i] <= 32'd0;
 000417                         plc <= 32'd0;
                            end
                        end
 001007                 S_F0A: state <= S_F0B;
 001007                 S_F0B: begin
                            // v2.0 patch loader: EXT and loader_mode 2; image geometry in the hi half
 001007                     img_patch <= desc_rdata[15] && (desc_rdata[231:230] == 2'd2);
 001007                     img_psz <= desc_rdata[235:232];
 000295                     if (desc_rdata[15] && (desc_rdata[231:230] == 2'd2)) begin
 000295                         img_h <= desc_rdata[221:214];
 000295                         img_w <= desc_rdata[229:222];
 000295                         img_packed <= 1'b0;
 000712                     end else begin
 000712                         img_h <= desc_rdata[23:16];
 000712                         img_w <= desc_rdata[31:24];
 000712                         img_packed <= desc_rdata[10] && (desc_rdata[3:0] == 4'd0);
                            end
 001007                     img_pad <= desc_rdata[4];
 001007                     state <= S_WIMG;
                        end
 463289                 S_WIMG: begin
 000554                     if (img_done) begin
 000554                         state <= S_LF0;
 000554                         l <= 10'd0;
 000554                         nl <= (num_layers == 11'd0) ? 11'd1 : ((num_layers > 11'd1024) ? 11'd1024 : num_layers);
 000554                         perf_total <= 32'd0; perf_mac <= 32'd0; perf_wload <= 32'd0;
 000554                         perf_ppu <= 32'd0; perf_pool <= 32'd0;
 000554                         for (int i = 0; i < 16; i++) pl[i] <= 32'd0;
 000554                         plc <= 32'd0;
 000435                     end else if (!run && !img_started) begin
 000435                         state <= S_IDLE;
 000435                         run_mode <= 1'b0;
                            end
                        end
 012272                 S_LF0: state <= S_LF1;
 012272                 S_LF1: begin
 012272                     d_op    <= desc_rdata[3:0];
 012272                     d_pad   <= desc_rdata[4];
 012272                     d_pk    <= desc_rdata[10];
 012272                     d_src   <= desc_rdata[6];
 012272                     d_dst   <= desc_rdata[8:7];
 012272                     d_rmode <= desc_rdata[9];
 012272                     d_h     <= desc_rdata[23:16];
 012272                     d_w     <= desc_rdata[31:24];
 012272                     d_cin   <= desc_rdata[43:32];
 012272                     d_cout  <= desc_rdata[54:44];
 012272                     d_zp    <= desc_rdata[63:56];
 012272                     d_amin  <= desc_rdata[71:64];
 012272                     d_ncls  <= desc_rdata[96:92];
 012272                     d_soff  <= desc_rdata[107:97];
 012272                     d_doff  <= desc_rdata[118:108];
 012272                     d_s2bank <= desc_rdata[119];
 012272                     d_v21 <= desc_rdata[120]; d_s2 <= desc_rdata[121];
 012272                     d_pt <= desc_rdata[122]; d_pb <= desc_rdata[123]; d_pl <= desc_rdata[124]; d_pr <= desc_rdata[125];
                            // v2.2 fields (only used with v21 = 1, which every v2.1+ descriptor pairs with ext = 1)
 012272                     d_k5 <= desc_rdata[120] && desc_rdata[250];
 012272                     d_padv <= desc_rdata[120] ? desc_rdata[204:197] : 8'd0;
 012272                     d_sstr8 <= desc_rdata[120] ? desc_rdata[212:205] : 8'd0;
 012272                     d_pt2 <= desc_rdata[120] && desc_rdata[251]; d_pb2 <= desc_rdata[120] && desc_rdata[252];
 012272                     d_pl2 <= desc_rdata[120] && desc_rdata[253]; d_pr2 <= desc_rdata[120] && desc_rdata[254];
 012272                     d_wen <= desc_rdata[126]; d_wn <= desc_rdata[14:11];
 012272                     d_dstr8 <= desc_rdata[221:214];
 012272                     dma_cmd <= {desc_rdata[182], desc_rdata[181:180], desc_rdata[165:153], desc_rdata[152:129],
 012272                                 desc_rdata[179:166]};
 001356                     if (desc_rdata[15]) begin
 010916                         d_wbase  <= desc_rdata[141:129];
 010916                         d_pbase  <= desc_rdata[152:142];
 010916                         d_sstr   <= desc_rdata[156:153];
 010916                         d_dstr   <= desc_rdata[160:157];
 010916                         d_s2off  <= desc_rdata[171:161];
 010916                         d_s2mode <= desc_rdata[173:172];
 010916                         d_subop  <= desc_rdata[175:174];
 010916                         lut_slot <= desc_rdata[180:176];
 010916                         d_ktmod  <= desc_rdata[184:181];
 010916                         d_segw   <= desc_rdata[188:185];
 010916                         mean_axis <= desc_rdata[195];
 010916                         wc_trans <= desc_rdata[196];
 010916                         wc_zpa   <= desc_rdata[205:197];
 010916                         wc_negzw <= desc_rdata[213:206];
 010916                         d_wck    <= desc_rdata[221:214];
 010916                         d_wcn    <= desc_rdata[229:222];
 010916                         d_ptmpl  <= desc_rdata[246:236];
 010916                         exp_slot <= desc_rdata[248:247];
 001356                     end else begin
 001356                         d_wbase  <= {1'b0, desc_rdata[83:72]};
 001356                         d_pbase  <= {4'd0, desc_rdata[90:84]};
 001356                         d_sstr   <= 4'd0; d_dstr <= 4'd0; d_ktmod <= 4'd0; d_segw <= 4'd0;
 001356                         d_s2off  <= desc_rdata[82:72];
 001356                         d_s2mode <= 2'd0; d_subop <= 2'd0;
 001356                         lut_slot <= 5'd0; mean_axis <= 1'b0; wc_trans <= 1'b0; wc_zpa <= 9'd0;
 001356                         wc_negzw <= 8'd0; d_wck <= 8'd0; d_wcn <= 8'd0; d_ptmpl <= 11'd0; exp_slot <= 2'd0;
                            end
 012272                     state <= S_LF2;
                        end
 012272                 S_LF2: begin
 012272                     is_fc   <= (d_op == 4'd2);
 012272                     is_pool <= (d_op == 4'd1);
 012272                     is_pk   <= (d_op == 4'd0) && d_pk;
 012272                     is_dw   <= (d_op == 4'd3);
 012272                     is_add  <= (d_op == 4'd4) || (d_op == 4'd6);
 012272                     is_dmad <= (d_op == 4'd10);
                            // v2.1: stride 2 and per-side padding (3x3 CONV / DW with v21 set); legacy: pad = all sides
 012272                     s2   <= d_v21 && d_s2 && !d_pk && (d_op == 4'd0 || d_op == 4'd3);
 012272                     ptop <= ((d_op == 4'd0 || d_op == 4'd3) && !d_pk) ? (d_v21 ? {d_pt2, d_pt} : {1'b0, d_pad}) : 2'd0;
 012272                     plft <= ((d_op == 4'd0 || d_op == 4'd3) && !d_pk) ? (d_v21 ? {d_pl2, d_pl} : {1'b0, d_pad}) : 2'd0;
 012272                     k5   <= d_k5 && (d_op == 4'd3) && !d_pk;
 012272                     cgi     <= cgi_c;
 012272                     cgo     <= cgo_c;
 012272                     pstr    <= (d_sstr8 != 8'd0) ? {1'b0, d_sstr8} : ((d_sstr != 4'd0) ? {5'd0, d_sstr} : cgi_c);
 012272                     dstr    <= (d_v21 && d_dstr8 != 8'd0) ? {1'b0, d_dstr8} : ((d_dstr != 4'd0) ? {5'd0, d_dstr} : cgo_c);
 012272                     ntn     <= ntn_c;
 012272                     wkt     <= {3'd0, d_wck[7:3]};
 012272                     wnt8    <= {3'd0, d_wcn[7:3]};
 002343                     if (d_op == 4'd10) begin
                                // v2.1 DMA descriptor: pushed into the command queue in S_LF3 (an empty layer)
 002343                         empty <= 1'b1;
 000209                     end else if (d_op == 4'd2) begin
 000209                         hh <= 8'd1; ww <= 8'd1; ho <= 8'd1; wo <= 8'd1;
 000209                         empty <= (d_cin == 12'd0) || (d_cout == 11'd0);
 005690                     end else if (d_op >= 4'd4) begin
                                // ADD / v2.0 VPU ops: elementwise over H x W x CG words
 005690                         hh <= d_h; ww <= d_w; ho <= d_h; wo <= d_w;
 005690                         empty <= (d_op == 4'd9) ? ((d_wck[7:3] == 5'd0) || (d_wcn[7:3] == 5'd0))
 005690                                                 : ((d_h == 8'd0) || (d_w == 8'd0) || (d_cin == 12'd0));
 000340                     end else if (d_op == 4'd1) begin
 000340                         hh <= d_h; ww <= d_w; ho <= {1'b0, d_h[7:1]}; wo <= {1'b0, d_w[7:1]};
 000340                         empty <= (d_h < 8'd2) || (d_w < 8'd2) || (d_cin == 12'd0);
 000307                     end else if (d_v21 && !d_pk) begin
                                // v2.1 3x3 CONV / DW band: Ho = (H + pt + pb - 3) >> s + 1 (same for W)
 000307                         hh <= d_h; ww <= d_w;
 000307                         ho <= ho_c; wo <= wo_c;
 000307                         empty <= (d_cin == 12'd0) || (d_cout == 11'd0) || (hv_c < (d_k5 ? 10'd5 : 10'd3)) ||
 000307                                  (wv_c < (d_k5 ? 10'd5 : 10'd3));
 003383                     end else begin
                                // packed taps (bit 10): the source holds CGi words per output pixel
                                // (1x1 layer over the Ho x Wo output grid, no padding)
 003383                         hh <= (d_pad || !d_pk) ? d_h : d_h - 8'd2;
 003383                         ww <= (d_pad || !d_pk) ? d_w : d_w - 8'd2;
 003383                         ho <= d_pad ? d_h : d_h - 8'd2;
 003383                         wo <= d_pad ? d_w : d_w - 8'd2;
 003383                         empty <= (d_cin == 12'd0) || (d_cout == 11'd0) || (d_h == 8'd0) || (d_w == 8'd0) ||
 003383                                  (!d_pad && ((d_h < 8'd3) || (d_w < 8'd3)));
                            end
 012272                     state <= S_LF3;
                        end
 967660                 S_LF3: begin
 967660                     wc <= wc_full[10:0];
 967660                     wcs <= s2 ? {wc_full[9:0], 1'b0} : wc_full[10:0];
 967660                     pstrs <= s2 ? {pstr[7:0], 1'b0} : pstr;
                            // block 0 setup
 967660                     nt <= '0; pnt <= d_pbase; wnt <= d_wbase; wptr <= d_wbase;
 967660                     c_oy <= 8'd0; c_ox <= 8'd0; c_roy <= 11'd0; c_pixb <= 11'd0; c_dptr <= d_doff;
 967660                     c_first <= 1'b1;
                            // pool walker init (the source offset rides on roy)
 967660                     oy <= 8'd0; ox <= 8'd0; roy <= d_soff; pixb <= 11'd0; dptr <= d_doff;
 967660                     cg <= 9'd0; pd <= 2'd0;
 967660                     j <= 4'd0;
 967660                     ktc <= 8'd0; tbk <= 11'd0; tbn <= 11'd0; rp <= 11'd0;
 009929                     if (!empty && go) begin
 009929                         case (d_op)
 000340                             4'd1: state <= S_POOL;
 001386                             4'd5: state <= S_LUT;
 001045                             4'd7: begin state <= S_MPRO; roy <= 11'd0; end
 000218                             4'd8: state <= S_SMPRO;
 000872                             4'd9: state <= S_WPRO;
 006068                             default: state <= S_PRO;
                                endcase
                            end
                        end
 195744                 S_PRO: begin
 195744                     j <= j + 4'd1;
 022299                     if (j == 4'd0) begin
                                // im2col constants (wc is registered by now): K-tile steps of the
                                // source offset koff and its value at kernel position (0, 0)
                                // DW steps one pixel (pstr words; = CGi unless a v2.2 channel chunk sets src_stride8)
 022299                         koff_base <= d_soff - (ptop[0] ? wc : 11'd0) - (ptop[1] ? {wc[9:0], 1'b0} : 11'd0)
 022299                                             - (plft[0] ? {2'b0, pxs} : 11'd0) - (plft[1] ? {1'b0, pxs, 1'b0} : 11'd0);
 022299                         kx_step   <= is_dw ? {2'b0, pxs} : 11'd1;
                                // DW: back to kx = 0 of the next row (kmax pixel steps were taken along the row)
 022299                         ky_step   <= is_dw ? (k5 ? (wc - {pxs, 2'b0}) : (wc - {pxs, 1'b0}))
 022299                                            : (wc - {cgi, 1'b0} - {2'b0, cgi} + 11'd1);
                            end
 034704                     if (is_add) begin
 002169                         if (j == 4'd15) begin
 002169                             j <= 4'd0;
 002169                             oy <= 8'd0; ox <= 8'd0; pixb <= 11'd0; dptr <= d_doff; cg <= 9'd0; pd <= 2'd0;
 002169                             state <= S_ADD;
                                end
 020130                     end else if (j[2:0] == 3'd7) begin
 020130                         j <= 4'd0;
 020130                         wptr <= wptr + 13'd8;
 020130                         oy <= c_oy; ox <= c_ox; roy <= c_roy; pixb <= c_pixb; dptr <= c_dptr;
 020130                         macc <= 10'd0; wdone <= 1'b0;
 020130                         ky <= 3'd0; kx <= 3'd0; cg <= 9'd0; koff <= koff_init;
 020130                         state <= S_TILE;
                            end
                        end
 4658606                 S_TILE: begin
 2314676                     if (j != 4'd15) j <= j + 4'd1;
 322996                     if (!wdone) begin
 4335610                         ox <= ox_s; oy <= oy_s; roy <= roy_s; pixb <= pixb_s;
 4335610                         dptr <= dptr + {2'd0, dstr};
 4335610                         macc <= macc + 10'd1;
 192143                         if (chunk_end) begin
 192143                             wdone <= 1'b1;
 192143                             n_ox <= ox_s; n_oy <= oy_s; n_roy <= roy_s; n_pixb <= pixb_s;
 192143                             n_dptr <= dptr + {2'd0, dstr};
 192143                             n_last <= last_pix;
                                end
                            end
 706720                     if (klast) begin
 020130                         if (!wdone && chunk_end) state <= S_TAIL;
 172013                     end else if ((wdone || chunk_end) && j >= 4'd7) begin
                                // K-tile end: advance kernel position, rewind cursor to chunk start
 172013                         j <= 4'd0;
 172013                         wptr <= wptr + 13'd8;
 172013                         oy <= c_oy; ox <= c_ox; roy <= c_roy; pixb <= c_pixb; dptr <= c_dptr;
 172013                         macc <= 10'd0; wdone <= 1'b0;
 035408                         if (!cg_last) begin
 136605                             cg <= cg + 9'd1;
                                    // v2.0 act_kt_mod: the zero-point correction K-tiles re-read the same words
 136605                             koff <= (d_ktmod != 4'd0 && cg + 9'd1 == {5'd0, d_ktmod}) ? koff_init : koff + 11'd1;
 035408                         end else begin
 035408                             cg <= 9'd0;
 007856                             if (kx != kmax) begin
 027552                                 kx <= kx + 3'd1; koff <= koff + kx_step;
 007856                             end else begin
 007856                                 kx <= 3'd0; ky <= ky + 3'd1;
 007856                                 koff <= koff + ky_step;
                                    end
                                end
                            end
                        end
 583770                 S_TAIL: begin
 020130                     if (wr_last) begin
 020130                         c_first <= 1'b0;
 020130                         j <= 4'd0;
 000005                         if (!n_last) begin
 000005                             c_oy <= n_oy; c_ox <= n_ox; c_roy <= n_roy; c_pixb <= n_pixb; c_dptr <= n_dptr;
 000005                             wptr <= wnt;
 000005                             state <= S_PRO;
 003899                         end else if (nt != ntn - 1'b1) begin
 016226                             nt <= nt + 1'b1;
 016226                             pnt <= pnt + PSTEP;
 016226                             wnt <= wptr;
 016226                             c_oy <= 8'd0; c_ox <= 8'd0; c_roy <= 11'd0; c_pixb <= 11'd0;
 016226                             c_dptr <= nt_w1 + d_doff;
 016226                             state <= S_PRO;
                                end
                            end
                        end
 180864                 S_POOL: begin
 180864                     pd <= pd + 2'd1;
 045216                     if (pd == 2'd3) begin
 045216                         dptr <= dptr + 11'd1;
 015112                         if (!cg_last) begin
 015112                             cg <= cg + 9'd1;
 030104                         end else begin
 030104                             cg <= 9'd0;
 002775                             if (!last_ox) begin
 027329                                 ox <= ox + 8'd1; pixb <= pixb + {1'b0, cgi, 1'b0};
 002775                             end else begin
 002775                                 ox <= 8'd0; pixb <= 11'd0;
 002775                                 oy <= oy + 8'd1; roy <= roy + {wc[9:0], 1'b0};
                                    end
                                end
 000340                         if (pool_final) state <= S_PTAIL;
                            end
                        end
 467934                 S_ADD: begin
 467934                     pd[0] <= !pd[0];
 233967                     if (pd[0]) begin
 233967                         pixb <= pixb + 11'd1;
 233967                         dptr <= dptr + 11'd1;
 047221                         if (!cg_last) begin
 186746                             cg <= cg + 9'd1;
 047221                         end else begin
 047221                             cg <= 9'd0;
 013486                             if (!last_ox) ox <= ox + 8'd1;
 033735                             else begin ox <= 8'd0; oy <= oy + 8'd1; end
                                end
 002169                         if (pool_final) state <= S_PTAIL;
                            end
                        end
                        // ---------------- v2.0 VPU layers
 093566                 S_LUT: begin
 093566                     pixb <= pixb + 11'd1;
 093566                     dptr <= dptr + 11'd1;
 026832                     if (!cg_last) cg <= cg + 9'd1;
 026832                     else begin
 026832                         cg <= 9'd0;
 005448                         if (!last_ox) ox <= ox + 8'd1;
 021384                         else begin ox <= 8'd0; oy <= oy + 8'd1; end
                            end
 001386                     if (cg_last && last_pix) state <= S_PTAIL;
                        end
 001045                 S_MPRO: state <= S_MEAN;
 114456                 S_MEAN: begin
 019416                     if (!mean_axis) begin       // per row: cg inner (the row's words), rows outer (W = 1)
 095040                         pixb <= pixb + 11'd1;
 015840                         if (!cg_last) cg <= cg + 9'd1;
 015840                         else begin
 015840                             cg <= 9'd0; dptr <= dptr + 11'd1;
 015840                             oy <= oy + 8'd1;
                                end
 000990                         if (cg_last && last_oy) state <= S_PTAIL;
 019416                     end else begin              // per channel group: pixels (H x W) inner
 001234                         if (!last_pix) begin
 018182                             ox <= ox_s; oy <= oy_s; roy <= roy + {2'd0, cgi};
 001234                         end else begin
 001234                             ox <= 8'd0; oy <= 8'd0; roy <= 11'd0; cg <= cg + 9'd1;
                                end
 000055                         if (last_pix && cg_last) state <= S_PTAIL;
                            end
                        end
 000218                 S_SMPRO: begin nwords <= nw_full[10:0]; state <= S_SM1; end
 013952                 S_SM1: begin
 006976                     if (sm_wlast) begin cg <= 9'd0; state <= S_SMW1; end
 006976                     else cg <= cg + 9'd1;
                        end
 006976                 S_SMW1: state <= S_SM2;
 013952                 S_SM2: begin
 006976                     if (sm_wlast) begin cg <= 9'd0; wcnt <= 5'd0; state <= S_SMW2; end
 006976                     else cg <= cg + 9'd1;
                        end
 216256                 S_SMW2: begin
                            // pass-2 last issue c2: the sum is final at c2+7 (reciprocal start), recip valid at c2+30;
                            // pass-2 last issue c2: the reciprocal starts at c2+8 and is valid at c2+38; the output pass
                            // uses it at issue+6, so its first issue is c2+32 (31 wait cycles)
 216256                     wcnt <= wcnt + 5'd1;
 006976                     if (wcnt == 5'd30) begin j <= 4'd0; state <= S_SM3; end
                        end
 111616                 S_SM3: begin
 111616                     j <= j + 4'd1;
 013952                     if (j[2:0] == 3'd7) begin
 013952                         j <= 4'd0;
 006976                         if (sm_wlast) begin
 006976                             cg <= 9'd0;
 006976                             pixb <= pixb + {7'd0, d_segw};
 006976                             state <= sm_seglast ? S_PTAIL : S_SM1;
 006976                         end else cg <= cg + 9'd1;
                            end
                        end
 000872                 S_WPRO: begin j <= 4'd0; rp <= 11'd0; state <= S_WRD; end
 041856                 S_WRD: begin
 041856                     j <= j + 4'd1;
 041856                     rp <= rp + {2'd0, pstr};
 005232                     if (j == 4'd7) begin j <= 4'd0; state <= S_WWT; end
                        end
 010464                 S_WWT: begin
 010464                     j <= j + 4'd1;
 005232                     if (j == 4'd1) begin j <= 4'd0; state <= S_WWR; end
                        end
 041856                 S_WWR: begin
 041856                     j <= j + 4'd1;
 005232                     if (j == 4'd7) begin
 005232                         j <= 4'd0; rp <= 11'd0;
 005232                         wptr <= wptr + 13'd8;
 005232                         tbk <= tbk + {pstr[7:0], 3'd0};
 002164                         if (ktc == wkt - 8'd1) begin ktc <= 8'd0; state <= S_WCT; end
 003068                         else begin ktc <= ktc + 8'd1; state <= S_WRD; end
                            end
                        end
 041856                 S_WCT: begin
 041856                     wptr <= wptr + 13'd1;
 041856                     j <= j + 4'd1;
 005232                     if (j == 4'd7) begin
 005232                         j <= 4'd0;
 002164                         if (ktc == wkt - 8'd1) begin ktc <= 8'd0; state <= S_WPS; end
 003068                         else ktc <= ktc + 8'd1;
                            end
                        end
 017312                 S_WPS: begin
 017312                     j <= j + 4'd1;
 002164                     if (j == 4'd7) begin
 002164                         j <= 4'd0;
 002164                         nt <= nt + 1'b1; pnt <= pnt + 11'd8;
 002164                         tbk <= 11'd0; tbn <= tbn + {pstr[7:0], 3'd0}; rp <= 11'd0;
 002164                         state <= S_WRD;
                            end
                        end
 060101                 S_PTAIL: ;
 003137                 S_RES: begin
 000143                     if (res_done) state <= S_DONE;
                        end
 000962                 S_DONE: begin
 000962                     img_count <= img_count + 32'd1;
 000417                     if (run_mode && run) state <= S_F0A;
 000417                     else begin
 000417                         state <= S_IDLE;
 000417                         run_mode <= 1'b0;
                            end
                        end
%000000                 default: state <= S_IDLE;
                    endcase
        
                    // common layer-end transition
 012272             if (layer_end) begin
 000971                 if ({1'b0, l} == nl - 11'd1) begin
 000149                     if (d_dst == 2'd2) begin
 000149                         state <= S_RES;
 000149                         res_go <= 1'b1;
 000822                     end else begin
 000822                         state <= S_DONE;
                            end
 011301                 end else begin
 011301                     l <= l + 10'd1;
 011301                     state <= S_LF0;
                        end
                    end
                end
            end
        
            assign res_start = res_go;
        
            genvar g;
            generate
                for (g = 0; g < 16; g = g + 1) begin : g_pl
                    assign perf_layer[g*32 +: 32] = pl[g];
                end
            endgenerate
        endmodule
        
