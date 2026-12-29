//      // verilator_coverage annotation
        // Generic simple-dual-port RAM: one write port, one registered read port, single clock.
        // Read-during-write to the same address is never relied upon by the design.
        module sdp_ram #(
            parameter int DW = 64,
            parameter int AW = 11
        ) (
            input  logic          clk,
            input  logic          we,
            input  logic [AW-1:0] waddr,
            input  logic [DW-1:0] wdata,
            input  logic          re,
            input  logic [AW-1:0] raddr,
            output logic [DW-1:0] rdata
        );
            logic [DW-1:0] mem [0:(1<<AW)-1];
        
 10627892     always_ff @(posedge clk) begin
 003401         if (we) mem[waddr] <= wdata;
            end
        
 10627892     always_ff @(posedge clk) begin
 004224         if (re) rdata <= mem[raddr];
            end
        endmodule
        
        // One ASRAM bank (2048 x 64 b, HWC8 words) for the COLS sweep. Built from sdp_ram only.
        //   COLS = 8 : a single sdp_ram; wbe / we2 / wdata2 are ignored (one PPU vector = one word).
        //   COLS = 4 : one PPU vector is half a word -> 8 byte-lane sdp_rams (8 x 2048 x 8) with byte
        //              write enables wbe (DP16KD 2048x9 per lane; same block count as 2048x64).
        //   COLS = 16: one PPU vector is two words -> even/odd word sub-banks (2 x 1024 x 64), so the
        //              word pair (waddr, waddr+1) is written in ONE cycle (we2 = write wdata2 at
        //              waddr+1); reads select the sub-bank with a registered raddr[0]. No stall cycle.
        /* verilator lint_off DECLFILENAME */
        module asram_bank #(
            parameter int COLS = 8
        ) (
            input  logic        clk,
            input  logic        we,
            input  logic [10:0] waddr,
            input  logic [63:0] wdata,
            /* verilator lint_off UNUSEDSIGNAL */
            input  logic [7:0]  wbe,       // byte enables (COLS = 4 only)
            input  logic        we2,       // second word at waddr+1 (COLS = 16 only)
            input  logic [63:0] wdata2,
            /* verilator lint_on UNUSEDSIGNAL */
            input  logic        re,
            input  logic [10:0] raddr,
            output logic [63:0] rdata
        );
            genvar k;
            generate
                if (COLS == 16) begin : g_c16
                    logic [9:0]  base, base1;
                    logic        we_e, we_o, rsel;
                    logic [9:0]  wa_e;
                    logic [63:0] wd_e, wd_o, rd_e, rd_o;
                    always_comb begin
                        base  = waddr[10:1];
                        base1 = waddr[10:1] + 10'd1;
                        we_e  = (we && !waddr[0]) || (we2 && waddr[0]);
                        we_o  = (we && waddr[0]) || (we2 && !waddr[0]);
                        wa_e  = waddr[0] ? base1 : base;
                        wd_e  = waddr[0] ? wdata2 : wdata;
                        wd_o  = waddr[0] ? wdata : wdata2;
                    end
                    always_ff @(posedge clk) begin
                        if (re) rsel <= raddr[0];
                    end
                    sdp_ram #(.DW(64), .AW(10)) u_even (
                        .clk(clk), .we(we_e), .waddr(wa_e), .wdata(wd_e), .re(re), .raddr(raddr[10:1]), .rdata(rd_e));
                    sdp_ram #(.DW(64), .AW(10)) u_odd (
                        .clk(clk), .we(we_o), .waddr(base), .wdata(wd_o), .re(re), .raddr(raddr[10:1]), .rdata(rd_o));
                    assign rdata = rsel ? rd_o : rd_e;
                end else if (COLS == 4) begin : g_c4
                    for (k = 0; k < 8; k = k + 1) begin : g_lane
                        sdp_ram #(.DW(8), .AW(11)) u_lane (
                            .clk(clk), .we(we && wbe[k]), .waddr(waddr), .wdata(wdata[k*8 +: 8]),
                            .re(re), .raddr(raddr), .rdata(rdata[k*8 +: 8]));
                    end
                end else begin : g_c8
                    sdp_ram #(.DW(64), .AW(11)) u_ram (
                        .clk(clk), .we(we), .waddr(waddr), .wdata(wdata), .re(re), .raddr(raddr), .rdata(rdata));
                end
            endgenerate
        endmodule
        /* verilator lint_on DECLFILENAME */
        
