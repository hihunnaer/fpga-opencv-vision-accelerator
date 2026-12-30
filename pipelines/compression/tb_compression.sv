// Two frames, no reset or reconfiguration between them. Drive at falling
// edges and observe handshakes at rising edges, before DUT register updates.
module tb_compression;
    `include "vectors/sizes.svh"
    localparam int PIXELS = W * H;
    localparam int ISP = 0, JPEG = 1;

    bit clk, run;
    bit rst = 1;
    always #5 clk = !clk;

    logic [15:0] raw_data;
    logic raw_sof, raw_eol, raw_valid, raw_ready;
    logic [7:0] jpg_data;
    logic jpg_last, jpg_valid, jpg_ready, isp_irq;
    logic [7:0] addr;
    logic [31:0] wdata, rdata [0:1];
    logic [1:0] awvalid, awready, wvalid, wready, bvalid, arvalid, arready, rvalid;
    logic [1:0] bresp [0:1], rresp [0:1];

    isp_jpeg_top dut (
        .clk, .rst, .isp_irq,
        .s_axis_tdata(raw_data), .s_axis_tuser(raw_sof), .s_axis_tlast(raw_eol),
        .s_axis_tvalid(raw_valid), .s_axis_tready(raw_ready),
        .m_axis_tdata(jpg_data), .m_axis_tlast(jpg_last),
        .m_axis_tvalid(jpg_valid), .m_axis_tready(jpg_ready),
        .isp_axil_awaddr(addr), .isp_axil_awvalid(awvalid[ISP]), .isp_axil_awready(awready[ISP]),
        .isp_axil_wdata(wdata), .isp_axil_wstrb(4'hf),
        .isp_axil_wvalid(wvalid[ISP]), .isp_axil_wready(wready[ISP]),
        .isp_axil_bresp(bresp[ISP]), .isp_axil_bvalid(bvalid[ISP]), .isp_axil_bready(1'b1),
        .isp_axil_araddr(addr), .isp_axil_arvalid(arvalid[ISP]), .isp_axil_arready(arready[ISP]),
        .isp_axil_rdata(rdata[ISP]), .isp_axil_rresp(rresp[ISP]),
        .isp_axil_rvalid(rvalid[ISP]), .isp_axil_rready(1'b1),
        .jpeg_axil_awaddr(addr), .jpeg_axil_awvalid(awvalid[JPEG]), .jpeg_axil_awready(awready[JPEG]),
        .jpeg_axil_wdata(wdata), .jpeg_axil_wstrb(4'hf),
        .jpeg_axil_wvalid(wvalid[JPEG]), .jpeg_axil_wready(wready[JPEG]),
        .jpeg_axil_bresp(bresp[JPEG]), .jpeg_axil_bvalid(bvalid[JPEG]), .jpeg_axil_bready(1'b1),
        .jpeg_axil_araddr(addr), .jpeg_axil_arvalid(arvalid[JPEG]), .jpeg_axil_arready(arready[JPEG]),
        .jpeg_axil_rdata(rdata[JPEG]), .jpeg_axil_rresp(rresp[JPEG]),
        .jpeg_axil_rvalid(rvalid[JPEG]), .jpeg_axil_rready(1'b1)
    );

    task automatic write_reg(input int bank, input logic [7:0] offset, input logic [31:0] value);
        bit aw_done, w_done;
        addr = offset;
        wdata = value;
        awvalid[bank] = 1;
        wvalid[bank] = 1;
        while (awvalid[bank] || wvalid[bank]) begin
            @(posedge clk);
            aw_done = awready[bank];
            w_done = wready[bank];
            @(negedge clk);
            if (aw_done) awvalid[bank] = 0;
            if (w_done) wvalid[bank] = 0;
        end
        do @(posedge clk); while (!bvalid[bank]);
        if (bresp[bank] !== 0) $fatal(1, "AXIL write error bank %d addr %h", bank, offset);
        @(negedge clk);
    endtask

    task automatic check_reg(input int bank, input logic [7:0] offset, input logic [31:0] expected);
        addr = offset;
        arvalid[bank] = 1;
        do @(posedge clk); while (!arready[bank]);
        @(negedge clk);
        arvalid[bank] = 0;
        do @(posedge clk); while (!rvalid[bank]);
        if (rresp[bank] !== 0 || rdata[bank] !== expected)
            $fatal(1, "AXIL bank %d addr %h got %h expected %h", bank, offset, rdata[bank], expected);
        @(negedge clk);
    endtask

    logic [7:0] gamma_lut [0:4095], qtables [0:127];
    logic [11:0] raw [0:2*PIXELS-1];
    logic [23:0] rgb [0:2*PIXELS-1];
    logic [7:0] jpg [0:TOTAL_BYTES-1];
    int nraw, nrgb, nbytes, cycles, raw_stalls, rgb_stalls, jpg_stalls, eoi_stalls;
    int rgb_file, first_file, second_file, counters;

    initial begin
        $readmemh("vectors/gamma.hex", gamma_lut);
        $readmemh("vectors/qtables.hex", qtables);
        $readmemh("vectors/raw.hex", raw);
        $readmemh("vectors/rgb.hex", rgb);
        $readmemh("vectors/jpeg.hex", jpg);
        rgb_file = $fopen("isp.rgb", "wb");
        if (rgb_file == 0) $fatal(1, "cannot open ISP capture");
        first_file = $fopen("image.jpg", "wb");
        second_file = $fopen("texture.jpg", "wb");
        if (first_file == 0 || second_file == 0) $fatal(1, "cannot open JPEG outputs");
        awvalid = 0;
        wvalid = 0;
        arvalid = 0;
        repeat (8) @(negedge clk);
        rst = 0;
        write_reg(ISP, 8'h08, 0);
        write_reg(JPEG, 8'h08, 0);
        write_reg(ISP, 8'h0c, W);
        write_reg(ISP, 8'h10, H);
        write_reg(ISP, 8'h70, 1); // CSC_MODE = RGB
        for (int c = 0; c < 3; ++c) begin
            write_reg(ISP, 8'h64, c);
            write_reg(ISP, 8'h68, 0);
            for (int k = 0; k < 4096; ++k)
                write_reg(ISP, 8'h6c, {24'd0, gamma_lut[k]});
        end
        write_reg(JPEG, 8'h0c, W);
        write_reg(JPEG, 8'h10, H);
        for (int c = 0; c < 2; ++c) begin
            write_reg(JPEG, 8'h14, c);
            write_reg(JPEG, 8'h18, 0);
            for (int k = 0; k < 64; ++k)
                write_reg(JPEG, 8'h1c, {24'd0, qtables[64*c + k]});
        end
        write_reg(JPEG, 8'h08, 5); // baseline 4:4:4, one pass
        write_reg(ISP, 8'h08, 1);
        run = 1;
        repeat (2) begin
            wait (isp_irq);
            @(negedge clk);
            write_reg(ISP, 8'h80, 32'h200); // acknowledge statistics
        end
        wait (nbytes == TOTAL_BYTES);
        repeat (64) @(negedge clk);
        if (nraw != 2*PIXELS || nrgb != 2*PIXELS)
            $fatal(1, "incomplete frames RAW=%d RGB=%d", nraw, nrgb);
        if (raw_stalls == 0 || rgb_stalls == 0 || jpg_stalls == 0 || eoi_stalls < 10)
            $fatal(1, "missing backpressure coverage");
        check_reg(ISP, 8'h80, 0); // STATUS incl. stats overrun
        check_reg(ISP, 8'h84, 2); // FRAMES_IN
        check_reg(ISP, 8'h88, 2); // FRAMES_OUT
        check_reg(ISP, 8'h8c, 0); // FRAMES_DROPPED
        check_reg(ISP, 8'h90, 0); // ERRORS
        check_reg(JPEG, 8'h20, 0); // STATUS
        check_reg(JPEG, 8'h24, TOTAL_BYTES - FIRST_BYTES);
        check_reg(JPEG, 8'h30, 2); // FRAMES
        check_reg(JPEG, 8'h34, 0); // ERRORS
        $fclose(rgb_file);
        $fclose(first_file);
        $fclose(second_file);
        counters = $fopen("counters.json", "w");
        if (counters == 0) $fatal(1, "cannot open counters.json");
        $fwrite(counters, "{\"cycles\":%0d,\"raw_stalls\":%0d,\"rgb_stalls\":%0d,", cycles, raw_stalls, rgb_stalls);
        $fwrite(counters, "\"jpeg_stalls\":%0d,\"eoi_stalls\":%0d}\n", jpg_stalls, eoi_stalls);
        $fclose(counters);
        $finish;
    end

    // Repeatable gaps and stalls, including a long hold inside the second
    // header and at least five clocks on the final byte of each file.
    bit raw_held;
    bit [31:0] prng = 32'hac15eeb1;
    int paused, held_last;
    always @(negedge clk) begin
        if (!run) begin
            raw_valid = 0;
            jpg_ready = 0;
        end else begin
            prng = {prng[30:0], prng[31] ^ prng[21] ^ prng[1] ^ prng[0]};
            if (!raw_held) begin
                raw_valid = (nraw < 2*PIXELS) && (prng[2:0] != 0);
                if (raw_valid) begin
                    raw_data = {4'b0, raw[nraw]};
                    raw_sof = (nraw % PIXELS == 0);
                    raw_eol = (nraw % W == W - 1);
                end
            end
            jpg_ready = (prng[13:12] != 0);
            if (nbytes == FIRST_BYTES + 256 && paused < 16384) begin
                jpg_ready = 0;
                paused++;
            end
            if (jpg_valid && jpg_last && held_last < 5) begin
                jpg_ready = 0;
                held_last++;
            end else if (!jpg_valid || !jpg_last) held_last = 0;
        end
    end

    assert property (@(posedge clk) disable iff (rst)
        raw_valid && !raw_ready |=> raw_valid && $stable({raw_data, raw_sof, raw_eol}));
    assert property (@(posedge clk) disable iff (rst)
        dut.rgb_valid && !dut.rgb_ready |=> dut.rgb_valid && $stable({dut.rgb_data, dut.rgb_sof, dut.rgb_eol}));
    assert property (@(posedge clk) disable iff (rst)
        jpg_valid && !jpg_ready |=> jpg_valid && $stable({jpg_data, jpg_last}));

    always @(posedge clk) if (run) begin
        raw_held = raw_valid && !raw_ready;
        if (raw_held) raw_stalls++;
        if (raw_valid && raw_ready) nraw++;
        if (nraw > 0 && nbytes < TOTAL_BYTES) cycles++;
        if (dut.rgb_valid && !dut.rgb_ready) rgb_stalls++;
        if (dut.rgb_valid && dut.rgb_ready) begin
            if (nrgb >= 2*PIXELS || dut.rgb_data !== rgb[nrgb] ||
                dut.rgb_sof !== (nrgb % PIXELS == 0) || dut.rgb_eol !== (nrgb % W == W-1))
                $fatal(1, "bad RGB beat %d, data %h SOF=%b EOL=%b", nrgb, dut.rgb_data, dut.rgb_sof, dut.rgb_eol);
            // Save accepted RTL pixels as packed RGB24 for the software H.264 bridge.
            $fwrite(rgb_file, "%c%c%c", dut.rgb_data[23:16], dut.rgb_data[7:0], dut.rgb_data[15:8]);
            nrgb++;
        end
        if (jpg_valid && !jpg_ready) begin
            jpg_stalls++;
            if (jpg_last) eoi_stalls++;
        end
        if (jpg_valid && jpg_ready) begin
            if (nbytes >= TOTAL_BYTES || jpg_data !== jpg[nbytes] ||
                jpg_last !== (nbytes == FIRST_BYTES-1 || nbytes == TOTAL_BYTES-1))
                $fatal(1, "bad JPEG beat %d, data %h TLAST=%b", nbytes, jpg_data, jpg_last);
            if (nbytes < FIRST_BYTES) $fwrite(first_file, "%c", jpg_data);
            else $fwrite(second_file, "%c", jpg_data);
            nbytes++;
        end
    end

    initial begin
        repeat (1_000_000) @(posedge clk);
        $fatal(1, "watchdog RAW=%d RGB=%d JPEG=%d", nraw, nrgb, nbytes);
    end
endmodule
