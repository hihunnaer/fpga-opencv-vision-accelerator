// The same checks run against the RTL and Yosys' generic gate netlist.
`timescale 1ns/1ps
module tb_head;
`ifdef NANO
    localparam integer ACCW=17, LOW=16, SHIFT=15;
`else
    localparam integer ACCW=33, LOW=17, SHIFT=0;
`endif
    reg clk = 0;
    reg signed [ACCW-1:0] acc;
    reg [15:0] m0;
    reg [5:0] sm1;
    wire [15:0] y;
    sd_conv_requant
`ifndef NETLIST
      #(.ACCW(ACCW), .LOW(LOW), .SHIFT(SHIFT), .OUT_KIND(1))
`endif
      dut (.clk(clk), .acc(acc), .m0(m0), .sm1(sm1), .y(y));

    reg [15:0] expected [0:4];
    integer checked = 0;
    integer sent = 0;
    task automatic tick(input signed [ACCW-1:0] a, input [15:0] mult, input integer shift);
        integer j, s;
        reg signed [63:0] product, rounded;
        begin
            acc = a;
            m0 = mult;
            sm1 = shift - 1;
            s = SHIFT == 0 ? shift : SHIFT;
            product = $signed(acc) * $signed({1'b0,m0});
            rounded = (product + (64'sd1 <<< (s-1))) >>> s;
            for (j=4; j>0; j=j-1) expected[j] = expected[j-1];
            expected[0] = rounded < -32768 ? 16'h8000 :
                          rounded >  32767 ? 16'h7fff : rounded[15:0];
            #1 clk = 1;
            #1 clk = 0;
            sent = sent + 1;
            if (sent >= 5) begin
                if (y !== expected[4])
                    $fatal(1, "ACCW=%0d vector=%0d expected %h got %h", ACCW, checked, expected[4], y);
                checked = checked + 1;
            end
        end
    endtask

    integer i, j;
    reg [63:0] q [0:13];
    reg [63:0] state = 64'h169631cafebeef35;
    initial begin
        // Unit gain: exercise both knees, their neighbours and zero exactly.
        for (i=-3; i<=3; i=i+1) begin
            tick(i,       SHIFT ? 32768 : 2, 1);
            tick(-32768+i,SHIFT ? 32768 : 2, 1);
            tick( 32767+i,SHIFT ? 32768 : 2, 1);
        end
        for (i=1; i<=47; i=i+1) begin
            tick({1'b1,{(ACCW-1){1'b0}}}, 65535, i);
            tick({1'b0,{(ACCW-1){1'b1}}}, 65535, i);
            tick(-1,1,i);
            tick(1,1,i);
            tick(-1,0,i);
            for (j=0; j<8; j=j+1) begin
                state = state * 64'h5851f42d4c957f2d + 1;
                tick(state[ACCW-1:0],state[63:48],i);
            end
        end
`ifdef NANO
        // Optional full sweep of every signed accumulator and every head ROM multiplier.
        if ($test$plusargs("exhaustive")) begin
            $readmemh("rtl/generated/nano/l4_q.hex", q);
            for (j=0; j<14; j=j+1) begin
                if (q[j][5:0] !== SHIFT || ^q[j] === 1'bx) $fatal(1, "invalid nano q-ROM entry %0d", j);
                for (i=-65536; i<=65535; i=i+1) tick(i, q[j][31:16], SHIFT);
            end
        end
`endif
        repeat (4) tick(0,0,1);
        $display("PASS ACCW=%0d SHIFT=%0d vectors=%0d", ACCW, SHIFT, checked);
        $finish;
    end
endmodule
