// axil_regs: AXI4-Lite register bank (docs/spec.md section 2) and the
// quantization-table write port.
module axil_regs (
  input  logic        clk,
  input  logic        rst,
  input  logic [7:0]  awaddr,
  input  logic        awvalid,
  output logic        awready,
  input  logic [31:0] wdata,
  input  logic [3:0]  wstrb,
  input  logic        wvalid,
  output logic        wready,
  output logic [1:0]  bresp,
  output logic        bvalid,
  input  logic        bready,
  input  logic [7:0]  araddr,
  input  logic        arvalid,
  output logic        arready,
  output logic [31:0] rdata,
  output logic [1:0]  rresp,
  output logic        rvalid,
  input  logic        rready,
  // control
  output logic        cfg_enable,
  output logic [1:0]  cfg_mode,     // 0 gray, 1 4:4:4, 2 4:2:0
  output logic        cfg_opt,      // v4.0: optimized Huffman tables (two passes per file)
  output logic        cfg_prog,     // v4.1: progressive (scan script, per-scan optimized tables)
  output logic [15:0] cfg_ri,       // v4.2: restart interval in MCUs (0 = none)
  output logic        soft_reset,
  output logic [15:0] cfg_width,
  output logic [15:0] cfg_height,
  output logic        qt_we,
  output logic [6:0]  qt_waddr,
  output logic [7:0]  qt_wdata,
  // status / counters
  input  logic        busy,
  input  logic [4:0]  err_pulse,    // {badcfg, midsof, nosof, late, early}
  input  logic        soft_clear,   // soft reset applied: clear sticky bits
  input  logic        opt_miss,     // v4.0: pass 2 met a symbol without a code (frames differ)
  input  logic [31:0] opt_cycles,   // v4.0: table-generation cycles of the last optimized file
  input  logic [31:0] bytes_out,
  input  logic [31:0] stall_cycles,
  input  logic [31:0] cycles,
  input  logic [31:0] frames,
  input  logic [31:0] errors
);
  logic       qsel;
  logic [5:0] qaddr;
  logic [5:0] sticky;   // bit0 early, bit1 late, bit2 nosof, bit3 midsof, bit4 bad WIDTH/HEIGHT,
                        // bit5 (STATUS bit13) optimize: pass 2 symbol without a code
  logic       wr;
  assign wr      = awvalid && wvalid && !bvalid;
  assign awready = wr;
  assign wready  = wr;
  assign bresp   = 2'b00;
  assign rresp   = 2'b00;
  assign arready = arvalid && !rvalid;

  always_ff @(posedge clk) begin
    qt_we      <= 1'b0;
    soft_reset <= 1'b0;
    if (rst) begin
      bvalid     <= 1'b0;
      rvalid     <= 1'b0;
      cfg_enable <= 1'b0;
      cfg_mode   <= 2'd0;
      cfg_opt    <= 1'b0;
      cfg_prog   <= 1'b0;
      cfg_ri     <= 16'd0;
      cfg_width  <= 16'd8;
      cfg_height <= 16'd8;
      qsel       <= 1'b0;
      qaddr      <= 6'd0;
      sticky     <= 6'd0;
    end else begin
      sticky <= soft_clear ? 6'd0 : (sticky | {opt_miss, err_pulse});
      if (wr) begin
        bvalid <= 1'b1;
        case (awaddr[7:2])
          6'h02: begin
            cfg_enable <= wdata[0];
            soft_reset <= wdata[1];
            cfg_mode   <= wdata[3:2];
            cfg_opt    <= wdata[4];
            cfg_prog   <= wdata[5];
          end
          6'h03: cfg_width  <= wdata[15:0];
          6'h04: cfg_height <= wdata[15:0];
          6'h05: qsel  <= wdata[0];
          6'h06: qaddr <= wdata[5:0];
          6'h07: begin
            qt_we    <= 1'b1;
            qt_waddr <= {qsel, qaddr};
            qt_wdata <= wdata[7:0];
            qaddr    <= qaddr + 6'd1;
          end
          6'h08: sticky <= (sticky & ~wdata[13:8]) | {opt_miss, err_pulse};
          6'h0F: cfg_ri <= wdata[15:0];
          default: ;
        endcase
      end else if (bvalid && bready) begin
        bvalid <= 1'b0;
      end
      if (soft_clear) sticky <= 6'd0;     // soft reset wins over a same-cycle STATUS write
      if (arready) begin
        rvalid <= 1'b1;
        case (araddr[7:2])
          6'h00: rdata <= 32'h4A504758;
          6'h01: rdata <= 32'h00010000;
          6'h02: rdata <= {26'd0, cfg_prog, cfg_opt, cfg_mode, 1'b0, cfg_enable};
          6'h03: rdata <= {16'd0, cfg_width};
          6'h04: rdata <= {16'd0, cfg_height};
          6'h05: rdata <= {31'd0, qsel};
          6'h06: rdata <= {26'd0, qaddr};
          6'h08: rdata <= {18'd0, sticky, 7'd0, busy};
          6'h09: rdata <= bytes_out;
          6'h0A: rdata <= stall_cycles;
          6'h0B: rdata <= cycles;
          6'h0C: rdata <= frames;
          6'h0D: rdata <= errors;
          6'h0E: rdata <= opt_cycles;
          6'h0F: rdata <= {16'd0, cfg_ri};
          default: rdata <= 32'd0;
        endcase
      end else if (rvalid && rready) begin
        rvalid <= 1'b0;
      end
    end
  end
  wire unused = &{1'b0, wstrb, awaddr[1:0], araddr[1:0], wdata[31:16]};
endmodule
