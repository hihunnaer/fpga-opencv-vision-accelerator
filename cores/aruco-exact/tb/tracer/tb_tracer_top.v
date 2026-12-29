// tb_tracer_top -- ae_fbuf + 3 x ae_tracer (simulation / synthesis wrapper)
`default_nettype none
module tb_tracer_top #(
    parameter integer MAX_W        = 320,
    parameter integer MAX_H        = 240,
    parameter integer MAX_CONTOURS = 4096
) (
    input  wire        clk,
    input  wire        rst_n,
    input  wire        w_valid,
    output wire        w_ready,
    input  wire [2:0]  w_bits,
    input  wire [15:0] w_x,
    input  wire [15:0] w_y,
    input  wire        w_sof,
    input  wire        w_eof,
    output wire        writer_stall,
    output wire        trace_start,
    output wire [2:0]  t_idle,
    output wire [2:0]  f_done,
    output wire [47:0] f_count,
    output wire [2:0]  ovf_contours,
    output wire [2:0]  p_valid,
    input  wire [2:0]  p_ready,
    output wire [47:0] p_x,
    output wire [47:0] p_y,
    output wire [2:0]  p_last
);
    localparam integer AW = $clog2(((MAX_H + 2) / 3) * (MAX_W / 16));

    wire [18*AW-1:0] rd_addr;
    wire [18*16-1:0] rd_data;
    wire [2:0]       wr_en;
    wire [8:0]       wr_bank;
    wire [3*AW-1:0]  wr_addr;
    wire [47:0]      wr_data;
    wire [15:0]      t_w, t_h;
    wire             wside, tside;

    ae_fbuf #(.MAX_W(MAX_W), .MAX_H(MAX_H)) u_fbuf (
        .clk(clk), .rst_n(rst_n),
        .w_valid(w_valid), .w_ready(w_ready), .w_bits(w_bits), .w_x(w_x), .w_y(w_y),
        .w_sof(w_sof), .w_eof(w_eof), .writer_stall(writer_stall),
        .trace_start(trace_start), .t_idle(t_idle), .t_w(t_w), .t_h(t_h),
        .wside(wside), .tside(tside),
        .t_rd_addr(rd_addr), .t_rd_data(rd_data),
        .t_wr_en(wr_en), .t_wr_bank(wr_bank), .t_wr_addr(wr_addr), .t_wr_data(wr_data)
    );

    genvar gp;
    generate
        for (gp = 0; gp < 3; gp = gp + 1) begin : g_tr
            ae_tracer #(.MAX_W(MAX_W), .MAX_H(MAX_H), .MAX_CONTOURS(MAX_CONTOURS)) u_tr (
                .clk(clk), .rst_n(rst_n),
                .cfg_w(t_w), .cfg_h(t_h),
                .trace_start(trace_start), .idle(t_idle[gp]),
                .f_done(f_done[gp]), .f_count(f_count[gp*16 +: 16]),
                .ovf_contours(ovf_contours[gp]),
                .rd_addr(rd_addr[gp*6*AW +: 6*AW]), .rd_data(rd_data[gp*96 +: 96]),
                .wr_en(wr_en[gp]), .wr_bank(wr_bank[gp*3 +: 3]),
                .wr_addr(wr_addr[gp*AW +: AW]), .wr_data(wr_data[gp*16 +: 16]),
                .p_valid(p_valid[gp]), .p_ready(p_ready[gp]),
                .p_x(p_x[gp*16 +: 16]), .p_y(p_y[gp*16 +: 16]), .p_last(p_last[gp])
            );
        end
    endgenerate

    // side flags are observation-only here
    wire _unused = &{1'b0, wside, tside, 1'b0};
endmodule
`default_nettype wire
