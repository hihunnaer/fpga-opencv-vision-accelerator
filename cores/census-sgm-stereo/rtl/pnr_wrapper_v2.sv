// Place-and-route wrapper for stereo_top (not part of the IP); same scheme as pnr_wrapper:
// LFSR stream inputs, serial AXI-Lite access, every output XOR-folded into one registered pin.
module pnr_wrapper_v2 #(
    parameter D = 64,
    parameter PATHS = 4,
    parameter II = 1,
    parameter WTA_REG_EVERY = 2,
    parameter DIAG_MIN_REG_EVERY = 0,
    parameter G = 4,
    parameter LOGN = 5,
    parameter RECT_ONLY = 0
) (
    input  wire clk,
    input  wire rst,
    input  wire cfg_sdi,      // serial {addr[8:0], data[31:0]}
    input  wire cfg_sh,
    input  wire cfg_wr,
    input  wire cfg_rd,
    output reg  dout
);
    reg [31:0] lfsr;
    always @(posedge clk)
        if (rst) lfsr <= 32'hACE1_2026;
        else lfsr <= {lfsr[30:0], lfsr[31] ^ lfsr[21] ^ lfsr[1] ^ lfsr[0]};

    reg [40:0] sh;
    always @(posedge clk) if (cfg_sh) sh <= {sh[39:0], cfg_sdi};

    reg aw, ar;
    wire awready, wready, bvalid, arready, rvalid;
    wire [1:0] bresp, rresp;
    wire [31:0] rdata;
    always @(posedge clk) begin
        if (rst) begin aw <= 1'b0; ar <= 1'b0; end
        else begin
            if (cfg_wr) aw <= 1'b1; else if (awready) aw <= 1'b0;
            if (cfg_rd) ar <= 1'b1; else if (arready) ar <= 1'b0;
        end
    end

    wire        s_tready, m_tvalid, m_tuser, m_tlast;
    wire [(RECT_ONLY != 0 ? 16 : 8)-1:0] m_tdata;
    stereo_top #(.D(D), .PATHS(PATHS), .II(II), .WTA_REG_EVERY(WTA_REG_EVERY),
                 .DIAG_MIN_REG_EVERY(DIAG_MIN_REG_EVERY), .G(G), .LOGN(LOGN), .RECT_ONLY(RECT_ONLY)) u_dut (
        .clk(clk), .rst(rst),
        .s_axis_tdata(lfsr[15:0]), .s_axis_tvalid(lfsr[16] | lfsr[17]), .s_axis_tready(s_tready),
        .s_axis_tuser(lfsr[18] & lfsr[19] & lfsr[20]), .s_axis_tlast(lfsr[21] & lfsr[22]),
        .m_axis_tdata(m_tdata), .m_axis_tvalid(m_tvalid), .m_axis_tready(lfsr[23] | lfsr[24]),
        .m_axis_tuser(m_tuser), .m_axis_tlast(m_tlast),
        .s_axil_awaddr(sh[40:32]), .s_axil_awvalid(aw), .s_axil_awready(awready),
        .s_axil_wdata(sh[31:0]), .s_axil_wstrb(4'hF), .s_axil_wvalid(aw), .s_axil_wready(wready),
        .s_axil_bresp(bresp), .s_axil_bvalid(bvalid), .s_axil_bready(1'b1),
        .s_axil_araddr(sh[40:32]), .s_axil_arvalid(ar), .s_axil_arready(arready),
        .s_axil_rdata(rdata), .s_axil_rresp(rresp), .s_axil_rvalid(rvalid), .s_axil_rready(1'b1));

    always @(posedge clk)
        dout <= ^{m_tdata, m_tvalid, m_tuser, m_tlast, s_tready, rdata, rresp, rvalid, bresp, bvalid, wready};
endmodule
