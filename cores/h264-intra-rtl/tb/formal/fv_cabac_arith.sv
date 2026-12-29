// Formal check (v2.0, G5 part A): the per-bin datapath of h264_cabac_engine (rtl/h264_cabac_arith.svh:
// cabac_s2 = S2 range/low update + RenormE, cabac_ev = S3 PutBit/bitsOutstanding events; EncodeFlush =
// two cycles) against one step of the standard's bit-serial encoder (9.3.4.2 EncodeDecision / RenormE /
// PutBit / EncodeBypass / EncodeTerminate / EncodeFlush), written independently below.
// Combinational and COMPLETE (no depth): for every codIRange in [256, 510] and codILow with
// codILow + codIRange <= 1024, every pStateIdx <= 62 / valMPS, every bin kind / value, every incoming
// bitsOutstanding 0..7 and firstBitFlag:
//   P1  the bits written (count and values) are the same -- the RTL's event summary is expanded with
//       the meaning h264_cabac_out implements (part B proves that module against the same meaning):
//       hp: b0 unless firstBitFlag, then (os + pre) x !b0, then the tail; os := post; !hp: os := os + pre
//   P2  the new bitsOutstanding / firstBitFlag are the same
//   P3  the new codIRange / codILow are the same (not after EncodeFlush: the engine is re-initialised)
//   P4  the invariant holds again (256 <= codIRange <= 510, codILow + codIRange <= 1024): it is inductive
//   P5  every summary has tail < 2^tl (the contract fv_cabac_out assumes)
// rLPS / transIdx come from the same generated tables as the RTL (checked against FFmpeg / x264 / x265 by G2).

