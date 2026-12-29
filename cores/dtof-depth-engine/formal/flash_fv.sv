// Formal top for rtl/dtof_flash_top.sv (flash-array mode, stretch 4). Read with -formal; every dtof_flash_top
// input is free, constrained by the environment assumptions below.
//
// Environment: rst high in cycle 0 only; per lane AXI4-Stream source rules (TVALID held, payload stable until
// TREADY, no TVALID in reset); AXI4-Lite master holds AW/W/AR VALID and payload until READY; all TREADY /
// BREADY / RREADY free. FV_NOWRITE (task bmc_lanes): no AXI-Lite writes (W = 32, B = 16 reset values).
//
// Task prove_glue (`FV_STUB`, unbounded k-induction): the lanes are formal/flash_lane_stub.sv (module dtof_top
// with free depth / hist / read-data outputs constrained by the AXI4-Stream / AXI4-Lite rules that the real
// dtof_top is proven to satisfy in formal/dtof_streams.sby (S1, S2, L2); the stub's AXI-Lite handshake follows
// the same rules as axil_regs). Properties of the glue:
//   G1 for every lane k: lane k's depth word leaves iff the P-wide beat leaves (no lane pops alone, none skipped)
//   G2 m_axis_depth TVALID == AND of the lane TVALIDs, and field k of the P-wide beat == lane k's word
//      (TDATA, TUSER, TLAST): with G1, beat n carries the n-th word of every lane (per-lane order preserved)
//   G3 m_axis_depth: TVALID && !TREADY -> next cycle TVALID and the whole P-wide payload unchanged
//   G4 a read response carries the read data of the lane selected by ARADDR[8+] at the AR handshake
//      (honest scope: the "all lanes agree on the handshake" part holds by construction of the stub, whose
//      handshake depends only on the shared AXI-Lite inputs; the reference lane select sel_n restates the
//      RTL's rsel expression, so G4 checks the capture timing and the read-data mux, not the select decode)
//      (lane >= FLASH_P -> lane 0); RVALID / BVALID / ready outputs equal every lane's
//   G5 lane k sees exactly input lane k (TDATA/TUSER/TLAST/TVALID) and drives TREADY[k]; debug-hist lane k of the
//      output is lane k's stream and lane k gets TREADY[k] (the lane-side nets are the stub's own port nets)
// Task bmc_lanes (real dtof_top lanes, FLASH_P = 2, LOG2B_P = 4, COATES_P = 0, data path cut as in
// formal/dtof_streams.sby; bounded, abc bmc3): per-lane framing through the join:
//   L1 the n-th P-wide beat only after every lane completed (TLAST accepted) its n-th pixel
//   L2 TUSER[k] of beat n == SOF on the first beat of lane k's n-th pixel
//   L3 TLAST[k] of beat n == (lane k's column of its n-th pixel == 31) (W = 32: no writes). Within the
//      bound only beat 0 is reachable, so only the TLAST = 0 case of L3 is exercised (TLAST = 1 needs 32 pixels)
//   L4 m_axis_hist lane k: TLAST exactly on every 16th beat of that lane
//   (n = one arbitrary ordinal, anyconst; covered: a P-wide beat with both lanes' TUSER set)
module flash_fv #(
  parameter int FLASH_P  = 2,
  parameter int LOG2B_P  = 4,
  parameter int COATES_P = 0
) (
  input logic                  clk,
  input logic                  rst,
  input logic                  s_axil_awvalid,
  input logic [7:0]            s_axil_awaddr,
  input logic                  s_axil_wvalid,
  input logic [31:0]           s_axil_wdata,
  input logic [3:0]            s_axil_wstrb,
  input logic                  s_axil_bready,
  input logic                  s_axil_arvalid,
  input logic [8+((FLASH_P > 1) ? $clog2(FLASH_P) : 1)-1:0] s_axil_araddr,
  input logic                  s_axil_rready,
  input logic [16*FLASH_P-1:0] s_axis_evt_tdata,
  input logic [FLASH_P-1:0]    s_axis_evt_tuser,
  input logic [FLASH_P-1:0]    s_axis_evt_tlast,
  input logic [FLASH_P-1:0]    s_axis_evt_tvalid,
  input logic                  m_axis_depth_tready,
  input logic [FLASH_P-1:0]    m_axis_hist_tready
);
  localparam int LW = (FLASH_P > 1) ? $clog2(FLASH_P) : 1;
  logic                   awready, wready, bvalid, arready, rvalid;
  logic [1:0]             bresp, rresp;
  logic [31:0]            rdata;
  logic [FLASH_P-1:0]     tready;
  logic [32*FLASH_P-1:0]  d_data;
  logic [FLASH_P-1:0]     d_user, d_last;
  logic                   d_valid;
  logic [16*FLASH_P-1:0]  h_data;
  logic [FLASH_P-1:0]     h_last, h_valid;

  dtof_flash_top #(.FLASH_P(FLASH_P), .LOG2B_P(LOG2B_P), .COATES_P(COATES_P)) dut (
    .clk(clk), .rst(rst),
    .s_axil_awvalid(s_axil_awvalid), .s_axil_awready(awready), .s_axil_awaddr(s_axil_awaddr),
    .s_axil_wvalid(s_axil_wvalid), .s_axil_wready(wready), .s_axil_wdata(s_axil_wdata), .s_axil_wstrb(s_axil_wstrb),
    .s_axil_bvalid(bvalid), .s_axil_bready(s_axil_bready), .s_axil_bresp(bresp),
    .s_axil_arvalid(s_axil_arvalid), .s_axil_arready(arready), .s_axil_araddr(s_axil_araddr),
    .s_axil_rvalid(rvalid), .s_axil_rready(s_axil_rready), .s_axil_rdata(rdata), .s_axil_rresp(rresp),
    .s_axis_evt_tdata(s_axis_evt_tdata), .s_axis_evt_tuser(s_axis_evt_tuser), .s_axis_evt_tlast(s_axis_evt_tlast),
    .s_axis_evt_tvalid(s_axis_evt_tvalid), .s_axis_evt_tready(tready),
    .m_axis_depth_tdata(d_data), .m_axis_depth_tuser(d_user), .m_axis_depth_tlast(d_last),
    .m_axis_depth_tvalid(d_valid), .m_axis_depth_tready(m_axis_depth_tready),
    .m_axis_hist_tdata(h_data), .m_axis_hist_tlast(h_last), .m_axis_hist_tvalid(h_valid),
    .m_axis_hist_tready(m_axis_hist_tready)
  );

  // ---------------------------------------------------------------- environment
  logic init = 1'b1;
  always @(posedge clk) init <= 1'b0;
  always @(*) assume (rst == init);

  logic [16*FLASH_P-1:0] p_td;
  logic [FLASH_P-1:0]    p_tu, p_tl, p_tv, p_tr;
  logic                  p_awv, p_awr, p_wv, p_wr, p_arv, p_arr, p_rst;
  logic [7:0]            p_awa;
  logic [31:0]           p_wd;
  logic [3:0]            p_ws;
  logic [8+LW-1:0]       p_ara;
  always @(posedge clk) begin
    p_td <= s_axis_evt_tdata; p_tu <= s_axis_evt_tuser; p_tl <= s_axis_evt_tlast; p_tv <= s_axis_evt_tvalid;
    p_tr <= tready; p_awv <= s_axil_awvalid; p_awr <= awready; p_wv <= s_axil_wvalid; p_wr <= wready;
    p_arv <= s_axil_arvalid; p_arr <= arready; p_awa <= s_axil_awaddr; p_wd <= s_axil_wdata;
    p_ws <= s_axil_wstrb; p_ara <= s_axil_araddr; p_rst <= rst;
  end
  always @(*) begin
    if (rst) assume (s_axis_evt_tvalid == '0 && !s_axil_awvalid && !s_axil_wvalid && !s_axil_arvalid);
`ifdef FV_NOWRITE
    assume (!s_axil_awvalid && !s_axil_wvalid);
`endif
    if (!init && !p_rst) begin
      for (int k = 0; k < FLASH_P; k++)
        if (p_tv[k] && !p_tr[k])
          assume (s_axis_evt_tvalid[k] && s_axis_evt_tdata[16*k +: 16] == p_td[16*k +: 16] &&
                  s_axis_evt_tuser[k] == p_tu[k] && s_axis_evt_tlast[k] == p_tl[k]);
      if (p_awv && !p_awr) assume (s_axil_awvalid && s_axil_awaddr == p_awa);
      if (p_wv && !p_wr)   assume (s_axil_wvalid && s_axil_wdata == p_wd && s_axil_wstrb == p_ws);
      if (p_arv && !p_arr) assume (s_axil_arvalid && s_axil_araddr == p_ara);
    end
  end

  // ---------------------------------------------------------------- G3: P-wide output hold
  logic                  p_dv, p_dr;
  logic [32*FLASH_P-1:0] p_dd;
  logic [FLASH_P-1:0]    p_du, p_dl;
  always @(posedge clk) begin
    p_dv <= d_valid; p_dr <= m_axis_depth_tready; p_dd <= d_data; p_du <= d_user; p_dl <= d_last;
  end
  always @(*) begin
    if (!init && !p_rst && p_dv && !p_dr)
      assert (d_valid && d_data == p_dd && d_user == p_du && d_last == p_dl);         // G3
  end

`ifdef FV_STUB
  // ---------------------------------------------------------------- G1, G2, G4 (lanes = stubs)
  // f_l_* are undriven here and connected to the stub lanes' outputs by `connect -set` in formal/flash.sby
  logic [FLASH_P-1:0]    f_l_dv, f_l_dr, f_l_du, f_l_dl, f_l_rv, f_l_bv, f_l_arr, f_l_awr, f_l_wr;
  logic [32*FLASH_P-1:0] f_l_dd, f_l_rd;
  logic [LW-1:0]         f_rsel_q;
  logic [FLASH_P-1:0]    f_awh, f_wh;      // stub lanes' AW / W holding flags (aux invariant: all lanes equal)
  // what each stub lane sees on its own ports (input / hist routing, G5)
  logic [16*FLASH_P-1:0] f_l_td, f_l_hd;
  logic [FLASH_P-1:0]    f_l_tu, f_l_tl, f_l_tv, f_l_tr, f_l_hv, f_l_hl, f_l_hr;
  logic [LW-1:0]         sel_m;            // reference model of the read lane
  logic [LW-1:0]         sel_n;
  assign sel_n = (FLASH_P > 1 && 32'(s_axil_araddr[8 +: LW]) < FLASH_P) ? s_axil_araddr[8 +: LW] : '0;
  always @(posedge clk) begin
    if (rst) sel_m <= '0;
    else if (s_axil_arvalid && arready) sel_m <= sel_n;
  end
  always @(*) begin
    if (!init) begin
      assert (d_valid == &f_l_dv);                                                    // G2
      for (int k = 0; k < FLASH_P; k++) begin
        assert ((f_l_dv[k] && f_l_dr[k]) == (d_valid && m_axis_depth_tready));       // G1
        if (d_valid)
          assert (d_data[32*k +: 32] == f_l_dd[32*k +: 32] && d_user[k] == f_l_du[k] &&
                  d_last[k] == f_l_dl[k]);                                            // G2
        assert (f_l_td[16*k +: 16] == s_axis_evt_tdata[16*k +: 16] && f_l_tu[k] == s_axis_evt_tuser[k] &&
                f_l_tl[k] == s_axis_evt_tlast[k] && f_l_tv[k] == s_axis_evt_tvalid[k] &&
                tready[k] == f_l_tr[k]);                                              // G5
        assert (h_data[16*k +: 16] == f_l_hd[16*k +: 16] && h_last[k] == f_l_hl[k] && h_valid[k] == f_l_hv[k] &&
                f_l_hr[k] == m_axis_hist_tready[k]);                                  // G5
        assert (f_l_rv[k] == rvalid && f_l_bv[k] == bvalid && f_l_arr[k] == arready &&
                f_l_awr[k] == awready && f_l_wr[k] == wready);                        // G4
      end
      assert (f_awh == {FLASH_P{f_awh[0]}} && f_wh == {FLASH_P{f_wh[0]}});              // G4 (aux)
      assert (f_rsel_q == sel_m);                                                     // G4 (aux)
      if (rvalid) assert (rdata == f_l_rd[32*sel_m +: 32]);                          // G4
    end
  end
`else
  // ---------------------------------------------------------------- L1-L4 (real lanes)
  (* anyconst *) logic [5:0] f_n;            // tracked ordinal (pixel / P-wide beat)
  logic [5:0] n_out;                          // P-wide beats emitted
  always @(posedge clk) begin
    if (rst) n_out <= '0;
    else if (d_valid && m_axis_depth_tready && n_out != 6'h3F) n_out <= n_out + 6'd1;
  end
  for (genvar k = 0; k < FLASH_P; k++) begin : g_l
    logic [5:0] n_in;                         // pixels completed (TLAST accepted)
    logic       first, rec_sof, rec_last;
    logic [5:0] col;                          // reference column (§3.2, W_eff = 32)
    logic [4:0] hcnt;
    logic       acc, psof, sof_px;
    logic [5:0] pcol;                         // column of the pixel whose beat is accepted
    assign acc    = s_axis_evt_tvalid[k] && tready[k];
    assign sof_px = first ? s_axis_evt_tuser[k] : psof;
    assign pcol   = sof_px ? 6'd0 : col;
    always @(posedge clk) begin
      if (rst) begin
        n_in <= '0; first <= 1'b1; col <= '0; psof <= 1'b0; rec_sof <= 1'b0; rec_last <= 1'b0; hcnt <= '0;
      end else begin
        if (acc) begin
          first <= s_axis_evt_tlast[k];
          if (first) psof <= s_axis_evt_tuser[k];
          if (first && n_in == f_n) rec_sof <= s_axis_evt_tuser[k];
          if (s_axis_evt_tlast[k]) begin
            if (n_in != 6'h3F) n_in <= n_in + 6'd1;
            if (n_in == f_n) rec_last <= (pcol == 6'd31);
            col <= (pcol == 6'd31) ? 6'd0 : pcol + 6'd1;
          end
        end
        if (h_valid[k] && m_axis_hist_tready[k]) hcnt <= (hcnt == 5'd15) ? 5'd0 : hcnt + 5'd1;
      end
    end
    always @(*) begin
      if (!rst && !init) begin
        if (d_valid) assert (n_in > n_out);                                           // L1
        if (d_valid && n_out == f_n) assert (d_user[k] == rec_sof && d_last[k] == rec_last);  // L2, L3
        if (h_valid[k]) assert (h_last[k] == (hcnt == 5'd15));                        // L4
      end
    end
  end
`ifdef FV_REACH
  // witness search (task reach_lanes): abc bmc3 must FAIL this, i.e. find a P-wide beat with both TUSERs set
  always @(*) if (!rst && !init) assert (!(d_valid && m_axis_depth_tready && &d_user));
`else
  always @(*) if (!rst && !init) cover (d_valid && m_axis_depth_tready && &d_user);
`endif
  /* verilator lint_off UNUSEDSIGNAL */
  logic unused_fv;
  assign unused_fv = ^{bresp, rresp, rdata, d_data, h_data, rvalid, bvalid};
  /* verilator lint_on UNUSEDSIGNAL */
`endif
endmodule
