// pnr_flash_wrapper — few-pin top for place & route of dtof_flash_top (stretch 4), same idea as pnr_wrapper:
// * one LFSR event source per lane (different seeds; has_photon ~75 %, TLAST every 1..64 beats, SOF on the
//   first beat of every 12th pixel), so every lane's input path is live and independent;
// * AXI-Lite: a tiny writer programs W/H/LOG2B/DBG_PIXEL/TAPS/T_DET/SHOTS and CTRL = 1 (Coates on) once after
//   reset (broadcast to all lanes), then a reader polls the counters of every lane (lane select ARADDR[8+]);
// * outputs: P-wide depth stream and per-lane hist streams with LFSR back-pressure, XOR-folded into 2 pins.
module pnr_flash_wrapper #(
  parameter int FLASH_P  = 4,
  parameter int COATES_P = 1
) (
  input  logic clk,
  input  logic rst,
  output logic led0,
  output logic led1
);
  localparam int LW = (FLASH_P > 1) ? $clog2(FLASH_P) : 1;

  logic [31:0] lfsr;
  always_ff @(posedge clk) begin
    if (rst) lfsr <= 32'hACE1_2468;
    else     lfsr <= {1'b0, lfsr[31:1]} ^ (lfsr[0] ? 32'hA300_0001 : 32'h0);
  end

  // ---------------------------------------------------------------- per-lane event sources
  logic [16*FLASH_P-1:0] tdata;
  logic [FLASH_P-1:0]    tvalid, tready, tlast, tuser;
  for (genvar k = 0; k < FLASH_P; k++) begin : g_src
    logic [31:0] lf;
    logic [5:0]  beat, plen;
    logic [3:0]  pix;
    logic        first;
    always_ff @(posedge clk) begin
      if (rst) begin
        lf     <= 32'h1357_9BDF ^ (32'(k + 1) * 32'h9E37_79B9);
        tvalid[k] <= 1'b0;
        beat   <= '0;
        plen   <= 6'd20;
        pix    <= '0;
        first  <= 1'b1;
        tdata[16*k +: 16] <= '0;
      end else begin
        lf <= {1'b0, lf[31:1]} ^ (lf[0] ? 32'hA300_0001 : 32'h0);
        if (!tvalid[k] || tready[k]) begin
          tvalid[k] <= lf[7] | lf[9];
          if (tvalid[k] && tready[k]) begin
            first <= tlast[k];
            if (tlast[k]) begin
              beat <= '0;
              plen <= lf[21:16];
              pix  <= (pix == 4'd11) ? 4'd0 : pix + 4'd1;
            end else begin
              beat <= beat + 6'd1;
            end
          end
          tdata[16*k +: 16] <= {lf[3] | lf[5], 5'd0, lf[19:10]};
        end
      end
    end
    assign tlast[k] = (beat == plen);
    assign tuser[k] = first && (pix == 4'd0);
  end

  // ---------------------------------------------------------------- AXI-Lite writer / poller
  logic          awvalid, awready, wvalid, wready, bvalid, arvalid, arready, rvalid;
  logic [7:0]    awaddr;
  logic [8+LW-1:0] araddr;
  logic [31:0]   wdata, rdata;
  logic [1:0]    bresp, rresp;
  logic [2:0]    widx, ridx;
  logic [LW-1:0] rlane;
  logic          wdone;
  always_comb begin
    case (widx)
      3'd0:    begin awaddr = 8'h08; wdata = 32'd4;          end
      3'd1:    begin awaddr = 8'h0C; wdata = 32'd3;          end
      3'd2:    begin awaddr = 8'h10; wdata = 32'd10;         end
      3'd3:    begin awaddr = 8'h28; wdata = 32'd5;          end
      3'd4:    begin awaddr = 8'h14; wdata = 32'h0520_80FF;  end
      3'd5:    begin awaddr = 8'h18; wdata = 32'd700;        end
      3'd6:    begin awaddr = 8'h34; wdata = 32'd200;        end
      default: begin awaddr = 8'h30; wdata = 32'd1;          end
    endcase
  end
  always_ff @(posedge clk) begin
    if (rst) begin
      awvalid <= 1'b0; wvalid <= 1'b0; widx <= '0; wdone <= 1'b0;
      arvalid <= 1'b0; ridx <= '0; rlane <= '0;
    end else begin
      if (!wdone && !awvalid && !wvalid && !bvalid) begin
        awvalid <= 1'b1; wvalid <= 1'b1;
      end
      if (awvalid && awready) awvalid <= 1'b0;
      if (wvalid && wready)   wvalid  <= 1'b0;
      if (bvalid) begin
        widx <= widx + 3'd1;
        if (widx == 3'd7) wdone <= 1'b1;
      end
      if (wdone && !arvalid && !rvalid) arvalid <= 1'b1;
      if (arvalid && arready) begin
        arvalid <= 1'b0;
        ridx    <= ridx + 3'd1;
        if (ridx == 3'd7) rlane <= (32'(rlane) == FLASH_P - 1) ? '0 : rlane + 1'b1;
      end
    end
  end
  assign araddr = {rlane, 3'b010, ridx[2:0], 2'b00};   // lane rlane, 0x40 .. 0x5C

  // ---------------------------------------------------------------- DUT
  logic [32*FLASH_P-1:0] d_data;
  logic [FLASH_P-1:0]    d_user, d_last;
  logic                  d_valid, d_ready;
  logic [16*FLASH_P-1:0] h_data;
  logic [FLASH_P-1:0]    h_last, h_valid, h_ready;
  assign d_ready = lfsr[11] | lfsr[13];
  for (genvar k = 0; k < FLASH_P; k++) begin : g_hr
    assign h_ready[k] = lfsr[(12 + k) % 32];
  end

  dtof_flash_top #(.FLASH_P(FLASH_P), .LOG2B_P(10), .COATES_P(COATES_P)) u_dut (
    .clk(clk), .rst(rst),
    .s_axil_awvalid(awvalid), .s_axil_awready(awready), .s_axil_awaddr(awaddr),
    .s_axil_wvalid(wvalid), .s_axil_wready(wready), .s_axil_wdata(wdata), .s_axil_wstrb(4'hF),
    .s_axil_bvalid(bvalid), .s_axil_bready(1'b1), .s_axil_bresp(bresp),
    .s_axil_arvalid(arvalid), .s_axil_arready(arready), .s_axil_araddr(araddr),
    .s_axil_rvalid(rvalid), .s_axil_rready(1'b1), .s_axil_rdata(rdata), .s_axil_rresp(rresp),
    .s_axis_evt_tdata(tdata), .s_axis_evt_tuser(tuser), .s_axis_evt_tlast(tlast),
    .s_axis_evt_tvalid(tvalid), .s_axis_evt_tready(tready),
    .m_axis_depth_tdata(d_data), .m_axis_depth_tuser(d_user), .m_axis_depth_tlast(d_last),
    .m_axis_depth_tvalid(d_valid), .m_axis_depth_tready(d_ready),
    .m_axis_hist_tdata(h_data), .m_axis_hist_tlast(h_last),
    .m_axis_hist_tvalid(h_valid), .m_axis_hist_tready(h_ready)
  );

  // ---------------------------------------------------------------- fold outputs
  logic [7:0] dfold, hfold;
  always_comb begin
    dfold = '0;
    hfold = '0;
    for (int k = 0; k < FLASH_P; k++) begin
      dfold = dfold ^ d_data[32*k +: 8] ^ d_data[32*k+8 +: 8] ^ d_data[32*k+16 +: 8] ^ d_data[32*k+24 +: 8]
                    ^ {6'd0, d_user[k], d_last[k]};
      if (h_valid[k] && h_ready[k]) hfold = hfold ^ h_data[16*k +: 8] ^ h_data[16*k+8 +: 8] ^ {7'd0, h_last[k]};
    end
  end
  logic [7:0] acc0, acc1;
  always_ff @(posedge clk) begin
    if (rst) begin
      acc0 <= '0; acc1 <= '0; led0 <= 1'b0; led1 <= 1'b0;
    end else begin
      if (d_valid && d_ready) acc0 <= {acc0[6:0], acc0[7]} ^ dfold;
      if (rvalid)
        acc1 <= {acc1[6:0], acc1[7]} ^ hfold ^ rdata[7:0] ^ rdata[15:8] ^ rdata[23:16] ^ rdata[31:24]
                ^ {4'd0, bresp, rresp};
      else
        acc1 <= {acc1[6:0], acc1[7]} ^ hfold;
      led0 <= ^acc0;
      led1 <= ^acc1;
    end
  end
endmodule
