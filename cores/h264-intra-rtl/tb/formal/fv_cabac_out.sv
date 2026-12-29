// Formal check (v2.0, G5 part B): h264_cabac_out (bitsOutstanding / firstBitFlag accumulation, record
// FIFO, expander splitting into <= 32-bit commands, output register) against the meaning of the event
// summaries (PutBit of 9.3.4.2):
//   hp: write b0 unless firstBitFlag, then (os + pre) copies of !b0, then the tail bits; os := post,
//       firstBitFlag := 0.            !hp: os := os + pre.      reinit: os := 0, firstBitFlag := 1.
// Bounded model check from an ARBITRARY start (bitsOutstanding < 2^OSW - 2^7, any firstBitFlag) with
// any summaries (pre / post / tail length <= 7) on any cycle the engine's protocol allows (a summary
// only while the FIFO had room 4 cycles earlier, at most one per cycle; reinit only when idle) and any
// o_ready back-pressure.  K = arbitrary output bit position:
//   B1  the bit at K of the command stream == the bit at K of the reference stream
//   B2  idle -> the same number of bits
//   B3  no bitsOutstanding overflow, no FIFO overflow
module fv_cabac_out #(parameter int OSW = 10) (input logic clk);
    (* anyseq *)   logic        in_v, in_hp, in_b0, reinit, o_ready;
    (* anyseq *)   logic [2:0]  in_pre, in_post, in_tl;
    (* anyseq *)   logic [6:0]  in_tail;
    (* anyconst *) logic [OSW-1:0] f_os;
    (* anyconst *) logic        f_first;
    (* anyconst *) logic [OSW+5:0] K;

    logic [1:0] tcyc = 2'd0;            // 0: reset, 1: preload, 2..: run
    always @(posedge clk) if (tcyc != 2'd2) tcyc <= tcyc + 2'd1;
    wire rst_n = (tcyc != 2'd0);
    wire run   = (tcyc == 2'd2);

    logic        o_valid, afull, busy, os_ovf;
    logic [5:0]  o_len;
    logic [31:0] o_bits;
    // protocol of h264_cabac_engine: a bin is accepted only while !afull; its summary reaches in_v 4 cycles
    // later (S1, S2, S3, S3b; EncodeFlush: a second summary 5 cycles later)
    logic [4:0] room;                   // room[i] = !afull i+1 cycles ago
    // before the run the FIFO is empty: bins accepted then are allowed to arrive from the first cycle on
    always @(posedge clk) room <= run ? {room[3:0], !afull} : 5'b11111;
    always @(*) begin
        assume (f_os < {{(OSW-7){1'b1}}, 7'd0});
        assume ((in_tail >> in_tl) == 7'd0);        // tail < 2^tl: proved for cabac_ev by fv_cabac_arith (P5)
        if (!run) assume (!in_v && !reinit);
        if (in_v) assume (room[3] || room[4]);
        if (reinit) assume (!busy && !in_v);
    end

    h264_cabac_out #(.OSW(OSW)) dut (
        .clk(clk), .rst_n(rst_n), .in_v(in_v), .in_hp(in_hp), .in_b0(in_b0), .in_pre(in_pre), .in_post(in_post),
        .in_tl(in_tl), .in_tail(in_tail), .reinit(reinit),
        .o_valid(o_valid), .o_ready(o_ready), .o_len(o_len), .o_bits(o_bits), .afull(afull), .busy(busy),
        .os_ovf(os_ovf), .f_set(tcyc == 2'd1), .f_os(f_os), .f_first(f_first));

    // ------------------------------------------------------------------ reference stream
    logic [OSW-1:0] ros;
    logic        rfirst;
    logic [OSW+5:0] rcnt;
    logic        rkv, rkb;
    always @(posedge clk) begin
        logic [OSW+5:0] c, run_n;
        logic        kv, kb, f;
        logic [OSW-1:0] o;
        if (tcyc == 2'd1) begin
            ros <= f_os; rfirst <= f_first; rcnt <= '0; rkv <= 1'b0; rkb <= 1'b0;
        end else if (run) begin
            c = rcnt; kv = rkv; kb = rkb; f = rfirst; o = ros;
            if (reinit) begin o = '0; f = 1'b1; end
            if (in_v) begin
                if (in_hp) begin
                    if (!f) begin if (c == K) begin kv = 1'b1; kb = in_b0; end c = c + 1'b1; end
                    f = 1'b0;
                    run_n = (OSW+6)'(o) + (OSW+6)'(in_pre);
                    if (K >= c && K < c + run_n) begin kv = 1'b1; kb = !in_b0; end
                    c = c + run_n;
                    for (int j = 6; j >= 0; j--)
                        if (3'(j) < in_tl) begin
                            if (c == K) begin kv = 1'b1; kb = in_tail[j]; end
                            c = c + 1'b1;
                        end
                    o = OSW'(in_post);
                end else o = o + OSW'(in_pre);
            end
            ros <= o; rfirst <= f; rcnt <= c; rkv <= kv; rkb <= kb;
        end
    end

    // ------------------------------------------------------------------ command stream
    logic [OSW+5:0] tcnt;
    logic        tkv, tkb;
    always @(posedge clk) begin
        if (!run) begin
            tcnt <= '0; tkv <= 1'b0; tkb <= 1'b0;
        end else if (o_valid && o_ready) begin
            if (K >= tcnt && K < tcnt + (OSW+6)'(o_len)) begin
                tkv <= 1'b1;
                tkb <= o_bits[6'(o_len - 6'd1 - 6'(K - tcnt))];
            end
            tcnt <= tcnt + (OSW+6)'(o_len);
        end
    end

    always @(*) begin
        if (run) begin
            if (rkv && tkv) assert (rkb == tkb);           // B1
            if (!busy && !in_v) assert (tcnt == rcnt);     // B2
            assert (!os_ovf);                              // B3
        end
    end
endmodule
