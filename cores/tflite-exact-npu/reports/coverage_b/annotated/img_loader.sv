//      // verilator_coverage annotation
        // Image loader: s_axis_img (8-bit pixels, TUSER[0]=SOF, TLAST=EOL) -> ASRAM bank A.
        // Framing (docs/spec.md section 6):
        //  * waiting for a frame: a pixel without SOF is dropped (not written, no error);
        //  * SOF inside a frame: error, and the frame restarts at this pixel as pixel 0 (resync);
        //  * TLAST must be set exactly on the last pixel of each row (x == W-1): an early TLAST or a
        //    missing TLAST is an error; loading continues, the frame geometry comes from descriptor 0.
        // err pulses (one cycle per offending pixel); npu_top reports it as STATUS.error code 1.
        //
        // Unpacked (packed = 0): word y*W+x = {56'h0, pixel}, one write per accepted pixel.
        // Packed taps (packed = 1, descriptor 0 bit 10, first CONV layer with Cin = 1, W <= 64):
        // for every output pixel m = oy*Wo+ox of that CONV layer the 9 padded taps t = ky*3+kx are
        // written as word 2m (lanes 0..7 = taps 0..7) and word 2m+1 (lane 0 = tap 8, other lanes 0).
        // Two line buffers (rows y-2, y-1; 64 x 8 b each) and a 3x3 window (columns x-2..x) hold the
        // neighbourhood; an output is emitted as soon as its bottom-right tap (or the frame edge)
        // arrives: at pixel (y,x) the outputs (y-2+pad+sr, x-2+pad+sc) with sr,sc in {0,1}, where
        // sr = 1 / sc = 1 only exist for SAME at the last row / column. Each output takes two write
        // cycles with TREADY low; the next pixel may be accepted in the last write cycle (not after
        // the frame's last pixel), so a frame costs about 2 cycles per output pixel.
        module img_loader (
            input  logic        clk,
            input  logic        rst,
            input  logic        ce,
            input  logic        active,      // sequencer waits for an image
            input  logic [7:0]  img_h,
            input  logic [7:0]  img_w,
            input  logic        packed_taps, // descriptor 0 bit 10
            input  logic        img_pad,     // descriptor 0 bit 4 (packed mode: SAME)
            // v2.0 patch mode (descriptor 0 loader_mode 2, ViT patch embedding, P <= 8): pixel (y, x) goes to lane
            // x%P of word (y/P)*W + (x/P)*P + y%P; the P pixels of a patch row are collected in a shift register
            // and written as one word (lanes >= P = 0) together with the patch row's last pixel
            input  logic        patch_mode,
            input  logic [3:0]  patch_p,
            input  logic [7:0]  s_tdata,
            input  logic        s_tvalid,
            input  logic        s_tlast,
            input  logic        s_tuser,
            output logic        s_tready,
            output logic        we,
            output logic [10:0] waddr,
            output logic [63:0] wdata,
            output logic        started,     // SOF received, frame in progress (or packed words pending)
            output logic        done,        // last word of the frame written this cycle
            output logic        err          // framing error (pulse)
        );
            logic [7:0]  x, y;
            logic [10:0] addr;
            logic        recv;
        
            // packed-tap state
            logic [7:0]  lb0 [0:63];          // row y-2
            logic [7:0]  lb1 [0:63];          // row y-1
            logic [71:0] win;                 // win[(i*3+j)*8 +: 8]: row y-2+i, column x-2+j
            logic [11:0] rbase;               // (y-2+pad)*Wo for the next pixel's row (mod 4096)
            logic [3:0]  pend;                // outputs still to write for the latched pixel, bit sr*2+sc
            logic        half;                // 0: word 2m, 1: word 2m+1
            logic        plast;               // the latched pixel was the frame's last one
            logic [7:0]  px, py;              // latched pixel position
            logic [11:0] prb;                 // latched row base
        
            // ex/ey/eaddr: position of the pixel on the bus (an SOF pixel is always pixel 0)
            logic        beat, take, resync, last_x, last_px;
            logic [7:0]  ex, ey, wo;
            logic [10:0] eaddr;
            logic [11:0] erb;
            logic [3:0]  npend;
            logic        emit, efin, can_take;
            logic [1:0]  k;                   // selected output: sr = k[1], sc = k[0]
            logic [3:0]  kmask;
            /* verilator lint_off UNUSEDSIGNAL */
            logic [11:0] m;                   // only m[9:0] addresses words (2m < 2048)
            /* verilator lint_on UNUSEDSIGNAL */
            logic [2:0]  rowok, colok;
            logic [71:0] taps;
            logic [5:0]  ex6;
            // patch mode state: column / row inside the patch, word offsets of the patch column / patch row band
            logic [3:0]  pkx, pky, e_pkx, e_pky;
            logic [10:0] pc0, pr0, e_pc0, e_pr0;
            logic [63:0] psr, pword;
            assign e_pkx = s_tuser ? 4'd0 : pkx;
            assign e_pky = s_tuser ? 4'd0 : pky;
            assign e_pc0 = s_tuser ? 11'd0 : pc0;
            assign e_pr0 = s_tuser ? 11'd0 : pr0;
 000003     always_comb begin
 000003         wo       = img_pad ? img_w : img_w - 8'd2;
 000003         emit     = packed_taps && (pend != 4'd0);
 000003         k        = pend[0] ? 2'd0 : (pend[1] ? 2'd1 : (pend[2] ? 2'd2 : 2'd3));
 000003         kmask    = 4'd1 << k;
 000003         efin     = emit && half && ((pend & ~kmask) == 4'd0);   // last write of the latched pixel
 000003         can_take = !emit || (efin && !plast);
 000003         s_tready = active && ce && can_take;
 000003         beat     = s_tvalid && s_tready;
 000003         take     = beat && (recv || s_tuser);
 000003         resync   = beat && recv && s_tuser;
 000003         ex       = s_tuser ? 8'd0  : x;
 000003         ey       = s_tuser ? 8'd0  : y;
 000003         eaddr    = s_tuser ? 11'd0 : addr;
 000003         erb      = s_tuser ? (img_pad ? 12'd0 - {4'd0, wo} : 12'd0 - {3'd0, wo, 1'b0}) : rbase;
 000003         last_x   = (ex == img_w - 8'd1);
 000003         last_px  = last_x && (ey == img_h - 8'd1);
 000003         ex6      = ex[5:0];
                // outputs completed by pixel (ey, ex)
 000003         npend[0] = ({1'b0, ey} + {8'd0, img_pad} >= 9'd2) && ({1'b0, ex} + {8'd0, img_pad} >= 9'd2);
 000003         npend[1] = ({1'b0, ey} + {8'd0, img_pad} >= 9'd2) && img_pad && last_x;
 000003         npend[2] = img_pad && (ey == img_h - 8'd1) && ({1'b0, ex} + {8'd0, img_pad} >= 9'd2);
 000003         npend[3] = img_pad && (ey == img_h - 8'd1) && last_x;
                // tap word of output k from the latched window
 000003         rowok = {1'b1, py != 8'd0, py >= 8'd2};
 000003         colok = {1'b1, px != 8'd0, px >= 8'd2};
 000003         taps = 72'd0;
 000003         for (int sr = 0; sr < 2; sr++)
 000006             for (int sc = 0; sc < 2; sc++)
 53077648                 if ({30'd0, k} == sr*2 + sc)
 53077648                     for (int ky = 0; ky < 3; ky++)
 159232944                         for (int kx = 0; kx < 3; kx++)
 217337332                             if (ky + sr <= 2 && kx + sc <= 2)
 828774                                 if (rowok[ky+sr] && colok[kx+sc])
 216508558                                     taps[(ky*3+kx)*8 +: 8] = win[((ky+sr)*3 + kx+sc)*8 +: 8];
 000003         m = prb + (k[1] ? {4'd0, wo} : 12'd0) + {4'd0, px} - 12'd2 + {11'd0, img_pad} + {11'd0, k[0]};
                // patch mode word: lanes below the current column from the shift register, then the pixel
 000003         pword = 64'd0;
 000003         for (int l = 0; l < 8; l++) begin
 2718986             if (l < {28'd0, e_pkx}) pword[l*8 +: 8] = psr[l*8 +: 8];
 53077648             else if (l == {28'd0, e_pkx}) pword[l*8 +: 8] = s_tdata;
                end
 4430390         if (packed_taps) begin
 4430390             we    = emit;
 4430390             waddr = {m[9:0], half};
 4430390             wdata = half ? {56'd0, taps[71:64]} : taps[63:0];
 4430390             done  = (efin && plast) || (take && last_px && (npend == 4'd0));
 016005         end else if (patch_mode) begin
 6181500             we    = take && (e_pkx == patch_p - 4'd1);
 6181500             waddr = e_pr0 + e_pc0 + {7'd0, e_pky};
 6181500             wdata = pword;
 6181500             done  = take && last_px;
 016005         end else begin
 016005             we    = take;
 016005             waddr = eaddr;
 016005             wdata = {56'd0, s_tdata};
 016005             done  = take && last_px;
                end
 000003         err      = (take && (s_tlast != last_x)) || resync;
 000003         started  = recv || emit;
            end
        
 10627892     always_ff @(posedge clk) begin
 000066         if (rst) begin
 000066             x <= 8'd0; y <= 8'd0; addr <= 11'd0; recv <= 1'b0;
 000066             pend <= 4'd0; half <= 1'b0; plast <= 1'b0; rbase <= 12'd0;
 000066             pkx <= 4'd0; pky <= 4'd0; pc0 <= 11'd0; pr0 <= 11'd0;
 000528         end else if (ce) begin
 211464             if (emit) begin
 211464                 half <= !half;
 105732                 if (half) pend <= pend & ~kmask;
                    end
 236534             if (take) begin
 000554                 if (last_px) begin
 000554                     recv <= 1'b0; x <= 8'd0; y <= 8'd0; addr <= 11'd0;
 235980                 end else begin
 235980                     recv <= 1'b1;
 235980                     addr <= eaddr + 11'd1;
 009136                     if (last_x) begin x <= 8'd0; y <= ey + 8'd1; end
 226844                     else begin x <= ex + 8'd1; y <= ey; end
                        end
 109526                 if (patch_mode) begin
 127008                     psr[e_pkx[2:0]*8 +: 8] <= s_tdata;
 004536                     if (last_x) begin
 004536                         pkx <= 4'd0; pc0 <= 11'd0;
 000648                         if (e_pky == patch_p - 4'd1) begin
 000648                             pky <= 4'd0; pr0 <= e_pr0 + {3'd0, img_w};
 003888                         end else begin
 003888                             pky <= e_pky + 4'd1; pr0 <= e_pr0;
                                end
 013608                     end else if (e_pkx == patch_p - 4'd1) begin
 013608                         pkx <= 4'd0; pc0 <= e_pc0 + {7'd0, patch_p}; pky <= e_pky; pr0 <= e_pr0;
 108864                     end else begin
 108864                         pkx <= e_pkx + 4'd1; pc0 <= e_pc0; pky <= e_pky; pr0 <= e_pr0;
                            end
                        end
 108974                 if (packed_taps) begin
 108974                     pend  <= npend;
 108974                     half  <= 1'b0;
 108974                     plast <= last_px;
 108974                     px <= ex; py <= ey; prb <= erb;
 108974                     rbase <= last_x ? erb + {4'd0, wo} : erb;
                        end
                    end
                end
            end
        
            // line buffers + window (data only, no reset needed: rows/columns outside the image are
            // masked by rowok / colok)
 10627892     always_ff @(posedge clk) begin
 108974         if (ce && take && packed_taps) begin
 108974             lb0[ex6] <= lb1[ex6];
 108974             lb1[ex6] <= s_tdata;
 108974             win <= {s_tdata, win[71:64], win[63:56], lb1[ex6], win[47:40], win[39:32],
 108974                     lb0[ex6], win[23:16], win[15:8]};
                end
            end
        endmodule
        
