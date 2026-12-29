// Minimal CSI-2 transmitter for the ULX3S self-test build (v2.x item 4, NOT tested on hardware).
// One lane, RAW8 (DT 0x2A), VC 0, word-level D-PHY model: lane_data is the deserializer word
// csi2_rx expects (bit j = j-th bit on the wire, bytes sent LSB first, bit phase 0), lane_hs the
// HS-active flag.  Each packet is one HS burst: HS-zero byte, sync 0xB8, header {DI, WC, ECC},
// payload, CRC-16 (long packets), one HS-trail byte (inverse of the last bit), then LP.
// Header ECC: csi2_ecc_syn (the module proven SEC-DED in formal/csi2_ecc.sby); payload CRC:
// csi2_crc NB = 1 (proven == bit-serial in formal/csi2_crc.sby).
// Pixels come from an AXI4-Stream (12-bit, the 8 MSBs are sent); like a sensor, a burst cannot
// stall: if the stream is not valid during the payload the byte is sent as 0 and `underrun` is set.
module csi2_tx_lite (
    input  logic        clk,
    input  logic        rst,
    input  logic        send_fs,          // pulses (ignored while a burst is in progress)
    input  logic        send_fe,
    input  logic        send_line,
    input  logic [15:0] frame_no,
    input  logic [15:0] line_wc,          // bytes per line (= width, RAW8)
    input  logic [11:0] s_tdata,
    input  logic        s_tvalid,
    output logic        s_tready,
    output logic [7:0]  lane_data,
    output logic        lane_hs,
    output logic        busy,
    output logic        underrun
);
    localparam [2:0] T_LP = 3'd0, T_ZERO = 3'd1, T_SYNC = 3'd2, T_HDR = 3'd3, T_PAY = 3'd4, T_CRC = 3'd5,
                     T_TRAIL = 3'd6;
    logic [2:0]  st;
    logic [1:0]  k;                       // header / CRC byte index
    logic [15:0] cnt, crc;
    logic [23:0] hdr;
    logic [5:0]  ecc;
    logic        long_p, last_bit;
    logic [7:0]  byte_o, pay;
    logic [15:0] crc_n;

    /* verilator lint_off UNUSEDSIGNAL */
    logic [5:0] syn_u;
    /* verilator lint_on UNUSEDSIGNAL */
    csi2_ecc_syn u_ecc (.h(hdr), .e(6'd0), .vcx_en(1'b0), .vx(2'b00), .ecc_calc(ecc), .s(syn_u));
    assign pay = s_tvalid ? s_tdata[11:4] : 8'd0;
    csi2_crc #(.NB(1)) u_crc (.c(crc), .d(pay), .n(3'd1), .q(crc_n));

    assign s_tready = (st == T_PAY);
    assign busy     = (st != T_LP);

    always_comb begin
        case (st)
            T_ZERO:  byte_o = 8'h00;
            T_SYNC:  byte_o = 8'hB8;
            T_HDR:   byte_o = (k == 2'd0) ? hdr[7:0] : (k == 2'd1) ? hdr[15:8] : (k == 2'd2) ? hdr[23:16] : {2'b00, ecc};
            T_PAY:   byte_o = pay;
            T_CRC:   byte_o = (k == 2'd0) ? crc[7:0] : crc[15:8];
            T_TRAIL: byte_o = last_bit ? 8'h00 : 8'hFF;
            default: byte_o = 8'h00;
        endcase
    end

    always_ff @(posedge clk) begin
        if (rst) begin
            st <= T_LP; k <= '0; cnt <= '0; crc <= 16'hFFFF; hdr <= '0; long_p <= 1'b0; last_bit <= 1'b0;
            lane_data <= '0; lane_hs <= 1'b0; underrun <= 1'b0;
        end else begin
            lane_data <= byte_o;
            lane_hs   <= (st != T_LP);
            if (st != T_LP) last_bit <= byte_o[7];
            case (st)
                T_LP: begin
                    if (send_fs || send_fe || send_line) begin
                        st <= T_ZERO;
                        long_p <= send_line && !send_fs && !send_fe;
                        // DI = {VC 0, DT}, WC (short packets: frame number)
                        hdr <= send_fs ? {frame_no, 8'h00} : send_fe ? {frame_no, 8'h01} : {line_wc, 8'h2A};
                    end
                end
                T_ZERO: st <= T_SYNC;
                T_SYNC: begin st <= T_HDR; k <= 2'd0; end
                T_HDR: begin
                    k <= k + 2'd1;
                    if (k == 2'd3) begin
                        k <= 2'd0;
                        if (long_p) begin st <= T_PAY; cnt <= line_wc; crc <= 16'hFFFF; end
                        else st <= T_TRAIL;
                    end
                end
                T_PAY: begin
                    if (!s_tvalid) underrun <= 1'b1;
                    crc <= crc_n;
                    cnt <= cnt - 16'd1;
                    if (cnt == 16'd1) begin st <= T_CRC; k <= 2'd0; end
                end
                T_CRC: begin
                    k <= k + 2'd1;
                    if (k == 2'd1) st <= T_TRAIL;
                end
                default: st <= T_LP;           // T_TRAIL: one trail byte, then LP
            endcase
        end
    end
endmodule
