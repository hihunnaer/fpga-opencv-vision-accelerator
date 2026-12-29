// pnr_wrapper — few-pin top for place & route of dtof_top (3 inputs/outputs + clock).
//
// * Event source: 32-bit Galois LFSR -> has_photon (~75 %), tdc; TVALID gated by an LFSR bit;
//   TLAST every 1..64 beats (LFSR-chosen pixel length), SOF on the first beat of every 12th pixel.
// * AXI-Lite: a tiny writer programs W/H/LOG2B/DBG_PIXEL/TAPS/T_DET/SHOTS and CTRL = 1 (Coates
//   correction on, so its datapath is live; CTRL = 3 with FOURIER_P = 1, bit2 = 1 with TOP2_P = 1) once after reset, then a reader polls
//   the counters forever (AW/W presented together; B/R accepted immediately).
// * Outputs: depth/hist streams with LFSR back-pressure; all output payloads and read data are
//   XOR-folded into two registered pins so nothing is optimised away.
module pnr_wrapper #(
  parameter int COATES_P = 1,     // 0: build without the Coates unit (area reference, scripts/pnr.py)
  parameter int FOURIER_P = 0,    // 1: build with the Fourier unit (CTRL = 3: Coates and Fourier mode on)
  parameter int BPC_P     = 1,    // 4: 4 bins/clk scan (stretch 3; needs COATES_P = 0)
  parameter int TOP2_P    = 0     // 1: top-2 peak unit (CTRL.bit2 written = 1: second words live)
) (
  input  logic clk,
  input  logic rst,
  output logic led0,
  output logic led1
);
  // ---------------------------------------------------------------- LFSR
  logic [31:0] lfsr;
  always_ff @(posedge clk) begin
    if (rst) lfsr <= 32'hACE1_2468;
    else     lfsr <= {1'b0, lfsr[31:1]} ^ (lfsr[0] ? 32'hA300_0001 : 32'h0);
  end

  // ---------------------------------------------------------------- event source
  logic        tvalid, tready, tlast, tuser;
  logic [15:0] tdata;
  logic [5:0]  beat, plen;
  logic [3:0]  pix;
  logic        first;
  always_ff @(posedge clk) begin
    if (rst) begin
      tvalid <= 1'b0;
      beat   <= '0;
      plen   <= 6'd20;
      pix    <= '0;
      first  <= 1'b1;
      tdata  <= '0;
    end else if (!tvalid || tready) begin
      tvalid <= lfsr[7] | lfsr[9];
      if (tvalid && tready) begin
        first <= tlast;
        if (tlast) begin
          beat <= '0;
          plen <= lfsr[21:16];
          pix  <= (pix == 4'd11) ? 4'd0 : pix + 4'd1;
        end else begin
          beat <= beat + 6'd1;
        end
      end
      tdata <= {lfsr[3] | lfsr[5], 5'd0, lfsr[19:10]};
    end
  end
  assign tlast = (beat == plen);
  assign tuser = first && (pix == 4'd0);

  // ---------------------------------------------------------------- AXI-Lite writer / poller
  logic       awvalid, awready, wvalid, wready, bvalid, arvalid, arready, rvalid;
  logic [7:0] awaddr, araddr;
  logic [31:0] wdata, rdata;
  logic [1:0] bresp, rresp;
  logic [2:0] widx;
  logic       wdone;
  logic [2:0] ridx;

  always_comb begin
    case (widx)
      3'd0:    begin awaddr = 8'h08; wdata = 32'd4;          end
      3'd1:    begin awaddr = 8'h0C; wdata = 32'd3;          end
      3'd2:    begin awaddr = 8'h10; wdata = 32'd10;         end
      3'd3:    begin awaddr = 8'h28; wdata = 32'd5;          end
      3'd4:    begin awaddr = 8'h14; wdata = 32'h0520_80FF;  end
      3'd5:    begin awaddr = 8'h18; wdata = 32'd700;        end
      3'd6:    begin awaddr = 8'h34; wdata = 32'd200;        end
      default: begin awaddr = 8'h30; wdata = {29'd0, 1'(TOP2_P != 0), 1'(FOURIER_P != 0), 1'b1}; end
    endcase
  end

  always_ff @(posedge clk) begin
    if (rst) begin
      awvalid <= 1'b0; wvalid <= 1'b0; widx <= '0; wdone <= 1'b0;
      arvalid <= 1'b0; ridx <= '0;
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
      end
    end
  end
  assign araddr = {3'b010, ridx[2:0], 2'b00};   // 0x40 .. 0x5C

  // ---------------------------------------------------------------- DUT
  logic [31:0] d_data;
  logic        d_user, d_last, d_valid, d_ready;
  logic [15:0] h_data;
  logic        h_last, h_valid, h_ready;
  assign d_ready = lfsr[11] | lfsr[13];
  assign h_ready = lfsr[12];

  dtof_top #(.LOG2B_P(10), .COATES_P(COATES_P), .FOURIER_P(FOURIER_P), .BPC_P(BPC_P), .TOP2_P(TOP2_P)) u_dut (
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
  logic [7:0] acc0, acc1;
  always_ff @(posedge clk) begin
    if (rst) begin
      acc0 <= '0; acc1 <= '0; led0 <= 1'b0; led1 <= 1'b0;
    end else begin
      if (d_valid && d_ready)
        acc0 <= {acc0[6:0], acc0[7]} ^ d_data[7:0] ^ d_data[15:8] ^ d_data[23:16] ^ d_data[31:24]
                ^ {6'd0, d_user, d_last};
      if (h_valid && h_ready)
        acc1 <= {acc1[6:0], acc1[7]} ^ h_data[7:0] ^ h_data[15:8] ^ {7'd0, h_last};
      else if (rvalid)
        acc1 <= {acc1[6:0], acc1[7]} ^ rdata[7:0] ^ rdata[15:8] ^ rdata[23:16] ^ rdata[31:24]
                ^ {4'd0, bresp, rresp};
      led0 <= ^acc0;
      led1 <= ^acc1;
    end
  end
endmodule
