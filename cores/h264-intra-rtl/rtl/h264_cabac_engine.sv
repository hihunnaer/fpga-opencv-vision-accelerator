// h264_cabac_engine.sv -- CABAC context store + binary arithmetic encoder (ITU-T H.264 9.3.1.1, 9.3.4).
//
// Bins in (valid/ready, 1 per clock): kind 0 = decision (ctxIdx 0..275), 1 = bypass, 2 = terminate.
// Commands out (valid/ready): <= 32 bits for h264_bit_packer.
//
// Pipeline (no internal stall once a bin is accepted):
//   S0  bin accepted, context RAM read address = ctxIdx
//   S1  context (pStateIdx, valMPS) from the RAM, or from the last write when that write happened at
//       the same clock edge as the read (distance 2); rLPS row (4 x 8 bit) of the state
//   S2  range / low update and renormalisation (the only loop: range[7:6] -> 4:1 rLPS mux -> subtract
//       -> leading-zero shift); next state written to the RAM; a decision on the same context in S1 is
//       forwarded the new state and its rLPS row (precomputed from the current state: off the loop)
//   S3  the PutBit events of the cycle's RenormE steps (unrolled) summarised as one output record
//       {b0 (dropped for the first bit of the engine, firstBitFlag), run = bitsOutstanding copies of !b0,
//       tail <= 7 bits}; bitsOutstanding / firstBitFlag live here (golden/cabac_hw_model.py)
//   FIFO (8 records) -> expander -> commands; a record longer than 32 bits is split.
// EncodeFlush (terminate with binVal 1) takes S2 twice: renorm with range 2, then
// PutBit((low >> 9) & 1) + 2 raw bits.  After it no bin is accepted until init_go / eng_reinit.
// Slice initialisation (init_go): 276 contexts from the (m, n) ROM and SliceQPY (9.3.1.1), ~280 cycles.
module h264_cabac_engine #(
    parameter int OSW = 32,     // bitsOutstanding counter width (bound: docs/design-decisions.md §16)
    parameter int CTX_AW = 9    // context RAM address bits (ctxIdx 0..275); the formal harness uses 1
) (
    input  logic        clk,
    input  logic        rst_n,
    input  logic        init_go,
    input  logic [5:0]  init_qp,
    input  logic [1:0]  init_tab,       // 0..2: cabac_init_idc of a P slice, 3: I slice
    input  logic        eng_reinit,     // arithmetic engine only (after I_PCM samples), 9.3.1.2
    input  logic        b_valid,
    output logic        b_ready,
    input  logic [1:0]  b_kind,
    input  logic [8:0]  b_ctx,
    input  logic        b_val,
    output logic        o_valid,
    input  logic        o_ready,
    output logic [5:0]  o_len,
    output logic [31:0] o_bits,
    output logic        idle,
    output logic [31:0] bin_cnt,
    output logic        os_ovf          // sticky: bitsOutstanding would exceed 2^OSW - 1 (impossible, see §16)
`ifdef FORMAL
    ,                                   // tb/formal/fv_cabac_engine.sv: start from an arbitrary engine state
    input  logic        f_set,
    input  logic [9:0]  f_low,
    input  logic [8:0]  f_range,
    input  logic [OSW-1:0] f_os,
    input  logic        f_first,
    input  logic        f_cwe,
    input  logic [8:0]  f_cwa,
    input  logic [6:0]  f_cwd
`endif
);
    `include "h264_cabac_tables.svh"
    localparam logic [1:0] K_DEC = 2'd0, K_TERM = 2'd2;    // kinds: 0 decision, 1 bypass, 2 terminate

    // ------------------------------------------------------------------ init ROM / context RAM
`ifndef FORMAL
    logic [15:0] rom [0:2047];
    initial begin
        for (int i = 0; i < 2048; i++) rom[i] = 16'h0000;
        `include "h264_cabac_init_rom.svh"
    end
`endif
    logic [6:0]  cmem [0:(1<<CTX_AW)-1]; // {valMPS, pStateIdx}
    logic        cwe;
    logic [8:0]  cwa;
    logic [6:0]  cwd, cq;

    logic        ibusy, iv1, iv2;
    logic [8:0]  ic, ic1, ic2;
    logic [15:0] rom_q;
    logic [5:0]  iqp;
    logic [1:0]  itab;
    logic signed [15:0] iprod;
    logic signed [7:0]  in2;
    always_ff @(posedge clk) begin
        if (!rst_n) begin
            ibusy <= 1'b0; iv1 <= 1'b0; iv2 <= 1'b0; ic <= '0;
        end else begin
            if (init_go) begin
                ibusy <= 1'b1; ic <= '0; iqp <= init_qp; itab <= init_tab;
            end else if (ibusy) begin
                ic <= ic + 9'd1;
                if (ic == 9'd275) ibusy <= 1'b0;
            end
            iv1 <= ibusy && !init_go;
            iv2 <= iv1;
        end
`ifndef FORMAL
        rom_q <= rom[{itab, ic}];
`else
        rom_q <= 16'd0;                 // the harness preloads contexts directly (f_cwe)
`endif
        ic1 <= ic;
        iprod <= 16'($signed(rom_q[15:8]) * $signed({1'b0, iqp}));
        in2 <= $signed(rom_q[7:0]);
        ic2 <= ic1;
    end
    // preCtxState = Clip3(1, 126, ((m * Clip3(0, 51, SliceQPY)) >> 4) + n)
    logic [6:0] init_d;
    always_comb begin
        logic signed [15:0] t;
        logic [6:0] pre;
        t = (iprod >>> 4) + 16'(in2);
        pre = (t < 16'sd1) ? 7'd1 : ((t > 16'sd126) ? 7'd126 : 7'(t));
        init_d = (pre <= 7'd63) ? {1'b0, 6'(7'd63 - pre)} : {1'b1, 6'(pre - 7'd64)};
    end

    // ------------------------------------------------------------------ S0 / S1
    logic        blk;               // terminate 1 accepted: wait for re-initialisation
    logic        afull;
    assign b_ready = !ibusy && !iv1 && !iv2 && !blk && !afull && !init_go && !eng_reinit;
    logic        acc;
    assign acc = b_valid && b_ready;
    logic        v1, x1;
    logic [1:0]  k1;
    logic [8:0]  c1;
    always_ff @(posedge clk) cq <= cmem[b_ctx[CTX_AW-1:0]];
    always_ff @(posedge clk) begin
        if (cwe) cmem[cwa[CTX_AW-1:0]] <= cwd;
    end
    // last context write (distance-2 forwarding)
    logic        wr_v;
    logic [8:0]  wr_c;
    logic [6:0]  wr_d;
    logic [6:0]  s1_ctx;
    assign s1_ctx = (wr_v && wr_c == c1) ? wr_d : cq;

    // ------------------------------------------------------------------ S2
    logic        v2, x2, fl2;
    logic [1:0]  k2;
    logic [8:0]  c2;
    logic [5:0]  st2;
    logic        mps2;
    logic [31:0] row2;
    logic [8:0]  range;
    logic [9:0]  low;
    // next context state of the S2 decision (forwarding / RAM write)
    logic        lps2;
    logic [5:0]  nst2;
    logic        nmps2;
    logic [31:0] nrow2;
    assign lps2  = (x2 != mps2);
    assign nst2  = lps2 ? trans_lps(st2) : trans_mps(st2);
    assign nmps2 = (lps2 && st2 == 6'd0) ? !mps2 : mps2;
    assign nrow2 = lps2 ? rlps_row_lps(st2) : rlps_row_mps(st2);

    `include "h264_cabac_arith.svh"
    logic [10:0] lo_c;          // value whose RenormE events S3 derives (bypass: 11-bit 2*low + bin*range)
    logic [2:0]  s_c;
    logic [1:0]  mode_c;        // 0: s RenormE steps on lo_c[9:0], 1: bypass step, 2: flush tail
    logic [8:0]  range_n;
    logic [9:0]  low_n;
    always_comb begin
        lo_c = {1'b0, low}; s_c = '0; mode_c = 2'd0; range_n = range; low_n = low;
        if (fl2) mode_c = 2'd2;                 // PutBit(low[9]), raw low[8], raw 1
        else if (v2) {range_n, low_n, lo_c, s_c, mode_c} = cabac_s2(range, low, row2, lps2, k2, x2);
    end

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            v1 <= 1'b0; v2 <= 1'b0; fl2 <= 1'b0; blk <= 1'b0; wr_v <= 1'b0;
            range <= 9'd510; low <= '0; bin_cnt <= '0;
        end else begin
            // S0 -> S1
            v1 <= acc; k1 <= b_kind; c1 <= b_ctx; x1 <= b_val;
            if (acc) bin_cnt <= bin_cnt + 32'd1;
            if (acc && b_kind == K_TERM && b_val) blk <= 1'b1;
            // S1 -> S2 (with distance-1 forwarding from the decision in S2)
            v2 <= v1; k2 <= k1; c2 <= c1; x2 <= x1;
            if (v2 && k2 == K_DEC && v1 && k1 == K_DEC && c2 == c1) begin
                st2 <= nst2; mps2 <= nmps2; row2 <= nrow2;
            end else begin
                st2 <= s1_ctx[5:0]; mps2 <= s1_ctx[6]; row2 <= rlps_row(s1_ctx[5:0]);
            end
            // S2
            fl2 <= v2 && k2 == K_TERM && x2;
            if (v2 || fl2) begin range <= range_n; low <= low_n; end
            if (v2 && k2 == K_DEC) begin wr_v <= 1'b1; wr_c <= c2; wr_d <= {nmps2, nst2}; end
            if (init_go || eng_reinit) begin
                range <= 9'd510; low <= '0; blk <= 1'b0;
            end
            if (init_go) begin bin_cnt <= '0; wr_v <= 1'b0; end
`ifdef FORMAL
            if (f_set) begin range <= f_range; low <= f_low; end
`endif
        end
    end
    // context RAM write: initialisation or the S2 decision
    always_comb begin
        if (iv2) begin cwe = 1'b1; cwa = ic2; cwd = init_d; end
        else begin cwe = v2 && k2 == K_DEC; cwa = c2; cwd = {nmps2, nst2}; end
`ifdef FORMAL
        if (f_cwe) begin cwe = 1'b1; cwa = f_cwa; cwd = f_cwd; end
`endif
    end

    // ------------------------------------------------------------------ S3: output records
    logic        v3;
    logic [1:0]  mode3;
    logic [10:0] lo3;
    logic [2:0]  s3;
    always_ff @(posedge clk) begin
        v3 <= rst_n && (fl2 || (v2 && !(k2 == K_TERM && !x2 && s_c == 3'd0) && !(k2 == K_DEC && s_c == 3'd0)));
        mode3 <= mode_c; lo3 <= (fl2 ? {1'b0, low} : lo_c); s3 <= s_c;
    end
    // PutBit events of the cycle (S3): first bit b0, outstanding increments before the first PutBit
    // (r_pre; all of them if there is none) and after the last one (r_post), tail bits
    logic        r_hp, r_b0;
    logic [2:0]  r_pre, r_post;
    logic [2:0]  r_tl;
    logic [6:0]  r_tail;
    // two stages (timing): step events registered, then the summary (cabac_ev = cabac_sum o cabac_evs)
    logic        v3b;
    logic [22:0] evs3;
    always_ff @(posedge clk) begin
        v3b  <= rst_n && v3;
        evs3 <= cabac_evs(lo3, s3, mode3);
    end
    assign {r_hp, r_b0, r_pre, r_post, r_tl, r_tail} = cabac_sum(evs3);
    // S4 .. output: bitsOutstanding, record FIFO, expander (h264_cabac_out)
    logic out_busy;
    h264_cabac_out #(.OSW(OSW)) u_out (
        .clk(clk), .rst_n(rst_n), .in_v(v3b), .in_hp(r_hp), .in_b0(r_b0), .in_pre(r_pre), .in_post(r_post),
        .in_tl(r_tl), .in_tail(r_tail), .reinit(init_go || eng_reinit),
        .o_valid(o_valid), .o_ready(o_ready), .o_len(o_len), .o_bits(o_bits), .afull(afull), .busy(out_busy),
        .os_ovf(os_ovf)
`ifdef FORMAL
        , .f_set(f_set), .f_os(f_os), .f_first(f_first)
`endif
    );

    assign idle = !ibusy && !iv1 && !iv2 && !init_go && !v1 && !v2 && !fl2 && !v3 && !v3b && !out_busy;
endmodule
