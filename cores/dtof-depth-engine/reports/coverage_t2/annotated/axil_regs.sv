//      // verilator_coverage annotation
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
 34771492   input  logic          clk,
 000162   input  logic          rst,
          // AXI4-Lite slave
 012440   input  logic          s_axil_awvalid,
 012521   output logic          s_axil_awready,
 000002   input  logic [AW-1:0] s_axil_awaddr,
 012440   input  logic          s_axil_wvalid,
 012521   output logic          s_axil_wready,
 002699   input  logic [31:0]   s_axil_wdata,
 002294   input  logic [3:0]    s_axil_wstrb,
 012440   output logic          s_axil_bvalid,
 6630607   input  logic          s_axil_bready,
%000000   output logic [1:0]    s_axil_bresp,
 003888   input  logic          s_axil_arvalid,
 003969   output logic          s_axil_arready,
%000000   input  logic [AW-1:0] s_axil_araddr,
 003888   output logic          s_axil_rvalid,
 6911357   input  logic          s_axil_rready,
 000016   output logic [31:0]   s_axil_rdata,
%000000   output logic [1:0]    s_axil_rresp,
          // shadow control
 001218   input  logic          sel_stg,      // offered beat is a SOF first beat: cur_* = staging
 001218   input  logic          load,         // that beat is accepted: active <= staging
 000002   output logic [11:0]   cur_wm1,      // W_eff - 1
 000002   output logic [11:0]   cur_hm1,      // H_eff - 1
 000132   output logic [3:0]    cur_l,        // clamp(LOG2B, 4, LOG2B_P)
 000050   output logic [31:0]   cur_taps,
 000008   output logic [31:0]   cur_tdet,
 000062   output logic [15:0]   cur_mm,
 000060   output logic [15:0]   cur_off,
 000034   output logic [4:0]    cur_cs,
 000004   output logic [23:0]   cur_dbg,
 000082   output logic          cur_coates,   // CTRL.bit0 (0 when COATES_P = 0)
 000024   output logic [15:0]   cur_shots,    // SHOTS
