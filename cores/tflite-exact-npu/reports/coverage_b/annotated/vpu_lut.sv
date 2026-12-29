//      // verilator_coverage annotation
        // v2.0 vector unit elementwise table: 8 lanes, SLOTS tables of 256 x 8 b (GELU, RSQRT, ADD/MUL with a scalar
        // constant, and the softmax exp tables as 4 byte slots). Tables are written over AXI from the compiler's
        // lut image (one byte per write, broadcast to every lane copy); every lane reads its own copy, so one HWC8
        // word (8 values) is looked up per cycle. Index = u8 activation a = q + 128; the stored byte is the int8
        // result q_out, emitted as a_out = q_out + 128. Read latency 2 (address register + registered RAM read).
        module vpu_lut #(
            parameter int SLOTS_AW = 5           // 32 slots
        ) (
            input  logic                  clk,
            input  logic                  ce,
            input  logic                  we,
            input  logic [SLOTS_AW+7:0]   waddr,   // {slot, index}
            input  logic [7:0]            wdata,
            input  logic [SLOTS_AW-1:0]   slot,
            input  logic                  in_valid,
            input  logic [63:0]           in_data,
            output logic                  out_valid,
            output logic [63:0]           out_data
        );
            logic v1, v2;
 10627892     always_ff @(posedge clk) begin
 000528         if (ce) begin
 10627364             v1 <= in_valid;
 10627364             v2 <= v1;
                end
            end
            assign out_valid = v2;
            genvar l;
            generate
                for (l = 0; l < 8; l = l + 1) begin : g_lane
                    logic [SLOTS_AW+7:0] ra;
                    logic [7:0] rd;
 85023136             always_ff @(posedge clk) begin
 004224                 if (ce) ra <= {slot, in_data[l*8 +: 8]};
                    end
                    sdp_ram #(.DW(8), .AW(SLOTS_AW + 8)) u_tab (
                        .clk(clk), .we(we), .waddr(waddr), .wdata(wdata), .re(ce), .raddr(ra), .rdata(rd));
                    assign out_data[l*8 +: 8] = rd ^ 8'h80;   // q_out + 128
                end
            endgenerate
        endmodule
        
