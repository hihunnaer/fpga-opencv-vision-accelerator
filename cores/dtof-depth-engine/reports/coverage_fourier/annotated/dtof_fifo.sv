//      // verilator_coverage annotation
        // dtof_fifo — small synchronous FIFO (register file), first-word-fall-through.
        // in_ready = !full (registered state, no combinational path from out_ready).
        // out_data is read from the storage slot of the head entry, so it is stable while out_valid && !out_ready.
        module dtof_fifo #(
          parameter int W     = 34,
          parameter int LOG2D = 3
        ) (
 31380704   input  logic         clk,
 000160   input  logic         rst,
 056692   input  logic         in_valid,
 000080   output logic         in_ready,
 000088   input  logic [W-1:0] in_data,
 001152   output logic         out_valid,
 072012   input  logic         out_ready,
 000688   output logic [W-1:0] out_data
        );
          localparam int D = 1 << LOG2D;
 000040   logic [W-1:0]     mem [0:D-1];
 003516   logic [LOG2D-1:0] wp, rp;
%000000   logic [LOG2D:0]   cnt;
 056692   logic             push, pop;
        
          assign in_ready  = (cnt != (LOG2D+1)'(D));
          assign out_valid = (cnt != '0);
          assign out_data  = mem[rp];
          assign push      = in_valid && in_ready;
          assign pop       = out_valid && out_ready;
        
 15690352   always_ff @(posedge clk) begin
 028346     if (push) mem[wp] <= in_data;
          end
        
 15690352   always_ff @(posedge clk) begin
 000400     if (rst) begin
 000400       wp  <= '0;
 000400       rp  <= '0;
 000400       cnt <= '0;
 15689952     end else begin
 028346       if (push) wp <= wp + 1'b1;
 028346       if (pop)  rp <= rp + 1'b1;
 15689952       cnt <= cnt + (LOG2D+1)'(push) - (LOG2D+1)'(pop);
            end
          end
        endmodule
        
