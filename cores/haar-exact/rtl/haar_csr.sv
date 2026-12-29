// AXI4-Lite register file.  See driver/haar_driver.py for the register map.
// Configuration registers written here are only "next" values: haar_top copies them, as a
// complete set, into the active set at the first SOF after CTRL.commit is written, so a frame
// never sees a half-written configuration.  The tables are double-buffered (bank bit in CTRL,
// itself shadowed at SOF): the driver writes the idle bank.
// SPDX-License-Identifier: MIT
module haar_csr #(
  parameter integer COEF_AW = 12,
  parameter [31:0]  VERSION = 32'h0001_0000,
  parameter [31:0]  CAPS = 32'h0
) (
  input  logic         clk,
  input  logic         rst,
  // AXI4-Lite slave
  input  logic [17:0]  s_axil_awaddr,
  input  logic         s_axil_awvalid,
  output logic         s_axil_awready,
  input  logic [31:0]  s_axil_wdata,
/* verilator lint_off UNUSEDSIGNAL */
  input  logic [3:0]   s_axil_wstrb,
/* verilator lint_on UNUSEDSIGNAL */
  input  logic         s_axil_wvalid,
  output logic         s_axil_wready,
  output logic [1:0]   s_axil_bresp,
  output logic         s_axil_bvalid,
  input  logic         s_axil_bready,
  input  logic [17:0]  s_axil_araddr,
  input  logic         s_axil_arvalid,
  output logic         s_axil_arready,
  output logic [31:0]  s_axil_rdata,
  output logic [1:0]   s_axil_rresp,
  output logic         s_axil_rvalid,
  input  logic         s_axil_rready,
  // configuration (next values)
  output logic         cfg_enable,
  output logic         cfg_bank,
  output logic         cfg_clear_pulse,   // one-cycle pulse: clear the sticky error flags
  output logic         cfg_commit,        // commit pending (cleared by commit_ack at SOF)
  input  logic         commit_ack,
  output logic [10:0]  cfg_w,
  output logic [10:0]  cfg_h,
  output logic [6:0]   cfg_nscales,
  output logic [4:0]   cfg_max_stages,
  output logic [31:0]  cfg_nf_thr,
  // table write ports
  output logic         st_we,
  output logic [8:0]   st_waddr,
  output logic [31:0]  st_wdata,
  output logic         cf_we,
  output logic [COEF_AW:0] cf_waddr,
  output logic [20:0]  cf_wdata,
  // status
  input  logic [32*16-1:0] stat_regs,   // word k -> address 0x40 + 4k
  input  logic [25*32-1:0] stat_exit,   // address 0x80 + 4k
  input  logic [31:0]  stat_passed
);
  logic [31:0] r_min_size, r_max_size, r_sf;

  // ---------------------------------------------------------------- write channel
  logic        aw_hold, w_hold;
  logic [17:0] aw_addr;
  logic [31:0] w_data;
  assign s_axil_awready = !aw_hold && !s_axil_bvalid;
  assign s_axil_wready  = !w_hold && !s_axil_bvalid;
  assign s_axil_bresp   = 2'b00;

  logic        do_wr;
  logic [17:0] wa;
  logic [31:0] wd;
  assign do_wr = (aw_hold || (s_axil_awvalid && s_axil_awready)) &&
                 (w_hold || (s_axil_wvalid && s_axil_wready)) && !s_axil_bvalid;
  assign wa = aw_hold ? aw_addr : s_axil_awaddr;
  assign wd = w_hold ? w_data : s_axil_wdata;

  assign st_we    = do_wr && (wa[17:12] == 6'h01);                 // 0x1000..0x1FFF
  assign st_waddr = {wa[11], wa[9:4], wa[3:2]};                    // {bank, idx, word}
  assign st_wdata = wd;
  assign cf_we    = do_wr && wa[17];                               // 0x20000..0x3FFFF
  assign cf_waddr = {wa[16], wa[COEF_AW+1:2]};                     // {bank, idx}, bank stride 64 KB
  assign cf_wdata = {wd[24:16], wd[11:0]};

  always_ff @(posedge clk) begin
    if (rst) begin
      aw_hold <= 1'b0; w_hold <= 1'b0; s_axil_bvalid <= 1'b0;
      cfg_enable <= 1'b0; cfg_bank <= 1'b0; cfg_clear_pulse <= 1'b0; cfg_commit <= 1'b0;
      cfg_w <= 11'd0; cfg_h <= 11'd0; cfg_nscales <= 7'd0; cfg_max_stages <= 5'd25;   // nothing active until the first commit
      cfg_nf_thr <= 32'd23425600;
      r_min_size <= 32'd0; r_max_size <= 32'd0; r_sf <= 32'd0;
      aw_addr <= 18'd0; w_data <= 32'd0;
    end else begin
      cfg_clear_pulse <= 1'b0;
      if (commit_ack) cfg_commit <= 1'b0;     // a commit written in the same cycle stays pending
      if (s_axil_awvalid && s_axil_awready && !do_wr) begin aw_hold <= 1'b1; aw_addr <= s_axil_awaddr; end
      if (s_axil_wvalid && s_axil_wready && !do_wr) begin w_hold <= 1'b1; w_data <= s_axil_wdata; end
      if (do_wr) begin
        aw_hold <= 1'b0;
        w_hold <= 1'b0;
        s_axil_bvalid <= 1'b1;
        case (wa)
          18'h00008: begin
            cfg_enable <= wd[0];
            cfg_bank <= wd[1];
            cfg_clear_pulse <= wd[2];
            if (wd[3]) cfg_commit <= 1'b1;   // the whole register set is loaded at the next SOF
          end
          18'h0000C: cfg_w <= wd[10:0];
          18'h00010: cfg_h <= wd[10:0];
          18'h00014: cfg_nscales <= wd[6:0];
          18'h00018: cfg_max_stages <= (wd[4:0] == 5'd0 || wd[4:0] > 5'd25) ? 5'd25 : wd[4:0];
          18'h0001C: cfg_nf_thr <= wd;
          18'h00020: r_min_size <= wd;
          18'h00024: r_max_size <= wd;
          18'h00028: r_sf <= wd;
          default: ;
        endcase
      end else if (s_axil_bvalid && s_axil_bready) begin
        s_axil_bvalid <= 1'b0;
      end
    end
  end

  // ---------------------------------------------------------------- read channel
  assign s_axil_arready = !s_axil_rvalid;
  assign s_axil_rresp   = 2'b00;
  always_ff @(posedge clk) begin
    if (rst) begin
      s_axil_rvalid <= 1'b0;
      s_axil_rdata <= 32'd0;
    end else if (s_axil_arvalid && s_axil_arready) begin
      s_axil_rvalid <= 1'b1;
      s_axil_rdata <= 32'd0;
      if (s_axil_araddr[17:8] == 10'd0) begin
        case (s_axil_araddr[7:0])
          8'h00: s_axil_rdata <= 32'h48414152;
          8'h04: s_axil_rdata <= VERSION;
          8'h08: s_axil_rdata <= {28'd0, cfg_commit, 1'b0, cfg_bank, cfg_enable};
          8'h0C: s_axil_rdata <= {21'd0, cfg_w};
          8'h10: s_axil_rdata <= {21'd0, cfg_h};
          8'h14: s_axil_rdata <= {25'd0, cfg_nscales};
          8'h18: s_axil_rdata <= {27'd0, cfg_max_stages};
          8'h1C: s_axil_rdata <= cfg_nf_thr;
          8'h20: s_axil_rdata <= r_min_size;
          8'h24: s_axil_rdata <= r_max_size;
          8'h28: s_axil_rdata <= r_sf;
          8'h2C: s_axil_rdata <= CAPS;
          default: begin
            if (s_axil_araddr[7:6] == 2'b01)                  // 0x40..0x7C
              s_axil_rdata <= stat_regs[s_axil_araddr[5:2] * 32 +: 32];
            else if (s_axil_araddr[7] && s_axil_araddr[6:2] < 5'd25)   // 0x80..0xE0
              s_axil_rdata <= stat_exit[s_axil_araddr[6:2] * 32 +: 32];
            else if (s_axil_araddr[7:0] == 8'hE4)
              s_axil_rdata <= stat_passed;
          end
        endcase
      end
    end else if (s_axil_rvalid && s_axil_rready) begin
      s_axil_rvalid <= 1'b0;
    end
  end
endmodule
