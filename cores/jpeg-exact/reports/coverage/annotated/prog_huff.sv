//      // verilator_coverage annotation
        // prog_huff: v4.1 progressive field -> {last, len, bits} for the bit packer.
        // Field {term, raw, t[1:0], sym[7:0], nb[4:0], val[15:0]}:
        //   raw = 0: Huffman code of `sym` in table t = {th, tc} (huff_opt code RAM) followed by the low
        //            nb bits of val (nb <= 11);
        //   raw = 1: just the low nb bits of val (nb <= 16);
        //   term   : end of scan, no bits: `last` goes onto the previous field (the packer then pads the
        //            final byte with 1s; a zero-length `last` field could leave nothing to mark).
        // Stages: hold (one field kept back for the terminator) | s1 (code RAM read) | s2 (code
        // registered) | output (shift).
        module prog_huff (
          input  logic        clk,
          input  logic        rst,
          input  logic [32:0] in_data,
          input  logic        in_valid,
          output logic        in_ready,
          output logic [32:0] out_data,     // {last, len[4:0], bits[26:0]}
          output logic        out_valid,
          input  logic        out_ready,
          output logic        cd_ren,
          output logic [9:0]  cd_raddr,
          input  logic [20:0] cd_rdata
        );
          logic        ce;
          logic        hv, v1, v2, ov;
          logic [32:0] hd;                  // held field
          logic [33:0] s1, s2;              // {last, field}
          logic [20:0] code2;
          assign ce        = !ov || out_ready;
          assign out_valid = ov;
          // a new field pushes the held one into s1; the terminator releases it with last
          logic in_term, push;
          assign in_term  = in_data[32];
          assign in_ready = !hv || ce;
          assign push     = hv && ce && in_valid;
          assign cd_ren   = ce;
          assign cd_raddr = {hd[30:29], hd[28:21]};
        
          logic        raw2;
          logic [4:0]  nb2;
          logic [15:0] val2;
          assign raw2 = s2[31];
          assign nb2  = s2[20:16];
          assign val2 = s2[15:0];
          logic [26:0] vmask, bits;
          assign vmask = (27'd1 << nb2) - 27'd1;
          assign bits  = raw2 ? ({11'd0, val2} & vmask)
                              : (({11'd0, code2[15:0]} << nb2) | ({11'd0, val2} & vmask));
          logic [4:0] len;
          assign len = raw2 ? nb2 : code2[20:16] + nb2;
        
 18154888   always_ff @(posedge clk) begin
 008826     if (rst) begin
 008826       hv <= 1'b0; v1 <= 1'b0; v2 <= 1'b0; ov <= 1'b0;
 18146062     end else begin
 085511       if (in_valid && in_ready) begin
 000140         if (in_term) hv <= 1'b0;              // the held field leaves now (with last)
 085371         else hv <= 1'b1;
              end
%000000       if (ce) begin
 18146062         v1 <= hv && in_valid;
 18146062         v2 <= v1;
 18146062         ov <= v2;
              end
            end
 085371     if (in_valid && in_ready && !in_term) hd <= in_data;
%000000     if (ce) begin
 18154888       s1    <= {in_term, hd};
 18154888       s2    <= s1;
 18154888       code2 <= cd_rdata;
 085371       if (v2) out_data <= {s2[33], len, bits};
            end
          end
          wire unused = &{1'b0, push, s2[32], s2[30:21]};
        endmodule
        
