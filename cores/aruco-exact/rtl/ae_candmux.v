// ae_candmux.v - merge the three per-window candidate streams into m_axis_cand.
// * Per window, candidates keep their order (discovery order of that window).
// * A window that reported frame_done is not served again until the footer of the
//   frame has been sent (its next candidates belong to the next frame).
// * After all three windows reported frame_done, one footer beat with TLAST=1 is
//   sent (also when the frame had no candidates).
// * `idle` is high when no frame is in flight in the back end; the top level
//   uses it to gate the start of the next traced frame, so at most one frame is
//   ever pending here (done flags are 1 bit, no FIFO needed).
// Beat format: docs/architecture.md.
module ae_candmux (
    input  wire         clk,
    input  wire         rst_n,
    // candidate inputs, window w at [w*CW +: CW]
    input  wire [2:0]   c_valid,
    output reg  [2:0]   c_ready,
    input  wire [3*164-1:0] c_data,   // per window {near_border[163], seq[162:147]?} see below
    // frame done pulses + per-window frame statistics (valid with the pulse)
    input  wire [2:0]   f_done,
    input  wire [47:0]  f_contours,   // 16 bit per window
    input  wire [2:0]   f_ovf_contours,
    input  wire [2:0]   f_ovf_points,
    // m_axis_cand
    output reg  [191:0] m_tdata,
    output reg          m_tvalid,
    input  wire         m_tready,
    output reg          m_tlast,
    // status
    output wire         idle,
    output reg  [31:0]  frames,
    output reg  [15:0]  last_cands,
    output reg  [47:0]  last_contours,
    output reg  [5:0]   last_ovf,
    output reg  [5:0]   sticky_ovf,
    output wire         footer_fire
);
    // c_data per window (164 bits):
    //   [127:0]  corners x0,y0,x1,y1,x2,y2,x3,y3 (16 bit each, x0 at LSB)
    //   [143:128] npts  [159:144] seq  [160] near_border  [163:161] reserved
    reg [2:0]  done_f;
    reg [47:0] cont_q;
    reg [2:0]  ovfc_q, ovfp_q;
    reg [15:0] ncand;
    reg [1:0]  rr;
    reg        busy;          // a frame is in flight (some window not yet done or footer pending)

    assign idle = !busy && !m_tvalid;

    wire out_free = !m_tvalid || m_tready;

    // pick a window: valid and not done, round robin starting at rr
    reg [1:0] pick;
    reg       pick_ok;
    integer i;
    wire [2:0] elig = c_valid & ~done_f;
    always @* begin
        pick = 2'd0;
        pick_ok = |elig;
        case (rr)
            2'd1:    pick = elig[1] ? 2'd1 : (elig[2] ? 2'd2 : 2'd0);
            2'd2:    pick = elig[2] ? 2'd2 : (elig[0] ? 2'd0 : 2'd1);
            default: pick = elig[0] ? 2'd0 : (elig[1] ? 2'd1 : 2'd2);
        endcase
    end

    wire all_done = &done_f;
    wire send_footer = out_free && all_done;
    wire send_cand = out_free && !all_done && pick_ok;
    assign footer_fire = send_footer;

    always @* begin
        c_ready = 3'b000;
        if (send_cand) c_ready[pick] = 1'b1;
    end

    // explicit 3:1 mux (an indexed part-select pick*164 synthesised to a multiplier + shifter)
    wire [163:0] sel = (pick == 2'd0) ? c_data[163:0] : (pick == 2'd1) ? c_data[327:164] : c_data[491:328];
    wire [2:0] unused_sel = sel[163:161];

    always @(posedge clk) begin
        if (!rst_n) begin
            done_f <= 3'b000;
            cont_q <= 48'd0;
            ovfc_q <= 3'd0;
            ovfp_q <= 3'd0;
            ncand  <= 16'd0;
            rr     <= 2'd0;
            busy   <= 1'b0;
            m_tvalid <= 1'b0;
            m_tlast  <= 1'b0;
            m_tdata  <= 192'd0;
            frames <= 32'd0;
            last_cands <= 16'd0;
            last_contours <= 48'd0;
            last_ovf <= 6'd0;
            sticky_ovf <= 6'd0;
        end else begin
            if (m_tvalid && m_tready) begin
                m_tvalid <= 1'b0;
                m_tlast  <= 1'b0;
            end
            for (i = 0; i < 3; i = i + 1) begin
                if (f_done[i]) begin
                    done_f[i] <= 1'b1;
                    cont_q[i*16 +: 16] <= f_contours[i*16 +: 16];
                    ovfc_q[i] <= f_ovf_contours[i];
                    ovfp_q[i] <= f_ovf_points[i];
                    busy <= 1'b1;
                end
            end
            if (|c_valid) busy <= 1'b1;
            if (send_cand) begin
                m_tvalid <= 1'b1;
                m_tlast  <= 1'b0;
                m_tdata  <= {28'd0, sel[159:144], sel[160], 1'b0, pick, sel[143:128], sel[127:0]};
                ncand <= ncand + 16'd1;
                rr <= (pick == 2'd2) ? 2'd0 : pick + 2'd1;
            end else if (send_footer) begin
                m_tvalid <= 1'b1;
                m_tlast  <= 1'b1;
                m_tdata  <= {frames, 13'd0, 1'b1, 76'd0, ovfp_q, ovfc_q, cont_q, ncand};
                done_f <= 3'b000;
                ncand  <= 16'd0;
                busy   <= 1'b0;
                frames <= frames + 32'd1;
                last_cands <= ncand;
                last_contours <= cont_q;
                last_ovf <= {ovfp_q, ovfc_q};
                sticky_ovf <= sticky_ovf | {ovfp_q, ovfc_q};
            end
        end
    end

`ifdef FORMAL
    // the beat presented must not change while stalled is guaranteed by construction:
    // m_tdata/m_tvalid only change when !m_tvalid || m_tready (see formal/candmux.sv).
`endif
endmodule
