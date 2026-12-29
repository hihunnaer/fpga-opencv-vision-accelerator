// AXI4-Lite register bank of rimg_top (32-bit data, 8-bit byte address), map in docs/spec_v2.md 1.2.
// Same handshake structure as rtl/axil_regs_rc.sv (one outstanding transaction per channel, AW and W in any
// order, BRESP/RRESP = OKAY, unmapped reads 0, writes to RO/unmapped addresses ignored).
// Reset values of the link constants are parameters (Q2.14), computed by golden/rimg_model.py link_consts()
// for theta = 10 deg and the sensor's ring / azimuth spacing.
module rimg_regs #(
    parameter logic [15:0] A_LEFT_RST = 16'd3257,
    parameter logic [15:0] B_LEFT_RST = 16'd2889,
    parameter logic [15:0] A_UP_RST   = 16'd2989,
    parameter logic [15:0] B_UP_RST   = 16'd2889
) (
    input  logic        clk,
    input  logic        rst,
    input  logic [7:0]  s_axil_awaddr,
    input  logic        s_axil_awvalid,
    output logic        s_axil_awready,
    input  logic [31:0] s_axil_wdata,
    input  logic [3:0]  s_axil_wstrb,
    input  logic        s_axil_wvalid,
    output logic        s_axil_wready,
    output logic [1:0]  s_axil_bresp,
    output logic        s_axil_bvalid,
    input  logic        s_axil_bready,
    input  logic [7:0]  s_axil_araddr,
    input  logic        s_axil_arvalid,
    output logic        s_axil_arready,
    output logic [31:0] s_axil_rdata,
    output logic [1:0]  s_axil_rresp,
    output logic        s_axil_rvalid,
    input  logic        s_axil_rready,
    // config
    output logic        reg_wrap_en,
    output logic        reg_dbg_en,
    output logic        reg_up_ring,     // CTRL bit 2 (v2.1): per-ring up / wrap A
    output logic [15:0] reg_h,
    output logic [15:0] reg_z_tol,
    output logic [15:0] reg_z_max,
    output logic [11:0] reg_tan,
    output logic [15:0] reg_al,
    output logic [15:0] reg_bl,
    output logic [15:0] reg_au,
    output logic [15:0] reg_bu,
    output logic [19:0] reg_n_min,
    output logic [15:0] reg_kerb_h,      // 0x40 (v2.1 kerb step, 2 mm units)
    output logic [15:0] reg_kerb_drho,   // 0x44
    output logic [15:0] reg_kerb_dmin,   // 0x48
    // status
    input  logic        frame_done,
    input  logic [15:0] st_n_obj,
    input  logic [15:0] st_n_alloc,
    input  logic [31:0] st_stall,
    input  logic        st_overflow,
    input  logic        err_sof,
    input  logic        err_eol
);
    localparam logic [31:0] VERSION = 32'h52494D21;   // "RIM!" v2.1 (v2.0: 0x52494D20)
    logic [31:0] r_frames, r_stall;
    logic [15:0] r_nobj, r_nalloc;
    logic        s_ovf, s_sof, s_eol;

    logic        aw_hold, w_hold;
    logic [7:0]  aw_addr;
    logic [31:0] w_data;
    logic [3:0]  w_strb;
    assign s_axil_awready = !aw_hold && !s_axil_bvalid;
    assign s_axil_wready  = !w_hold && !s_axil_bvalid;
    assign s_axil_bresp   = 2'b00;
    assign s_axil_rresp   = 2'b00;
    wire        aw_now = aw_hold || (s_axil_awvalid && s_axil_awready);
    wire        w_now  = w_hold  || (s_axil_wvalid && s_axil_wready);
    wire [7:0]  wa  = aw_hold ? aw_addr : s_axil_awaddr;
    wire [31:0] wd  = w_hold ? w_data : s_axil_wdata;
    wire [3:0]  ws  = w_hold ? w_strb : s_axil_wstrb;
    wire        do_write = aw_now && w_now && !s_axil_bvalid;

    function automatic [31:0] wmask(input [31:0] old, input [31:0] nw, input [3:0] st);
        integer i;
        begin
            wmask = old;
            for (i = 0; i < 4; i = i + 1)
                if (st[i]) wmask[i*8 +: 8] = nw[i*8 +: 8];
        end
    endfunction

    wire [31:0] m_ctrl = wmask({29'd0, reg_up_ring, reg_dbg_en, reg_wrap_en}, wd, ws);
    wire [31:0] m_h    = wmask({16'd0, reg_h}, wd, ws);
    wire [31:0] m_zt   = wmask({16'd0, reg_z_tol}, wd, ws);
    wire [31:0] m_zm   = wmask({16'd0, reg_z_max}, wd, ws);
    wire [31:0] m_tan  = wmask({20'd0, reg_tan}, wd, ws);
    wire [31:0] m_al   = wmask({16'd0, reg_al}, wd, ws);
    wire [31:0] m_bl   = wmask({16'd0, reg_bl}, wd, ws);
    wire [31:0] m_au   = wmask({16'd0, reg_au}, wd, ws);
    wire [31:0] m_bu   = wmask({16'd0, reg_bu}, wd, ws);
    wire [31:0] m_nmin = wmask({12'd0, reg_n_min}, wd, ws);
    wire [31:0] m_kh   = wmask({16'd0, reg_kerb_h}, wd, ws);
    wire [31:0] m_kd   = wmask({16'd0, reg_kerb_drho}, wd, ws);
    wire [31:0] m_km   = wmask({16'd0, reg_kerb_dmin}, wd, ws);
    wire unused_ok = &{1'b0, s_axil_araddr[1:0], wa[1:0], m_ctrl[31:3], m_h[31:16], m_zt[31:16], m_zm[31:16],
                       m_tan[31:12], m_al[31:16], m_bl[31:16], m_au[31:16], m_bu[31:16], m_nmin[31:20],
                       m_kh[31:16], m_kd[31:16], m_km[31:16]};
    wire w1c = do_write && wa[7:2] == 6'h0F && ws[0];

    always_ff @(posedge clk) begin
        if (rst) begin
            aw_hold <= 1'b0; w_hold <= 1'b0; aw_addr <= '0; w_data <= '0; w_strb <= '0; s_axil_bvalid <= 1'b0;
            reg_wrap_en <= 1'b1; reg_dbg_en <= 1'b0; reg_up_ring <= 1'b1; reg_h <= 16'd865; reg_z_tol <= 16'd150; reg_z_max <= 16'd600;
            reg_tan <= 12'd218; reg_al <= A_LEFT_RST; reg_bl <= B_LEFT_RST; reg_au <= A_UP_RST; reg_bu <= B_UP_RST;
            reg_n_min <= 20'd8;
            reg_kerb_h <= 16'd75; reg_kerb_drho <= 16'd400; reg_kerb_dmin <= 16'd75;   // 0.15 m, 0.8 m, 0.15 m (BUG-25)
            r_frames <= '0; r_stall <= '0; r_nobj <= '0; r_nalloc <= '0; s_ovf <= 1'b0; s_sof <= 1'b0; s_eol <= 1'b0;
        end else begin
            if (s_axil_bvalid && s_axil_bready) s_axil_bvalid <= 1'b0;
            if (do_write) begin
                aw_hold <= 1'b0; w_hold <= 1'b0; s_axil_bvalid <= 1'b1;
            end else begin
                if (s_axil_awvalid && s_axil_awready) begin aw_hold <= 1'b1; aw_addr <= s_axil_awaddr; end
                if (s_axil_wvalid && s_axil_wready) begin w_hold <= 1'b1; w_data <= s_axil_wdata; w_strb <= s_axil_wstrb; end
            end
            if (frame_done) begin
                r_frames <= r_frames + 1'b1; r_stall <= st_stall; r_nobj <= st_n_obj; r_nalloc <= st_n_alloc;
            end
            if (do_write) begin
                case (wa[7:2])
                    6'h01: begin reg_wrap_en <= m_ctrl[0]; reg_dbg_en <= m_ctrl[1]; reg_up_ring <= m_ctrl[2]; end
                    6'h02: reg_h     <= m_h[15:0];
                    6'h03: reg_z_tol <= m_zt[15:0];
                    6'h04: reg_z_max <= m_zm[15:0];
                    6'h05: reg_tan   <= m_tan[11:0];
                    6'h06: reg_al    <= m_al[15:0];
                    6'h07: reg_bl    <= m_bl[15:0];
                    6'h08: reg_au    <= m_au[15:0];
                    6'h09: reg_bu    <= m_bu[15:0];
                    6'h0A: reg_n_min <= m_nmin[19:0];
                    6'h10: reg_kerb_h    <= m_kh[15:0];
                    6'h11: reg_kerb_drho <= m_kd[15:0];
                    6'h12: reg_kerb_dmin <= m_km[15:0];
                    default: ;
                endcase
            end
            s_ovf <= (s_ovf && !(w1c && wd[0])) || (frame_done && st_overflow);
            s_sof <= (s_sof && !(w1c && wd[1])) || err_sof;
            s_eol <= (s_eol && !(w1c && wd[2])) || err_eol;
        end
    end

    logic [31:0] rmux;
    always_comb begin
        case (s_axil_araddr[7:2])
            6'h00: rmux = VERSION;
            6'h01: rmux = {29'd0, reg_up_ring, reg_dbg_en, reg_wrap_en};
            6'h02: rmux = {16'd0, reg_h};
            6'h03: rmux = {16'd0, reg_z_tol};
            6'h04: rmux = {16'd0, reg_z_max};
            6'h05: rmux = {20'd0, reg_tan};
            6'h06: rmux = {16'd0, reg_al};
            6'h07: rmux = {16'd0, reg_bl};
            6'h08: rmux = {16'd0, reg_au};
            6'h09: rmux = {16'd0, reg_bu};
            6'h0A: rmux = {12'd0, reg_n_min};
            6'h0B: rmux = r_frames;
            6'h0C: rmux = {16'd0, r_nobj};
            6'h0D: rmux = {16'd0, r_nalloc};
            6'h0E: rmux = r_stall;
            6'h0F: rmux = {29'd0, s_eol, s_sof, s_ovf};
            6'h10: rmux = {16'd0, reg_kerb_h};
            6'h11: rmux = {16'd0, reg_kerb_drho};
            6'h12: rmux = {16'd0, reg_kerb_dmin};
            default: rmux = 32'd0;
        endcase
    end
    assign s_axil_arready = !s_axil_rvalid;
    always_ff @(posedge clk) begin
        if (rst) begin
            s_axil_rvalid <= 1'b0; s_axil_rdata <= '0;
        end else begin
            if (s_axil_arvalid && s_axil_arready) begin
                s_axil_rvalid <= 1'b1; s_axil_rdata <= rmux;
            end else if (s_axil_rvalid && s_axil_rready) begin
                s_axil_rvalid <= 1'b0;
            end
        end
    end
endmodule
