// AXI4-Lite control/status registers of the H.264 intra encoder.
//
// Register map (32-bit, byte offsets):
//   0x00 CTRL       RW  b0 enable, b1 debug-recon port enable, b2 deblocking, b3 Intra4x4,
//                       b4 rate control, b5 P pictures, b6 CABAC (Main profile), b8:7 cabac_init_idc,
//                       b16:9 MB rows per slice (0 = one slice) (reset 0x07; b2..b16 are sampled at SOF)
//   0x04 QP         RW  [5:0], reset 28, written values > 51 clamp to 51
//   0x08 WIDTH      RW  [11:0] pixels, reset 64
//   0x0C HEIGHT     RW  [11:0] lines,  reset 48
//   0x10 FRAME_CNT  RO  number of frame_done pulses
//   0x14 BYTE_CNT   RO  number of byte_pulse pulses
//   0x18 ERR        W1C b0 early EOL, b1 missing EOL, b2 SOF mid-frame,
//                       b3 data before SOF, b4 bad config (sticky; a set
//                       pulse in the same cycle as the clear wins)
//   0x1C ERR_FRAMES RO  number of frame_err pulses (frames filled with 128)
//   0x20 STATUS     RO  b0 busy
//   0x24 ID         RO  0x48323634 ("H264")
//   0x28 RC_TARGET  RW  target bytes per picture for rate control (reset 16384)
//   0x2C RC_QP_RANGE RW [5:0] QP_MIN (reset 10), [13:8] QP_MAX (reset 51); values > 51 clamp
//   0x30 RC_QP      RO  current rate-control QP state
//   0x34 GOP        RW  [7:0] IDR period with P pictures enabled (reset 8; 0/1 = all IDR)
//   other           reads 0, writes ignored
// AW and W channels are accepted independently (each has a one-entry holding
// register); the write is performed when both are held and no response is
// pending.  BRESP/RRESP are always OKAY.  WSTRB is honoured per byte.
module h264_axil_csr #(
    parameter int ADDR_W = 8
) (
    input  logic              clk,
    input  logic              rst_n,
    // AXI4-Lite slave
    input  logic [ADDR_W-1:0] s_axil_awaddr,
    input  logic              s_axil_awvalid,
    output logic              s_axil_awready,
    input  logic [31:0]       s_axil_wdata,
    input  logic [3:0]        s_axil_wstrb,
    input  logic              s_axil_wvalid,
    output logic              s_axil_wready,
    output logic [1:0]        s_axil_bresp,
    output logic              s_axil_bvalid,
    input  logic              s_axil_bready,
    input  logic [ADDR_W-1:0] s_axil_araddr,
    input  logic              s_axil_arvalid,
    output logic              s_axil_arready,
    output logic [31:0]       s_axil_rdata,
    output logic [1:0]        s_axil_rresp,
    output logic              s_axil_rvalid,
    input  logic              s_axil_rready,
    // status inputs
    input  logic              frame_done,   // 1-cycle pulse per encoded frame
    input  logic              byte_pulse,   // 1-cycle pulse per output byte
    input  logic [4:0]        err_pulse,    // per-error 1-cycle pulses
    input  logic              frame_err,    // 1-cycle pulse per filled frame
    input  logic              busy,
    // configuration outputs
    output logic              cfg_enable,
    output logic              cfg_rec_en,     // CTRL[1]: debug reconstruction port enable
    output logic              cfg_dbk,        // CTRL[2]: in-loop deblocking enable (disable_deblocking_filter_idc 0/1)
    output logic              cfg_i4,         // CTRL[3]: Intra4x4 (I_NxN) mode decision enable
    output logic              cfg_rc,         // CTRL[4]: frame-level rate control enable
    output logic              cfg_pen,        // CTRL[5]: P pictures enable
    output logic              cfg_cab,        // CTRL[6]: CABAC entropy coding (Main profile)
    output logic [1:0]        cfg_cidc,       // CTRL[8:7]: cabac_init_idc of P slices
    output logic [7:0]        cfg_slr,        // CTRL[16:9]: MB rows per slice (0 = one slice per picture)
    output logic [7:0]        cfg_gop,
    output logic [31:0]       cfg_rc_target,
    output logic [5:0]        cfg_qp_min,
    output logic [5:0]        cfg_qp_max,
    input  logic [5:0]        rc_qp,
    output logic [5:0]        cfg_qp,
    output logic [11:0]       cfg_width,
    output logic [11:0]       cfg_height
);
    localparam logic [31:0] ID_VAL = 32'h4832_3634;

    logic [ADDR_W-1:0] aw_addr;
    logic              aw_have;
    logic [31:0]       w_data;
    logic [3:0]        w_strb;
    logic              w_have;
    logic [31:0]       frame_cnt, byte_cnt, err_frames;
    logic [4:0]        err_sticky;

    assign s_axil_awready = !aw_have;
    assign s_axil_wready  = !w_have;
    assign s_axil_bresp   = 2'b00;
    assign s_axil_rresp   = 2'b00;
    assign s_axil_arready = !s_axil_rvalid;

    logic do_write;
    assign do_write = aw_have && w_have && !s_axil_bvalid;

    // byte-merge of the write data into a current register value
    function automatic logic [31:0] merge(input logic [31:0] old, input logic [31:0] d,
                                          input logic [3:0] strb);
        for (int i = 0; i < 4; i++)
            merge[i*8 +: 8] = strb[i] ? d[i*8 +: 8] : old[i*8 +: 8];
    endfunction

    logic [5:0]  wr_off;
    logic [31:0] qp_new, w_new, h_new, ctrl_new, clr_mask, tgt_new, rng_new;
    assign wr_off   = aw_addr[7:2];
    assign ctrl_new = merge({15'd0, cfg_slr, cfg_cidc, cfg_cab, cfg_pen, cfg_rc, cfg_i4, cfg_dbk, cfg_rec_en, cfg_enable}, w_data, w_strb);
    logic [31:0] gop_new;
    assign gop_new  = merge({24'd0, cfg_gop}, w_data, w_strb);
    assign tgt_new  = merge(cfg_rc_target, w_data, w_strb);
    assign rng_new  = merge({18'd0, cfg_qp_max, 2'd0, cfg_qp_min}, w_data, w_strb);
    assign qp_new   = merge({26'd0, cfg_qp},     w_data, w_strb);
    assign w_new    = merge({20'd0, cfg_width},  w_data, w_strb);
    assign h_new    = merge({20'd0, cfg_height}, w_data, w_strb);
    assign clr_mask = merge(32'd0,               w_data, w_strb);

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            aw_have       <= 1'b0;
            w_have        <= 1'b0;
            aw_addr       <= '0;
            w_data        <= 32'd0;
            w_strb        <= 4'd0;
            s_axil_bvalid <= 1'b0;
            cfg_enable    <= 1'b1;
            cfg_rec_en    <= 1'b1;
            cfg_dbk       <= 1'b1;
            cfg_i4        <= 1'b0;
            cfg_rc        <= 1'b0;
            cfg_pen       <= 1'b0;
            cfg_cab       <= 1'b0;
            cfg_cidc      <= 2'd0;
            cfg_slr       <= 8'd0;
            cfg_gop       <= 8'd8;
            cfg_rc_target <= 32'd16384;
            cfg_qp_min    <= 6'd10;
            cfg_qp_max    <= 6'd51;
            cfg_qp        <= 6'd28;
            cfg_width     <= 12'd64;
            cfg_height    <= 12'd48;
            err_sticky    <= 5'd0;
        end else begin
            if (s_axil_awvalid && s_axil_awready) begin
                aw_have <= 1'b1;
                aw_addr <= s_axil_awaddr;
            end
            if (s_axil_wvalid && s_axil_wready) begin
                w_have <= 1'b1;
                w_data <= s_axil_wdata;
                w_strb <= s_axil_wstrb;
            end
            if (s_axil_bvalid && s_axil_bready) s_axil_bvalid <= 1'b0;

            if (do_write) begin
                aw_have       <= 1'b0;
                w_have        <= 1'b0;
                s_axil_bvalid <= 1'b1;
                case (wr_off)
                    6'h00: begin cfg_enable <= ctrl_new[0]; cfg_rec_en <= ctrl_new[1]; cfg_dbk <= ctrl_new[2]; cfg_i4 <= ctrl_new[3]; cfg_rc <= ctrl_new[4]; cfg_pen <= ctrl_new[5];
                                 cfg_cab <= ctrl_new[6]; cfg_cidc <= ctrl_new[8:7]; cfg_slr <= ctrl_new[16:9]; end
                    6'h01: cfg_qp     <= (qp_new > 32'd51) ? 6'd51 : qp_new[5:0];
                    6'h02: cfg_width  <= w_new[11:0];
                    6'h03: cfg_height <= h_new[11:0];
                    6'h0A: cfg_rc_target <= tgt_new;
                    6'h0D: cfg_gop <= gop_new[7:0];
                    6'h0B: begin
                        cfg_qp_min <= (rng_new[5:0] > 6'd51) ? 6'd51 : rng_new[5:0];
                        cfg_qp_max <= (rng_new[13:8] > 6'd51) ? 6'd51 : rng_new[13:8];
                    end
                    default: ;
                endcase
            end

            err_sticky <= (err_sticky &
                           ~((do_write && wr_off == 6'h06) ? clr_mask[4:0] : 5'd0))
                          | err_pulse;
        end
    end

    // counters
    always_ff @(posedge clk) begin
        if (!rst_n) begin
            frame_cnt  <= 32'd0;
            byte_cnt   <= 32'd0;
            err_frames <= 32'd0;
        end else begin
            if (frame_done) frame_cnt  <= frame_cnt + 32'd1;
            if (byte_pulse) byte_cnt   <= byte_cnt + 32'd1;
            if (frame_err)  err_frames <= err_frames + 32'd1;
        end
    end

    // bits of the merged write values / addresses that are intentionally ignored
    logic unused_bits;
    assign unused_bits = ^{w_new[31:12], h_new[31:12], ctrl_new[31:17], ctrl_new[16:6], gop_new[31:8], clr_mask[31:5], rng_new[31:14], rng_new[7:6],
                           aw_addr[1:0], s_axil_araddr[1:0]};

    // read channel
    logic [31:0] rd_mux;
    logic [5:0]  rd_off;
    assign rd_off = s_axil_araddr[7:2];
    always_comb begin
        case (rd_off)
            6'h00:   rd_mux = {15'd0, cfg_slr, cfg_cidc, cfg_cab, cfg_pen, cfg_rc, cfg_i4, cfg_dbk, cfg_rec_en, cfg_enable};
            6'h01:   rd_mux = {26'd0, cfg_qp};
            6'h02:   rd_mux = {20'd0, cfg_width};
            6'h03:   rd_mux = {20'd0, cfg_height};
            6'h04:   rd_mux = frame_cnt;
            6'h05:   rd_mux = byte_cnt;
            6'h06:   rd_mux = {27'd0, err_sticky};
            6'h07:   rd_mux = err_frames;
            6'h08:   rd_mux = {31'd0, busy};
            6'h09:   rd_mux = ID_VAL;
            6'h0A:   rd_mux = cfg_rc_target;
            6'h0B:   rd_mux = {18'd0, cfg_qp_max, 2'd0, cfg_qp_min};
            6'h0C:   rd_mux = {26'd0, rc_qp};
            6'h0D:   rd_mux = {24'd0, cfg_gop};
            default: rd_mux = 32'd0;
        endcase
    end

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            s_axil_rvalid <= 1'b0;
            s_axil_rdata  <= 32'd0;
        end else begin
            if (s_axil_arvalid && s_axil_arready) begin
                s_axil_rvalid <= 1'b1;
                s_axil_rdata  <= rd_mux;
            end else if (s_axil_rready) begin
                s_axil_rvalid <= 1'b0;
            end
        end
    end
endmodule
