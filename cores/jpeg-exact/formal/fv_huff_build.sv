// Proof A (sequential): after the 16 BITS writes through the real port, h_build and the 16-cycle
// build, the table dec_huff_lut hands to dec_huff_cmp equals the Annex C formulas (fv_huff_spec.svh),
// for any table select. Proof B shows dec_huff_cmp on those tables == a per-symbol decoder, so
// together: builder + lookup == per-symbol decoder.
module fv_huff_build #(parameter int NS = 256, parameter int BW = 8) (input logic clk);
  // BITS[L] as BW free bits each (BW = 8: any byte; BW = 4 is lossless when NS <= 15, since
  // then every BITS[L] <= 15, and shrinks the solver's search space)
  (* anyconst *) logic [16*BW-1:0] bnar;
  logic [127:0] bflat;
  genvar gk;
  generate for (gk = 0; gk < 16; gk++) begin : g_bn
    assign bflat[8*gk +: 8] = 8'(bnar[BW*gk +: BW]);
  end endgenerate
  logic [15:0] win;
  assign win = 16'd0;              // the lookup is proof B's business
  (* anyconst *) logic [1:0]   tsel;
`include "fv_huff_spec.svh"
  always_comb assume (contract_ok);
  logic [5:0] cyc = 6'd0;
  always_ff @(posedge clk) if (cyc != 6'd63) cyc <= cyc + 6'd1;
  logic       rst, hb_we, h_build, busy, found;
  logic [3:0] hb_idx;
  logic [7:0] hb_data, vidx;
  logic [4:0] len;
  logic [1:0] hsel_q;
  logic [255:0] maxc;
  logic [15:0]  maxv;
  logic [127:0] voff;
  assign rst     = (cyc == 6'd0);
  assign hb_we   = (cyc >= 6'd1) && (cyc <= 6'd16);
  assign hb_idx  = 4'(cyc - 6'd1);
  assign hb_data = bflat[8*hb_idx +: 8];
  assign h_build = (cyc == 6'd17);
  dec_huff_lut dut (.clk(clk), .rst(rst), .hb_we(hb_we), .hb_sel(tsel), .hb_idx(hb_idx), .hb_data(hb_data),
                    .h_build(h_build), .hsel_q(hsel_q), .building(busy),
                    .sel(tsel), .w16(win), .len(len), .found(found), .vidx(vidx),
                    .fv_maxc(maxc), .fv_maxv(maxv), .fv_voff(voff));
  // once the builder is done, the selected table equals the Annex C formulas (every length,
  // also those without codes, so proof B's assumption holds bit for bit)
  always_comb begin
    if (cyc >= 6'd36) begin
      assert (!busy);
      assert (maxv == f_maxv);
      assert (maxc == f_maxc);
      assert (voff == f_voff);
    end
  end
endmodule
