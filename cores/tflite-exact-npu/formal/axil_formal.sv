// Formal harness for rtl/axil_regs.sv (SymbiYosys, yosys 0.33, immediate assertions + $past).
// Assumes AXI4-Lite master rules on the inputs, proves slave rules on the outputs:
//   A1 BVALID stays high until BREADY; A2 RVALID stays high and RDATA stable until RREADY;
//   A3 BRESP/RRESP are OKAY; A4 every BVALID is preceded by an accepted AW and W;
//   A5 every RVALID is preceded by an accepted AR; A6 no memory-window write while busy;
//   A7 at most one write response / read response outstanding.
module axil_formal (input logic clk);
    (* anyseq *) logic [7:0]  awaddr, araddr;
    (* anyseq *) logic        awvalid, wvalid, bready, arvalid, rready;
    (* anyseq *) logic [31:0] wdata;
    (* anyseq *) logic [3:0]  wstrb;
    (* anyseq *) logic        busy, done_set, err_set;
    (* anyseq *) logic [3:0]  err_code_in;
    (* anyseq *) logic [127:0] mem_rdata;
    (* anyseq *) logic [31:0] p0, p1, p2, p3, p4, p5;
    (* anyseq *) logic [511:0] pl;
    logic rst;
    logic awready, wready, bvalid, arready, rvalid;
    logic [1:0] bresp, rresp;
    logic [31:0] rdata;
    logic ctrl_run, soft_reset, oneshot, irq, mem_we, mem_re;
    logic [10:0] num_layers;
    logic [2:0] mem_sel;
    logic [13:0] mem_addr;
    logic [127:0] mem_wdata;

    axil_regs dut (
        .clk(clk), .rst(rst),
        .s_axil_awaddr(awaddr), .s_axil_awvalid(awvalid), .s_axil_awready(awready),
        .s_axil_wdata(wdata), .s_axil_wstrb(wstrb), .s_axil_wvalid(wvalid), .s_axil_wready(wready),
        .s_axil_bresp(bresp), .s_axil_bvalid(bvalid), .s_axil_bready(bready),
        .s_axil_araddr(araddr), .s_axil_arvalid(arvalid), .s_axil_arready(arready),
        .s_axil_rdata(rdata), .s_axil_rresp(rresp), .s_axil_rvalid(rvalid), .s_axil_rready(rready),
        .ctrl_run(ctrl_run), .soft_reset(soft_reset), .oneshot(oneshot), .num_layers(num_layers), .irq(irq),
        .busy(busy), .done_set(done_set), .err_set(err_set), .err_code_in(err_code_in),
        .mem_we(mem_we), .mem_re(mem_re), .mem_sel(mem_sel), .mem_addr(mem_addr), .mem_wdata(mem_wdata),
        .mem_rdata(mem_rdata), .perf_total(p0), .perf_mac(p1), .perf_wload(p2), .perf_ppu(p3),
        .perf_pool(p4), .img_count(p5), .perf_layer(pl));

    logic past_valid = 1'b0;
    always_ff @(posedge clk) past_valid <= 1'b1;
    assign rst = !past_valid;

    // outstanding-transaction bookkeeping
    logic [1:0] aw_acc, w_acc, ar_acc;   // accepted-but-unanswered counts
    initial begin aw_acc = 0; w_acc = 0; ar_acc = 0; end
    always_ff @(posedge clk) begin
        if (rst) begin aw_acc <= 0; w_acc <= 0; ar_acc <= 0; end
        else begin
            aw_acc <= aw_acc + (awvalid && awready) - (bvalid && bready);
            w_acc  <= w_acc  + (wvalid && wready)   - (bvalid && bready);
            ar_acc <= ar_acc + (arvalid && arready) - (rvalid && rready);
        end
    end

    always_ff @(posedge clk) begin
        if (past_valid && !$past(rst)) begin
            // ---- master assumptions: VALID held and payload stable until READY
            if ($past(awvalid && !awready)) assume (awvalid && awaddr == $past(awaddr));
            if ($past(wvalid && !wready))   assume (wvalid && wdata == $past(wdata) && wstrb == $past(wstrb));
            if ($past(arvalid && !arready)) assume (arvalid && araddr == $past(araddr));
            // ---- slave rules
            if ($past(bvalid && !bready)) assert (bvalid);                                  // A1
            if ($past(rvalid && !rready)) assert (rvalid && rdata == $past(rdata));         // A2
        end
        if (!rst) begin
            if (bvalid) assert (bresp == 2'b00);                                            // A3
            if (rvalid) assert (rresp == 2'b00);
            if (bvalid) assert (aw_acc != 0 && w_acc != 0);                                 // A4
            if (rvalid) assert (ar_acc != 0);                                               // A5
            if (mem_we) assert (!busy);                                                     // A6
            assert (aw_acc <= 1 && w_acc <= 1 && ar_acc <= 1);                              // A7
        end
    end
endmodule
