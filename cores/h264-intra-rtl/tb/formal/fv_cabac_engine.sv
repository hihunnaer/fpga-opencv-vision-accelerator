// Formal harness for h264_cabac_engine (v2.0, G5): bounded equivalence of the RTL arithmetic encoder
// with a reference model of the standard's bit-serial encoder (9.3.4.2 EncodeDecision / RenormE /
// PutBit with bitsOutstanding / EncodeBypass / EncodeTerminate / EncodeFlush).
//
// Start state (cycle 1, FORMAL preload port): ANY codIRange in [256, 510] and codILow with
// codILow + codIRange <= 1024 (the encoder invariant, docs/design-decisions.md §16), ANY bitsOutstanding
// (< 2^OSW - 2^10), ANY firstBitFlag and two contexts (ctxIdx 0 and 1) with ANY pStateIdx <= 62 / valMPS;
// the reference model starts from the same state.  Then any sequence of bins (decision on ctx 0 / 1,
// bypass, terminate 0 / 1) with any valid / gaps and any o_ready back-pressure.
// The reference processes each bin when the RTL accepts it.  K is an arbitrary (anyconst) position of
// the output bit stream; the reference records the bit it writes at K, the harness records the bit
// the RTL command stream carries at K:
//   A1  both have produced bit K -> the bits are equal
//   A2  the engine is idle -> both have produced the same number of bits
//   A3  no bitsOutstanding overflow
// Because K and the start state are arbitrary, a pass covers every bit of every bin sequence within
// the bound from every state satisfying the invariant.
// PutBit(B) of the standard (firstBitFlag, bitsOutstanding) on the bit counter c / bit K
`define PUT(B) begin \
    if (f) f = 1'b0; \
    else begin if (c == K) begin kv = 1'b1; kb = (B); end c = c + 1'b1; end \
    if (o != '0) begin \
        if (K >= c && K < c + (OSW+10)'(o)) begin kv = 1'b1; kb = !(B); end \
        c = c + (OSW+10)'(o); o = '0; \
    end \
end
// WriteBits of EncodeFlush (no bitsOutstanding)
`define RAW(B) begin if (c == K) begin kv = 1'b1; kb = (B); end c = c + 1'b1; end
// one RenormE iteration
`define RENORM_STEP \
    if (l >= 10'd512) begin `PUT(1'b1) l = l - 10'd512; end \
    else if (l < 10'd256) begin `PUT(1'b0) end \
    else begin l = l - 10'd256; o = o + 1'b1; end \
    r = r << 1; l = l << 1;

module fv_cabac_engine #(parameter int OSW = 12) (input logic clk);
    `include "h264_cabac_tables.svh"
    (* anyseq *)   logic        b_valid, b_val, o_ready;
    (* anyseq *)   logic [1:0]  b_kind;
    (* anyseq *)   logic        b_c;            // ctxIdx 0 / 1
    (* anyconst *) logic [9:0]  f_low;
    (* anyconst *) logic [8:0]  f_range;
    (* anyconst *) logic [OSW-1:0] f_os;
    (* anyconst *) logic        f_first;
    (* anyconst *) logic [6:0]  f_c0, f_c1;
    (* anyconst *) logic [OSW+9:0] K;

    logic [1:0] tcyc = 2'd0;            // 0: reset, 1: preload state + ctx 0, 2: preload ctx 1, 3: run
    always @(posedge clk) if (tcyc != 2'd3) tcyc <= tcyc + 2'd1;
    wire rst_n = (tcyc != 2'd0);
    wire run   = (tcyc == 2'd3);

    always @(*) begin
        assume (f_range >= 9'd256 && f_range <= 9'd510);
        assume ({1'b0, f_low} + {2'b00, f_range} <= 11'd1024);
        assume (f_os < {{(OSW-10){1'b1}}, 10'd0});
        assume (f_c0[5:0] <= 6'd62 && f_c1[5:0] <= 6'd62);
        assume (b_kind != 2'd3);
        if (!run) assume (!b_valid);
    end

    logic b_ready, o_valid, idle, os_ovf;
    logic [5:0]  o_len;
    logic [31:0] o_bits, bin_cnt;
    h264_cabac_engine #(.OSW(OSW), .CTX_AW(1)) dut (
        .clk(clk), .rst_n(rst_n), .init_go(1'b0), .init_qp(6'd0), .init_tab(2'd0), .eng_reinit(1'b0),
        .b_valid(b_valid), .b_ready(b_ready), .b_kind(b_kind), .b_ctx({8'd0, b_c}), .b_val(b_val),
        .o_valid(o_valid), .o_ready(o_ready), .o_len(o_len), .o_bits(o_bits), .idle(idle), .bin_cnt(bin_cnt),
        .os_ovf(os_ovf),
        .f_set(tcyc == 2'd1), .f_low(f_low), .f_range(f_range), .f_os(f_os), .f_first(f_first),
        .f_cwe(tcyc == 2'd1 || tcyc == 2'd2), .f_cwa(tcyc == 2'd1 ? 9'd0 : 9'd1), .f_cwd(tcyc == 2'd1 ? f_c0 : f_c1));

    // ------------------------------------------------------------------ reference model
    logic [9:0]  rlow;
    logic [8:0]  rrange;
    logic [OSW-1:0] ros;
    logic        rfirst;
    logic [5:0]  rst0, rst1;
    logic        rm0, rm1;
    logic [OSW+9:0] rcnt;               // bits written by the reference
    logic        rkv, rkb;              // bit K written / its value
    wire acc = run && b_valid && b_ready;

    always @(posedge clk) begin
        logic [9:0]  l;
        logic [8:0]  r;
        logic [OSW-1:0] o;
        logic        f, kv, kb;
        logic [OSW+9:0] c;
        logic [5:0]  st;
        logic        mps;
        logic [7:0]  rl;
        logic [10:0] lb;
        logic [31:0] row;
        if (tcyc == 2'd1) begin
            rlow <= f_low; rrange <= f_range; ros <= f_os; rfirst <= f_first;
            rst0 <= f_c0[5:0]; rm0 <= f_c0[6]; rst1 <= f_c1[5:0]; rm1 <= f_c1[6];
            rcnt <= '0; rkv <= 1'b0; rkb <= 1'b0;
        end else if (acc) begin
            l = rlow; r = rrange; o = ros; f = rfirst; c = rcnt; kv = rkv; kb = rkb;
            st = b_c ? rst1 : rst0; mps = b_c ? rm1 : rm0;
            case (b_kind)
                2'd0: begin                                        // EncodeDecision
                    row = rlps_row(st);
                    rl = row[r[7:6]*8 +: 8];
                    r = r - 9'(rl);
                    if (b_val != mps) begin
                        l = l + 10'(r); r = 9'(rl);
                        if (st == 6'd0) mps = !mps;
                        st = trans_lps(st);
                    end else st = trans_mps(st);
                    for (int i = 0; i < 7; i++) if (r < 9'd256) begin `RENORM_STEP end
                end
                2'd1: begin                                        // EncodeBypass
                    lb = {l, 1'b0} + (b_val ? {2'b00, r} : 11'd0);
                    if (lb >= 11'd1024) begin `PUT(1'b1) lb = lb - 11'd1024; end
                    else if (lb < 11'd512) begin `PUT(1'b0) end
                    else begin lb = lb - 11'd512; o = o + 1'b1; end
                    l = lb[9:0];
                end
                default: begin                                     // EncodeTerminate
                    r = r - 9'd2;
                    if (b_val) begin
                        l = l + 10'(r);
                        r = 9'd2;                                  // EncodeFlush
                        for (int i = 0; i < 7; i++) if (r < 9'd256) begin `RENORM_STEP end
                        `PUT(l[9])
                        `RAW(l[8])
                        `RAW(1'b1)
                    end else
                        for (int i = 0; i < 1; i++) if (r < 9'd256) begin `RENORM_STEP end
                end
            endcase
            rlow <= l; rrange <= r; ros <= o; rfirst <= f; rcnt <= c; rkv <= kv; rkb <= kb;
            if (b_kind == 2'd0) begin
                if (b_c) begin rst1 <= st; rm1 <= mps; end else begin rst0 <= st; rm0 <= mps; end
            end
        end
    end

    // ------------------------------------------------------------------ RTL output stream
    logic [OSW+9:0] tcnt;
    logic        tkv, tkb;
    always @(posedge clk) begin
        if (tcyc != 2'd3) begin
            tcnt <= '0; tkv <= 1'b0; tkb <= 1'b0;
        end else if (o_valid && o_ready) begin
            if (K >= tcnt && K < tcnt + (OSW+10)'(o_len)) begin
                tkv <= 1'b1;
                tkb <= o_bits[6'(o_len - 6'd1 - 6'(K - tcnt))];
            end
            tcnt <= tcnt + (OSW+10)'(o_len);
        end
    end

    always @(*) begin
        if (run) begin
            if (rkv && tkv) assert (rkb == tkb);                   // A1
            if (idle) assert (tcnt == rcnt);                       // A2
            assert (!os_ovf);                                      // A3
        end
    end
endmodule
