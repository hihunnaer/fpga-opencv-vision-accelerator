//      // verilator_coverage annotation
        // dtof_chk — Verilator-only bind checker for dtof_top (simulation-time checks; never synthesized).
        //
        //  * per pixel: sum of scanned bins == photons accepted for that pixel (when no bin saturated),
        //    and sc_pc == min(photons, 2^20-1)
        //  * scan framing: sc_first .. sc_last spans exactly 1<<sc_l beats, sc_l == L sampled with TLAST
        //  * coates_unit output (pk_*, the stream into peak_unit): same framing (1<<L beats per pixel, one
        //    pixel per input scan, in order), and for pixels with Coates disabled every beat equals the
        //    hist_unit scan beat it was produced from (bit-identical bypass)
        //  * AXI4-Stream output rules (concurrent SVA): TDATA/TUSER/TLAST stable and TVALID held while
        //    TVALID && !TREADY on m_axis_depth / m_axis_hist; AXI4-Lite B/R channel hold rules.
        // Every violation calls the DPI function chk_fail() implemented by the C++ harness (counted there).
        // NL = bins per scan beat (dtof_top BPC_P): a beat carries NL bins, a pixel's scan is (1<<L)/NL beats.
        module dtof_chk #(
          parameter int NL = 1
        ) (
 33613492   input logic        clk,
 000164   input logic        rst,
 950172   input logic        in_valid,
 056132   input logic        in_ready,
 006882   input logic        in_photon,
 040714   input logic        in_last,
 000133   input logic [3:0]  in_l,
 059092   input logic        sc_valid,
 170138   input logic        sc_ready,
 059092   input logic        sc_first,
 059092   input logic        sc_last,
 000036   input logic [16*NL-1:0] sc_data,
 000004   input logic [19:0] sc_pc,
 000133   input logic [3:0]  sc_l,
 000082   input logic        c_en,
 059092   input logic        pk_valid,
 114586   input logic        pk_ready,
 059092   input logic        pk_first,
 059092   input logic        pk_last,
 000220   input logic [16*NL-1:0] pk_data,
 056288   input logic        d_valid,
 2221242   input logic        d_ready,
 005360   input logic [31:0] d_data,
 001350   input logic        d_user,
 002678   input logic        d_last,
 001156   input logic        h_valid,
 2161164   input logic        h_ready,
 000048   input logic [15:0] h_data,
 001168   input logic        h_last,
 012490   input logic        b_valid,
 6360961   input logic        b_ready,
 003936   input logic        r_valid,
 6624856   input logic        r_ready,
 000016   input logic [31:0] r_data
        );
          import "DPI-C" function void chk_fail(input string msg);
        
          int unsigned cnt_q[$];
          int unsigned l_q[$];
          int unsigned cur;
          longint unsigned sum;
          int unsigned nbeat;
 000030   bit sat, in_scan;
          int unsigned expc, expl;
          // coates_unit output checks
          logic [16*NL-1:0] raw_q[$]; // scan beats not yet emitted by coates_unit
 000036   logic [16*NL-1:0] raw;
          bit          en_q[$];       // per scanned pixel: Coates enable
          int unsigned pl_q[$];       // per scanned pixel: L
 000082   bit          pk_in, pk_en;
          int unsigned pk_n, pk_l;
        
 000082   initial begin
 000082     cur = 0; sum = 0; nbeat = 0; sat = 0; in_scan = 0; pk_in = 0; pk_en = 0; pk_n = 0; pk_l = 0;
          end
        
 16806746   always @(posedge clk) begin
 000410     if (!rst) begin
 6359168       if (sc_valid && sc_ready) begin
 10447168         raw_q.push_back(sc_data);
 029546         if (sc_first) begin
 029546           en_q.push_back(c_en);
 029546           pl_q.push_back(32'(sc_l));
                end
              end
 6359168       if (pk_valid && pk_ready) begin
 029546         if (pk_first) begin
 029546           if (pk_in) chk_fail("coates: pk_first inside a pixel");
 029546           if (en_q.size() == 0) begin
%000000             chk_fail("coates: output pixel without a scanned pixel");
 029546           end else begin
 029546             pk_en = en_q.pop_front();
 029546             pk_l = pl_q.pop_front();
                  end
 029546           pk_in = 1; pk_n = 0;
 10417622         end else if (!pk_in) begin
%000000           chk_fail("coates: output beat outside a pixel");
                end
 10447168         pk_n = pk_n + 1;
%000000         if (raw_q.size() == 0) begin
%000000           chk_fail("coates: output beat ahead of the scan");
 10447168         end else begin
 10447168           raw = raw_q.pop_front();
 455126           if (!pk_en && pk_data != raw) chk_fail("coates: disabled pixel, output != scanned count");
                end
 029546         if (pk_last) begin
 029546           pk_in = 0;
%000000           if (pk_n * NL != (32'd1 << pk_l)) chk_fail("coates: output pixel length != 1<<L");
                end
              end
            end
          end
        
 16806746   always @(posedge clk) begin
 000410     if (!rst) begin
 6107109       if (in_valid && in_ready) begin
 004591         if (in_photon) cur = cur + 1;
 029546         if (in_last) begin
 029546           cnt_q.push_back(cur);
 029546           l_q.push_back(32'(in_l));
 029546           cur = 0;
                end
              end
 6359168       if (sc_valid && sc_ready) begin
 029546         if (sc_first) begin
 029546           if (in_scan) chk_fail("scan: sc_first inside a scan");
 029546           sum = 0; sat = 0; nbeat = 0; in_scan = 1;
 10417622         end else if (!in_scan) begin
%000000           chk_fail("scan: beat outside a scan");
                end
 10447168         for (int l = 0; l < NL; l++) begin
 10447168           sum = sum + 64'(sc_data[16*l +: 16]);
 000058           if (sc_data[16*l +: 16] == 16'hFFFF) sat = 1;
                end
 10447168         nbeat = nbeat + NL;
 029546         if (sc_last) begin
 029546           in_scan = 0;
 029546           if (cnt_q.size() == 0) begin
%000000             chk_fail("scan: scan without an accepted pixel");
 029546           end else begin
 029546             expc = cnt_q.pop_front();
 029546             expl = l_q.pop_front();
 006103             if (32'(sc_pc) != ((expc > 32'hFFFFF) ? 32'hFFFFF : expc))
 023443               chk_fail("scan: sc_pc != photons accepted for the pixel");
 005928             if (!sat && sum != 64'(expc))
 023618               chk_fail("scan: sum of scanned bins != photons accepted for the pixel");
%000000             if (nbeat != (32'd1 << sc_l))
 029546               chk_fail("scan: number of scanned bins != 1<<L");
 000399             if (32'(sc_l) != expl)
 000399               chk_fail("scan: sc_l != L of the pixel (sampled with TLAST)");
                  end
                end
              end
            end
          end
        
          // ---------------------------------------------------------------- AXI4-Stream output rules
          a_depth_hold: assert property (@(posedge clk) disable iff (rst)
              (d_valid && !d_ready) |=> (d_valid && $stable(d_data) && $stable(d_user) && $stable(d_last)))
            else chk_fail("m_axis_depth: TVALID dropped or TDATA/TUSER/TLAST changed while stalled");
          a_hist_hold: assert property (@(posedge clk) disable iff (rst)
              (h_valid && !h_ready) |=> (h_valid && $stable(h_data) && $stable(h_last)))
            else chk_fail("m_axis_hist: TVALID dropped or TDATA/TLAST changed while stalled");
          // ---------------------------------------------------------------- AXI4-Lite slave rules
          a_b_hold: assert property (@(posedge clk) disable iff (rst) (b_valid && !b_ready) |=> b_valid)
            else chk_fail("axil: BVALID dropped before BREADY");
          a_r_hold: assert property (@(posedge clk) disable iff (rst)
              (r_valid && !r_ready) |=> (r_valid && $stable(r_data)))
            else chk_fail("axil: RVALID dropped or RDATA changed before RREADY");
        endmodule
        
        bind dtof_top dtof_chk #(.NL(BPC_P)) u_chk (
          .clk(clk), .rst(rst),
          .in_valid(s_axis_evt_tvalid), .in_ready(s_axis_evt_tready), .in_photon(s_axis_evt_tdata[15]),
          .in_last(s_axis_evt_tlast), .in_l(cur_l),
          .sc_valid(sc_valid), .sc_ready(sc_ready), .sc_first(sc_first), .sc_last(sc_last),
          .sc_data(sc_data), .sc_pc(sc_pc), .sc_l(sc_l),
          .c_en((COATES_P != 0) && sc_cfg[CFG_C-1]), .pk_valid(pk_valid), .pk_ready(pk_ready), .pk_first(pk_first),
          .pk_last(pk_last), .pk_data(pk_data),
          .d_valid(m_axis_depth_tvalid), .d_ready(m_axis_depth_tready), .d_data(m_axis_depth_tdata),
          .d_user(m_axis_depth_tuser), .d_last(m_axis_depth_tlast),
          .h_valid(m_axis_hist_tvalid), .h_ready(m_axis_hist_tready), .h_data(m_axis_hist_tdata),
          .h_last(m_axis_hist_tlast),
          .b_valid(s_axil_bvalid), .b_ready(s_axil_bready),
          .r_valid(s_axil_rvalid), .r_ready(s_axil_rready), .r_data(s_axil_rdata)
        );
        
