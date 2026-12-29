// fv_pool_chain -- formal harness for a reduced inter-layer chain (docs/formal.md, proof A2):
//
//   free source --(valid/ready, sof/eol)--> sd_maxpool2 (C=1, MAX_W=4) --> sd_fifo (DEPTH 2,
//   {sof,eol,data}) --> free sink
//
// Configuration: cfg_w in {2,4}, cfg_h in {2,4,6,8} (anyconst, i.e. fixed but arbitrary for the
// whole trace -- the CSR only changes the size while the core is idle). The source is free
// (valid, data chosen by the solver every clock, no hold/stability assumption); its sof/eol are
// assumed to follow the raster position (the contract guarantees whole frames after
// sd_in_stage). The sink's ready is free.
//
// Scoreboard (tagged-token technique on the output grid):
//   pend   = outputs owed: +1 when the input pixel that completes a 2x2 block is accepted,
//            -1 per sink handshake. Must stay in 0..3 (pool output register + 2 FIFO words).
//   An arbitrary output position (oy, ox) is chosen once (anyconst); the harness records the
//   three earlier pixels of that block in the current frame. When the completing pixel of the
//   block is accepted the solver may tag it (`pick`, once per trace): the expected value
//   max(4 pixels) and the number of owed outputs ahead of it are latched. The sink handshake
//   at which that number reaches 0 must deliver exactly the expected value, at sink position
//   (oy, ox), with sof/eol of that position. Since the tagged frame and position are arbitrary,
//   every output of every frame appears exactly once, in raster order, with the right value.
// Also: sink-side sof/eol follow the sink's own raster counters on every beat; AXI-stream
// output rules on the pool output and on the FIFO output; a drain bound.
`default_nettype none
module fv_pool_chain #(
    parameter int FIX_W = 0,        // 0: cfg_w free in {2,4}; else fixed
    parameter int FIX_H = 0,        // 0: cfg_h free in {2,4,6,8}; else fixed
    parameter int DB    = 8,        // free data bits of the source (s_data >> DB == 0 assumed)
    parameter int MAX_W = 4         // v2.3: 6 = non-power-of-two line buffer (3 entries; F4_320 pools: 160 / 80 / 40)
) (
    input wire       clk,
    input wire       rst_n,
    input wire       s_valid,
    input wire [7:0] s_data,
    input wire       s_sof,
    input wire       s_eol,
    input wire       k_ready,       // sink ready
    input wire       pick
);


    (* anyconst *) reg [10:0] cfg_w;
    (* anyconst *) reg [10:0] cfg_h;
    (* anyconst *) reg [10:0] oy, ox;

    wire       s_ready;
    wire       p_valid, p_ready, p_sof, p_eol;
    wire [7:0] p_data;
    wire       k_valid;
    wire [9:0] k_word;
    wire [1:0] lvl;

    sd_maxpool2 #(.C(1), .MAX_W(MAX_W)) pool (
        .clk(clk), .rst_n(rst_n), .cfg_w(cfg_w), .cfg_h(cfg_h),
        .s_valid(s_valid), .s_ready(s_ready), .s_data(s_data), .s_sof(s_sof), .s_eol(s_eol),
        .m_valid(p_valid), .m_ready(p_ready), .m_data(p_data), .m_sof(p_sof), .m_eol(p_eol)
    );
    sd_fifo #(.WIDTH(10), .DEPTH(2)) fifo (
        .clk(clk), .rst_n(rst_n),
        .s_valid(p_valid), .s_ready(p_ready), .s_data({p_sof, p_eol, p_data}),
        .m_valid(k_valid), .m_ready(k_ready), .m_data(k_word), .level(lvl)
    );
    wire       k_sof  = k_word[9];
    wire       k_eol  = k_word[8];
    wire [7:0] k_data = k_word[7:0];

`ifdef FORMAL
    reg f_past = 1'b0;
    always @(posedge clk) f_past <= 1'b1;
    always @* begin
        if (!f_past) assume (!rst_n);
        if (FIX_W != 0) assume (cfg_w == 11'(FIX_W));
        else            assume (cfg_w == 11'd2 || cfg_w == 11'd4);
        if (FIX_H != 0) assume (cfg_h == 11'(FIX_H));
        else            assume (cfg_h == 11'd2 || cfg_h == 11'd4 || cfg_h == 11'd6 || cfg_h == 11'd8);
        if (DB < 8) assume ((s_data >> DB) == 8'd0);
        assume ({oy, 1'b0} < cfg_h);
        assume ({ox, 1'b0} < cfg_w);
    end

    // input raster position (harness copy) and well-formed sof/eol
    reg [10:0] ir, ic;
    wire in_fire = s_valid && s_ready;
    always @* if (rst_n && s_valid) begin
        assume (s_sof == (ir == 11'd0 && ic == 11'd0));
        assume (s_eol == (ic == cfg_w - 11'd1));
    end
    wire in_last_c = (ic == cfg_w - 11'd1);
    wire in_last_r = (ir == cfg_h - 11'd1);
    wire completes = in_fire && ir[0] && ic[0];               // last pixel of a 2x2 block

    // sink raster position
    reg [10:0] kr, kc;
    wire k_fire = k_valid && k_ready;
    wire [10:0] ow = {1'b0, cfg_w[10:1]};
    wire [10:0] oh = {1'b0, cfg_h[10:1]};

    reg [7:0]  rec0, rec1, rec2;
    reg [2:0]  pend;
    reg        tr_armed, tr_done;
    reg [7:0]  tr_val;
    reg [2:0]  tr_ahead;
    reg [3:0]  drain_run;

    function automatic [7:0] max8(input [7:0] a, input [7:0] b);
        max8 = (a > b) ? a : b;
    endfunction
    wire [7:0] blk_max = max8(max8(rec0, rec1), max8(rec2, s_data));

    always @(posedge clk) begin
        if (in_fire) begin
            if (ir == {oy[9:0], 1'b0} && ic == {ox[9:0], 1'b0}) rec0 <= s_data;
            if (ir == {oy[9:0], 1'b0} && ic == {ox[9:0], 1'b1}) rec1 <= s_data;
            if (ir == {oy[9:0], 1'b1} && ic == {ox[9:0], 1'b0}) rec2 <= s_data;
        end
        if (!rst_n) begin
            ir <= '0; ic <= '0; kr <= '0; kc <= '0;
            pend <= '0; tr_armed <= 1'b0; tr_done <= 1'b0; tr_ahead <= '0; drain_run <= '0;
        end else begin
            if (in_fire) begin
                ic <= in_last_c ? 11'd0 : ic + 11'd1;
                if (in_last_c) ir <= in_last_r ? 11'd0 : ir + 11'd1;
            end
            if (k_fire) begin
                kc <= (kc == ow - 11'd1) ? 11'd0 : kc + 11'd1;
                if (kc == ow - 11'd1) kr <= (kr == oh - 11'd1) ? 11'd0 : kr + 11'd1;
            end
            pend <= pend + 3'(completes) - 3'(k_fire);
            if (completes && pick && !tr_armed && !tr_done &&
                ir == {oy[9:0], 1'b1} && ic == {ox[9:0], 1'b1}) begin
                tr_armed <= 1'b1;
                tr_val   <= blk_max;
                tr_ahead <= pend - 3'(k_fire);
            end
            if (tr_armed && k_fire) begin
                if (tr_ahead == '0) begin tr_armed <= 1'b0; tr_done <= 1'b1; end
                else tr_ahead <= tr_ahead - 1'b1;
            end
            if (k_ready && !s_valid) drain_run <= (drain_run == 4'hf) ? drain_run : drain_run + 1'b1;
            else                     drain_run <= '0;
        end
    end

    // input/sink position bookkeeping: blocks completed in the current input frame (P) minus
    // outputs delivered in the current sink frame (K) == owed outputs, modulo the frame size
    wire [7:0] nblk = 8'(ow) * 8'(oh);
    wire [7:0] P    = 8'(ir[10:1]) * 8'(ow) + (ir[0] ? 8'(ic[10:1]) : 8'd0);
    wire [7:0] K    = 8'(kr) * 8'(ow) + 8'(kc);

    always @(posedge clk) begin
        if (f_past && rst_n) begin
            // harness bookkeeping invariants (lemmas for k-induction)
            assert (ir < cfg_h && ic < cfg_w && kr < oh && kc < ow);
            assert (((P + 8'd3 * nblk - K - 8'(pend)) % nblk) == 8'd0);
            if (tr_armed) assert (!tr_done);
            // owed outputs are all buffered (pool register + FIFO), never more
            assert (pend <= 3'd3);
            assert (pend == 3'(lvl) + 3'(p_valid));
            // sink stream structure
            if (k_valid) begin
                assert (k_sof == (kr == 11'd0 && kc == 11'd0));
                assert (k_eol == (kc == ow - 11'd1));
            end
            // tagged output: delivered once, in order, at its position, with max of its block
            if (tr_armed) assert (tr_ahead < pend);
            if (tr_armed && k_fire && tr_ahead == '0) begin
                assert (k_data == tr_val);
                assert (kr == oy && kc == ox);
            end
            // drain bound: sink ready and no input for 4 clocks -> everything delivered
            if (drain_run >= 4'd4) assert (pend == '0);
        end
        // AXI-stream rules on the pool -> FIFO link and on the sink link
        if (f_past && $past(rst_n) && rst_n) begin
            if ($past(p_valid) && !$past(p_ready)) begin
                assert (p_valid);
                assert ({p_sof, p_eol, p_data} == $past({p_sof, p_eol, p_data}));
            end
            if ($past(k_valid) && !$past(k_ready)) begin
                assert (k_valid);
                assert (k_word == $past(k_word));
            end
        end
    end

    always @(posedge clk) begin
        if (f_past && rst_n) begin
            cover (tr_done && cfg_w == 11'd4 && cfg_h == 11'd4 && oy == 11'd1 && ox == 11'd1);
            cover (pend == 3'd3);
            cover (k_fire && k_sof && $past(k_fire && k_eol) && cfg_h == 11'd4);   // back-to-back frames
        end
    end
`endif
endmodule
`default_nettype wire
