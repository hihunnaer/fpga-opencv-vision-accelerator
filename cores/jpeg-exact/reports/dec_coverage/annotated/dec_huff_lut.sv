//      // verilator_coverage annotation
        // dec_huff_lut: Huffman tables of the decoder (T.81 Annex F.2.2.3 / C.2).
        //   BITS of the 4 tables {class, id} -> a 16-cycle builder -> per length L: largest code
        //   (maxcode), "has codes" and valptr - mincode (mod 256) in flip-flops; then, for the table
        //   `sel` and the next 16 window bits, all 16 lengths are compared in parallel and the shortest
        //   match gives the code length and the HUFFVAL index (dec_huff_cmp). Formal (make dec_formal):
        //   proof A (formal/fv_huff_build.sv) checks the built tables against the Annex C formulas,
        //   proof B (formal/fv_huff_cmp.sv) checks dec_huff_cmp on those tables against a per-symbol
        //   decoder, for every BITS the parser accepts (not over-full) and every window.
        module dec_huff_lut (
          input  logic        clk,
          input  logic        rst,
          input  logic        hb_we,
          input  logic [1:0]  hb_sel,       // {class, id}
          input  logic [3:0]  hb_idx,       // L-1
          input  logic [7:0]  hb_data,
          input  logic        h_build,
          output logic [1:0]  hsel_q,       // table of the last BITS write (for the HUFFVAL writes)
          output logic        building,
          input  logic [1:0]  sel,
          input  logic [15:0] w16,
          output logic [4:0]  len,
          output logic        found,
          output logic [7:0]  vidx
        `ifdef FORMAL
          ,                                 // proof A (formal/fv_huff_build.sv) reads the built tables
          output logic [255:0] fv_maxc,
          output logic [15:0]  fv_maxv,
          output logic [127:0] fv_voff
        `endif
        );
          logic [7:0]  bits   [0:63];       // {sel, L-1}
          // derived tables in flip-flops (flat vectors, entry e = {sel, L-1}): phase A reads all 16
          // lengths of one table through a 4:1 mux on the registered sel, not through LUT RAM
          logic [1023:0] maxc_f;            // 64 x 16: largest code of length L
          logic [63:0]   maxv_f;            // length L has codes
          logic [511:0]  voff_f;            // 64 x 8: valptr - mincode (mod 256; vidx < 256 because
                                            // the parser rejects over-full code spaces, bug B30)
 8891937   always_ff @(posedge clk) begin
 094389     if (hb_we) bits[{hb_sel, hb_idx}] <= hb_data;
          end
        
          // builder: L = 1..16 over 16 cycles (Annex F.2.2.3 / C.2)
          logic        bld;
          logic [4:0]  bl;
          logic [16:0] bcode;
          logic [8:0]  bk;
          logic [1:0]  bsel;
          logic [7:0]  bcnt;
          assign bcnt = bits[{bsel, bl[3:0]}];
 8891937   always_ff @(posedge clk) begin
 094389     if (hb_we) hsel_q <= hb_sel;
 025504     if (rst) begin
 025504       bld <= 1'b0;
 005719     end else if (h_build) begin
 005719       bld   <= 1'b1;
 005719       bl    <= 5'd0;
 005719       bcode <= 17'd0;
 005719       bk    <= 9'd0;
 005719       bsel  <= hsel_q;
 091504     end else if (bld) begin
 091504       for (int e = 0; e < 64; e++) begin
 091504         if ({bsel, bl[3:0]} == 6'(e)) begin
 091504           voff_f[8*e +: 8]   <= 8'(bk[7:0] - bcode[7:0]);
 091504           maxc_f[16*e +: 16] <= 16'(bcode + {9'd0, bcnt} - 17'd1);
 091504           maxv_f[e]          <= (bcnt != 8'd0);
                end
              end
 091504       bcode <= (bcode + {9'd0, bcnt}) << 1;
 091504       bk    <= bk + {1'b0, bcnt};
 091504       bl    <= bl + 5'd1;
 005719       if (bl == 5'd15) bld <= 1'b0;
            end
          end
        
          assign building = bld;
        
          logic [255:0] t_maxc;             // the selected table: 16 x 16
          logic [15:0]  t_maxv;
          logic [127:0] t_voff;             // 16 x 8
 001500   always_comb begin
 001500     t_maxc = 256'd0;
 001500     t_maxv = 16'd0;
 001500     t_voff = 128'd0;
 001500     for (int t = 0; t < 4; t++)
 8893437       if (sel == 2'(t)) begin
 8893437         t_maxc = maxc_f[256*t +: 256];
 8893437         t_maxv = maxv_f[16*t +: 16];
 8893437         t_voff = voff_f[128*t +: 128];
              end
          end
        `ifdef FORMAL
          assign fv_maxc = t_maxc;
          assign fv_maxv = t_maxv;
          assign fv_voff = t_voff;
        `endif
          dec_huff_cmp u_cmp (.t_maxc(t_maxc), .t_maxv(t_maxv), .t_voff(t_voff), .w16(w16),
                              .len(len), .found(found), .vidx(vidx));
        endmodule
        
