// iCE40 UP5K pin wrapper for the generated nano streamdet_top (syn/synth_ice40.sh, docs/nano.md §6).
//
// The UP5K SG48 package has 39 user IO, the AXI ports of streamdet_top need ~180 pins, so this
// wrapper reduces the pin count with two small, realistic adapters (29 pins in total):
//   * m_axis_det (64 bit) -> byte stream: each 64-bit beat is sent as 8 bytes, MSB first
//     (det_tdata, det_tvalid/tready, det_tlast = TLAST of the beat on its last byte); the byte
//     outputs are combinational from the detection FIFO output register.
//   * AXI4-Lite CSR -> SPI mode 0 slave (sck/cs_n/mosi/miso, oversampled: f_sck <= f_clk/8):
//       write : 40 bits  {1'b1, 1'b0, addr[7:2], wdata[31:0]}    (WSTRB = 4'hF)
//       read  :  8 bits  {1'b0, 1'b0, addr[7:2]}, then >= 4 idle clk, then 32 bits clocked out on
//               MISO (rdata, MSB first). During every command byte MISO shifts out
//               {last BRESP[1:0], 6'b0}, so SLVERR of a refused IMG_W/IMG_H/THRESH write is visible.
// mon_head_* (verification only) is left unconnected as in syn/streamdet_syn_top.sv; it is an alias
// of the head->peak stream that sd_peak consumes in full, so no logic is lost.
// The bit-exact verification drives streamdet_top directly (AXI ports), not this wrapper;
// the wrapper has its own small Icarus bench (tb/nano/tb_nano_wrap.sv).
`default_nettype none
module nano_ice40_top (
    input  wire       clk,
    input  wire       rst_n,
    // video in (AXI4-Stream, 8-bit grey)
    input  wire [7:0] s_axis_tdata,
    input  wire       s_axis_tvalid,
    output wire       s_axis_tready,
    input  wire       s_axis_tuser,
    input  wire       s_axis_tlast,
    // detections out, byte serial
    output reg  [7:0] det_tdata,
    output reg        det_tvalid,
    input  wire       det_tready,
    output reg        det_tlast,     // (combinational outputs, see below)
    // SPI CSR port
    input  wire       spi_sck,
    input  wire       spi_cs_n,
    input  wire       spi_mosi,
    output wire       spi_miso
);
    wire [63:0] m_tdata;
    wire        m_tvalid, m_tlast;
    wire        m_tready;
    reg  [7:0]  araddr;
    wire [7:0]  awaddr;
    wire [31:0] wdata;
    reg         awvalid, wvalid, arvalid;
    wire        awready, wready, arready, bvalid, rvalid;
    wire [1:0]  bresp, rresp;
    wire [31:0] rdata;

    /* verilator lint_off PINCONNECTEMPTY */
    streamdet_top u_top (
        .clk(clk), .rst_n(rst_n),
        .s_axis_tdata(s_axis_tdata), .s_axis_tvalid(s_axis_tvalid), .s_axis_tready(s_axis_tready),
        .s_axis_tuser(s_axis_tuser), .s_axis_tlast(s_axis_tlast),
        .m_axis_tdata(m_tdata), .m_axis_tvalid(m_tvalid), .m_axis_tready(m_tready),
        .m_axis_tlast(m_tlast),
        .s_axil_awaddr(awaddr), .s_axil_awvalid(awvalid), .s_axil_awready(awready),
        .s_axil_wdata(wdata), .s_axil_wstrb(4'hF), .s_axil_wvalid(wvalid),
        .s_axil_wready(wready), .s_axil_bresp(bresp), .s_axil_bvalid(bvalid),
        .s_axil_bready(1'b1), .s_axil_araddr(araddr), .s_axil_arvalid(arvalid),
        .s_axil_arready(arready), .s_axil_rdata(rdata), .s_axil_rresp(rresp),
        .s_axil_rvalid(rvalid), .s_axil_rready(1'b1),
        .mon_head_valid(), .mon_head_data());
    /* verilator lint_on PINCONNECTEMPTY */

    // ------------------------------------------------------------------ 64-bit beat -> 8 bytes
    // The beat stays in the detection FIFO output register (m_tready = 0) until its last byte is
    // taken; bytes are selected from it, MSB first.
    reg [2:0] bcnt;
    assign m_tready = m_tvalid && det_tready && (bcnt == 3'd7);
    always @(*) begin
        det_tvalid = m_tvalid;
        det_tlast  = m_tlast && (bcnt == 3'd7);
        case (bcnt)
            3'd0: det_tdata = m_tdata[63:56];
            3'd1: det_tdata = m_tdata[55:48];
            3'd2: det_tdata = m_tdata[47:40];
            3'd3: det_tdata = m_tdata[39:32];
            3'd4: det_tdata = m_tdata[31:24];
            3'd5: det_tdata = m_tdata[23:16];
            3'd6: det_tdata = m_tdata[15:8];
            default: det_tdata = m_tdata[7:0];
        endcase
    end
    always @(posedge clk) begin
        if (!rst_n)                        bcnt <= 3'd0;
        else if (m_tvalid && det_tready)   bcnt <= bcnt + 3'd1;
    end

    // ------------------------------------------------------------------ SPI -> AXI4-Lite
    reg [2:0] sck_s;
    reg [1:0] cs_s;
    reg [1:0] mosi_s;
    always @(posedge clk) begin
        sck_s  <= {sck_s[1:0], spi_sck};
        cs_s   <= {cs_s[0], spi_cs_n};
        mosi_s <= {mosi_s[0], spi_mosi};
    end
    wire sck_rise = (sck_s[2:1] == 2'b01);
    wire sck_fall = (sck_s[2:1] == 2'b10);
    wire cs_act   = !cs_s[1];

    reg [5:0]  nbit;           // bits received in this transaction (saturates at 40)
    reg [39:0] rx;
    reg [31:0] tx;
    reg [1:0]  last_bresp;
    reg        is_wr;
    assign spi_miso = tx[31];
    assign awaddr   = {rx[37:32], 2'b00};          // after 40 bits: rx = {cmd[7:0], wdata[31:0]}
    assign wdata    = rx[31:0];

    always @(posedge clk) begin
        if (!rst_n) begin
            nbit       <= 6'd0;
            awvalid    <= 1'b0;
            wvalid     <= 1'b0;
            arvalid    <= 1'b0;
            last_bresp <= 2'b00;
            tx         <= 32'd0;
            is_wr      <= 1'b0;
        end else begin
            if (!cs_act) begin
                nbit <= 6'd0;
                if (!awvalid && !wvalid && !arvalid) tx <= {last_bresp, 30'd0};
            end else if (sck_rise && nbit != 6'd40) begin
                rx   <= {rx[38:0], mosi_s[1]};
                nbit <= nbit + 6'd1;
                if (nbit == 6'd0) is_wr <= mosi_s[1];
                if (nbit == 6'd7 && !is_wr) begin           // read command complete
                    araddr  <= {rx[4:0], mosi_s[1], 2'b00};
                    arvalid <= 1'b1;
                end
                if (nbit == 6'd39 && is_wr) begin           // write data complete
                    awvalid <= 1'b1;                        // address/data = rx (held: nbit = 40)
                    wvalid  <= 1'b1;
                end
            end else if (sck_fall && !(nbit == 6'd8 && !is_wr)) begin   // keep rdata MSB for bit 9
                tx <= {tx[30:0], 1'b0};
            end
            if (awvalid && awready) awvalid <= 1'b0;
            if (wvalid && wready)   wvalid  <= 1'b0;
            if (arvalid && arready) arvalid <= 1'b0;
            if (bvalid)             last_bresp <= bresp;
            if (rvalid)             tx <= rdata;
        end
    end
    wire unused_w = &{1'b0, rresp, rx[39:38]};
endmodule
`default_nettype wire
