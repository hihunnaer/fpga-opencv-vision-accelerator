// Synthesis / P&R wrapper for the generated --overlay top rtl/generated/F<F>_ovl (syn/synth_ecp5_ovl.sh).
// Same as syn/streamdet_syn_top.sv plus the 28 m_axis_vid pins. To fit the 205 user IOs of the
// CABGA381 package, s_axil_wstrb is tied to 4'hF inside the wrapper (4 pins saved; WSTRB merging in
// sd_axil_csr is then constant-folded, a few LUTs -- noted in reports/overlay.md).
// The verification-only monitor port mon_head_* (225 pins with the 14-channel head, 193 with 12) does not fit the LFE5U-85F CABGA381
// package (205 user IO) together with the functional ports (178 pins), so it is left
// unconnected here. No logic is lost: mon_head_data is a plain alias of the head->peak stream
// hd_data, which sd_peak consumes in full (10 logits + w + h [+ dx + dy]), and mon_head_valid = hd_valid &
// hd_ready. Every other port of streamdet_top is a pin.
`default_nettype none
module streamdet_ovl_syn_top (
    input  wire         clk,
    input  wire         rst_n,
    input  wire [7:0]   s_axis_tdata,
    input  wire         s_axis_tvalid,
    output wire         s_axis_tready,
    input  wire         s_axis_tuser,
    input  wire         s_axis_tlast,
    output wire [63:0]  m_axis_tdata,
    output wire         m_axis_tvalid,
    input  wire         m_axis_tready,
    output wire         m_axis_tlast,
    output wire [23:0]  m_axis_vid_tdata,
    output wire         m_axis_vid_tvalid,
    input  wire         m_axis_vid_tready,
    output wire         m_axis_vid_tuser,
    output wire         m_axis_vid_tlast,
    input  wire [7:0]   s_axil_awaddr,
    input  wire         s_axil_awvalid,
    output wire         s_axil_awready,
    input  wire [31:0]  s_axil_wdata,
    input  wire         s_axil_wvalid,
    output wire         s_axil_wready,
    output wire [1:0]   s_axil_bresp,
    output wire         s_axil_bvalid,
    input  wire         s_axil_bready,
    input  wire [7:0]   s_axil_araddr,
    input  wire         s_axil_arvalid,
    output wire         s_axil_arready,
    output wire [31:0]  s_axil_rdata,
    output wire [1:0]   s_axil_rresp,
    output wire         s_axil_rvalid,
    input  wire         s_axil_rready
);
    /* verilator lint_off PINCONNECTEMPTY */
    streamdet_top u_top (
        .clk(clk), .rst_n(rst_n),
        .s_axis_tdata(s_axis_tdata), .s_axis_tvalid(s_axis_tvalid), .s_axis_tready(s_axis_tready),
        .s_axis_tuser(s_axis_tuser), .s_axis_tlast(s_axis_tlast),
        .m_axis_tdata(m_axis_tdata), .m_axis_tvalid(m_axis_tvalid), .m_axis_tready(m_axis_tready),
        .m_axis_tlast(m_axis_tlast),
        .m_axis_vid_tdata(m_axis_vid_tdata), .m_axis_vid_tvalid(m_axis_vid_tvalid),
        .m_axis_vid_tready(m_axis_vid_tready), .m_axis_vid_tuser(m_axis_vid_tuser),
        .m_axis_vid_tlast(m_axis_vid_tlast),
        .s_axil_awaddr(s_axil_awaddr), .s_axil_awvalid(s_axil_awvalid), .s_axil_awready(s_axil_awready),
        .s_axil_wdata(s_axil_wdata), .s_axil_wstrb(4'hF), .s_axil_wvalid(s_axil_wvalid),
        .s_axil_wready(s_axil_wready), .s_axil_bresp(s_axil_bresp), .s_axil_bvalid(s_axil_bvalid),
        .s_axil_bready(s_axil_bready), .s_axil_araddr(s_axil_araddr), .s_axil_arvalid(s_axil_arvalid),
        .s_axil_arready(s_axil_arready), .s_axil_rdata(s_axil_rdata), .s_axil_rresp(s_axil_rresp),
        .s_axil_rvalid(s_axil_rvalid), .s_axil_rready(s_axil_rready),
        .mon_head_valid(), .mon_head_data());
    /* verilator lint_on PINCONNECTEMPTY */
endmodule
`default_nettype wire
