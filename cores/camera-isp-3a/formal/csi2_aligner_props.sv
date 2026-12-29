// G5 (formal): the D-PHY byte aligner finds the sync at every bit phase and then
// delivers exactly the transmitted bytes.
// Stimulus: transmitted bytes b_t = 0 (HS-zero, nz = 1..3 bytes, anyconst), then
// the sync 0xB8, then arbitrary data bytes (anyseq).  The deserializer has an
// arbitrary but fixed bit phase o = 0..7 (anyconst): word_t = the 8 bits of the
// serial stream starting o bits before byte t, i.e.
//   word_t = ({b_t, b_(t-1)} >> (8 - o))[7:0].
// hs is high from the end of reset.  Properties (sync byte index s = nz):
//   * no output before the first data byte can exist (t < s + 3);
//   * from t = s + 3 on, valid = 1 every clock (locked, no gaps) - liveness at a bound;
//   * whenever valid: dout == b_(t-2) (the byte stream, fixed 2-clock latency).
module csi2_aligner_props (
    input logic       clk,
    input logic [7:0] free_byte
);
    (* anyconst *) logic [2:0] o;
    (* anyconst *) logic [1:0] nz;
    logic [4:0] t;
    logic       rst;
    logic [7:0] b, b1, b2;                // b_t, b_(t-1), b_(t-2)
    initial begin t = 0; b1 = 0; b2 = 0; end
    assign rst = (t == 5'd0);
    always_comb begin
        if (t <= {3'd0, nz})          b = 8'h00;       // t = 0 is the reset clock (word 0 = 0)
        else if (t == {3'd0, nz} + 5'd1) b = 8'hB8;
        else                           b = free_byte;
    end
    always_ff @(posedge clk) begin
        if (t != 5'd31) t <= t + 5'd1;
        b1 <= b;
        b2 <= b1;
    end
    logic [15:0] cat;
    logic [7:0]  word;
    assign cat  = {b, b1};
    assign word = cat[(5'd8 - {2'd0, o}) +: 8];

    logic valid, hs_d, locked;
    logic [7:0] dout;
    csi2_aligner dut (.clk(clk), .rst(rst), .ce(1'b1), .hs(!rst), .din(word), .valid(valid), .dout(dout), .hs_d(hs_d),
                      .locked(locked));

    // sync byte is b at t = nz + 1; first data byte at t = nz + 2; visible two clocks later
    always_ff @(posedge clk) begin
        assume (nz != 2'd0);
        if (t != 5'd0) begin
            if (t < {3'd0, nz} + 5'd4) assert (!valid);
            if (t >= {3'd0, nz} + 5'd4 && t < 5'd31) assert (valid);
            if (valid) assert (dout == b2);
        end
    end
    /* verilator lint_off UNUSEDSIGNAL */
    logic unused;
    /* verilator lint_on UNUSEDSIGNAL */
    assign unused = hs_d ^ locked;
endmodule
