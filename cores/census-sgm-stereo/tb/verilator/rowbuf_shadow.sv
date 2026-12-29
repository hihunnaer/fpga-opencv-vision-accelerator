// Testbench-only row-buffer shadow model, bound into every path_diag instance.
// It mirrors every RAM write with the row it belongs to, and for every read whose
// data is consumed (valid pixel, y > 0, not a restart column) it checks that
//   (1) the shadow entry at that address was written by row y-1, and
//   (2) the RAM returns exactly the shadow data one tick later.
// Any violation means the write-delay rule 2 <= L_w <= W-2 or the bank wiring is broken.
module rowbuf_shadow #(
    parameter WD = 390,
    parameter AW = 10,
    parameter integer DX = 0,
    parameter integer M_REG = 0      // min-tree latency in path_diag: write data lags yc by M_REG ticks
) (
    input wire              clk,
    input wire              ce,
    input wire              va,
    input wire [10:0]       xa,
    input wire signed [12:0] ya,
    input wire [10:0]       W,
    input wire [AW-1:0]     raddr,
    input wire              we,
    input wire [AW-1:0]     waddr,
    input wire [WD-1:0]     wdata,
    input wire signed [12:0] yw,
    input wire [WD-1:0]     rdata
);
    // row label of the write, delayed like waddr/wdata inside path_diag
    reg signed [12:0] ydly [0:M_REG];
    integer q;
    always @(posedge clk) if (ce) for (q = M_REG; q > 0; q = q - 1) ydly[q] <= ydly[q-1];
    always @* ydly[0] = yw;
    wire signed [12:0] wrow = ydly[M_REG];
    wire [10:0] exp_ra = xa + DX[10:0];          // independent recomputation of the read address
    reg [WD-1:0] sdata [0:(1<<AW)-1];
    integer      srow  [0:(1<<AW)-1];
    reg          pend;
    reg [WD-1:0] expd;
    longint      n_reads, n_viol;
    integer i;
    initial begin
        pend = 1'b0; n_reads = 0; n_viol = 0;
        for (i = 0; i < (1 << AW); i = i + 1) srow[i] = -999;
    end
    wire used = va && (ya > 0) && !((DX < 0) && (xa == 11'd0)) && !((DX > 0) && (xa == W - 11'd1));
    always @(posedge clk) begin
        if (ce) begin
            if (pend) begin
                if (rdata !== expd) begin
                    n_viol = n_viol + 1;
                    if (n_viol < 10) $display("SHADOW_VIOLATION dx=%0d data mismatch", DX);
                end
            end
            pend <= 1'b0;
            if (used) begin
                n_reads = n_reads + 1;
                if (raddr != exp_ra[AW-1:0]) begin
                    n_viol = n_viol + 1;
                    if (n_viol < 10) $display("SHADOW_VIOLATION dx=%0d read address %0d, expected %0d", DX, raddr, exp_ra[AW-1:0]);
                end
                if (srow[raddr] != ya - 1) begin
                    n_viol = n_viol + 1;
                    if (n_viol < 10)
                        $display("SHADOW_VIOLATION dx=%0d addr=%0d holds row %0d, expected %0d",
                                 DX, raddr, srow[raddr], ya - 1);
                end
                if (we && waddr == raddr) begin   // same-address read/write in one edge
                    n_viol = n_viol + 1;
                    if (n_viol < 10) $display("SHADOW_VIOLATION dx=%0d read/write collision addr=%0d", DX, raddr);
                end
                expd <= sdata[raddr];
                pend <= 1'b1;
            end
            if (we) begin
                sdata[waddr] <= wdata;
                srow[waddr]  <= wrow;
            end
        end
    end
    final $display("SHADOW dx=%0d reads=%0d violations=%0d", DX, n_reads, n_viol);
endmodule

bind path_diag rowbuf_shadow #(.WD(WD), .AW(AW), .DX(DX), .M_REG(M_REG)) u_shadow (
    .clk(clk), .ce(ce), .va(va), .xa(xa), .ya(ya), .W(W), .raddr(raddr),
    .we(we), .waddr(waddr), .wdata(wdata), .yw(yc), .rdata(rdata));
