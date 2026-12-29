// axil_regs — AXI4-Lite register file of the dToF engine (docs/spec.md §2).
//
// * Config registers are double-buffered: AXI writes land in the *staging* copy (returned by reads);
//   the *active* copy is loaded from staging when `load` is asserted (an accepted input beat that
//   carries SOF on the first beat of a pixel). The `cur_*` outputs are the values that apply to the
//   beat currently offered on the input: staging (decoded) when `sel_stg` (that beat is a SOF first
//   beat), else the active copy — so the SOF beat itself already uses the new values.
// * AW and W are captured independently (either order, same cycle allowed); the write is performed
//   one cycle after both are held, then B is issued. A new AW/W is not accepted while B is pending.
// * Reads: AR accepted when no R is pending, RDATA registered from the address decoder.
// * Counters 0x40..0x58 are 32-bit wrapping; CNT_CLR (bit0) clears 0x40..0x58 (clear wins over a
//   simultaneous event). ERR_FLAGS bits are sticky.
module axil_regs #(
  parameter int LOG2B_P  = 10,
  parameter int AW       = 8,
  parameter int COATES_P = 1,     // 1: Coates unit present (CTRL.bit0 writable, PARAMS.bit16 = 1)
  parameter int FOURIER_P = 0,    // 1: Fourier unit present (CTRL.bit1 writable, PARAMS.bit17 = 1)
  parameter int BPC_P    = 1,     // bins per clock of the scan (1 / 4; PARAMS.bit18 = (BPC_P == 4))
  parameter int TOP2_P   = 0      // 1: top-2 peak unit present (CTRL.bit2 writable, PARAMS.bit19 = 1)
) (
  input  logic          clk,
  input  logic          rst,
  // AXI4-Lite slave
  input  logic          s_axil_awvalid,
  output logic          s_axil_awready,
  input  logic [AW-1:0] s_axil_awaddr,
  input  logic          s_axil_wvalid,
  output logic          s_axil_wready,
  input  logic [31:0]   s_axil_wdata,
  input  logic [3:0]    s_axil_wstrb,
  output logic          s_axil_bvalid,
  input  logic          s_axil_bready,
  output logic [1:0]    s_axil_bresp,
  input  logic          s_axil_arvalid,
  output logic          s_axil_arready,
  input  logic [AW-1:0] s_axil_araddr,
  output logic          s_axil_rvalid,
  input  logic          s_axil_rready,
  output logic [31:0]   s_axil_rdata,
  output logic [1:0]    s_axil_rresp,
  // shadow control
  input  logic          sel_stg,      // offered beat is a SOF first beat: cur_* = staging
  input  logic          load,         // that beat is accepted: active <= staging
  output logic [11:0]   cur_wm1,      // W_eff - 1
  output logic [11:0]   cur_hm1,      // H_eff - 1
  output logic [3:0]    cur_l,        // clamp(LOG2B, 4, LOG2B_P)
  output logic [31:0]   cur_taps,
  output logic [31:0]   cur_tdet,
  output logic [15:0]   cur_mm,
  output logic [15:0]   cur_off,
  output logic [4:0]    cur_cs,
  output logic [23:0]   cur_dbg,
  output logic          cur_coates,   // CTRL.bit0 (0 when COATES_P = 0)
  output logic [15:0]   cur_shots,    // SHOTS
  output logic          cur_fourier,  // CTRL.bit1 (0 when FOURIER_P = 0)
  output logic          cur_top2,     // CTRL.bit2 (0 when TOP2_P = 0)
  // events
  input  logic          ev_frame,
  input  logic          ev_photon,
  input  logic          ev_sat,
  input  logic          ev_stall,
  input  logic          ev_pixel,
  input  logic [2:0]    ev_err
);
  localparam logic [3:0] LMAX = 4'(LOG2B_P);

  // ---------------------------------------------------------------- staging registers
  logic [11:0] stg_w, stg_h;
  logic [3:0]  stg_l;
  logic [31:0] stg_taps, stg_tdet;
  logic [15:0] stg_mm, stg_off;
  logic [4:0]  stg_cs;
  logic [23:0] stg_dbg;

  // decoded staging values, updated together with the raw staging value when a write is performed
  // (keeps the decode off the input-beat path): W_eff-1, H_eff-1, clamp(LOG2B, 4, LOG2B_P)
  logic [11:0] dec_wm1, dec_hm1;
  logic [3:0]  dec_l;

  // ---------------------------------------------------------------- active registers (decoded)
  logic [11:0] act_wm1, act_hm1;
  logic [3:0]  act_l;
  logic [31:0] act_taps, act_tdet;
  logic [15:0] act_mm, act_off;
  logic [4:0]  act_cs;
  logic [23:0] act_dbg;

  assign cur_wm1  = sel_stg ? dec_wm1  : act_wm1;
  assign cur_hm1  = sel_stg ? dec_hm1  : act_hm1;
  assign cur_l    = sel_stg ? dec_l    : act_l;
  assign cur_taps = sel_stg ? stg_taps : act_taps;
  assign cur_tdet = sel_stg ? stg_tdet : act_tdet;
  assign cur_mm   = sel_stg ? stg_mm   : act_mm;
  assign cur_off  = sel_stg ? stg_off  : act_off;
  assign cur_cs   = sel_stg ? stg_cs   : act_cs;
  assign cur_dbg  = sel_stg ? stg_dbg  : act_dbg;

  always_ff @(posedge clk) begin
    if (rst) begin
      act_wm1  <= 12'd31;
      act_hm1  <= 12'd23;
      act_l    <= LMAX;
      act_taps <= 32'h03239BFF;
      act_tdet <= 32'd2000;
      act_mm   <= 16'd9600;
      act_off  <= 16'd19;
      act_cs   <= 5'd8;
      act_dbg  <= 24'd0;
    end else if (load) begin
      act_wm1  <= dec_wm1;
      act_hm1  <= dec_hm1;
      act_l    <= dec_l;
      act_taps <= stg_taps;
      act_tdet <= stg_tdet;
      act_mm   <= stg_mm;
      act_off  <= stg_off;
      act_cs   <= stg_cs;
      act_dbg  <= stg_dbg;
    end
  end

  // ---------------------------------------------------------------- write channel
  logic          aw_have, w_have, do_wr;
  logic [AW-1:0] aw_q;
  logic [31:0]   wd_q;
  logic [3:0]    ws_q;
  logic [31:0]   wmask;
  logic [AW-1:0] wa;

  assign s_axil_awready = !aw_have && !s_axil_bvalid;
  assign s_axil_wready  = !w_have  && !s_axil_bvalid;
  assign s_axil_bresp   = 2'b00;
  assign do_wr          = aw_have && w_have;
  assign wmask          = {{8{ws_q[3]}}, {8{ws_q[2]}}, {8{ws_q[1]}}, {8{ws_q[0]}}};
  assign wa             = {aw_q[AW-1:2], 2'b00};

  function automatic logic [31:0] merge(input logic [31:0] old, input logic [31:0] nw,
                                        input logic [31:0] m);
    merge = (old & ~m) | (nw & m);
  endfunction

  logic [11:0] w_new, h_new;
  logic [3:0]  l_new;
  assign w_new = 12'(merge({20'd0, stg_w}, wd_q, wmask));
  assign h_new = 12'(merge({20'd0, stg_h}, wd_q, wmask));
  assign l_new = 4'(merge({28'd0, stg_l}, wd_q, wmask));

  logic        clr;
  assign clr = do_wr && (wa == AW'(8'h54)) && ws_q[0] && wd_q[0];

  always_ff @(posedge clk) begin
    if (rst) begin
      aw_have       <= 1'b0;
      w_have        <= 1'b0;
      s_axil_bvalid <= 1'b0;
      stg_w         <= 12'd32;
      stg_h         <= 12'd24;
      stg_l         <= LMAX;
      dec_wm1       <= 12'd31;
      dec_hm1       <= 12'd23;
      dec_l         <= LMAX;
      stg_taps      <= 32'h03239BFF;
      stg_tdet      <= 32'd2000;
      stg_mm        <= 16'd9600;
      stg_off       <= 16'd19;
      stg_cs        <= 5'd8;
      stg_dbg       <= 24'd0;
    end else begin
      if (s_axil_awvalid && s_axil_awready) begin
        aw_have <= 1'b1;
        aw_q    <= s_axil_awaddr;
      end
      if (s_axil_wvalid && s_axil_wready) begin
        w_have  <= 1'b1;
        wd_q    <= s_axil_wdata;
        ws_q    <= s_axil_wstrb;
      end
      if (do_wr) begin
        aw_have       <= 1'b0;
        w_have        <= 1'b0;
        s_axil_bvalid <= 1'b1;
        case (wa)
          AW'(8'h08): begin
            stg_w   <= w_new;
            dec_wm1 <= (w_new == 12'd0) ? 12'd0 : w_new - 12'd1;
          end
          AW'(8'h0C): begin
            stg_h   <= h_new;
            dec_hm1 <= (h_new == 12'd0) ? 12'd0 : h_new - 12'd1;
          end
          AW'(8'h10): begin
            stg_l   <= l_new;
            dec_l   <= (l_new < 4'd4) ? 4'd4 : ((l_new > LMAX) ? LMAX : l_new);
          end
          AW'(8'h14): stg_taps <= merge(stg_taps, wd_q, wmask);
          AW'(8'h18): stg_tdet <= merge(stg_tdet, wd_q, wmask);
          AW'(8'h1C): stg_mm   <= 16'(merge({16'd0, stg_mm}, wd_q, wmask));
          AW'(8'h20): stg_off  <= 16'(merge({16'd0, stg_off}, wd_q, wmask));
          AW'(8'h24): stg_cs   <= 5'(merge({27'd0, stg_cs}, wd_q, wmask));
          AW'(8'h28): stg_dbg  <= 24'(merge({8'd0, stg_dbg}, wd_q, wmask));
          default: ;
        endcase
      end
      if (s_axil_bvalid && s_axil_bready) s_axil_bvalid <= 1'b0;
    end
  end

  // ---------------------------------------------------------------- Coates registers
  // CTRL (0x30) / SHOTS (0x34), shadowed like the others. Only built with COATES_P != 0; with
  // COATES_P = 0 both addresses are unmapped (read 0, writes ignored) and no flip-flop is left.
  logic        stg_coates;
  logic [15:0] stg_shots;
  generate
    if (COATES_P != 0) begin : g_coates_regs
      logic        act_coates;
      logic [15:0] act_shots;
      assign cur_coates = sel_stg ? stg_coates : act_coates;
      assign cur_shots  = sel_stg ? stg_shots  : act_shots;
      always_ff @(posedge clk) begin
        if (rst) begin
          stg_coates <= 1'b0;
          stg_shots  <= 16'd1000;
          act_coates <= 1'b0;
          act_shots  <= 16'd1000;
        end else begin
          if (do_wr && wa == AW'(8'h30)) stg_coates <= (ws_q[0] ? wd_q[0] : stg_coates);
          if (do_wr && wa == AW'(8'h34)) stg_shots  <= 16'(merge({16'd0, stg_shots}, wd_q, wmask));
          if (load) begin
            act_coates <= stg_coates;
            act_shots  <= stg_shots;
          end
        end
      end
    end else begin : g_no_coates_regs
      assign stg_coates = 1'b0;
      assign stg_shots  = 16'd0;
      assign cur_coates = 1'b0;
      assign cur_shots  = 16'd0;
    end
  endgenerate

  // ---------------------------------------------------------------- Fourier register bit
  // CTRL.bit1 (FOURIER_EN), shadowed like the others; only built with FOURIER_P != 0 (no flip-flop
  // otherwise). CTRL (0x30) is mapped when either optional unit is present.
  logic stg_fourier;
  generate
    if (FOURIER_P != 0) begin : g_fourier_regs
      logic act_fourier;
      assign cur_fourier = sel_stg ? stg_fourier : act_fourier;
      always_ff @(posedge clk) begin
        if (rst) begin
          stg_fourier <= 1'b0;
          act_fourier <= 1'b0;
        end else begin
          if (do_wr && wa == AW'(8'h30)) stg_fourier <= (ws_q[0] ? wd_q[1] : stg_fourier);
          if (load) act_fourier <= stg_fourier;
        end
      end
    end else begin : g_no_fourier_regs
      assign stg_fourier = 1'b0;
      assign cur_fourier = 1'b0;
    end
  endgenerate

  // ---------------------------------------------------------------- top-2 register bit
  // CTRL.bit2 (TOP2_EN, spec §4.T), shadowed like the others; only built with TOP2_P != 0.
  logic stg_top2;
  generate
    if (TOP2_P != 0) begin : g_top2_regs
      logic act_top2;
      assign cur_top2 = sel_stg ? stg_top2 : act_top2;
      always_ff @(posedge clk) begin
        if (rst) begin
          stg_top2 <= 1'b0;
          act_top2 <= 1'b0;
        end else begin
          if (do_wr && wa == AW'(8'h30)) stg_top2 <= (ws_q[0] ? wd_q[2] : stg_top2);
          if (load) act_top2 <= stg_top2;
        end
      end
    end else begin : g_no_top2_regs
      assign stg_top2 = 1'b0;
      assign cur_top2 = 1'b0;
    end
  endgenerate

  // ---------------------------------------------------------------- counters / flags
  logic [31:0] cnt_frames, cnt_photons, cnt_sat, cnt_stall, cnt_pixels;
  logic [2:0]  err_q;

  always_ff @(posedge clk) begin
    if (rst || clr) begin
      cnt_frames  <= '0;
      cnt_photons <= '0;
      cnt_sat     <= '0;
      cnt_stall   <= '0;
      cnt_pixels  <= '0;
      err_q       <= '0;
    end else begin
      if (ev_frame)  cnt_frames  <= cnt_frames  + 32'd1;
      if (ev_photon) cnt_photons <= cnt_photons + 32'd1;
      if (ev_sat)    cnt_sat     <= cnt_sat     + 32'd1;
      if (ev_stall)  cnt_stall   <= cnt_stall   + 32'd1;
      if (ev_pixel)  cnt_pixels  <= cnt_pixels  + 32'd1;
      err_q <= err_q | ev_err;
    end
  end

  // ---------------------------------------------------------------- read channel
  logic [AW-1:0] ra;
  logic [31:0]   rmux;
  assign ra             = {s_axil_araddr[AW-1:2], 2'b00};
  assign s_axil_arready = !s_axil_rvalid;
  assign s_axil_rresp   = 2'b00;

  always_comb begin
    case (ra)
      AW'(8'h00): rmux = 32'h64544F46;
      AW'(8'h04): rmux = 32'h0001_0000;
      AW'(8'h08): rmux = {20'd0, stg_w};
      AW'(8'h0C): rmux = {20'd0, stg_h};
      AW'(8'h10): rmux = {28'd0, stg_l};
      AW'(8'h14): rmux = stg_taps;
      AW'(8'h18): rmux = stg_tdet;
      AW'(8'h1C): rmux = {16'd0, stg_mm};
      AW'(8'h20): rmux = {16'd0, stg_off};
      AW'(8'h24): rmux = {27'd0, stg_cs};
      AW'(8'h28): rmux = {8'd0, stg_dbg};
      AW'(8'h2C): rmux = {12'd0, 1'(TOP2_P != 0), 1'(BPC_P == 4), 1'(FOURIER_P != 0), 1'(COATES_P != 0), 8'd10,
                          8'(LOG2B_P)};
      AW'(8'h30): rmux = {29'd0, stg_top2, stg_fourier, stg_coates};
      AW'(8'h34): rmux = {16'd0, stg_shots};
      AW'(8'h40): rmux = cnt_frames;
      AW'(8'h44): rmux = cnt_photons;
      AW'(8'h48): rmux = cnt_sat;
      AW'(8'h4C): rmux = cnt_stall;
      AW'(8'h50): rmux = {29'd0, err_q};
      AW'(8'h58): rmux = cnt_pixels;
      default:    rmux = 32'd0;
    endcase
  end

  always_ff @(posedge clk) begin
    if (rst) begin
      s_axil_rvalid <= 1'b0;
      s_axil_rdata  <= '0;
    end else begin
      if (s_axil_arvalid && s_axil_arready) begin
        s_axil_rvalid <= 1'b1;
        s_axil_rdata  <= rmux;
      end else if (s_axil_rready) begin
        s_axil_rvalid <= 1'b0;
      end
    end
  end

  // unused low address bits (word aligned registers)
  /* verilator lint_off UNUSEDSIGNAL */
  logic unused_ok;
  assign unused_ok = ^{s_axil_awaddr[1:0], s_axil_araddr[1:0], aw_q[1:0]};
  /* verilator lint_on UNUSEDSIGNAL */
endmodule
