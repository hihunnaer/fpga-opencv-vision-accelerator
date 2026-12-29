// sd_axil_csr -- AXI4-Lite CSR slave, register map docs/contract.md §6.
//
// Handshakes: AW and W are accepted independently (either order, or together) into holding
// registers; the write is performed once both are present and no B response is pending.
// One read outstanding: AR accepted when no R response is pending, RDATA registered.
// Unmapped addresses read 0 and ignore writes (OKAY). Writes honour WSTRB.
// IMG_W / IMG_H (review round 1, findings 1, 3, 9): the WSTRB-merged new value is accepted only
// if the core is idle (busy = 0: no frame open, no beat in the input register slice, every
// started frame has sent its footer) and the value is legal:
//     IMG_W: multiple of 8, 16 <= W <= MAX_W        IMG_H: multiple of 8, 16 <= H <= MAX_H (512)
// otherwise the register keeps its value and B answers SLVERR (2'b10). The registers therefore
// always hold, and read back, exactly the size in use. THRESH 16 bit ([31:16] read 0),
// STATUS bit0 W1C sticky ERR, bit1 RO busy. The sticky ERR set (err_evt) wins over a
// simultaneous W1C clear. All reads answer OKAY.
// THRESH (review round 2, N4) follows the same busy rule as IMG_W / IMG_H: a write while busy is
// ignored and answered with SLVERR, so one frame always uses one THRESH (any 16-bit value is legal).
// AWREADY / WREADY / ARREADY (review round 2, N2) are gated by rst_n and the registered
// out-of-reset flag rst_done (0 during reset and in the first clock after it), so no AXI-Lite
// request is accepted (and then lost) while the slave is held in reset.
`default_nettype none
module sd_axil_csr #(
    parameter int          F        = 16,
    parameter logic [31:0] FOLD_CFG = 32'h0,
    parameter int          RESET_W  = 128,
    parameter int          RESET_H  = 128,
    parameter int          MAX_W    = 128,
    parameter int          MAX_H    = 512,
    // VERSION register: [31:16] = m_axis_det packet format version (1 = legacy v1, 2 = v2 with sub-cell
    // centre offset, docs/contract.md §4.4 / §6), [15:0] = 0
    parameter logic [31:0] VERSION  = 32'h0001_0000
) (
    input  wire        clk,
    input  wire        rst_n,
    input  wire [7:0]  s_axil_awaddr,
    input  wire        s_axil_awvalid,
    output wire        s_axil_awready,
    input  wire [31:0] s_axil_wdata,
    input  wire [3:0]  s_axil_wstrb,
    input  wire        s_axil_wvalid,
    output wire        s_axil_wready,
    output reg  [1:0]  s_axil_bresp,
    output reg         s_axil_bvalid,
    input  wire        s_axil_bready,
    input  wire [7:0]  s_axil_araddr,
    input  wire        s_axil_arvalid,
    output wire        s_axil_arready,
    output reg  [31:0] s_axil_rdata,
    output wire [1:0]  s_axil_rresp,
    output reg         s_axil_rvalid,
    input  wire        s_axil_rready,
    // configuration
    output wire [10:0] cfg_img_w,
    output wire [10:0] cfg_img_h,
    output wire [15:0] cfg_thresh,
    // status inputs
    input  wire        err_evt,
    input  wire        busy,
    input  wire [31:0] frame_cnt,
    input  wire [31:0] det_cnt,
    input  wire [31:0] err_cnt,
    input  wire [31:0] drop_cnt,
    input  wire [31:0] stall_cnt,
    input  wire [31:0] footer_cnt
);
    reg [15:0] img_w, img_h, thresh;
    reg        sticky_err;
    reg        rst_done;     // 0 in reset and in the first clock after it

    reg        aw_have, w_have;
    reg [7:0]  aw_addr;
    reg [31:0] w_data;
    reg [3:0]  w_strb;

    assign s_axil_awready = rst_n && rst_done && !aw_have;
    assign s_axil_wready  = rst_n && rst_done && !w_have;
    assign s_axil_rresp   = 2'b00;
    assign s_axil_arready = rst_n && rst_done && !s_axil_rvalid;

    assign cfg_img_w  = img_w[10:0];
    assign cfg_img_h  = img_h[10:0];
    assign cfg_thresh = thresh;

    wire unused_bits = &{1'b0, s_axil_araddr[1:0], aw_addr[1:0], w_data[31:16], w_strb[3:2]};
    wire do_write = aw_have && w_have && !s_axil_bvalid;

    localparam logic [1:0] OKAY = 2'b00, SLVERR = 2'b10;

    function automatic legal_size(input [15:0] v, input [15:0] vmax);
        legal_size = (v[2:0] == 3'd0) && (v >= 16'd16) && (v <= vmax);
    endfunction

    function automatic [15:0] wmerge16(input [15:0] old, input [15:0] d, input [1:0] st);
        wmerge16 = {st[1] ? d[15:8] : old[15:8], st[0] ? d[7:0] : old[7:0]};
    endfunction

    wire [15:0] new_w  = wmerge16(img_w, w_data[15:0], w_strb[1:0]);
    wire [15:0] new_h  = wmerge16(img_h, w_data[15:0], w_strb[1:0]);
    wire        w_ok   = !busy && legal_size(new_w, 16'(MAX_W));
    wire        h_ok   = !busy && legal_size(new_h, 16'(MAX_H));
    wire        t_ok   = !busy;

    reg [31:0] rd_mux;
    always @* begin
        case (s_axil_araddr[7:2])
            6'h00: rd_mux = 32'h5344_4554;
            6'h01: rd_mux = VERSION;
            6'h02: rd_mux = {16'd0, img_w};
            6'h03: rd_mux = {16'd0, img_h};
            6'h04: rd_mux = {16'd0, thresh};
            6'h05: rd_mux = {30'd0, busy, sticky_err};
            6'h06: rd_mux = frame_cnt;
            6'h07: rd_mux = det_cnt;
            6'h08: rd_mux = err_cnt;
            6'h09: rd_mux = drop_cnt;
            6'h0A: rd_mux = 32'(F);
            6'h0B: rd_mux = FOLD_CFG;
            6'h0C: rd_mux = stall_cnt;
            6'h0D: rd_mux = footer_cnt;
            default: rd_mux = 32'd0;
        endcase
    end

    always @(posedge clk) begin
        rst_done <= rst_n;
        if (!rst_n) begin
            img_w <= 16'(RESET_W);
            img_h <= 16'(RESET_H);
            thresh <= 16'd0;
            sticky_err <= 1'b0;
            aw_have <= 1'b0; w_have <= 1'b0;
            aw_addr <= '0; w_data <= '0; w_strb <= '0;
            s_axil_bvalid <= 1'b0;
            s_axil_bresp  <= OKAY;
            s_axil_rvalid <= 1'b0;
            s_axil_rdata  <= '0;
        end else begin
            // write address / data capture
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
                aw_have <= 1'b0;
                w_have  <= 1'b0;
                s_axil_bvalid <= 1'b1;
                s_axil_bresp  <= OKAY;
                case (aw_addr[7:2])
                    6'h02: if (w_ok) img_w <= new_w; else s_axil_bresp <= SLVERR;
                    6'h03: if (h_ok) img_h <= new_h; else s_axil_bresp <= SLVERR;
                    6'h04: if (t_ok) thresh <= wmerge16(thresh, w_data[15:0], w_strb[1:0]); else s_axil_bresp <= SLVERR;
                    default: ;
                endcase
            end
            // sticky error: set wins over W1C
            if (err_evt)
                sticky_err <= 1'b1;
            else if (do_write && aw_addr[7:2] == 6'h05 && w_strb[0] && w_data[0])
                sticky_err <= 1'b0;
            // read
            if (s_axil_arvalid && s_axil_arready) begin
                s_axil_rvalid <= 1'b1;
                s_axil_rdata  <= rd_mux;
            end else if (s_axil_rready) begin
                s_axil_rvalid <= 1'b0;
            end
        end
    end
endmodule
`default_nettype wire
