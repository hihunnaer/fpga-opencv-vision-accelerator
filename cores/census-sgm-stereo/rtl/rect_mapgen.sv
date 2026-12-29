// Map decompressor for both cameras: node grid (one signed 16-bit (dx, dy) offset pair in 1/32 px per
// 2^G x 2^G cell corner) -> per-pixel source coordinates, in raster order, one pixel per enabled clock.
//
//   V(gx) = 2^G * N(gy,gx) + fy * (N(gy+1,gx) - N(gy,gx))            serial FSM, 5 clocks per column
//   o(x)  = (2^G * V(gx) + fx * (V(gx+1) - V(gx)) + 2^(2G-1)) >> 2G  accumulator, no multiplier
//   s     = 32 * x + o
// The FSM runs ahead of the pixel loop through a 4-entry FIFO; a row start costs two bubbles.
module rect_mapgen #(
    parameter G  = 4,
    parameter NA = 11                             // node address bits (2^NA nodes per camera)
) (
    input  wire              clk,
    input  wire              rst,
    input  wire              start,               // new frame (registers below are stable from here on)
    input  wire [10:0]       W,
    input  wire [11:0]       H,
    input  wire [10:0]       ngx,                 // nodes per grid row = ((W-1) >> G) + 2
    // node memory load port
    input  wire [1:0]        nwe,                 // {right, left}
    input  wire [NA-1:0]     nwaddr,
    input  wire [31:0]       nwdata,              // {dy, dx}
    // pixel stream (registered)
    input  wire              en,
    output reg               v,
    output reg  [10:0]       x,
    output reg  [11:0]       y,
    output reg  signed [17:0] sxl, syl, sxr, syr, // absolute source coordinates, 1/32 px
    output reg               ovf                  // this frame needs more than 2^NA nodes (pulses)
);
    localparam VW = 16 + G + 1;                   // V
    localparam CW = VW + G + 1;                   // accumulator
    localparam BW = 15;                           // node index of the largest frame (1024 x 2047, G >= 4), NA < BW

    // ---------------- node memories ----------------
    reg  [NA-1:0] na;
    reg           nre;
    wire [35:0]   nq [0:1];
    genvar c, k;
    generate
        for (c = 0; c < 2; c = c + 1) begin : cam
            wire [35:0] wp = {2'b00, nwdata[31:16], 2'b00, nwdata[15:0]};
            for (k = 0; k < 4; k = k + 1) begin : blk
                sdp_ram #(.DW(9), .AW(NA)) u_node (
                    .clk(clk), .we(nwe[c]), .waddr(nwaddr), .wdata(wp[k*9 +: 9]),
                    .re(nre), .raddr(na), .rdata(nq[c][k*9 +: 9]));
            end
        end
    endgenerate
    wire signed [15:0] nd [0:3];                  // dxL, dyL, dxR, dyR
    assign nd[0] = nq[0][15:0];
    assign nd[1] = nq[0][33:18];
    assign nd[2] = nq[1][15:0];
    assign nd[3] = nq[1][33:18];

    // ---------------- vertical interpolation FSM ----------------
    reg  [2:0]    st;
    reg           run;
    reg  [BW-1:0] base;                           // node index of (gy, 0)
    reg  [BW-1:0] ni;                             // node index read now (wraps in the memory if too large)
    reg  [10:0]   gx;
    reg  [11:0]   py;
    reg  signed [15:0]   n0 [0:3];
    reg  signed [16:0]   df [0:3];
    reg  signed [VW-1:0] vv [0:3];
    // 4-entry FIFO of V columns
    reg  signed [VW-1:0] fq [0:3][0:3];
    reg  [2:0]    fcnt;
    reg  [1:0]    fwp, frp;
    wire          fpop;
    wire          fpush = run && (st == 3'd4);
    wire          fav   = (fcnt != 3'd0);
    wire signed [G:0] fys = {1'b0, py[G-1:0]};
    wire signed [VW-1:0] dfy [0:3];               // full-width product (assignment context)
    generate
        for (c = 0; c < 4; c = c + 1) begin : mul
            assign dfy[c] = {{(VW-17){df[c][16]}}, df[c]} * {{(VW-G-1){1'b0}}, fys};
        end
    endgenerate
    always @* begin
        nre = run && (st == 3'd0 || st == 3'd1);
        ni  = base + {4'd0, gx};
        if (st == 3'd1) ni = base + {4'd0, gx} + {4'd0, ngx};
        na  = ni[NA-1:0];
    end
    integer i;
    always @(posedge clk) begin
        if (rst) begin
            run <= 1'b0; st <= 3'd0; fcnt <= 3'd0;
        end else if (start) begin
            run <= 1'b1; st <= 3'd0; fcnt <= 3'd0;
        end else begin
            fcnt <= fcnt + {2'b00, fpush} - {2'b00, fpop};
            if (run) begin
                case (st)
                    3'd0: if (fcnt != 3'd4) st <= 3'd1;
                    3'd4: begin
                        st <= 3'd0;
                        if (gx == ngx - 11'd1 && py == H - 12'd1) run <= 1'b0;
                    end
                    default: st <= st + 3'd1;
                endcase
            end
        end
        if (start) begin
            base <= {BW{1'b0}}; gx <= 11'd0; py <= 12'd0; fwp <= 2'd0; frp <= 2'd0;
        end else begin
            if (fpush) begin
                fwp <= fwp + 2'd1;
                if (gx == ngx - 11'd1) begin
                    gx <= 11'd0;
                    py <= py + 12'd1;
                    if (&py[G-1:0]) base <= base + {4'd0, ngx};
                end else gx <= gx + 11'd1;
            end
            if (fpop) frp <= frp + 2'd1;
        end
        for (i = 0; i < 4; i = i + 1) begin
            if (st == 3'd1) n0[i] <= nd[i];
            if (st == 3'd2) df[i] <= {nd[i][15], nd[i]} - {n0[i][15], n0[i]};
            if (st == 3'd3) vv[i] <= $signed({n0[i][15], n0[i], {G{1'b0}}}) + dfy[i];
            if (fpush) fq[fwp][i] <= vv[i];
        end
    end

    // ---------------- pixel loop ----------------
    localparam [1:0] C_IDLE = 2'd0, C_L0 = 2'd1, C_L1 = 2'd2, C_RUN = 2'd3;
    reg  [1:0]    cs;
    reg  [10:0]   cx;
    reg  [11:0]   cy;
    reg  signed [VW-1:0] vb [0:3];                // V at the right edge of the current cell
    reg  signed [VW:0]   stp [0:3];
    reg  signed [CW-1:0] acc [0:3];
    integer n;
    wire cell_end = &cx[G-1:0];
    wire row_end  = (cx == W - 11'd1);
    wire need     = (cs == C_L0) || (cs == C_L1) || (cs == C_RUN && cell_end && !row_end);
    wire adv      = en && (cs != C_IDLE) && (!need || fav);
    assign fpop   = adv && need;
    wire emit     = adv && (cs == C_RUN);
    localparam signed [CW-1:0] HALF = {{(CW-2*G){1'b0}}, 1'b1, {(2*G-1){1'b0}}};
    always @(posedge clk) begin
        if (rst) cs <= C_IDLE;
        else if (start) cs <= C_L0;
        else if (adv) begin
            case (cs)
                C_L0:    cs <= C_L1;
                C_L1:    cs <= C_RUN;
                default: if (row_end) cs <= (cy == H - 12'd1) ? C_IDLE : C_L0;
            endcase
        end
        if (start) begin cx <= 11'd0; cy <= 12'd0; end
        else if (emit) begin
            cx <= row_end ? 11'd0 : cx + 11'd1;
            if (row_end) cy <= cy + 12'd1;
        end
        if (adv) for (n = 0; n < 4; n = n + 1) begin
            if (need) begin                       // C_L0 only loads vb; its acc/stp are overwritten in C_L1
                vb[n]  <= fq[frp][n];
                stp[n] <= {fq[frp][n][VW-1], fq[frp][n]} - {vb[n][VW-1], vb[n]};
                acc[n] <= $signed({vb[n][VW-1], vb[n], {G{1'b0}}}) + HALF;
            end else acc[n] <= acc[n] + {{(CW-VW-1){stp[n][VW]}}, stp[n]};
        end
        ovf <= nre && (|ni[BW-1:NA]) && !rst;
        if (rst || start) v <= 1'b0;
        else if (en) v <= emit;
        if (en) begin
            x <= cx; y <= cy;
            sxl <= pos(acc[0]) + {2'b00, cx, 5'd0};
            syl <= pos(acc[1]) + {1'b0, cy, 5'd0};
            sxr <= pos(acc[2]) + {2'b00, cx, 5'd0};
            syr <= pos(acc[3]) + {1'b0, cy, 5'd0};
        end
    end
    function signed [17:0] pos;                   // acc >> 2G, sign-extended
        input signed [CW-1:0] a;
        pos = {{(18-(CW-2*G)){a[CW-1]}}, a[CW-1:2*G]};
    endfunction
endmodule
