// h264_cabac_arith.svh -- combinational per-bin datapath of h264_cabac_engine (included there and in
// the formal check tb/formal/fv_cabac_arith.sv, which proves it against the standard's bit-serial
// encoder for every state satisfying the invariant codILow + codIRange <= 1024, 256 <= codIRange <= 510).

// low after s RenormE steps (the PutBit / bitsOutstanding events are derived by cabac_ev)
function automatic [9:0] renorm_low(input logic [9:0] l0, input logic [2:0] s);
    logic [9:0] l;
    begin
        l = l0;
        for (int i = 0; i < 7; i++)
            if (3'(i) < s) begin
                if (l[9]) l[9] = 1'b0;
                else if (l[8]) l[8] = 1'b0;
                l = {l[8:0], 1'b0};
            end
        renorm_low = l;
    end
endfunction

// S2: one bin.  kind 0 decision (row = rLPS row of the context state, lps = binVal != valMPS),
// 1 bypass, 2 terminate (val 1: first cycle of EncodeFlush).
// returns {range_n[8:0], low_n[9:0], lo_c[10:0], s_c[2:0], mode_c[1:0]}: lo_c / s_c / mode_c describe the
// RenormE events for cabac_ev (mode 0: s_c steps on lo_c[9:0], 1: one bypass step on lo_c[10:9]).
function automatic [34:0] cabac_s2(input logic [8:0] rg, input logic [9:0] lw, input logic [31:0] row,
                                   input logic lps, input logic [1:0] kind, input logic val);
    logic [7:0]  rl;
    logic [8:0]  rm, r, range_n;
    logic [9:0]  lo, low_n;
    logic [10:0] lo_c;
    logic [2:0]  s_c;
    logic [1:0]  mode_c;
    begin
        rl = '0; rm = '0; r = rg; lo = lw;
        lo_c = {1'b0, lw}; s_c = '0; mode_c = 2'd0; range_n = rg; low_n = lw;
        case (kind)
            2'd0: begin
                rl = row[rg[7:6]*8 +: 8];
                rm = rg - 9'(rl);
                r  = lps ? 9'(rl) : rm;
                lo = lps ? lw + 10'(rm) : lw;
                if (r[8])      s_c = 3'd0;
                else if (r[7]) s_c = 3'd1;
                else if (r[6]) s_c = 3'd2;
                else if (r[5]) s_c = 3'd3;
                else if (r[4]) s_c = 3'd4;
                else if (r[3]) s_c = 3'd5;
                else           s_c = 3'd6;      // rLPS >= 6
                range_n = r << s_c;
                lo_c = {1'b0, lo};
                low_n = renorm_low(lo, s_c);
            end
            2'd1: begin
                lo_c = {lw, 1'b0} + (val ? {2'b00, rg} : 11'd0);
                mode_c = 2'd1;
                low_n = {(!lo_c[10] && lo_c[9]) ? 1'b0 : lo_c[9], lo_c[8:0]};
            end
            default: begin
                r = rg - 9'd2;
                if (val) begin
                    lo = lw + 10'(r);
                    s_c = 3'd7;                 // EncodeFlush: range = 2, RenormE: 7 steps
                    range_n = 9'd256;
                end else begin
                    s_c = r[8] ? 3'd0 : 3'd1;
                    range_n = r << s_c;
                end
                lo_c = {1'b0, lo};
                low_n = renorm_low(lo, s_c);
            end
        endcase
        cabac_s2 = {range_n, low_n, lo_c, s_c, mode_c};
    end
endfunction

// S3: the PutBit / bitsOutstanding events of one cycle (mode 2: second cycle of EncodeFlush,
// PutBit(low[9]) + raw low[8], 1).  returns {hp, b0, pre[2:0], post[2:0], tl[2:0], tail[6:0]}:
// hp = a PutBit happened, b0 its bit, pre = outstanding increments before the first PutBit (all of
// them if hp = 0), post = increments after the last PutBit, tail = the bits of the later PutBits.
// computed in two pipeline stages (timing): cabac_evs = the events of each step, cabac_sum = summary.
// cabac_evs returns {flush2, raw (low[8]), put[6:0], bit[6:0], inc[6:0]}
function automatic [22:0] cabac_evs(input logic [10:0] lo3, input logic [2:0] s3, input logic [1:0] mode3);
    logic [9:0] l;
    logic [6:0] put, bt, inc;
    begin
        put = '0; bt = '0; inc = '0;
        l = lo3[9:0];
        for (int i = 0; i < 7; i++) begin
            if (mode3 == 2'd0 && 3'(i) < s3) begin
                if (l[9]) begin put[i] = 1'b1; bt[i] = 1'b1; l[9] = 1'b0; end
                else if (!l[8]) begin put[i] = 1'b1; bt[i] = 1'b0; end
                else begin l[8] = 1'b0; inc[i] = 1'b1; end
                l = {l[8:0], 1'b0};
            end else if (mode3 != 2'd0 && i == 0) begin
                if (mode3 == 2'd2) begin put[i] = 1'b1; bt[i] = lo3[9]; end
                else if (lo3[10]) begin put[i] = 1'b1; bt[i] = 1'b1; end
                else if (!lo3[9]) begin put[i] = 1'b1; bt[i] = 1'b0; end
                else inc[i] = 1'b1;
            end
        end
        cabac_evs = {mode3 == 2'd2, lo3[8], put, bt, inc};
    end
endfunction

function automatic [17:0] cabac_sum(input logic [22:0] evs);
    logic [2:0] ol, pre, post, tl;
    logic       hp, b0, fl, raw;
    logic [6:0] tail, put, bt, inc;
    begin
        {fl, raw, put, bt, inc} = evs;
        hp = 1'b0; b0 = 1'b0; pre = '0; post = '0; tl = '0; tail = '0; ol = '0;
        for (int i = 0; i < 7; i++) begin
            if (inc[i]) ol = ol + 3'd1;
            if (put[i]) begin
                if (!hp) begin
                    hp = 1'b1; b0 = bt[i]; pre = ol;
                end else begin
                    tail = (tail << (3'd1 + ol)) | (7'(bt[i]) << ol) | (bt[i] ? 7'd0 : ((7'd1 << ol) - 7'd1));
                    tl = tl + 3'd1 + ol;
                end
                ol = '0;
            end
        end
        if (fl) begin
            tail = {5'd0, raw, 1'b1}; tl = 3'd2;
        end
        if (hp) post = ol;
        else pre = ol;
        cabac_sum = {hp, b0, pre, post, tl, tail};
    end
endfunction

function automatic [17:0] cabac_ev(input logic [10:0] lo3, input logic [2:0] s3, input logic [1:0] mode3);
    cabac_ev = cabac_sum(cabac_evs(lo3, s3, mode3));
endfunction
