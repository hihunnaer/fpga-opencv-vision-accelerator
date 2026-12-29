// pnr_tracer_top -- pin-limited timing wrapper for ae_fbuf + 3 x ae_tracer.
// Wide inputs come from a serial-in shift register, wide outputs are registered and
// XOR-folded, so the place&route result measures the internal register-to-register paths.
`default_nettype none
module pnr_tracer_top (
    input  wire       clk,
    input  wire       rst_n,
    input  wire       sin,     // serial stimulus
    output reg  [7:0] dout
);
    localparam integer NIN = 44;
    reg [NIN-1:0] sh;
    always @(posedge clk) sh <= {sh[NIN-2:0], sin};

    wire        w_ready, writer_stall, trace_start;
    wire [2:0]  t_idle, f_done, ovf, p_valid, p_last;
    wire [47:0] f_count, p_x, p_y;

    tb_tracer_top #(.MAX_W(320), .MAX_H(240), .MAX_CONTOURS(65535)) u_dut (
        .clk(clk), .rst_n(rst_n),
        .w_valid(sh[0]), .w_ready(w_ready), .w_bits(sh[3:1]), .w_x(sh[19:4]), .w_y(sh[35:20]),
        .w_sof(sh[36]), .w_eof(sh[37]), .writer_stall(writer_stall),
        .trace_start(trace_start), .t_idle(t_idle), .f_done(f_done), .f_count(f_count),
        .ovf_contours(ovf), .p_valid(p_valid), .p_ready(sh[40:38]),
        .p_x(p_x), .p_y(p_y), .p_last(p_last)
    );

    reg [143:0] cap;
    always @(posedge clk) begin
        cap  <= {p_x, p_y, f_count};
        dout <= {^cap[143:96], ^cap[95:48], ^cap[47:0], ^p_valid, ^p_last, ^f_done,
                 ^ovf ^ ^t_idle, w_ready ^ writer_stall ^ trace_start};
    end
    wire _unused = &{1'b0, sh[NIN-1:41], 1'b0};
endmodule
`default_nettype wire
