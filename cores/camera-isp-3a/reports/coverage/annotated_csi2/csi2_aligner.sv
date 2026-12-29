//      // verilator_coverage annotation
        // D-PHY HS byte aligner, one lane (byte clock domain).
        // Input: the deserializer's 8-bit word per byte clock, bit j = j-th bit received
        // (D-PHY sends LSB first), with an arbitrary bit phase relative to the bytes,
        // and hs_active (the lane is in a high-speed burst).
        // Sync: HS-zero (all 0) is followed by the sync byte 0xB8 (bits 0,0,0,1,1,1,0,1
        // in time order).  The 16-bit window {din, prev} is searched at offsets 0..7;
        // with zeros before the sync no other offset can match (a shifted prefix of
        // 00011101 preceded by zeros has >= 4 leading zeros), so the first match locks
        // the offset for the rest of the burst.  The bytes after the sync (packet bytes
        // and the HS-trail) are output one per clock, starting two clocks after the
        // sync word arrived.  hs low (LP / end of burst) unlocks; prev is cleared so LP
        // garbage can never complete a false sync.  When the burst ends at offset 0
        // the last (complete) byte is still delivered.
        // Formal: formal/csi2_aligner.sby (every offset 0..7 locks on the sync and
        // delivers the following bytes exactly).
        module csi2_aligner (
            input  logic       clk,
            input  logic       rst,
            input  logic       ce,             // a new deserializer word this clock (1 for 1:8 gearing)
            input  logic       hs,
            input  logic [7:0] din,
            output logic       valid,
            output logic [7:0] dout,
            output logic       hs_d,           // hs delayed to line up with valid/dout
            output logic       locked
        );
            logic [7:0]  prev;
            logic [2:0]  off;
            logic [15:0] win;
            logic        found;
            logic [2:0]  fo;
            integer o;
            assign win = {din, prev};
 004272     always_comb begin
 004272         found = 1'b0;
 004272         fo = 3'd0;
 004272         for (o = 7; o >= 0; o = o - 1)
 24597120             if (win[o +: 8] == 8'hB8) begin found = 1'b1; fo = o[2:0]; end
            end
 279051112     always_ff @(posedge clk) begin
 180633336         if (rst) begin
 180633336             prev <= '0; locked <= 1'b0; valid <= 1'b0; hs_d <= 1'b0; off <= '0; dout <= '0;
 98417776         end else if (!ce) begin
%000000             valid <= 1'b0;                 // no new word: hold the state, no output this clock
 98417776         end else begin
 98417776             hs_d <= hs;
 9035681             if (!hs) begin
 89382095                 prev <= '0; locked <= 1'b0; valid <= 1'b0;
                        // burst ended: at offset 0 the byte in prev is complete (it would have been output
                        // from {din, prev} on the next clock) -> deliver it, and keep hs_d high one more clock
                        // so that the merger sees the byte before the lane end (truncated bursts without
                        // HS-trail, bug_log #36).  At offsets 1..7 the last byte is incomplete: dropped.
 010568                 if (locked && off == 3'd0) begin
 010568                     valid <= 1'b1; dout <= prev; hs_d <= 1'b1;
                        end
 9035681             end else begin
 9035681                 prev <= din;
 501440                 if (!locked) begin
 501440                     valid <= 1'b0;
 084265                     if (found) begin locked <= 1'b1; off <= fo; end
 8534241                 end else begin
 8534241                     valid <= 1'b1;
 8534241                     dout  <= win[{1'b0, off} +: 8];
                        end
                    end
                end
            end
        endmodule
        
