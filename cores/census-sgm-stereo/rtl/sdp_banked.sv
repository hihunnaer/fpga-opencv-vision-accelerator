// A wide SDP memory built from explicit NB banks of AW x 18 b.
module sdp_banked #(
    parameter WIDTH = 390,
    parameter AW = 10
) (
    input  wire             clk,
    input  wire             we,
    input  wire [AW-1:0]    waddr,
    input  wire [WIDTH-1:0] wdata,
    input  wire             re,
    input  wire [AW-1:0]    raddr,
    output wire [WIDTH-1:0] rdata
);
    localparam NB = (WIDTH + 17) / 18;
    wire [NB*18-1:0] wpad = {{(NB*18-WIDTH){1'b0}}, wdata};
    wire [NB*18-1:0] rpad;
    genvar b;
    generate
        for (b = 0; b < NB; b = b + 1) begin : bank
            sdp_ram #(.DW(18), .AW(AW)) u_ram (
                .clk(clk), .we(we), .waddr(waddr), .wdata(wpad[b*18 +: 18]),
                .re(re), .raddr(raddr), .rdata(rpad[b*18 +: 18]));
        end
    endgenerate
    assign rdata = rpad[WIDTH-1:0];
endmodule
