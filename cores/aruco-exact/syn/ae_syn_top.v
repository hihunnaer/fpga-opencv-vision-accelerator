// ae_syn_top.v - pin-limited wrapper used only for ECP5 P&R timing/area runs.
// The real interfaces (192-bit m_axis_cand, AXI4-Lite) exceed the package pins,
// so the AXI-Lite request inputs come from a serial-load shift register and the
// wide outputs are XOR-folded (every output bit stays observable -> nothing is
// optimised away). Not a functional board design.
module ae_syn_top (
    input  wire        clk,
    input  wire        rst_n,
    input  wire [7:0]  vid_tdata,
    input  wire        vid_tvalid,
    output wire        vid_tready,
    input  wire        vid_tuser,
    input  wire        vid_tlast,
    output wire [15:0] cand_fold,
    output wire        cand_tvalid,
    input  wire        cand_tready,
    output wire        cand_tlast,
    input  wire        cfg_sin,
    input  wire        cfg_load,
    output wire [7:0]  axil_fold,
    output wire [5:0]  axil_flags
);
    reg [53:0] sh, hold;
    always @(posedge clk) begin
        sh <= {sh[52:0], cfg_sin};
        if (cfg_load) hold <= sh;
    end
    wire [191:0] td;
    wire [31:0]  rdata;
    wire [1:0]   bresp, rresp;
    wire awready, wready, bvalid, arready, rvalid;
    aruco_frontend u (
        .clk(clk), .rst_n(rst_n),
        .s_axis_video_tdata(vid_tdata), .s_axis_video_tvalid(vid_tvalid), .s_axis_video_tready(vid_tready),
        .s_axis_video_tuser(vid_tuser), .s_axis_video_tlast(vid_tlast),
        .m_axis_cand_tdata(td), .m_axis_cand_tvalid(cand_tvalid), .m_axis_cand_tready(cand_tready),
        .m_axis_cand_tlast(cand_tlast),
        .s_axil_awaddr(hold[7:0]), .s_axil_awvalid(hold[8]), .s_axil_awready(awready),
        .s_axil_wdata(hold[40:9]), .s_axil_wstrb(hold[44:41]), .s_axil_wvalid(hold[45]), .s_axil_wready(wready),
        .s_axil_bresp(bresp), .s_axil_bvalid(bvalid), .s_axil_bready(hold[46]),
        .s_axil_araddr({hold[52:47], 2'b00}), .s_axil_arvalid(hold[53]), .s_axil_arready(arready),
        .s_axil_rdata(rdata), .s_axil_rresp(rresp), .s_axil_rvalid(rvalid), .s_axil_rready(hold[46]));
    genvar i;
    generate for (i = 0; i < 16; i = i + 1) begin : g_fold
        assign cand_fold[i] = ^td[i*12 +: 12];
    end endgenerate
    assign axil_fold = rdata[7:0] ^ rdata[15:8] ^ rdata[23:16] ^ rdata[31:24];
    assign axil_flags = {awready, wready, bvalid ^ bresp[0] ^ bresp[1], arready, rvalid ^ rresp[0] ^ rresp[1], 1'b0};
endmodule
