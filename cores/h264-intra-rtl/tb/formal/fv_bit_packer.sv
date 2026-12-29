// Formal harness for h264_bit_packer (Stretch 5), bounded model check with a symbolic bit position.
// Commands are unconstrained except in_len <= 32 and in_last -> in_align (the packer's contract);
// valid/ready sequences are arbitrary.  K is an arbitrary (anyconst) position in the output bit
// stream.  The harness follows the stream position of every accepted command and records which bit
// lands at K (a command bit, MSB first, or an alignment zero) and the in_ep / in_last tags of the
// byte containing K (the command that completes that byte).  When output byte K/8 appears, its bit
// 7 - K%8, out_ep and out_last must match.  Because K is arbitrary, a proof covers every bit of
// every stream that fits the bound.  Also: no byte leaves before all its bits were supplied.
module fv_bit_packer (input logic clk);
    (* anyseq *)   logic        in_valid, in_align, in_ep, in_last, out_ready;
    (* anyseq *)   logic [5:0]  in_len;
    (* anyseq *)   logic [31:0] in_bits;
    (* anyconst *) logic [9:0]  K;
    logic        rst_n, in_ready, out_valid, out_ep, out_last;
    logic [7:0]  out_data;
    logic        started = 1'b0;   // explicit init (opt_dff would fold an uninitialised flop with D = 1)
    always @(posedge clk) started <= 1'b1;
    assign rst_n = started;
    always @(*) begin
        assume (in_len <= 6'd32);
        assume (!in_last || in_align);
    end
    h264_bit_packer dut (.clk(clk), .rst_n(rst_n), .in_valid(in_valid), .in_ready(in_ready), .in_len(in_len),
                         .in_bits(in_bits), .in_align(in_align), .in_ep(in_ep), .in_last(in_last),
                         .out_valid(out_valid), .out_ready(out_ready), .out_data(out_data), .out_ep(out_ep),
                         .out_last(out_last));
    wire acc_in  = rst_n && in_valid && in_ready;
    wire acc_out = rst_n && out_valid && out_ready;

    logic [10:0] tot;          // bits appended so far (incl. alignment)
    logic [7:0]  ob;           // bytes output so far
    logic        kb, kep, klast;
    wire  [10:0] n1 = tot + 11'(in_len);
    wire  [10:0] na = in_align ? ((n1 + 11'd7) & 11'h7f8) : n1;
    wire  [10:0] kbyte_end = {K[9:3], 3'b000} + 11'd8;
    always @(posedge clk) begin
        if (!rst_n) begin
            tot <= '0; ob <= '0; kb <= 1'b0; kep <= 1'b0; klast <= 1'b0;
        end else begin
            if (acc_in) begin
                tot <= na;
                if (11'(K) >= tot && 11'(K) < n1) kb <= in_bits[6'(n1 - 11'(K) - 11'd1)];   // MSB first
                else if (11'(K) >= n1 && 11'(K) < na) kb <= 1'b0;                          // alignment zero
                if (kbyte_end > tot && kbyte_end <= na) begin kep <= in_ep; klast <= in_last && (kbyte_end == na); end
            end
            if (acc_out) ob <= ob + 8'd1;
        end
    end
    always @(posedge clk) if (rst_n && acc_out) begin
        assert ({ob, 3'b000} + 11'd8 <= tot);                       // byte complete before it leaves
        if (ob == 8'(K[9:3])) begin
            assert (out_data[3'd7 - K[2:0]] == kb);
            assert (out_ep == kep);
            assert (out_last == klast);
        end
    end
endmodule
