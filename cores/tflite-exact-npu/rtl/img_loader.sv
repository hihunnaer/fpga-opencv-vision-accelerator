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
    always_comb begin
        wo       = img_pad ? img_w : img_w - 8'd2;
        emit     = packed_taps && (pend != 4'd0);
        k        = pend[0] ? 2'd0 : (pend[1] ? 2'd1 : (pend[2] ? 2'd2 : 2'd3));
        kmask    = 4'd1 << k;
        efin     = emit && half && ((pend & ~kmask) == 4'd0);   // last write of the latched pixel
        can_take = !emit || (efin && !plast);
        s_tready = active && ce && can_take;
        beat     = s_tvalid && s_tready;
        take     = beat && (recv || s_tuser);
        resync   = beat && recv && s_tuser;
        ex       = s_tuser ? 8'd0  : x;
        ey       = s_tuser ? 8'd0  : y;
        eaddr    = s_tuser ? 11'd0 : addr;
        erb      = s_tuser ? (img_pad ? 12'd0 - {4'd0, wo} : 12'd0 - {3'd0, wo, 1'b0}) : rbase;
        last_x   = (ex == img_w - 8'd1);
        last_px  = last_x && (ey == img_h - 8'd1);
        ex6      = ex[5:0];
        // outputs completed by pixel (ey, ex)
        npend[0] = ({1'b0, ey} + {8'd0, img_pad} >= 9'd2) && ({1'b0, ex} + {8'd0, img_pad} >= 9'd2);
        npend[1] = ({1'b0, ey} + {8'd0, img_pad} >= 9'd2) && img_pad && last_x;
        npend[2] = img_pad && (ey == img_h - 8'd1) && ({1'b0, ex} + {8'd0, img_pad} >= 9'd2);
        npend[3] = img_pad && (ey == img_h - 8'd1) && last_x;
        // tap word of output k from the latched window
        rowok = {1'b1, py != 8'd0, py >= 8'd2};
        colok = {1'b1, px != 8'd0, px >= 8'd2};
        taps = 72'd0;
        for (int sr = 0; sr < 2; sr++)
            for (int sc = 0; sc < 2; sc++)
                if ({30'd0, k} == sr*2 + sc)
                    for (int ky = 0; ky < 3; ky++)
                        for (int kx = 0; kx < 3; kx++)
                            if (ky + sr <= 2 && kx + sc <= 2)
                                if (rowok[ky+sr] && colok[kx+sc])
                                    taps[(ky*3+kx)*8 +: 8] = win[((ky+sr)*3 + kx+sc)*8 +: 8];
        m = prb + (k[1] ? {4'd0, wo} : 12'd0) + {4'd0, px} - 12'd2 + {11'd0, img_pad} + {11'd0, k[0]};
        // patch mode word: lanes below the current column from the shift register, then the pixel
        pword = 64'd0;
        for (int l = 0; l < 8; l++) begin
            if (l < {28'd0, e_pkx}) pword[l*8 +: 8] = psr[l*8 +: 8];
            else if (l == {28'd0, e_pkx}) pword[l*8 +: 8] = s_tdata;
        end
        if (packed_taps) begin
            we    = emit;
            waddr = {m[9:0], half};
            wdata = half ? {56'd0, taps[71:64]} : taps[63:0];
            done  = (efin && plast) || (take && last_px && (npend == 4'd0));
        end else if (patch_mode) begin
            we    = take && (e_pkx == patch_p - 4'd1);
            waddr = e_pr0 + e_pc0 + {7'd0, e_pky};
            wdata = pword;
            done  = take && last_px;
        end else begin
            we    = take;
            waddr = eaddr;
            wdata = {56'd0, s_tdata};
            done  = take && last_px;
        end
        err      = (take && (s_tlast != last_x)) || resync;
        started  = recv || emit;
    end

    always_ff @(posedge clk) begin
        if (rst) begin
            x <= 8'd0; y <= 8'd0; addr <= 11'd0; recv <= 1'b0;
            pend <= 4'd0; half <= 1'b0; plast <= 1'b0; rbase <= 12'd0;
            pkx <= 4'd0; pky <= 4'd0; pc0 <= 11'd0; pr0 <= 11'd0;
        end else if (ce) begin
            if (emit) begin
                half <= !half;
                if (half) pend <= pend & ~kmask;
            end
            if (take) begin
                if (last_px) begin
                    recv <= 1'b0; x <= 8'd0; y <= 8'd0; addr <= 11'd0;
                end else begin
                    recv <= 1'b1;
                    addr <= eaddr + 11'd1;
                    if (last_x) begin x <= 8'd0; y <= ey + 8'd1; end
                    else begin x <= ex + 8'd1; y <= ey; end
                end
                if (patch_mode) begin
                    psr[e_pkx[2:0]*8 +: 8] <= s_tdata;
                    if (last_x) begin
                        pkx <= 4'd0; pc0 <= 11'd0;
                        if (e_pky == patch_p - 4'd1) begin
                            pky <= 4'd0; pr0 <= e_pr0 + {3'd0, img_w};
                        end else begin
                            pky <= e_pky + 4'd1; pr0 <= e_pr0;
                        end
                    end else if (e_pkx == patch_p - 4'd1) begin
                        pkx <= 4'd0; pc0 <= e_pc0 + {7'd0, patch_p}; pky <= e_pky; pr0 <= e_pr0;
                    end else begin
                        pkx <= e_pkx + 4'd1; pc0 <= e_pc0; pky <= e_pky; pr0 <= e_pr0;
                    end
                end
                if (packed_taps) begin
                    pend  <= npend;
                    half  <= 1'b0;
                    plast <= last_px;
                    px <= ex; py <= ey; prb <= erb;
                    rbase <= last_x ? erb + {4'd0, wo} : erb;
                end
            end
        end
    end

    // line buffers + window (data only, no reset needed: rows/columns outside the image are
    // masked by rowok / colok)
    always_ff @(posedge clk) begin
        if (ce && take && packed_taps) begin
            lb0[ex6] <= lb1[ex6];
            lb1[ex6] <= s_tdata;
            win <= {s_tdata, win[71:64], win[63:56], lb1[ex6], win[47:40], win[39:32],
                    lb0[ex6], win[23:16], win[15:8]};
        end
    end
endmodule
