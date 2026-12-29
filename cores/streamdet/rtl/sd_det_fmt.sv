// sd_det_fmt -- detection / footer packet builder (docs/contract.md §4.4) + output FIFO.
//
// PKT = 1 (legacy v1, nano):
//   peak record (eof=0) -> det beat    {2'b01, frame_id, y, x, cls, score, w, h}, TLAST=0
//   peak record (eof=1) -> footer beat {2'b10, frame_id, det_count, 3'b0, DROPPED, 32'b0}, TLAST=1
// PKT = 2 (v2.2, sub-cell centre offset; every 64-bit v1 decoder rejects these beats):
//   det beat    {2'b11, 2'd2 (version), frame_id[3:0], y, x, cls, score, dx, dy, w[8:0], h[8:0]}
//               (w/h <= 511: sd_peak runs with WH_MAX = 511)
//   footer beat {2'b10, frame_id, det_count, 3'b0, DROPPED, 4'd2 (version), 28'b0}
// A footer pops one entry of the frame-info FIFO (DROPPED flag);
// frame_id <= frame_id+1 (mod 1024), det_count <= 0.
// A footer is only built when the frame-info entry of that frame is available.
// Output FIFO (OUT_DEPTH entries) absorbs m_axis_tready=0; when it is full the peak unit is
// back-pressured (s_ready=0), and so on up the pipeline. Nothing is lost or duplicated.
`default_nettype none
module sd_det_fmt #(
    parameter int PKT       = 1,     // packet format version: 1 (legacy) or 2
    parameter int OUT_DEPTH = 16,
    parameter int LW        = $clog2(OUT_DEPTH + 1)
) (
    input  wire          clk,
    input  wire          rst_n,
    // detection records from sd_peak
    input  wire          s_valid,
    output wire          s_ready,
    input  wire          s_eof,
    input  wire [5:0]    s_y,
    input  wire [5:0]    s_x,
    input  wire [3:0]    s_cls,
    input  wire [15:0]   s_score,
    input  wire [9:0]    s_w,
    input  wire [9:0]    s_h,
    input  wire [2:0]    s_dx,          // centre offset codes (PKT = 2 only)
    input  wire [2:0]    s_dy,
    // frame-info FIFO read side
    input  wire          fi_valid,
    output wire          fi_ready,
    input  wire          fi_dropped,
    // AXI4-Stream detections out
    output wire [63:0]   m_axis_tdata,
    output wire          m_axis_tvalid,
    input  wire          m_axis_tready,
    output wire          m_axis_tlast,
    // statistics
    output reg  [31:0]   det_cnt,       // detection beats sent on m_axis
    output reg  [31:0]   footer_cnt,    // footers sent on m_axis
    output wire [LW-1:0] out_level
);
    reg [9:0]  frame_id;
    reg [15:0] det_count;

    wire f_ready;
    assign s_ready  = f_ready && (!s_eof || fi_valid);
    assign fi_ready = s_valid && s_eof && f_ready;
    wire push = s_valid && s_ready;

    wire [63:0] det_word, ftr_word;
    if (PKT == 2) begin : g_v2
        assign det_word = {2'b11, 2'd2, frame_id[3:0], s_y, s_x, s_cls, s_score, s_dx, s_dy, s_w[8:0], s_h[8:0]};
        assign ftr_word = {2'b10, frame_id, det_count, 3'b000, fi_dropped, 4'd2, 28'd0};
    end else begin : g_v1
        assign det_word = {2'b01, frame_id, s_y, s_x, s_cls, s_score, s_w, s_h};
        assign ftr_word = {2'b10, frame_id, det_count, 3'b000, fi_dropped, 32'd0};
    end
    wire [64:0] f_in     = s_eof ? {1'b1, ftr_word} : {1'b0, det_word};
    wire [64:0] f_out;

    sd_fifo #(.WIDTH(65), .DEPTH(OUT_DEPTH)) u_out (
        .clk(clk), .rst_n(rst_n),
        .s_valid(push), .s_ready(f_ready), .s_data(f_in),
        .m_valid(m_axis_tvalid), .m_ready(m_axis_tready), .m_data(f_out),
        .level(out_level)
    );
    assign m_axis_tdata = f_out[63:0];
    assign m_axis_tlast = f_out[64];

    always @(posedge clk) begin
        if (!rst_n) begin
            frame_id   <= '0;
            det_count  <= '0;
            det_cnt    <= '0;
            footer_cnt <= '0;
        end else begin
            if (push) begin
                if (s_eof) begin
                    frame_id  <= frame_id + 10'd1;
                    det_count <= '0;
                end else begin
                    det_count <= det_count + 16'd1;
                end
            end
            if (m_axis_tvalid && m_axis_tready) begin
                if (m_axis_tlast) footer_cnt <= footer_cnt + 32'd1;
                else              det_cnt    <= det_cnt + 32'd1;
            end
        end
    end
    // unused inputs per packet version (lint)
    wire unused_fmt = &{1'b0, s_dx, s_dy, s_w[9], s_h[9]};

`ifndef SYNTHESIS
    always @(posedge clk) begin
        if (rst_n && push && !s_eof && PKT == 2 && (s_w > 10'd511 || s_h > 10'd511))
            $error("sd_det_fmt: w/h %0d/%0d do not fit the 9-bit v2 fields (sd_peak WH_MAX must be 511)", s_w, s_h);
    end
`endif
endmodule
`default_nettype wire
