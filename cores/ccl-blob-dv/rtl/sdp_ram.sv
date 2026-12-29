// Simple dual-port RAM: 1 write port + 1 registered read port with read enable.
// Infers DP16KD on ECP5 / RAMB on Xilinx. Read-before-write on same-address collision
// (the FSMs never rely on it). NEVER instantiate with two write ports.
module sdp_ram #(
    parameter int DW    = 12,
    parameter int DEPTH = 4096,
    parameter int AW    = $clog2(DEPTH)
) (
    input  logic          clk,
    input  logic          we,
    input  logic [AW-1:0] wa,
    input  logic [DW-1:0] wd,
    input  logic          re,
    input  logic [AW-1:0] ra,
    output logic [DW-1:0] rd
);
    // no_rw_check: callers never read and write the same address in one cycle (FSM-serialised),
    // so no read-during-write bypass logic is needed
    (* no_rw_check *)
    logic [DW-1:0] mem [0:DEPTH-1];
    always_ff @(posedge clk) begin
        if (we) mem[wa] <= wd;
        if (re) rd <= mem[ra];
    end
endmodule
