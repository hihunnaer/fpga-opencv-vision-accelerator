// h264_cabac_out.sv -- output side of h264_cabac_engine: bitsOutstanding / firstBitFlag, the record
// FIFO and the expander that turns records into <= 32-bit packer commands.
// In: one event summary per S3 cycle (h264_cabac_arith.svh cabac_ev): hp = a PutBit happened, b0 its
// bit, pre = outstanding increments before it (all of them if hp = 0), post = increments after the last
// PutBit, tail (tl bits) = the bits of the later PutBits.  Meaning (9.3.4.2 PutBit):
//   hp: write b0 (dropped once after (re)initialisation: firstBitFlag), then os + pre copies of !b0,
//       then the tail; os := post.     !hp: os := os + pre.
// tb/formal/fv_cabac_out.sv checks this bit stream (symbolic bit position) for arbitrary inputs.
module h264_cabac_out #(
    parameter int OSW = 32
) (
    input  logic        clk,
    input  logic        rst_n,
    input  logic        in_v,
    input  logic        in_hp,
    input  logic        in_b0,
    input  logic [2:0]  in_pre,
    input  logic [2:0]  in_post,
    input  logic [2:0]  in_tl,
    input  logic [6:0]  in_tail,
    input  logic        reinit,         // init_go / eng_reinit: bitsOutstanding = 0, firstBitFlag = 1
    output logic        o_valid,
    input  logic        o_ready,
    output logic [5:0]  o_len,
    output logic [31:0] o_bits,
    output logic        afull,          // < 7 FIFO entries free: stop accepting bins
    output logic        busy,
    output logic        os_ovf
`ifdef FORMAL
    ,
    input  logic        f_set,
    input  logic [OSW-1:0] f_os,
    input  logic        f_first
`endif
);
    localparam int OSW1 = OSW + 1;
    logic [OSW-1:0] os;
    logic        first;
    // S4: bitsOutstanding accumulation (32-bit add off the S3 event logic), record push
    logic        v4, hp4, b04;
    logic [2:0]  pre4, post4, tl4;
    logic [6:0]  tail4;
    always_ff @(posedge clk) begin
        v4 <= rst_n && in_v;
        hp4 <= in_hp; b04 <= in_b0; pre4 <= in_pre; post4 <= in_post; tl4 <= in_tl; tail4 <= in_tail;
    end
    logic        r_sup, r_ovf;
    logic [OSW-1:0] r_run, os_n;
    logic [OSW:0] sum4;
    always_comb begin
        sum4  = {1'b0, os} + OSW1'(pre4);
        r_ovf = sum4[OSW];
        r_run = sum4[OSW-1:0];
        r_sup = first;
        os_n  = hp4 ? OSW'(post4) : sum4[OSW-1:0];
    end

    // ------------------------------------------------------------------ record FIFO
    localparam int RW = 2 + OSW + 3 + 7;
    logic [RW-1:0] fq [0:7];
    logic [2:0]  fw, fr;
    logic [3:0]  fn;
    logic        fpush, fpop;
    assign fpush = v4 && hp4;
    assign afull = (fn >= 4'd2);        // S1, S2 (+ flush), S3, S3b, S4 of the engine may still push (<= 6)
    always_ff @(posedge clk) begin
        if (!rst_n) begin
            os <= '0; first <= 1'b1; os_ovf <= 1'b0; fw <= '0; fr <= '0; fn <= '0;
        end else begin
            if (v4) begin os <= os_n; if (hp4) first <= 1'b0; if (r_ovf) os_ovf <= 1'b1; end
            if (reinit) begin os <= '0; first <= 1'b1; end
`ifdef FORMAL
            if (f_set) begin os <= f_os; first <= f_first; end
`endif
            if (fpush) begin fq[fw] <= {r_sup, b04, r_run, tl4, tail4}; fw <= fw + 3'd1; end
            if (fpop) fr <= fr + 3'd1;
            fn <= fn + (fpush ? 4'd1 : 4'd0) - (fpop ? 4'd1 : 4'd0);
        end
    end

    // ------------------------------------------------------------------ expander
    logic        ev;                // a record is being expanded
    logic        e_sup, e_b0;
    logic [OSW-1:0] e_run;
    logic [2:0]  e_tl;
    logic [6:0]  e_tail;
    // the command is built combinationally (x_*) and registered (q_*) in front of the packer (timing)
    logic        x_valid, x_ready, xh;
    logic [5:0]  x_len;
    logic [31:0] x_bits;
    logic        q_v;
    logic [5:0]  q_len;
    logic [31:0] q_bits;
    assign x_ready = !q_v || o_ready;
    assign xh = x_valid && x_ready;
    logic        e_fits;
    logic [OSW:0] e_tot;
    logic [31:0] ones;
    assign fpop = (fn != 4'd0) && (!ev || (xh && e_fits));
    always_comb begin
        e_tot = OSW1'(e_sup ? 0 : 1) + OSW1'(e_run) + OSW1'(e_tl);
        e_fits = (e_tot <= OSW1'(32));
        x_valid = ev;
        ones = '0;
        if (e_fits) begin
            ones = (e_run >= OSW'(32)) ? 32'hffff_ffff : ((32'd1 << e_run[4:0]) - 32'd1);
            x_len = 6'(e_tot);
            x_bits = (e_sup ? 32'd0 : (32'(e_b0) << (e_run[4:0] + 5'(e_tl))))
                   | ((e_b0 ? 32'd0 : ones) << e_tl) | 32'(e_tail);
        end else begin
            // the run is cut first: a chunk carries [b0 +] at most the remaining run bits, the tail
            // follows in a later command (tail <= 7 bits, so the remainder then fits)
            if (e_sup) begin
                if (e_run >= OSW'(32)) begin x_len = 6'd32; x_bits = e_b0 ? 32'd0 : 32'hffff_ffff; end
                else begin
                    x_len = 6'(e_run);
                    x_bits = e_b0 ? 32'd0 : ((32'd1 << e_run[4:0]) - 32'd1);
                end
            end else begin
                if (e_run >= OSW'(31)) begin x_len = 6'd32; x_bits = e_b0 ? 32'h8000_0000 : 32'h7fff_ffff; end
                else begin
                    x_len = 6'd1 + 6'(e_run);
                    x_bits = e_b0 ? (32'd1 << e_run[4:0]) : ((32'd1 << e_run[4:0]) - 32'd1);
                end
            end
        end
    end
    always_ff @(posedge clk) begin
        if (!rst_n) begin
            ev <= 1'b0; q_v <= 1'b0;
        end else begin
            if (fpop) begin
                ev <= 1'b1;
                {e_sup, e_b0, e_run, e_tl, e_tail} <= fq[fr];
            end else if (xh) begin
                if (e_fits) ev <= 1'b0;
                else begin
                    e_run <= (e_run >= OSW'(e_sup ? 32 : 31)) ? e_run - OSW'(e_sup ? 32 : 31) : '0;
                    e_sup <= 1'b1;
                end
            end
            if (o_valid && o_ready) q_v <= 1'b0;
            if (xh) begin q_v <= 1'b1; q_len <= x_len; q_bits <= x_bits; end
        end
    end
    assign o_valid = q_v;
    assign o_len   = q_len;
    assign o_bits  = q_bits;
    assign busy    = v4 || (fn != 4'd0) || ev || q_v;
`ifdef FORMAL
    always @(*) if (rst_n) assert (!(fpush && !fpop && fn == 4'd8));     // no FIFO overflow
`endif
endmodule
