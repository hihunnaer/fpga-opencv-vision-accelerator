// ae_fbuf -- ping-pong 2-bit/pixel frame store for 3 planes (one per threshold window).
//
// 2 sides x 3 planes x 6 banks = 36 simple-dual-port memories of DEPTH x 16 bit
// (DEPTH = ceil(MAX_H/3) * MAX_W/16; 1600 for 320x240 -> 2 DP16KD each).
// bank = (y mod 3)*2 + (word mod 2), word = x>>3, addr = (y/3)*(MAX_W/16) + (word>>1),
// pixel x&7 at bits [2*(x&7)+1 : 2*(x&7)].
//
// Writer (side wside): pixel stream -> 8-pixel packing. The packed word is (re)written on
// every accepted pixel (the word register is cleared at x&7==0), so a partial last word
// of a row is written with 00 beyond W and no flush cycle is ever needed.
// Tracers (side tside): 6 synchronous read ports (2-cycle latency: EBR + fabric
// output register) + 1 word write port per plane.
// Each bank's single write port is muxed between writer and tracer by side; the read
// port is only used by the tracer.
// Swap: writer has finished a frame (eof accepted) and all three tracers are idle ->
// wside/tside exchange, trace_start pulses, t_w/t_h carry the traced frame's size.
`default_nettype none
module ae_fbuf #(
    parameter integer MAX_W = 320,  // multiple of 16
    parameter integer MAX_H = 240,
    // derived, do not override
    parameter integer AW    = $clog2(((MAX_H + 2) / 3) * (MAX_W / 16))
) (
    input  wire             clk,
    input  wire             rst_n,
    // writer port (from ae_athresh)
    input  wire             w_valid,
    output wire             w_ready,
    input  wire [2:0]       w_bits,
    input  wire [15:0]      w_x,
    input  wire [15:0]      w_y,
    input  wire             w_sof,
    input  wire             w_eof,
    output wire             writer_stall,   // writer finished a frame and waits for the swap
    // tracer control
    output reg              trace_start,    // 1-cycle pulse after a swap
    input  wire [2:0]       t_idle,
    output reg  [15:0]      t_w,            // size of the frame on the trace side
    output reg  [15:0]      t_h,
    output reg              wside,
    output reg              tside,
    // tracer memory ports, plane p bank b: [(p*6+b)*AW +: AW] / [(p*6+b)*16 +: 16]
    input  wire [18*AW-1:0] t_rd_addr,
    output wire [18*16-1:0] t_rd_data,
    input  wire [2:0]       t_wr_en,
    input  wire [8:0]       t_wr_bank,      // plane p at [p*3 +: 3]
    input  wire [3*AW-1:0]  t_wr_addr,
    input  wire [47:0]      t_wr_data
);
    localparam integer PPR   = MAX_W / 16;
    localparam integer NGRP  = (MAX_H + 2) / 3;
    localparam integer DEPTH = NGRP * PPR;
    localparam integer XW    = $clog2(MAX_W + 1);
    localparam integer YW    = $clog2(MAX_H + 1);
    localparam integer WW    = XW - 3;
    localparam [AW-1:0] PPR_A = PPR[AW-1:0];
    localparam [YW-1:0] ONE_Y = 1;

    // ------------------------------------------------------------------ writer
    reg          wdone;      // frame complete, waiting for swap
    reg          wbusy;      // inside a frame (sof accepted, eof not yet)
    reg [YW-1:0] ylast;      // y of the last accepted pixel
    reg [1:0]    wym3;       // ylast mod 3
    reg [AW-1:0] wbase;      // (ylast/3)*PPR
    reg [15:0]   acc0, acc1, acc2;
    reg [15:0]   fw, fh;

    assign w_ready      = !wdone;
    assign writer_stall = wdone;
    wire          wfire = w_valid && w_ready;

    wire [YW-1:0] wy    = w_y[YW-1:0];
    wire          y0    = (wy == {YW{1'b0}});
    wire          ysame = (wy == ylast);
    wire [1:0]    pm3   = y0 ? 2'd0 : ysame ? wym3 : ((wym3 == 2'd2) ? 2'd0 : wym3 + 2'd1);
    wire [AW-1:0] pbase = y0 ? {AW{1'b0}} : ysame ? wbase : ((wym3 == 2'd2) ? wbase + PPR_A : wbase);
    wire [WW-1:0] wwi   = w_x[XW-1:3];
    wire [2:0]    wb    = w_x[2:0];
    wire [2:0]    wr_bank = {pm3, wwi[0]};
    wire [AW-1:0] wr_addr = pbase + {{(AW-WW+1){1'b0}}, wwi[WW-1:1]};
    wire [15:0]   pset  = 16'h3 << {wb, 1'b0};
    wire [15:0]   nacc0 = ((wb == 3'd0) ? 16'h0 : acc0) | (w_bits[0] ? pset : 16'h0);
    wire [15:0]   nacc1 = ((wb == 3'd0) ? 16'h0 : acc1) | (w_bits[1] ? pset : 16'h0);
    wire [15:0]   nacc2 = ((wb == 3'd0) ? 16'h0 : acc2) | (w_bits[2] ? pset : 16'h0);
    wire [47:0]   wdat  = {nacc2, nacc1, nacc0};

    // registered writer write request (committed one cycle after the pixel is accepted;
    // wq_side follows wside one cycle late, so the request lands on the side it was
    // issued for even across a swap)
    reg           wq_en, wq_side;
    reg [2:0]     wq_bank;
    reg [AW-1:0]  wq_addr;
    reg [47:0]    wq_data;
    always @(posedge clk) begin
        if (!rst_n) begin
            wq_en <= 1'b0; wq_side <= 1'b0; wq_bank <= 3'd0;
            wq_addr <= {AW{1'b0}}; wq_data <= 48'h0;
        end else begin
            wq_en   <= wfire;
            wq_side <= wside;
            if (wfire) begin
                wq_bank <= wr_bank; wq_addr <= wr_addr; wq_data <= wdat;
            end
        end
    end

    wire          swap  = wdone && (&t_idle) && !trace_start;

    always @(posedge clk) begin
        if (!rst_n) begin
            wdone <= 1'b0; wbusy <= 1'b0;
            ylast <= {YW{1'b0}}; wym3 <= 2'd0; wbase <= {AW{1'b0}};
            acc0 <= 16'h0; acc1 <= 16'h0; acc2 <= 16'h0;
            fw <= 16'd1; fh <= 16'd1;
            wside <= 1'b0; tside <= 1'b1;
            trace_start <= 1'b0;
            t_w <= 16'd1; t_h <= 16'd1;
        end else begin
            trace_start <= 1'b0;
            if (wfire) begin
                acc0 <= nacc0; acc1 <= nacc1; acc2 <= nacc2;
                ylast <= wy; wym3 <= pm3; wbase <= pbase;
                if (w_sof) wbusy <= 1'b1;
                if (w_eof) begin
                    wdone <= 1'b1; wbusy <= 1'b0;
                    fw <= w_x + 16'd1; fh <= w_y + 16'd1;
                end
            end
            if (swap) begin
                wside <= ~wside;
                tside <= wside;
                wdone <= 1'b0;
                trace_start <= 1'b1;
                t_w <= fw; t_h <= fh;
            end
        end
    end

`ifdef FORMAL
    // formal bookkeeping used by the per-bank checks below
    reg f_past, f_rst_q;
    initial f_past = 1'b0;
    always @(posedge clk) begin
        f_past  <= 1'b1;
        f_rst_q <= !rst_n;
    end
    wire f_chk = f_past && rst_n && !f_rst_q;
