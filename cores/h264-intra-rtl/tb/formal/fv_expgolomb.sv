// Formal check of h264_expgolomb for every 17-bit code_num (combinational, proved by SAT):
// the codeword (len bits, right-aligned, leading zeros implicit) is M zeros followed by the
// M+1-bit binary value of code_num+1, i.e. bits == code_num + 1, len == 2M+1 and
// bits >> M == 1 (exactly M+1 significant bits).
module fv_expgolomb;
    (* anyconst *) logic [16:0] code_num;
    logic [5:0]  len;
    logic [31:0] bits;
    h264_expgolomb dut (.code_num(code_num), .len(len), .bits(bits));
    wire [4:0] m = len[5:1];
    always @(*) begin
        assert (len[0] == 1'b1);
        assert (bits == 32'(code_num) + 32'd1);
        assert ((bits >> m) == 32'd1);
    end
endmodule
