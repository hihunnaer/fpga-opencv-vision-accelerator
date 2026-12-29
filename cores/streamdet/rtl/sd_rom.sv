// sd_rom -- read-only memory initialised with $readmemh from INIT_FILE, registered read.
// rdata updates when en=1 (holds otherwise), 1 cycle latency. Infers ECP5 DP16KD (or LUTs for
// tiny ROMs). File format: one hex word per line (see python/streamdet/romfmt.py).
`default_nettype none
module sd_rom #(
    parameter int DW        = 8,
    parameter int DEPTH     = 16,
    parameter int AW        = (DEPTH > 1) ? $clog2(DEPTH) : 1,
    parameter     INIT_FILE = ""
) (
    input  wire          clk,
    input  wire          en,
    input  wire [AW-1:0] addr,
    output reg  [DW-1:0] rdata
);
    reg [DW-1:0] mem [0:DEPTH-1];
    initial begin
        if (INIT_FILE != "") $readmemh(INIT_FILE, mem);
    end
    always @(posedge clk) begin
        if (en) rdata <= mem[addr];
    end
endmodule
`default_nettype wire
