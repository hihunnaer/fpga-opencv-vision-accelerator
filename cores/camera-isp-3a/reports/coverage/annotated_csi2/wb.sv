//      // verilator_coverage annotation
        // White balance: out = min(4095, (x * g[colour] + 128) >> 8), g u4.8.  One
        // multiplier (12x12 unsigned) on registered operands with a registered
        // product.  3 register stages, advance on ce.  Bypass: x.
        module wb (
            input  logic        clk,
            input  logic        rst,
            input  logic        ce,
            input  logic        in_valid,
            input  logic [11:0] in_data,
            input  logic        in_sb,
            input  logic        in_xodd,
            input  logic        in_yodd,
            input  logic [1:0]  cfa_phase,
            input  logic [35:0] gains,        // {B, G, R}
            input  logic        bypass,
            output logic        out_valid,
            output logic [11:0] out_data,
            output logic        out_sb
        );
            // stage 1: operands
            logic        v1, sb1;
            logic [11:0] a1, g1;
            // stage 2: product
            logic        v2, sb2;
            logic [23:0] p2;
            logic [11:0] a2;
        
            logic       ry, rx;
            logic [1:0] col;
            assign ry  = in_yodd ^ cfa_phase[1];
            assign rx  = in_xodd ^ cfa_phase[0];
            assign col = ({ry, rx} == 2'b00) ? 2'd0 : (({ry, rx} == 2'b11) ? 2'd2 : 2'd1);
        
            /* verilator lint_off UNUSEDSIGNAL */
            logic [24:0] rnd;            // [7:0] dropped by >> 8
            /* verilator lint_on UNUSEDSIGNAL */
            assign rnd = {1'b0, p2} + 25'd128;
        
 66626555     always_ff @(posedge clk) begin
 113715         if (rst) begin
 113715             v1 <= 1'b0; v2 <= 1'b0; out_valid <= 1'b0;
 1101425         end else if (ce) begin
 65411415             v1 <= in_valid; v2 <= v1; out_valid <= v2;
                end
            end
 66626555     always_ff @(posedge clk) begin
 1102622         if (ce) begin
 65523933             a1  <= in_data;
 65523933             g1  <= (col == 2'd0) ? gains[11:0] : (col == 2'd1) ? gains[23:12] : gains[35:24];
 65523933             sb1 <= in_sb;
 65523933             p2  <= a1 * g1;
 65523933             a2  <= a1;
 65523933             sb2 <= sb1;
 65523933             out_sb   <= sb2;
%000000             if (bypass)                 out_data <= a2;
 365781             else if (rnd[24:8] > 17'd4095) out_data <= 12'd4095;
 65158152             else                        out_data <= rnd[19:8];
                end
            end
        endmodule
        
