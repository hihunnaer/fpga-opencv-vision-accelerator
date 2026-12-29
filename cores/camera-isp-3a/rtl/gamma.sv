// Gamma: 3 x 4096x8 LUT (R, G, B).  Port A: pipeline read (synchronous,
// advances on ce).  Port B: AXI read/write at one address (single write
// port + 2 read ports, read-before-write) -> DP16KD (no second write port).
// Latency 2 (EBR read + output register after the bypass mux; the output
// register was added to fix the 74.25 MHz critical path, docs/bug_log.md #3).
// Bypass: in >> 4.
module gamma #(
    parameter SBW = 4
) (
    input  logic           clk,
    input  logic           rst,
    input  logic           ce,
    input  logic           in_valid,
    input  logic [35:0]    in_rgb,          // {R, G, B} u12
    input  logic [SBW-1:0] in_sb,
    input  logic           bypass,
    output logic           out_valid,
    output logic [23:0]    out_rgb,         // {R, G, B} u8
    output logic [SBW-1:0] out_sb,
    // AXI port (B)
    input  logic [1:0]     lut_sel,
    input  logic [11:0]    lut_addr,
    input  logic           lut_we,
    input  logic [7:0]     lut_wdata,
    output logic [7:0]     lut_rdata        // LUT[lut_sel][lut_addr], 1 cycle after the address
);
    logic        byp_r;
    logic [23:0] shr_r;
    logic [23:0] lut_q;
    logic [23:0] rd_b;
    logic [1:0]  sel_r;
    logic        v0;
    logic [SBW-1:0] sb0;

    genvar c;
    generate
        for (c = 0; c < 3; c = c + 1) begin : g_lut
            gamma_ram u_ram (
                .clk    (clk),
                .ce_a   (ce),
                .addr_a (in_rgb[(2-c)*12 +: 12]),
                .dout_a (lut_q[(2-c)*8 +: 8]),
                .we_b   (lut_we && (lut_sel == c)),
                .addr_b (lut_addr),
                .din_b  (lut_wdata),
                .dout_b (rd_b[(2-c)*8 +: 8])
            );
        end
    endgenerate

    always_ff @(posedge clk) begin
        if (rst)     begin v0 <= 1'b0; out_valid <= 1'b0; end
        else if (ce) begin v0 <= in_valid; out_valid <= v0; end
    end
    always_ff @(posedge clk) begin
        if (ce) begin
            sb0 <= in_sb; out_sb <= sb0;
            out_rgb <= byp_r ? shr_r : lut_q;
            byp_r  <= bypass;
            shr_r  <= {in_rgb[35:28], in_rgb[23:16], in_rgb[11:4]};
        end
        sel_r <= lut_sel;
    end
    // lut_sel = 3 selects no table: reads return 0 (writes are blocked in axil_regs)
    assign lut_rdata = (sel_r == 2'd0) ? rd_b[23:16] : (sel_r == 2'd1) ? rd_b[15:8] :
                       (sel_r == 2'd2) ? rd_b[7:0] : 8'd0;
endmodule

/* verilator lint_off DECLFILENAME */
// One 4096x8 table: one write port (B), two synchronous read ports (A, B).
module gamma_ram (
    input  logic        clk,
    input  logic        ce_a,
    input  logic [11:0] addr_a,
    output logic [7:0]  dout_a,
    input  logic        we_b,
    input  logic [11:0] addr_b,
    input  logic [7:0]  din_b,
    output logic [7:0]  dout_b
);
    logic [7:0] mem [0:4095];
`ifndef SYNTHESIS
    integer k;
    initial for (k = 0; k < 4096; k = k + 1) mem[k] = 8'd0;
`endif
    always_ff @(posedge clk) begin
        if (we_b) mem[addr_b] <= din_b;
        dout_b <= mem[addr_b];
    end
    always_ff @(posedge clk) begin
        if (ce_a) dout_a <= mem[addr_a];
    end
endmodule
/* verilator lint_on DECLFILENAME */