%000000   output logic          cur_fourier,  // CTRL.bit1 (0 when FOURIER_P = 0)
 000053   output logic          cur_top2,     // CTRL.bit2 (0 when TOP2_P = 0)
          // events
 001218   input  logic          ev_frame,
 1135984   input  logic          ev_photon,
 008210   input  logic          ev_sat,
 066246   input  logic          ev_stall,
 064454   input  logic          ev_pixel,
 000036   input  logic [2:0]    ev_err
        );
          localparam logic [3:0] LMAX = 4'(LOG2B_P);
        
          // ---------------------------------------------------------------- staging registers
 000002   logic [11:0] stg_w, stg_h;
 000132   logic [3:0]  stg_l;
 000008   logic [31:0] stg_taps, stg_tdet;
 000060   logic [15:0] stg_mm, stg_off;
 000034   logic [4:0]  stg_cs;
 000004   logic [23:0] stg_dbg;
        
          // decoded staging values, updated together with the raw staging value when a write is performed
          // (keeps the decode off the input-beat path): W_eff-1, H_eff-1, clamp(LOG2B, 4, LOG2B_P)
 000002   logic [11:0] dec_wm1, dec_hm1;
 000132   logic [3:0]  dec_l;
        
          // ---------------------------------------------------------------- active registers (decoded)
 000002   logic [11:0] act_wm1, act_hm1;
 000132   logic [3:0]  act_l;
 000008   logic [31:0] act_taps, act_tdet;
 000060   logic [15:0] act_mm, act_off;
 000034   logic [4:0]  act_cs;
 000004   logic [23:0] act_dbg;
        
          assign cur_wm1  = sel_stg ? dec_wm1  : act_wm1;
          assign cur_hm1  = sel_stg ? dec_hm1  : act_hm1;
          assign cur_l    = sel_stg ? dec_l    : act_l;
          assign cur_taps = sel_stg ? stg_taps : act_taps;
          assign cur_tdet = sel_stg ? stg_tdet : act_tdet;
          assign cur_mm   = sel_stg ? stg_mm   : act_mm;
          assign cur_off  = sel_stg ? stg_off  : act_off;
          assign cur_cs   = sel_stg ? stg_cs   : act_cs;
          assign cur_dbg  = sel_stg ? stg_dbg  : act_dbg;
        
 17385746   always_ff @(posedge clk) begin
 000405     if (rst) begin
 000405       act_wm1  <= 12'd31;
 000405       act_hm1  <= 12'd23;
 000405       act_l    <= LMAX;
 000405       act_taps <= 32'h03239BFF;
 000405       act_tdet <= 32'd2000;
 000405       act_mm   <= 16'd9600;
 000405       act_off  <= 16'd19;
 000405       act_cs   <= 5'd8;
 000405       act_dbg  <= 24'd0;
 000609     end else if (load) begin
 000609       act_wm1  <= dec_wm1;
 000609       act_hm1  <= dec_hm1;
 000609       act_l    <= dec_l;
 000609       act_taps <= stg_taps;
 000609       act_tdet <= stg_tdet;
 000609       act_mm   <= stg_mm;
 000609       act_off  <= stg_off;
 000609       act_cs   <= stg_cs;
 000609       act_dbg  <= stg_dbg;
            end
          end
        
          // ---------------------------------------------------------------- write channel
 012440   logic          aw_have, w_have, do_wr;
 000002   logic [AW-1:0] aw_q;
 002699   logic [31:0]   wd_q;
 002284   logic [3:0]    ws_q;
 002284   logic [31:0]   wmask;
 000002   logic [AW-1:0] wa;
        
          assign s_axil_awready = !aw_have && !s_axil_bvalid;
          assign s_axil_wready  = !w_have  && !s_axil_bvalid;
          assign s_axil_bresp   = 2'b00;
          assign do_wr          = aw_have && w_have;
          assign wmask          = {{8{ws_q[3]}}, {8{ws_q[2]}}, {8{ws_q[1]}}, {8{ws_q[0]}}};
          assign wa             = {aw_q[AW-1:2], 2'b00};
        
 52160381   function automatic logic [31:0] merge(input logic [31:0] old, input logic [31:0] nw,
                                                input logic [31:0] m);
 52160381     merge = (old & ~m) | (nw & m);
          endfunction
        
 000921   logic [11:0] w_new, h_new;
 002232   logic [3:0]  l_new;
          assign w_new = 12'(merge({20'd0, stg_w}, wd_q, wmask));
          assign h_new = 12'(merge({20'd0, stg_h}, wd_q, wmask));
          assign l_new = 4'(merge({28'd0, stg_l}, wd_q, wmask));
        
 000004   logic        clr;
          assign clr = do_wr && (wa == AW'(8'h54)) && ws_q[0] && wd_q[0];
        
 17385746   always_ff @(posedge clk) begin
 000405     if (rst) begin
 000405       aw_have       <= 1'b0;
 000405       w_have        <= 1'b0;
 000405       s_axil_bvalid <= 1'b0;
 000405       stg_w         <= 12'd32;
 000405       stg_h         <= 12'd24;
 000405       stg_l         <= LMAX;
 000405       dec_wm1       <= 12'd31;
 000405       dec_hm1       <= 12'd23;
 000405       dec_l         <= LMAX;
 000405       stg_taps      <= 32'h03239BFF;
 000405       stg_tdet      <= 32'd2000;
 000405       stg_mm        <= 16'd9600;
 000405       stg_off       <= 16'd19;
 000405       stg_cs        <= 5'd8;
 000405       stg_dbg       <= 24'd0;
 17385341     end else begin
 006220       if (s_axil_awvalid && s_axil_awready) begin
 006220         aw_have <= 1'b1;
 006220         aw_q    <= s_axil_awaddr;
              end
 006220       if (s_axil_wvalid && s_axil_wready) begin
 006220         w_have  <= 1'b1;
 006220         wd_q    <= s_axil_wdata;
 006220         ws_q    <= s_axil_wstrb;
              end
 006220       if (do_wr) begin
 006220         aw_have       <= 1'b0;
 006220         w_have        <= 1'b0;
 006220         s_axil_bvalid <= 1'b1;
 006220         case (wa)
 000685           AW'(8'h08): begin
 000685             stg_w   <= w_new;
 000685             dec_wm1 <= (w_new == 12'd0) ? 12'd0 : w_new - 12'd1;
                  end
 000690           AW'(8'h0C): begin
 000690             stg_h   <= h_new;
 000690             dec_hm1 <= (h_new == 12'd0) ? 12'd0 : h_new - 12'd1;
                  end
 000690           AW'(8'h10): begin
 000690             stg_l   <= l_new;
 000690             dec_l   <= (l_new < 4'd4) ? 4'd4 : ((l_new > LMAX) ? LMAX : l_new);
                  end
 000264           AW'(8'h14): stg_taps <= merge(stg_taps, wd_q, wmask);
 000678           AW'(8'h18): stg_tdet <= merge(stg_tdet, wd_q, wmask);
 000292           AW'(8'h1C): stg_mm   <= 16'(merge({16'd0, stg_mm}, wd_q, wmask));
 000294           AW'(8'h20): stg_off  <= 16'(merge({16'd0, stg_off}, wd_q, wmask));
 000359           AW'(8'h24): stg_cs   <= 5'(merge({27'd0, stg_cs}, wd_q, wmask));
 000673           AW'(8'h28): stg_dbg  <= 24'(merge({8'd0, stg_dbg}, wd_q, wmask));
 001595           default: ;
                endcase
              end
 006220       if (s_axil_bvalid && s_axil_bready) s_axil_bvalid <= 1'b0;
            end
          end
        
          // ---------------------------------------------------------------- Coates registers
          // CTRL (0x30) / SHOTS (0x34), shadowed like the others. Only built with COATES_P != 0; with
          // COATES_P = 0 both addresses are unmapped (read 0, writes ignored) and no flip-flop is left.
 000082   logic        stg_coates;
 000024   logic [15:0] stg_shots;
          generate
            if (COATES_P != 0) begin : g_coates_regs
              logic        act_coates;
              logic [15:0] act_shots;
              assign cur_coates = sel_stg ? stg_coates : act_coates;
              assign cur_shots  = sel_stg ? stg_shots  : act_shots;
 17385746       always_ff @(posedge clk) begin
 000405         if (rst) begin
 000405           stg_coates <= 1'b0;
 000405           stg_shots  <= 16'd1000;
 000405           act_coates <= 1'b0;
 000405           act_shots  <= 16'd1000;
 17385341         end else begin
 000521           if (do_wr && wa == AW'(8'h30)) stg_coates <= (ws_q[0] ? wd_q[0] : stg_coates);
 000340           if (do_wr && wa == AW'(8'h34)) stg_shots  <= 16'(merge({16'd0, stg_shots}, wd_q, wmask));
 000609           if (load) begin
 000609             act_coates <= stg_coates;
 000609             act_shots  <= stg_shots;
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
%000000   logic stg_fourier;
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
 000053   logic stg_top2;
          generate
            if (TOP2_P != 0) begin : g_top2_regs
              logic act_top2;
              assign cur_top2 = sel_stg ? stg_top2 : act_top2;
 17385746       always_ff @(posedge clk) begin
 000405         if (rst) begin
 000405           stg_top2 <= 1'b0;
 000405           act_top2 <= 1'b0;
 17385341         end else begin
 000521           if (do_wr && wa == AW'(8'h30)) stg_top2 <= (ws_q[0] ? wd_q[2] : stg_top2);
 000609           if (load) act_top2 <= stg_top2;
                end
              end
            end else begin : g_no_top2_regs
              assign stg_top2 = 1'b0;
              assign cur_top2 = 1'b0;
            end
          endgenerate
        
          // ---------------------------------------------------------------- counters / flags
 000047   logic [31:0] cnt_frames, cnt_photons, cnt_sat, cnt_stall, cnt_pixels;
 000002   logic [2:0]  err_q;
        
 17385746   always_ff @(posedge clk) begin
 000407     if (rst || clr) begin
 000407       cnt_frames  <= '0;
 000407       cnt_photons <= '0;
 000407       cnt_sat     <= '0;
 000407       cnt_stall   <= '0;
 000407       cnt_pixels  <= '0;
 000407       err_q       <= '0;
 17385339     end else begin
 000609       if (ev_frame)  cnt_frames  <= cnt_frames  + 32'd1;
 6292507       if (ev_photon) cnt_photons <= cnt_photons + 32'd1;
 026320       if (ev_sat)    cnt_sat     <= cnt_sat     + 32'd1;
 8211038       if (ev_stall)  cnt_stall   <= cnt_stall   + 32'd1;
 029946       if (ev_pixel)  cnt_pixels  <= cnt_pixels  + 32'd1;
 17385339       err_q <= err_q | ev_err;
            end
          end
        
          // ---------------------------------------------------------------- read channel
