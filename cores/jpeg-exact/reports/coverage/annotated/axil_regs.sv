//      // verilator_coverage annotation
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
        
 18154888   always_ff @(posedge clk) begin
 18154888     qt_we      <= 1'b0;
 18154888     soft_reset <= 1'b0;
 008304     if (rst) begin
 008304       bvalid     <= 1'b0;
 008304       rvalid     <= 1'b0;
 008304       cfg_enable <= 1'b0;
 008304       cfg_mode   <= 2'd0;
 008304       cfg_opt    <= 1'b0;
 008304       cfg_prog   <= 1'b0;
 008304       cfg_ri     <= 16'd0;
 008304       cfg_width  <= 16'd8;
 008304       cfg_height <= 16'd8;
 008304       qsel       <= 1'b0;
 008304       qaddr      <= 6'd0;
 008304       sticky     <= 6'd0;
 18146584     end else begin
 18146584       sticky <= soft_clear ? 6'd0 : (sticky | {opt_miss, err_pulse});
 071315       if (wr) begin
 071315         bvalid <= 1'b1;
 071315         case (awaddr[7:2])
 001566           6'h02: begin
 001566             cfg_enable <= wdata[0];
 001566             soft_reset <= wdata[1];
 001566             cfg_mode   <= wdata[3:2];
 001566             cfg_opt    <= wdata[4];
 001566             cfg_prog   <= wdata[5];
                  end
 000524           6'h03: cfg_width  <= wdata[15:0];
 000522           6'h04: cfg_height <= wdata[15:0];
 001040           6'h05: qsel  <= wdata[0];
 001040           6'h06: qaddr <= wdata[5:0];
 066560           6'h07: begin
 066560             qt_we    <= 1'b1;
 066560             qt_waddr <= {qsel, qaddr};
 066560             qt_wdata <= wdata[7:0];
 066560             qaddr    <= qaddr + 6'd1;
                  end
 000043           6'h08: sticky <= (sticky & ~wdata[13:8]) | {opt_miss, err_pulse};
 000020           6'h0F: cfg_ri <= wdata[15:0];
%000000           default: ;
                endcase
 071315       end else if (bvalid && bready) begin
 071315         bvalid <= 1'b0;
              end
 000522       if (soft_clear) sticky <= 6'd0;     // soft reset wins over a same-cycle STATUS write
 005522       if (arready) begin
 005522         rvalid <= 1'b1;
 005522         case (araddr[7:2])
%000000           6'h00: rdata <= 32'h4A504758;
%000000           6'h01: rdata <= 32'h00010000;
%000000           6'h02: rdata <= {26'd0, cfg_prog, cfg_opt, cfg_mode, 1'b0, cfg_enable};
%000000           6'h03: rdata <= {16'd0, cfg_width};
%000000           6'h04: rdata <= {16'd0, cfg_height};
%000000           6'h05: rdata <= {31'd0, qsel};
%000000           6'h06: rdata <= {26'd0, qaddr};
 002893           6'h08: rdata <= {18'd0, sticky, 7'd0, busy};
 000516           6'h09: rdata <= bytes_out;
 000500           6'h0A: rdata <= stall_cycles;
 000500           6'h0B: rdata <= cycles;
 000537           6'h0C: rdata <= frames;
 000532           6'h0D: rdata <= errors;
 000029           6'h0E: rdata <= opt_cycles;
 000015           6'h0F: rdata <= {16'd0, cfg_ri};
%000000           default: rdata <= 32'd0;
                endcase
 005522       end else if (rvalid && rready) begin
 005522         rvalid <= 1'b0;
              end
            end
          end
          wire unused = &{1'b0, wstrb, awaddr[1:0], araddr[1:0], wdata[31:16]};
        endmodule
        
