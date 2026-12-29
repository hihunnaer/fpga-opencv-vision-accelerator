// Icarus (iverilog -g2012) frame-level test of isp_top: proves the top
// simulates in Icarus 12 (used by the cocotb AWB firmware loop) and is
// bit-exact there too.  Vectors from tb/unit/gen_top_vectors.py:
//   regs.hex : "aa dddddddd" AXI-Lite writes (gamma tables included)
//   in.hex   : input beats  {eol, sof, data[15:0]}
//   exp.hex  : expected m_axis beats {tlast, tuser, tdata[23:0]}
//   chk.hex  : "aa dddddddd" register reads compared after the frames
// Random TVALID / TREADY (seeded).  Prints "UNIT_TOP PASS" or "UNIT_TOP FAIL".
`timescale 1ns/1ps
module tb_isp_top_icarus;
    localparam MAXN = 1 << 16;
    logic clk = 0, rst = 1;
    always #5 clk = ~clk;

    logic [15:0] s_tdata;  logic s_tuser, s_tlast, s_tvalid, s_tready;
    logic [23:0] m_tdata;  logic m_tuser, m_tlast, m_tvalid, m_tready;
    logic [7:0]  awaddr, araddr; logic awvalid, awready, wvalid, wready, bvalid, bready, arvalid, arready, rvalid, rready;
    logic [31:0] wdata, rdata; logic [3:0] wstrb; logic [1:0] bresp, rresp;
    logic dem_v, gam_v, irq; logic [35:0] dem_rgb; logic [23:0] gam_rgb;

    isp_top dut (
        .clk, .rst,
        .s_axis_tdata(s_tdata), .s_axis_tuser(s_tuser), .s_axis_tlast(s_tlast), .s_axis_tvalid(s_tvalid), .s_axis_tready(s_tready),
        .m_axis_tdata(m_tdata), .m_axis_tuser(m_tuser), .m_axis_tlast(m_tlast), .m_axis_tvalid(m_tvalid), .m_axis_tready(m_tready),
        .s_axil_awaddr(awaddr), .s_axil_awvalid(awvalid), .s_axil_awready(awready),
        .s_axil_wdata(wdata), .s_axil_wstrb(wstrb), .s_axil_wvalid(wvalid), .s_axil_wready(wready),
        .s_axil_bresp(bresp), .s_axil_bvalid(bvalid), .s_axil_bready(bready),
        .s_axil_araddr(araddr), .s_axil_arvalid(arvalid), .s_axil_arready(arready),
        .s_axil_rdata(rdata), .s_axil_rresp(rresp), .s_axil_rvalid(rvalid), .s_axil_rready(rready),
        .dbg_dem_valid(dem_v), .dbg_dem_rgb(dem_rgb), .dbg_gam_valid(gam_v), .dbg_gam_rgb(gam_rgb), .irq
    );

    logic [39:0] regs [0:MAXN-1];
    logic [39:0] chks [0:255];
    logic [17:0] ins  [0:MAXN-1];
    logic [25:0] exps [0:MAXN-1];
    integer n_regs, n_chk, n_in, n_exp, errors, seed;
    string dir;

    task automatic axil_write(input [7:0] a, input [31:0] d);
        @(negedge clk); awaddr = a; awvalid = 1; wdata = d; wstrb = 4'hF; wvalid = 1;
        while (awvalid || wvalid) begin
            @(posedge clk);
            if (awready) awvalid <= 0;
            if (wready)  wvalid  <= 0;
            @(negedge clk);
        end
        while (!bvalid) @(negedge clk);
        @(negedge clk);
    endtask

    task automatic axil_read(input [7:0] a, output [31:0] d);
        @(negedge clk); araddr = a; arvalid = 1;
        @(posedge clk); while (!arready) @(posedge clk);
        @(negedge clk); arvalid = 0;
        while (!rvalid) @(negedge clk);
        d = rdata;
        @(negedge clk);
    endtask

    // input driver + output checker (one clocked process; pre-edge values are sampled)
    logic streaming = 0;
    integer ii, oi, nxt;
    always @(posedge clk) begin
        if (rst || !streaming) begin
            s_tvalid <= 1'b0;
            m_tready <= 1'b0;
        end else begin
            nxt = (s_tvalid && s_tready) ? ii + 1 : ii;
            if (!s_tvalid || s_tready) begin
                if (nxt < n_in && ($urandom % 100) < 70) begin
                    s_tvalid <= 1'b1;
                    {s_tlast, s_tuser, s_tdata} <= ins[nxt];
                end else s_tvalid <= 1'b0;
            end
            ii <= nxt;
            m_tready <= ($urandom % 100) < 60;
            if (m_tvalid && m_tready) begin
                if (oi >= n_exp) begin
                    errors = errors + 1;
                    $display("unexpected beat %0d: %h", oi, {m_tlast, m_tuser, m_tdata});
                end else if ({m_tlast, m_tuser, m_tdata} !== exps[oi]) begin
                    errors = errors + 1;
                    if (errors < 10) $display("beat %0d: got %h exp %h", oi, {m_tlast, m_tuser, m_tdata}, exps[oi]);
                end
                oi <= oi + 1;
            end
        end
    end

    integer k, fd, r;
    logic [31:0] rd;
    initial begin
        if (!$value$plusargs("dir=%s", dir)) dir = "build/unit_top";
        errors = 0; ii = 0; oi = 0;
        s_tvalid = 0; m_tready = 0; awvalid = 0; wvalid = 0; arvalid = 0; bready = 1; rready = 1;
        awaddr = 0; araddr = 0; wdata = 0; wstrb = 0;
        fd = $fopen({dir, "/sizes.txt"}, "r");
        r = $fscanf(fd, "%d %d %d %d", n_regs, n_in, n_exp, n_chk);
        $fclose(fd);
        $readmemh({dir, "/regs.hex"}, regs, 0, n_regs - 1);
        $readmemh({dir, "/in.hex"}, ins, 0, n_in - 1);
        $readmemh({dir, "/exp.hex"}, exps, 0, n_exp - 1);
        $readmemh({dir, "/chk.hex"}, chks, 0, n_chk - 1);
        repeat (4) @(posedge clk);
        rst = 0;
        for (k = 0; k < n_regs; k = k + 1) axil_write(regs[k][39:32], regs[k][31:0]);
        streaming = 1;
        k = 0;
        while ((ii < n_in || oi < n_exp) && k < 2000000) begin @(posedge clk); k = k + 1; end
        repeat (200) @(posedge clk);
        if (k >= 2000000) begin errors = errors + 1; $display("TIMEOUT ii=%0d/%0d oi=%0d/%0d", ii, n_in, oi, n_exp); end
        for (k = 0; k < n_chk; k = k + 1) begin
            axil_read(chks[k][39:32], rd);
            if (rd !== chks[k][31:0]) begin
                errors = errors + 1;
                $display("reg 0x%h: got %h exp %h", chks[k][39:32], rd, chks[k][31:0]);
            end
        end
        if (errors == 0) $display("UNIT_TOP PASS beats=%0d", oi);
        else             $display("UNIT_TOP FAIL errors=%0d", errors);
        $finish;
    end
endmodule
