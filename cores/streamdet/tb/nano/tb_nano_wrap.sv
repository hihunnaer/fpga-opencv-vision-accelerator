// Icarus bench for the iCE40 pin wrapper syn/nano_ice40_top.sv (docs/nano.md §6), around the
// generated nano top: SPI CSR bridge (reads, writes, SLVERR status) and the 64-bit -> byte
// serializer of m_axis_det (bytes == internal m_axis beats, MSB first, TLAST on the last byte of
// a footer), with random det_tready. Run: tb/nano/run_wrap.sh  (prints "WRAP TEST PASS").
`timescale 1ns/1ps
`default_nettype none
module tb_nano_wrap;
    reg clk = 0, rst_n = 0;
    always #5 clk = ~clk;
    reg  [7:0] s_tdata = 0;
    reg        s_tvalid = 0, s_tuser = 0, s_tlast = 0;
    wire       s_tready;
    wire [7:0] det_tdata;
    wire       det_tvalid, det_tlast;
    reg        det_tready = 0;
    reg        sck = 0, cs_n = 1, mosi = 0;
    wire       miso;
    integer    errors = 0;
    reg        s_hs = 0;                         // s_axis handshake at the last clock edge
    always @(posedge clk) s_hs <= s_tvalid && s_tready;
    integer    FOLD_F;

    nano_ice40_top dut (
        .clk(clk), .rst_n(rst_n),
        .s_axis_tdata(s_tdata), .s_axis_tvalid(s_tvalid), .s_axis_tready(s_tready),
        .s_axis_tuser(s_tuser), .s_axis_tlast(s_tlast),
        .det_tdata(det_tdata), .det_tvalid(det_tvalid), .det_tready(det_tready), .det_tlast(det_tlast),
        .spi_sck(sck), .spi_cs_n(cs_n), .spi_mosi(mosi), .spi_miso(miso));

    // ------------------------------------------------------------ SPI master (mode 0, sck = clk/16)
    task automatic half; begin repeat (8) @(negedge clk); end endtask
    task automatic spi_xfer(input integer nbits, input [39:0] out, output [39:0] inb, input bit rd_gap);
        integer k;
        begin
            inb = 0;
            cs_n = 0; half;
            for (k = nbits - 1; k >= 0; k = k - 1) begin
                mosi = out[k]; half;
                sck = 1; inb = {inb[38:0], miso}; half;
                sck = 0;
                if (rd_gap && k == nbits - 8) begin half; half; end   // read: >= 4 clk before bit 9
            end
            half; cs_n = 1; half; half;
        end
    endtask
    reg [39:0] rb;
    task automatic csr_write(input [7:0] addr, input [31:0] d);
        begin spi_xfer(40, {1'b1, 1'b0, addr[7:2], d}, rb, 0); end
    endtask
    task automatic csr_read(input [7:0] addr, output [31:0] d, output [1:0] st);
        begin
            spi_xfer(40, {1'b0, 1'b0, addr[7:2], 32'd0}, rb, 1);
            d  = rb[31:0];
            st = rb[39:38];
        end
    endtask
    task automatic expect_rd(input [7:0] addr, input [31:0] exp, input [1:0] exp_st);
        reg [31:0] d; reg [1:0] st;
        begin
            csr_read(addr, d, st);
            if (d !== exp || st !== exp_st) begin
                $display("CSR READ MISMATCH addr %02x: got %08x st %0d, exp %08x st %0d", addr, d, st, exp, exp_st);
                errors = errors + 1;
            end else $display("csr read %02x = %08x (last BRESP %0d) ok", addr, d, st);
        end
    endtask

    // ------------------------------------------------------------ byte serializer check
    reg [63:0] beats [0:255];
    reg        lasts [0:255];
    integer    nb_in = 0, nb_out = 0, byte_k = 0;
    reg [63:0] acc_b;
    always @(posedge clk) begin
        det_tready <= ($random & 3) != 0;
        if (dut.m_tvalid && dut.m_tready) begin
            beats[nb_in] <= dut.m_tdata;
            lasts[nb_in] <= dut.m_tlast;
            nb_in <= nb_in + 1;
        end
        if (det_tvalid && det_tready) begin
            acc_b = {acc_b[55:0], det_tdata};
            if (det_tlast !== (byte_k == 7 && dut.m_tlast)) begin
                $display("TLAST MISMATCH byte %0d of beat %0d", byte_k, nb_out); errors = errors + 1;
            end
            if (byte_k == 7) begin
                byte_k = 0;
                if (acc_b !== dut.m_tdata) begin
                    $display("BEAT MISMATCH %0d: bytes %016x internal %016x", nb_out, acc_b, dut.m_tdata);
                    errors = errors + 1;
                end
                nb_out = nb_out + 1;
            end else byte_k = byte_k + 1;
        end
    end

    // ------------------------------------------------------------ stimulus
    integer r, c, f;
    initial begin
        if (!$value$plusargs("F=%d", FOLD_F)) FOLD_F = 0;
        acc_b = 0;
        repeat (10) @(negedge clk);
        rst_n = 1;
        repeat (10) @(negedge clk);
        expect_rd(8'h00, 32'h5344_4554, 2'b00);
        expect_rd(8'h28, FOLD_F, 2'b00);
        csr_write(8'h08, 32'd16);
        csr_write(8'h0C, 32'd16);
        csr_write(8'h10, 32'h8000);                  // THRESH = -32768: every local maximum
        expect_rd(8'h08, 32'd16, 2'b00);
        expect_rd(8'h0C, 32'd16, 2'b00);
        expect_rd(8'h10, 32'h8000, 2'b00);
        csr_write(8'h08, 32'd15);                    // illegal width -> SLVERR, register unchanged
        expect_rd(8'h08, 32'd16, 2'b10);
        expect_rd(8'h00, 32'h5344_4554, 2'b10);      // status = BRESP of the last WRITE (still SLVERR)
        for (f = 0; f < 2; f = f + 1) begin
            for (r = 0; r < 16; r = r + 1)
                for (c = 0; c < 16; c = c + 1) begin
                    @(negedge clk);                       // drive away from the active edge
                    s_tdata  = (((r / 4 + c / 4 + f) % 3) == 0) ? 8'd220 : (8'd20 + r * 3 + c);
                    s_tuser  = (r == 0 && c == 0);
                    s_tlast  = (c == 15);
                    s_tvalid = 1;
                    @(negedge clk);
                    while (!s_hs) @(negedge clk);         // handshake happened at the last edge
                    s_tvalid = 0;
                end
        end
        repeat (200000) @(negedge clk);
        expect_rd(8'h18, 32'd2, 2'b10);              // FRAME_CNT
        expect_rd(8'h20, 32'd0, 2'b10);              // ERR_CNT
        expect_rd(8'h34, 32'd2, 2'b10);              // FOOTER_CNT
        if (nb_in == 0 || nb_out != nb_in || byte_k != 0) begin
            $display("COUNT MISMATCH: %0d internal beats, %0d serialized beats", nb_in, nb_out);
            errors = errors + 1;
        end
        $display("%0d beats (%0d bytes) serialized and checked", nb_out, 8 * nb_out);
        if (errors == 0) $display("WRAP TEST PASS"); else $display("WRAP TEST FAIL (%0d errors)", errors);
        $finish;
    end
endmodule
`default_nettype wire
