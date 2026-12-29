// Test wrapper: mac_array_a (VARIANT 0) or mac_array_b (VARIANT 1) + acc_unit (the GEMM datapath of npu_top), driven at
// array-input timing. Sideband (first/last K-tile, ACC address) is delayed by the
// array latency exactly as in npu_top.
module gemm_tb #(
    parameter int VARIANT = 0
) (
    input  logic         clk,
    input  logic         rst,
    input  logic         ce,
    input  logic         act_valid,
    input  logic [63:0]  act_in,
    input  logic         act_first,
    input  logic         act_last,
    input  logic [9:0]   act_addr,
    input  logic         wl_valid,
    input  logic [2:0]   wl_row,
    input  logic [63:0]  wl_data,
    input  logic         w_swap,
    output logic         out_valid,
    output logic [255:0] out_sum,
    output logic [9:0]   out_addr
);
    localparam int LAT = (VARIANT == 1) ? 16 : 4;
    logic psum_valid; logic [159:0] psum; logic [63:0] pe_active;
    generate
        if (VARIANT == 1) begin : g_b
            mac_array_b #(.LAT(LAT)) u_array (
                .clk(clk), .rst(rst), .ce(ce), .act_valid(act_valid), .act_in(act_in),
                .wl_valid(wl_valid), .wl_row(wl_row), .wl_data(wl_data), .w_swap(w_swap),
                .psum_valid(psum_valid), .psum_out(psum), .pe_active(pe_active)
            );
        end else begin : g_a
            mac_array_a #(.LAT(LAT)) u_array (
                .clk(clk), .rst(rst), .ce(ce), .act_valid(act_valid), .act_in(act_in),
                .wl_valid(wl_valid), .wl_row(wl_row), .wl_data(wl_data), .w_swap(w_swap),
                .psum_valid(psum_valid), .psum_out(psum), .pe_active(pe_active)
            );
        end
    endgenerate
    logic [11:0] side_d [0:LAT-1];
    always_ff @(posedge clk) begin
        if (ce) begin
            side_d[0] <= {act_first, act_last, act_addr};
            for (int k = 1; k < LAT; k++) side_d[k] <= side_d[k-1];
        end
    end
    logic p_first, p_last; logic [9:0] p_addr;
    assign {p_first, p_last, p_addr} = side_d[LAT-1];
    acc_unit #(.SW(10)) u_acc (
        .clk(clk), .rst(rst), .ce(ce), .in_valid(psum_valid), .in_psum(psum), .in_first(p_first),
        .in_last(p_last), .in_addr(p_addr), .in_side(p_addr),
        .out_valid(out_valid), .out_sum(out_sum), .out_side(out_addr)
    );
endmodule