// reference PutBit(B): firstBitFlag, then bitsOutstanding copies of !B (o <= 14 here)
`define REF_PUT(B) begin \
    if (f) f = 1'b0; else begin b = {b[30:0], (B)}; n = n + 6'd1; end \
    for (int j = 0; j < 16; j++) if (o != 6'd0) begin b = {b[30:0], !(B)}; n = n + 6'd1; o = o - 6'd1; end \
end
// reference RenormE iteration
`define REF_RENORM \
    if (l < 10'd256) begin `REF_PUT(1'b0) end \
    else if (l >= 10'd512) begin l = l - 10'd512; `REF_PUT(1'b1) end \
    else begin l = l - 10'd256; o = o + 6'd1; end \
    r = r << 1; l = l << 1;
// meaning of one RTL event summary (what h264_cabac_out writes)
`define REC_EXPAND begin \
    if (hp) begin \
        if (!f) begin b = {b[30:0], b0}; n = n + 6'd1; end \
        f = 1'b0; \
        o = o + 6'(pre); \
        for (int j = 0; j < 16; j++) if (o != 6'd0) begin b = {b[30:0], !b0}; n = n + 6'd1; o = o - 6'd1; end \
        for (int j = 6; j >= 0; j--) if (3'(j) < ntl) begin b = {b[30:0], tail[j]}; n = n + 6'd1; end \
        o = 6'(post); \
    end else o = o + 6'(pre); \
end

module fv_cabac_arith (
    input logic [8:0] rg,
    input logic [9:0] lw,
    input logic [5:0] st,
    input logic       mps,
    input logic [1:0] kind,
    input logic       val,
    input logic [2:0] os0,
    input logic       first0
);
    `include "h264_cabac_tables.svh"
    `include "h264_cabac_arith.svh"

    always @(*) begin
        assume (rg >= 9'd256 && rg <= 9'd510);
        assume ({1'b0, lw} + {2'b00, rg} <= 11'd1024);
        assume (st <= 6'd62);
        assume (kind != 2'd3);
    end

    // ------------------------------------------------------------------ reference: one bit-serial step
    logic [31:0] rbits;                 // written bits, first written at bit rn-1 .. last at bit 0
    logic [5:0]  rn;
    logic [5:0]  ros;
    logic        rfirst;
    logic [8:0]  rr;
    logic [9:0]  rl;
    always @(*) begin
        logic [8:0] r;
        logic [9:0] l;
        logic [10:0] lb;
        logic [5:0] o;
        logic       f;
        logic [31:0] b;
        logic [5:0] n;
        logic [31:0] row;
        logic [7:0] rlps;
        r = rg; l = lw; o = 6'(os0); f = first0; b = '0; n = '0;
        row = rlps_row(st);
        case (kind)
            2'd0: begin
                rlps = row[r[7:6]*8 +: 8];
                r = r - 9'(rlps);
                if (val != mps) begin l = l + 10'(r); r = 9'(rlps); end
                for (int i = 0; i < 7; i++) if (r < 9'd256) begin `REF_RENORM end
            end
            2'd1: begin
                lb = {l, 1'b0} + (val ? {2'b00, r} : 11'd0);
                if (lb >= 11'd1024) begin `REF_PUT(1'b1) lb = lb - 11'd1024; end
                else if (lb < 11'd512) begin `REF_PUT(1'b0) end
                else begin lb = lb - 11'd512; o = o + 6'd1; end
                l = lb[9:0];
            end
            default: begin
                r = r - 9'd2;
                if (val) begin
                    l = l + 10'(r);
                    r = 9'd2;                                  // EncodeFlush
                    for (int i = 0; i < 7; i++) if (r < 9'd256) begin `REF_RENORM end
                    `REF_PUT(l[9])
                    b = {b[30:0], l[8]}; n = n + 6'd1;          // WriteBits(((low >> 7) & 3) | 1, 2)
                    b = {b[30:0], 1'b1}; n = n + 6'd1;
                end else
                    for (int i = 0; i < 1; i++) if (r < 9'd256) begin `REF_RENORM end
            end
        endcase
        rbits = b; rn = n; ros = o; rfirst = f; rr = r; rl = l;
    end

    // ------------------------------------------------------------------ RTL datapath + record meaning
    logic [31:0] tbits;
    logic [5:0]  tn;
    logic [5:0]  tos;
    logic        tfirst;
    logic [8:0]  tr;
    logic [9:0]  tl_;
    logic        tail_ok;
    always @(*) begin
        logic [8:0]  range_n;
        logic [9:0]  low_n;
        logic [10:0] lo_c;
        logic [2:0]  s_c;
        logic [1:0]  mode_c;
        logic        hp, b0;
        logic [2:0]  pre, post, ntl;
        logic [6:0]  tail;
        logic [31:0] b;
        logic [5:0]  n, o;
        logic        f;
        b = '0; n = '0; o = 6'(os0); f = first0;
        {range_n, low_n, lo_c, s_c, mode_c} = cabac_s2(rg, lw, rlps_row(st), val != mps, kind, val);
        {hp, b0, pre, post, ntl, tail} = cabac_ev(lo_c, s_c, mode_c);
        tail_ok = ((tail >> ntl) == 7'd0);
        `REC_EXPAND
        if (kind == 2'd2 && val) begin                      // EncodeFlush, second cycle
            {hp, b0, pre, post, ntl, tail} = cabac_ev({1'b0, low_n}, 3'd0, 2'd2);
            tail_ok = tail_ok && ((tail >> ntl) == 7'd0);
            `REC_EXPAND
        end
        tbits = b; tn = n; tos = o; tfirst = f; tr = range_n; tl_ = low_n;
    end

    always @(*) begin
        assert (tn == rn);                                                    // P1
        assert (tbits == rbits);                                              // P1
        assert (tos == ros && tfirst == rfirst);                              // P2
        assert (tail_ok);                                                     // P5: tail < 2^tl (part B's assumption)
        if (!(kind == 2'd2 && val)) begin
            assert (tr == rr && tl_ == rl);                                   // P3
            assert (tr >= 9'd256 && tr <= 9'd510);                            // P4
            assert ({1'b0, tl_} + {2'b00, tr} <= 11'd1024);                   // P4
        end
    end
endmodule
