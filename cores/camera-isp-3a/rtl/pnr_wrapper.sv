// pnr_wrapper -- place-and-route / synthesis harness for isp_top.
// Every isp_top input is driven from free-running LFSRs (including the
// AXI4-Lite channels, so the register file, shadow set and gamma port B
// stay live); every output is registered and XOR-folded onto 4 pins, so no
// logic can be optimised away and the pin count stays tiny.
module pnr_wrapper (
    input  logic       clk,
    input  logic       rst,
    output logic [3:0] dout
);
    // the reset pin is registered before use (harness: no pin-to-logic path, bug_log #35)
    logic rst_q;
    always_ff @(posedge clk) rst_q <= rst;
    // ------------------------------------------------------------------
    // stimulus: 4 x 32-bit Galois LFSRs (x^32 + x^22 + x^2 + x + 1)
    // ------------------------------------------------------------------
    logic [127:0] lf;
    function automatic [31:0] lfsr_step(input logic [31:0] s);
        lfsr_step = s[0] ? ((s >> 1) ^ 32'h8020_0003) : (s >> 1);
    endfunction
    always_ff @(posedge clk) begin
        if (rst_q) begin
            lf <= {32'hACE1_2468, 32'h1357_9BDF, 32'hDEAD_BEEF, 32'h0BAD_F00D};
        end else begin
            lf[31:0]   <= lfsr_step(lf[31:0]);
            lf[63:32]  <= lfsr_step(lf[63:32]);
            lf[95:64]  <= lfsr_step(lf[95:64]);
            lf[127:96] <= lfsr_step(lf[127:96]);
        end
    end

    // registered stimulus (keeps the LFSR fan-out off the DUT input paths)
    logic [15:0] s_tdata;
    logic        s_tuser, s_tlast, s_tvalid, m_tready;
    logic [7:0]  awaddr, araddr;
    logic [31:0] wdata;
    logic [3:0]  wstrb;
    logic        awvalid, wvalid, bready, arvalid, rready;
    always_ff @(posedge clk) begin
        s_tdata  <= lf[15:0];
        s_tuser  <= &lf[25:16];          // rare SOF
        s_tlast  <= &lf[31:26];          // occasional EOL
        s_tvalid <= lf[32] | lf[33];
        m_tready <= lf[34] | lf[35] | lf[36];
        awaddr   <= {lf[43:38], 2'b00};
        araddr   <= {lf[49:44], 2'b00};
        wdata    <= lf[95:64];
        wstrb    <= lf[99:96];
        awvalid  <= &lf[102:100];
        wvalid   <= &lf[105:103];
        bready   <= lf[106];
        arvalid  <= lf[107] & lf[108];
        rready   <= lf[109];
    end

    // ------------------------------------------------------------------
    // DUT
    // ------------------------------------------------------------------
    logic        s_tready, m_tvalid, m_tuser, m_tlast;
    logic [23:0] m_tdata;
    logic        awready, wready, bvalid, arready, rvalid;
    logic [1:0]  bresp, rresp;
    logic [31:0] rdata;
    logic        dem_v, gam_v, irq;
    /* verilator lint_off UNUSEDSIGNAL */
    logic [11:0] wlive;                   // used only by the 2 px/clk stripe wrapper
    /* verilator lint_on UNUSEDSIGNAL */
    logic [35:0] dem_rgb;
    logic [23:0] gam_rgb;

    isp_top u_isp (
        .clk, .rst(rst_q),
        .s_axis_tdata(s_tdata), .s_axis_tuser(s_tuser), .s_axis_tlast(s_tlast),
        .s_axis_tvalid(s_tvalid), .s_axis_tready(s_tready),
        .m_axis_tdata(m_tdata), .m_axis_tuser(m_tuser), .m_axis_tlast(m_tlast),
        .m_axis_tvalid(m_tvalid), .m_axis_tready(m_tready),
        .s_axil_awaddr(awaddr), .s_axil_awvalid(awvalid), .s_axil_awready(awready),
        .s_axil_wdata(wdata), .s_axil_wstrb(wstrb), .s_axil_wvalid(wvalid), .s_axil_wready(wready),
        .s_axil_bresp(bresp), .s_axil_bvalid(bvalid), .s_axil_bready(bready),
        .s_axil_araddr(araddr), .s_axil_arvalid(arvalid), .s_axil_arready(arready),
        .s_axil_rdata(rdata), .s_axil_rresp(rresp), .s_axil_rvalid(rvalid), .s_axil_rready(rready),
        .dbg_dem_valid(dem_v), .dbg_dem_rgb(dem_rgb), .dbg_gam_valid(gam_v), .dbg_gam_rgb(gam_rgb),
        .irq,
        .cfg_width_live(wlive)
    );

    // ------------------------------------------------------------------
    // observation: register all outputs, XOR-fold to 4 pins
    // ------------------------------------------------------------------
    localparam integer OW = 1 + 24 + 3 + 5 + 4 + 32 + 2 + 36 + 24 + 1;   // 132
    logic [OW-1:0] obs, obs_r;
    assign obs = {s_tready, m_tdata, m_tuser, m_tlast, m_tvalid,
                  awready, wready, bvalid, arready, rvalid, bresp, rresp, rdata,
                  dem_v, gam_v, dem_rgb, gam_rgb, irq};
    // two registered fold levels (OW -> 16 -> 4): a one-level fold of ~40 inputs per pin
    // became the critical path of the harness itself once the design grew (bug_log #35)
    logic [15:0] part, part_r;
    logic [3:0]  fold;
    integer k;
    always_comb begin
        part = 16'd0;
        for (k = 0; k < OW; k = k + 1) part[k % 16] = part[k % 16] ^ obs_r[k];
        fold = 4'd0;
        for (k = 0; k < 16; k = k + 1) fold[k % 4] = fold[k % 4] ^ part_r[k];
    end
    always_ff @(posedge clk) begin
        obs_r  <= obs;
        part_r <= part;
        dout   <= fold;
    end
endmodule
