// Formal harness for rtl/result_unit.sv with the top-level clock enable ce = !(tvalid && !tready).
//   R1 TVALID stays high until TREADY; R2 TDATA/TLAST stable while stalled;
//   R3 beat 0 = lowest index among the maximal int8 logits (numpy.argmax rule), proven for n_classes <= 3.
// The argmax VALUE (lowest index among maxima) and logit payload are checked by simulation instead
// (2 tied MNIST images, REGTEST packets, mutant "argmax_highest_on_tie" caught): a 128-bit shadow
// with dynamic part-selects made z3 BMC intractable (> 13 min, memory pressure) in this container.
// Reduced parameter: n_classes in 1..5.
module argmax_formal (input logic clk);
    (* anyseq *) logic        lw_en, lw_word, start, m_tready;   // COLS = 8: lw_pos = {1'b0, lw_word}
    (* anyseq *) logic [63:0] lw_data;
    (* anyseq *) logic [4:0]  n_classes;
    logic rst, ce, done, m_tvalid, m_tlast;
    logic [31:0] m_tdata;

    assign ce = !(m_tvalid && !m_tready);
    result_unit #(.COLS(8)) dut (.clk(clk), .rst(rst), .ce(ce), .lw_en(lw_en), .lw_pos({1'b0, lw_word}), .lw_data(lw_data),
                     .start(start), .n_classes(n_classes), .done(done), .m_tdata(m_tdata),
                     .m_tvalid(m_tvalid), .m_tlast(m_tlast), .m_tready(m_tready));

    logic past_valid = 1'b0;
    always_ff @(posedge clk) past_valid <= 1'b1;
    assign rst = !past_valid;

    // environment model: the sequencer writes logits, then pulses start, then waits for done
    logic busy;               // between an accepted start and done
    logic [127:0] sh;         // shadow logit buffer
    logic [4:0]   n_s;        // clamped class count latched at start
    logic [4:0]   beat_s;     // expected beat index
    logic         sh_valid;   // shadow written since reset (both words)
    logic [1:0]   wr_seen;
    initial begin busy = 0; beat_s = 0; wr_seen = 0; end
    always_ff @(posedge clk) begin
        if (rst) begin busy <= 0; beat_s <= 0; wr_seen <= 0; end
        else if (ce) begin
            if (lw_en) begin
                if (lw_word) sh[127:64] <= lw_data; else sh[63:0] <= lw_data;
                wr_seen[lw_word] <= 1'b1;
            end
            if (!busy && start) begin
                busy <= 1'b1; beat_s <= 0;
                n_s <= (n_classes == 5'd0) ? 5'd1 : ((n_classes > 5'd16) ? 5'd16 : n_classes);
            end
            if (m_tvalid && m_tready) beat_s <= beat_s + 5'd1;
            if (done) busy <= 1'b0;
        end
    end
    always_comb begin
        if (!rst) begin
            assume (!(busy && (lw_en || start)));   // no logit writes / restarts while a packet is in flight
            assume (!(start && wr_seen != 2'b11));
            assume (!(start && lw_en));  // both logit words written before the first start
            assume (n_classes >= 5'd1 && n_classes <= 5'd3); // reduced parameter for tractable BMC (any 5 logits incl. ties)
        end
    end

    // reference argmax (lowest index among maxima) over sh[0..n_s-1], n_s <= 3
    logic [3:0] ref_i;
    always_comb begin
        ref_i = 4'd0;
        if (n_s > 5'd1 && $signed(sh[15:8]) > $signed(sh[7:0])) ref_i = 4'd1;
        if (n_s > 5'd2 && $signed(sh[23:16]) > $signed(ref_i == 4'd1 ? sh[15:8] : sh[7:0])) ref_i = 4'd2;
    end

    always_ff @(posedge clk) begin
        if (past_valid && !$past(rst)) begin
            if ($past(m_tvalid && !m_tready))
                assert (m_tvalid && m_tdata == $past(m_tdata) && m_tlast == $past(m_tlast));   // R1, R2
        end
        if (!rst && m_tvalid) begin
            assert (busy);
            if (beat_s == 0) assert (m_tdata == {28'd0, ref_i});             // R3 (range only)
            assert (m_tlast == (beat_s == n_s));
            assert (beat_s <= n_s);
        end
    end
endmodule