`endif

    // ------------------------------------------------------------------ memories
    genvar gs, gp, gb;
    generate
        for (gp = 0; gp < 3; gp = gp + 1) begin : g_plane
            wire [AW-1:0] tw_a = t_wr_addr[gp*AW +: AW];
            wire [2:0]    tw_b = t_wr_bank[gp*3 +: 3];
            wire [15:0]   tw_d = t_wr_data[gp*16 +: 16];
            wire [15:0]   ww_d = wq_data[gp*16 +: 16];
            for (gb = 0; gb < 6; gb = gb + 1) begin : g_bank
                localparam [2:0] B = gb;
                wire [AW-1:0] ra = t_rd_addr[(gp*6+gb)*AW +: AW];
                wire [31:0]   rqv;
                for (gs = 0; gs < 2; gs = gs + 1) begin : g_side
                    // two byte-wide halves: DEPTH x 8 fits one DP16KD (2048x9) for
                    // DEPTH <= 2048, avoiding depth cascades + output muxes
                    (* no_rw_check *) reg [7:0] mem_lo [0:DEPTH-1];
                    (* no_rw_check *) reg [7:0] mem_hi [0:DEPTH-1];
                    reg  [15:0]   rq;
                    wire          is_w = (wq_side == gs[0]);   // writer owns the write port
                    wire          is_t = (tside == gs[0]);
                    wire          we_w = is_w && wq_en && (wq_bank == B);
                    wire          we_t = !is_w && is_t && t_wr_en[gp] && (tw_b == B);
                    wire          we   = we_w || we_t;
                    wire [AW-1:0] wa   = is_w ? wq_addr : tw_a;
                    wire [15:0]   wd   = is_w ? ww_d : tw_d;
                    always @(posedge clk) begin
                        if (we) mem_lo[wa] <= wd[7:0];
                        if (we) mem_hi[wa] <= wd[15:8];
                    end
                    // separate process: read-during-write collision is "don't care"
                    // (the tracer never uses data read on the edge of its own write),
                    // so Yosys needs no transparency-emulation logic
                    always @(posedge clk)
                        rq <= {mem_hi[ra], mem_lo[ra]};
                    // second (fabric) register next to the EBR: cuts the slow EBR
                    // clock-to-out + chip-crossing route from the tracer logic
                    reg  [15:0]   rq2;
                    always @(posedge clk)
                        rq2 <= rq;
                    assign rqv[gs*16 +: 16] = rq2;
`ifdef FORMAL
                    always @* if (f_chk) begin
                        assert(!(we_w && we_t));
                        if (we) assert({1'b0, wa} < DEPTH);
                        // P3 (bank level): no tracer write into the side being written,
                        // and the side whose read data feeds the tracer is not written
                        // by the writer while a tracer is busy
                        if (we_t) assert(wside != gs[0]);
                        if (we_w && !(&t_idle)) assert(tside != gs[0]);
                    end
`endif
                end
                assign t_rd_data[(gp*6+gb)*16 +: 16] = tside ? rqv[31:16] : rqv[15:0];
            end
        end
    endgenerate

    // x/y bits above the configured maxima are ignored (stream guarantees x<MAX_W, y<MAX_H)
    // wbusy is observation state for the formal side-separation property.
    wire _unused = &{1'b0, w_x[15:XW], w_y[15:YW], wbusy, ONE_Y, 1'b0};

    generate
        if ((DEPTH > (1 << AW)) || (AW < WW - 1) || (MAX_W % 16 != 0) || (DEPTH < 2)) begin : g_bad_param
            ae_fbuf_invalid_parameters u_err ();
        end
    endgenerate

`ifdef FORMAL
    always @* if (!f_past) assume(!rst_n);
    // environment: raster stream inside MAX_W x MAX_H, rows in order
    always @* if (w_valid) begin
        assume(w_x < MAX_W);
        assume(w_y < MAX_H);
        assume(w_y == 16'd0 || w_y[YW-1:0] == ylast || w_y[YW-1:0] == ylast + ONE_Y);
    end
    // environment (assume-guarantee): tracer addresses are in range (proved in tracer.sby)
    integer fa;
    always @* for (fa = 0; fa < 18; fa = fa + 1) assume({1'b0, t_rd_addr[fa*AW +: AW]} < DEPTH);
    always @* begin
        if (t_wr_en[0]) assume({1'b0, t_wr_addr[0*AW +: AW]} < DEPTH);
        if (t_wr_en[1]) assume({1'b0, t_wr_addr[1*AW +: AW]} < DEPTH);
        if (t_wr_en[2]) assume({1'b0, t_wr_addr[2*AW +: AW]} < DEPTH);
    end
    // environment (assume-guarantee, proved/checked on ae_tracer): a tracer leaves idle
    // only in the cycle after trace_start, is idle right after reset, and issues RAM
    // writes only while not idle.
    reg [2:0] f_idle_q;
    reg       f_ts_q, f_wdone_q, f_tside_q;
    always @(posedge clk) begin
        f_idle_q <= t_idle; f_ts_q <= trace_start;
        f_wdone_q <= wdone; f_tside_q <= tside;
    end
    integer ft;
    always @* if (f_past) begin
        if (f_rst_q) assume(&t_idle);
        for (ft = 0; ft < 3; ft = ft + 1) begin
            if (!f_rst_q && f_idle_q[ft] && !t_idle[ft]) assume(f_ts_q);
            if (t_wr_en[ft]) assume(!t_idle[ft]);
        end
    end
    // ghost state
    //  f_cmpl[s] : side s holds a completed frame not modified by the writer since its eof
    //  f_trs     : side the tracers were started on (frozen while any tracer is busy)
    reg [1:0] f_cmpl;
    reg       f_trs;
    wire      f_busy = !(&t_idle);
    always @(posedge clk) begin
        if (!rst_n) begin
            f_cmpl <= 2'b00; f_trs <= 1'b1;
        end else begin
            if (wfire) f_cmpl[wside] <= w_eof;
            if (!f_busy) f_trs <= tside;
        end
    end
    always @* if (f_chk) begin
        // P1: the tracer side only changes after a cycle with all tracers idle and the
        //     writer's frame complete
        if (tside != f_tside_q) assert(f_idle_q == 3'b111 && f_wdone_q);
        // P2: while any tracer is busy it works on the side it was started on, and that
        //     side holds a completed, unmodified frame
        if (f_busy) assert(tside == f_trs);
        if (f_busy) assert(f_cmpl[tside]);
        // P3: tracer reads/writes never target the side being written (see also the
        //     per-bank asserts) while the writer is active
        if (f_busy && (wbusy || wfire)) assert(tside != wside);
        // P4: the writer never writes the side a busy tracer uses
        if (wfire && f_busy) assert(wside != f_trs);
        if (wq_en && f_busy) assert(wq_side != f_trs);
        if (wq_en) assert({1'b0, wq_addr} < DEPTH);
        // helper invariants for the writer address
        assert(wym3 != 2'd3);
        assert({1'b0, wbase} == (ylast / 3) * PPR);
        assert(wym3 == ylast % 3);
        assert(ylast < MAX_H);
        if (wfire) assert({1'b0, wr_addr} < DEPTH);
    end
`endif
endmodule
`default_nettype wire
