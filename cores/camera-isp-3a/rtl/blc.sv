// Black-level correction (1 register stage, advances on ce).
//   x  = in[RAW_BITS-1:0]   (RAW_BITS 10 or 12; any other value is treated as 12)
//   x' = max(x - BL[{y0,x0}], 0) << (12 - RAW_BITS);  bypass: x << (12 - RAW_BITS)
module blc (
    input  logic        clk,
    input  logic        rst,
    input  logic        ce,
    input  logic        in_valid,
    input  logic [11:0] in_data,
    input  logic        in_drop,
    input  logic        in_xodd,
    input  logic        in_yodd,
    input  logic [3:0]  raw_bits,
    input  logic [47:0] bl,          // {BL3, BL2, BL1, BL0}
    input  logic        bypass,
    output logic        out_valid,
    output logic [11:0] out_data,
    output logic        out_drop
);
    logic        is10;
    logic [11:0] x, blv, sub, res;
    logic [12:0] diff;
    assign is10 = (raw_bits == 4'd10);
    assign x    = is10 ? {2'b00, in_data[9:0]} : in_data;
    always_comb begin
        case ({in_yodd, in_xodd})
            2'd0:    blv = bl[11:0];
            2'd1:    blv = bl[23:12];
            2'd2:    blv = bl[35:24];
            default: blv = bl[47:36];
        endcase
    end
    assign diff = {1'b0, x} - {1'b0, blv};
    assign sub  = bypass ? x : (diff[12] ? 12'd0 : diff[11:0]);
    assign res  = is10 ? {sub[9:0], 2'b00} : sub;

    always_ff @(posedge clk) begin
        if (rst)     out_valid <= 1'b0;
        else if (ce) out_valid <= in_valid;
    end
    always_ff @(posedge clk) begin
        if (ce) begin
            out_data <= res;
            out_drop <= in_drop;
        end
    end
endmodule
