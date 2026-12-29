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
  input logic        clk,
  input logic        rst,
  input logic        in_valid,
  input logic        in_ready,
  input logic        in_photon,
  input logic        in_last,
  input logic [3:0]  in_l,
  input logic        sc_valid,
  input logic        sc_ready,
  input logic        sc_first,
  input logic        sc_last,
  input logic [16*NL-1:0] sc_data,
  input logic [19:0] sc_pc,
  input logic [3:0]  sc_l,
  input logic        c_en,
  input logic        pk_valid,
  input logic        pk_ready,
  input logic        pk_first,
  input logic        pk_last,
  input logic [16*NL-1:0] pk_data,
  input logic        d_valid,
  input logic        d_ready,
  input logic [31:0] d_data,
  input logic        d_user,
  input logic        d_last,
  input logic        h_valid,
  input logic        h_ready,
  input logic [15:0] h_data,
  input logic        h_last,
  input logic        b_valid,
  input logic        b_ready,
  input logic        r_valid,
  input logic        r_ready,
  input logic [31:0] r_data
);
  import "DPI-C" function void chk_fail(input string msg);

  int unsigned cnt_q[$];
  int unsigned l_q[$];
  int unsigned cur;
  longint unsigned sum;
  int unsigned nbeat;
  bit sat, in_scan;
  int unsigned expc, expl;
  // coates_unit output checks
  logic [16*NL-1:0] raw_q[$]; // scan beats not yet emitted by coates_unit
  logic [16*NL-1:0] raw;
  bit          en_q[$];       // per scanned pixel: Coates enable
  int unsigned pl_q[$];       // per scanned pixel: L
  bit          pk_in, pk_en;
  int unsigned pk_n, pk_l;

  initial begin
    cur = 0; sum = 0; nbeat = 0; sat = 0; in_scan = 0; pk_in = 0; pk_en = 0; pk_n = 0; pk_l = 0;
  end

  always @(posedge clk) begin
    if (!rst) begin
      if (sc_valid && sc_ready) begin
        raw_q.push_back(sc_data);
        if (sc_first) begin
          en_q.push_back(c_en);
          pl_q.push_back(32'(sc_l));
        end
      end
      if (pk_valid && pk_ready) begin
        if (pk_first) begin
          if (pk_in) chk_fail("coates: pk_first inside a pixel");
          if (en_q.size() == 0) begin
            chk_fail("coates: output pixel without a scanned pixel");
          end else begin
            pk_en = en_q.pop_front();
            pk_l = pl_q.pop_front();
          end
          pk_in = 1; pk_n = 0;
        end else if (!pk_in) begin
          chk_fail("coates: output beat outside a pixel");
        end
        pk_n = pk_n + 1;
        if (raw_q.size() == 0) begin
          chk_fail("coates: output beat ahead of the scan");
        end else begin
          raw = raw_q.pop_front();
          if (!pk_en && pk_data != raw) chk_fail("coates: disabled pixel, output != scanned count");
        end
        if (pk_last) begin
          pk_in = 0;
          if (pk_n * NL != (32'd1 << pk_l)) chk_fail("coates: output pixel length != 1<<L");
        end
      end
    end
  end

  always @(posedge clk) begin
    if (!rst) begin
      if (in_valid && in_ready) begin
        if (in_photon) cur = cur + 1;
        if (in_last) begin
          cnt_q.push_back(cur);
          l_q.push_back(32'(in_l));
          cur = 0;
        end
      end
      if (sc_valid && sc_ready) begin
        if (sc_first) begin
          if (in_scan) chk_fail("scan: sc_first inside a scan");
          sum = 0; sat = 0; nbeat = 0; in_scan = 1;
        end else if (!in_scan) begin
          chk_fail("scan: beat outside a scan");
        end
        for (int l = 0; l < NL; l++) begin
          sum = sum + 64'(sc_data[16*l +: 16]);
          if (sc_data[16*l +: 16] == 16'hFFFF) sat = 1;
        end
        nbeat = nbeat + NL;
        if (sc_last) begin
          in_scan = 0;
          if (cnt_q.size() == 0) begin
            chk_fail("scan: scan without an accepted pixel");
          end else begin
            expc = cnt_q.pop_front();
            expl = l_q.pop_front();
            if (32'(sc_pc) != ((expc > 32'hFFFFF) ? 32'hFFFFF : expc))
              chk_fail("scan: sc_pc != photons accepted for the pixel");
            if (!sat && sum != 64'(expc))
              chk_fail("scan: sum of scanned bins != photons accepted for the pixel");
            if (nbeat != (32'd1 << sc_l))
              chk_fail("scan: number of scanned bins != 1<<L");
            if (32'(sc_l) != expl)
              chk_fail("scan: sc_l != L of the pixel (sampled with TLAST)");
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