%000000   logic [AW-1:0] ra;
 000016   logic [31:0]   rmux;
          assign ra             = {s_axil_araddr[AW-1:2], 2'b00};
          assign s_axil_arready = !s_axil_rvalid;
          assign s_axil_rresp   = 2'b00;
        
 000081   always_comb begin
 000081     case (ra)
 52138650       AW'(8'h00): rmux = 32'h64544F46;
 000792       AW'(8'h04): rmux = 32'h0001_0000;
 000804       AW'(8'h08): rmux = {20'd0, stg_w};
 000831       AW'(8'h0C): rmux = {20'd0, stg_h};
 000777       AW'(8'h10): rmux = {28'd0, stg_l};
 000858       AW'(8'h14): rmux = stg_taps;
 000846       AW'(8'h18): rmux = stg_tdet;
 000864       AW'(8'h1C): rmux = {16'd0, stg_mm};
 000759       AW'(8'h20): rmux = {16'd0, stg_off};
 000816       AW'(8'h24): rmux = {27'd0, stg_cs};
 000792       AW'(8'h28): rmux = {8'd0, stg_dbg};
 000819       AW'(8'h2C): rmux = {12'd0, 1'(TOP2_P != 0), 1'(BPC_P == 4), 1'(FOURIER_P != 0), 1'(COATES_P != 0), 8'd10,
 000819                           8'(LOG2B_P)};
 000759       AW'(8'h30): rmux = {29'd0, stg_top2, stg_fourier, stg_coates};
 000837       AW'(8'h34): rmux = {16'd0, stg_shots};
 000813       AW'(8'h40): rmux = cnt_frames;
 000798       AW'(8'h44): rmux = cnt_photons;
 000810       AW'(8'h48): rmux = cnt_sat;
 000813       AW'(8'h4C): rmux = cnt_stall;
 000789       AW'(8'h50): rmux = {29'd0, err_q};
 000804       AW'(8'h58): rmux = cnt_pixels;
 003045       default:    rmux = 32'd0;
            endcase
          end
        
 17385746   always_ff @(posedge clk) begin
 000405     if (rst) begin
 000405       s_axil_rvalid <= 1'b0;
 000405       s_axil_rdata  <= '0;
 17385341     end else begin
 001944       if (s_axil_arvalid && s_axil_arready) begin
 001944         s_axil_rvalid <= 1'b1;
 001944         s_axil_rdata  <= rmux;
 6905336       end else if (s_axil_rready) begin
 10478061         s_axil_rvalid <= 1'b0;
              end
            end
          end
        
          // unused low address bits (word aligned registers)
          /* verilator lint_off UNUSEDSIGNAL */
 001668   logic unused_ok;
          assign unused_ok = ^{s_axil_awaddr[1:0], s_axil_araddr[1:0], aw_q[1:0]};
          /* verilator lint_on UNUSEDSIGNAL */
        endmodule
        
