// Pin-limited P&R wrapper for ae_polyfit (timing only, not functional).
// Wide inputs (config, point coordinates) come from a serial shift register, wide outputs
// are XOR-folded into 8 registered pins. All I/O is registered so that nextpnr reports the
// internal register-to-register Fmax of ae_polyfit.
module pf_pnr_top (
    input  wire       clk,
    input  wire       rst_n,
    input  wire       si,          // serial data for the wide inputs
    input  wire       ctl_valid,
    input  wire       ctl_last,
    input  wire       ctl_fs,
    input  wire       ctl_fe,
    input  wire       ctl_cready,
    output reg  [7:0] fold,
    output reg        o_pready,
    output reg        o_cvalid,
    output reg        o_busy,
    output reg        o_fdone
);
    localparam SRW = 16*5 + 32*2 + 64*2 + 16*2;  // w,h,border,x,y | min,max | acc,corner | spare
    reg [SRW-1:0] sr;
    reg r_valid_in, r_last, r_fs, r_fe, r_cready, r_rst;
    always @(posedge clk) begin
        sr <= {sr[SRW-2:0], si};
        r_valid_in <= ctl_valid; r_last <= ctl_last; r_fs <= ctl_fs; r_fe <= ctl_fe;
        r_cready <= ctl_cready; r_rst <= rst_n;
    end
    wire p_ready, c_valid, busy, frame_done, frame_ovf_points, c_nb, ovf_points, r_valid;
    wire [15:0] c_x0, c_y0, c_x1, c_y1, c_x2, c_y2, c_x3, c_y3, c_npts, c_seq, frame_contours,
                n_contours, r_seq;
    wire [1:0]  c_win;
    wire [2:0]  r_reason;
    wire [23:0] r_cycles;
    ae_polyfit u (
        .clk(clk), .rst_n(r_rst), .frame_start(r_fs),
        .cfg_w(sr[15:0]), .cfg_h(sr[31:16]), .cfg_border(sr[47:32]),
        .cfg_min_pix(sr[111:80]), .cfg_max_pix(sr[143:112]),
        .cfg_acc_rate(sr[207:144]), .cfg_corner_rate(sr[271:208]),
        .p_valid(r_valid_in), .p_ready(p_ready), .p_x(sr[63:48]), .p_y(sr[79:64]), .p_last(r_last),
        .frame_end(r_fe),
        .c_valid(c_valid), .c_ready(r_cready),
        .c_x0(c_x0), .c_y0(c_y0), .c_x1(c_x1), .c_y1(c_y1), .c_x2(c_x2), .c_y2(c_y2),
        .c_x3(c_x3), .c_y3(c_y3), .c_npts(c_npts), .c_seq(c_seq), .c_near_border(c_nb), .c_win(c_win),
        .frame_done(frame_done), .frame_contours(frame_contours), .frame_ovf_points(frame_ovf_points),
        .n_contours(n_contours), .ovf_points(ovf_points), .busy(busy),
        .r_valid(r_valid), .r_reason(r_reason), .r_seq(r_seq), .r_cycles(r_cycles)
    );
    wire [255:0] all = {c_x0, c_y0, c_x1, c_y1, c_x2, c_y2, c_x3, c_y3, c_npts, c_seq,
                        frame_contours, n_contours, r_seq, r_cycles[15:0],
                        r_cycles[23:16], r_reason, c_win, c_nb, frame_ovf_points, ovf_points,
                        r_valid, sr[SRW-1:SRW-16]};
    reg [7:0] f;
    integer i;
    always @* begin
        f = 8'd0;
        for (i = 0; i < 32; i = i + 1) f = f ^ all[i*8 +: 8];
    end
    always @(posedge clk) begin
        fold <= f; o_pready <= p_ready; o_cvalid <= c_valid; o_busy <= busy; o_fdone <= frame_done;
    end
endmodule
