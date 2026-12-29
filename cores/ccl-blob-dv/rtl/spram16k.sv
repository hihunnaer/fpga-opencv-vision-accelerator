// 16K x 16 single-port RAM: SB_SPRAM256KA on iCE40 UP5K (yosys defines SYNTHESIS), behavioural otherwise.
module spram16k (
    input  logic        clk,
    input  logic        we,
    input  logic [13:0] addr,
    input  logic [15:0] wd,
    output logic [15:0] rd
);
`ifdef SYNTHESIS
    SB_SPRAM256KA u_spram (
        .ADDRESS(addr), .DATAIN(wd), .MASKWREN(4'b1111), .WREN(we), .CHIPSELECT(1'b1), .CLOCK(clk),
        .STANDBY(1'b0), .SLEEP(1'b0), .POWEROFF(1'b1), .DATAOUT(rd));
`else
    logic [15:0] mem [0:16383];
    initial for (int i = 0; i < 16384; i++) mem[i] = 16'd0;
    always_ff @(posedge clk) begin
        if (we) mem[addr] <= wd;
        else rd <= mem[addr];
    end
`endif
endmodule
