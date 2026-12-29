// ae_csr.v - AXI4-Lite control/status registers for aruco-exact.
// Configuration registers are written any time; the datapath samples the
// `cfg_*` outputs only at the SOF beat of a frame (shadowing is done in the
// consumers: athresh latches at SOF, the frame-carried copy travels through the
// ping-pong buffer with the frame). Status registers are read-only.
//
// Register map (byte offsets, 32-bit):
//  0x00 CTRL        [2:0] window enable mask (reset 3'b111)
//  0x04 WIDTH       [15:0]  (reset MAX_W)
//  0x08 HEIGHT      [15:0]  (reset MAX_H)
//  0x0C WIN0        [4:0] odd window size (reset 3)
//  0x10 WIN1        (reset 13)
//  0x14 WIN2        (reset 23)
//  0x18 IDELTA      [8:0] signed, = floor(C) (reset 7)
//  0x1C MIN_PERIM   [23:0] contour points (reset (unsigned)(0.03*max(W,H)))
//  0x20 MAX_PERIM   [23:0] (reset (unsigned)(4.0*max(W,H)))
//  0x24 ACC_LO      polygonalApproxAccuracyRate double, low word  (0.03)
//  0x28 ACC_HI
//  0x2C CORNER_LO   minCornerDistanceRate double (0.05)
//  0x30 CORNER_HI
//  0x34 BORDER      [7:0] minDistanceToBorder (near_border flag only) (reset 3)
//  0x40 FRAMES      RO frames completed
//  0x44 CONT0       RO contours in last frame, window 0
//  0x48 CONT1       RO
//  0x4C CONT2       RO
//  0x50 CANDS       RO candidates in last frame
//  0x54 OVF         RO [2:0] ovf_contours, [5:3] ovf_points (last frame), [8:6] sticky ovf_contours, [11:9] sticky ovf_points
//  0x58 STALLS      RO cycles s_axis_video had tvalid=1 and tready=0 (cumulative)
//  0x5C LASTCYC     RO cycles from SOF accepted to footer sent, last frame
//  0x60 ID          RO 0x41455831 ("AEX1")
//  0x64 ERR_SHORT   RO frames that ended early (new SOF before W*H pixels; zero-padded)
//  0x68 ERR_TLAST   RO input beats whose TLAST did not match x == W-1
module ae_csr #(
    parameter MAX_W = 320,
    parameter MAX_H = 240
) (
    input  wire        clk,
    input  wire        rst_n,
    // AXI4-Lite slave
    input  wire [7:0]  s_axil_awaddr,
    input  wire        s_axil_awvalid,
    output reg         s_axil_awready,
    input  wire [31:0] s_axil_wdata,
    input  wire [3:0]  s_axil_wstrb,
    input  wire        s_axil_wvalid,
    output reg         s_axil_wready,
    output reg  [1:0]  s_axil_bresp,
    output reg         s_axil_bvalid,
    input  wire        s_axil_bready,
    input  wire [7:0]  s_axil_araddr,
    input  wire        s_axil_arvalid,
    output reg         s_axil_arready,
    output reg  [31:0] s_axil_rdata,
    output reg  [1:0]  s_axil_rresp,
    output reg         s_axil_rvalid,
    input  wire        s_axil_rready,
    // configuration
    output reg  [2:0]  cfg_win_en,
    output reg  [15:0] cfg_w,
    output reg  [15:0] cfg_h,
    output reg  [4:0]  cfg_k0,
    output reg  [4:0]  cfg_k1,
    output reg  [4:0]  cfg_k2,
    output reg  [8:0]  cfg_idelta,
    output reg  [23:0] cfg_min_pix,
    output reg  [23:0] cfg_max_pix,
    output reg  [63:0] cfg_acc_rate,
    output reg  [63:0] cfg_corner_rate,
    output reg  [7:0]  cfg_border,
    // status
    input  wire [31:0] st_frames,
    input  wire [15:0] st_cont0,
    input  wire [15:0] st_cont1,
    input  wire [15:0] st_cont2,
    input  wire [15:0] st_cands,
    input  wire [11:0] st_ovf,
    input  wire [31:0] st_stalls,
    input  wire [31:0] st_lastcyc,
    input  wire [31:0] st_err_short,
    input  wire [31:0] st_err_tlast
);
    localparam MAXWH = (MAX_W > MAX_H) ? MAX_W : MAX_H;
    // (unsigned int)(0.03*m) and (unsigned int)(4.0*m) for integer m: 3*m/100 is exact
    // for every m < 2^20 except where 0.03*m rounds below an integer; checked in tb for
    // the parameter values used. Software rewrites these on every resolution change.
    localparam integer MINP_I = (3 * MAXWH) / 100;
    localparam integer MAXP_I = 4 * MAXWH;
    localparam [23:0] MINP_RST = MINP_I[23:0];
    localparam [23:0] MAXP_RST = MAXP_I[23:0];

    // ---------------- write channel ----------------
    reg [7:0]  aw_addr;
    reg        aw_have, w_have;
    reg [31:0] w_data;
    reg [3:0]  w_strb;

    function [31:0] merge;
        input [31:0] old;
        input [31:0] nw;
        input [3:0]  st;
        integer b;
        begin
            merge = old;
            for (b = 0; b < 4; b = b + 1)
                if (st[b]) merge[b*8 +: 8] = nw[b*8 +: 8];
        end
    endfunction

    wire do_write = aw_have && w_have && !s_axil_bvalid;
    wire [3:0] unused_lsb = {s_axil_araddr[1:0], aw_addr[1:0]};  // word aligned map
    wire [31:0] wm = merge(regval(aw_addr[7:2]), w_data, w_strb);

    always @(posedge clk) begin
        if (!rst_n) begin
            s_axil_awready <= 1'b0;
            s_axil_wready  <= 1'b0;
            s_axil_bvalid  <= 1'b0;
            s_axil_bresp   <= 2'b00;
            aw_have <= 1'b0;
            w_have  <= 1'b0;
            aw_addr <= 8'd0;
            w_data  <= 32'd0;
            w_strb  <= 4'd0;
            cfg_win_en      <= 3'b111;
            cfg_w           <= MAX_W[15:0];
            cfg_h           <= MAX_H[15:0];
            cfg_k0          <= 5'd3;
            cfg_k1          <= 5'd13;
            cfg_k2          <= 5'd23;
            cfg_idelta      <= 9'd7;
            cfg_min_pix     <= MINP_RST;
            cfg_max_pix     <= MAXP_RST;
            cfg_acc_rate    <= 64'h3F9EB851EB851EB8;   // 0.03
            cfg_corner_rate <= 64'h3FA999999999999A;   // 0.05
            cfg_border      <= 8'd3;
        end else begin
            // accept address / data independently (one outstanding write)
            s_axil_awready <= !aw_have && !s_axil_awready;
            s_axil_wready  <= !w_have && !s_axil_wready;
            if (s_axil_awvalid && s_axil_awready) begin
                aw_have <= 1'b1;
                aw_addr <= s_axil_awaddr;
                s_axil_awready <= 1'b0;
            end
            if (s_axil_wvalid && s_axil_wready) begin
                w_have <= 1'b1;
                w_data <= s_axil_wdata;
                w_strb <= s_axil_wstrb;
                s_axil_wready <= 1'b0;
            end
            if (s_axil_bvalid && s_axil_bready)
                s_axil_bvalid <= 1'b0;
            if (do_write) begin
                aw_have <= 1'b0;
                w_have  <= 1'b0;
                s_axil_bvalid <= 1'b1;
                s_axil_bresp  <= 2'b00;
                case (aw_addr[7:2])
                    6'h00: cfg_win_en  <= wm[2:0];
                    6'h01: cfg_w       <= wm[15:0];
                    6'h02: cfg_h       <= wm[15:0];
                    6'h03: cfg_k0      <= wm[4:0];
                    6'h04: cfg_k1      <= wm[4:0];
                    6'h05: cfg_k2      <= wm[4:0];
                    6'h06: cfg_idelta  <= wm[8:0];
                    6'h07: cfg_min_pix <= wm[23:0];
                    6'h08: cfg_max_pix <= wm[23:0];
                    6'h09: cfg_acc_rate[31:0]     <= wm;
                    6'h0A: cfg_acc_rate[63:32]    <= wm;
                    6'h0B: cfg_corner_rate[31:0]  <= wm;
                    6'h0C: cfg_corner_rate[63:32] <= wm;
                    6'h0D: cfg_border  <= wm[7:0];
                    default: ;   // writes to RO/unused addresses are ignored (OKAY)
                endcase
            end
        end
    end

    // ---------------- read channel ----------------
    reg [31:0] rd;
    always @* rd = regval(s_axil_araddr[7:2]);

    function [31:0] regval;
        input [5:0] a;
        begin
        case (a)
            6'h00: regval = {29'd0, cfg_win_en};
            6'h01: regval = {16'd0, cfg_w};
            6'h02: regval = {16'd0, cfg_h};
            6'h03: regval = {27'd0, cfg_k0};
            6'h04: regval = {27'd0, cfg_k1};
            6'h05: regval = {27'd0, cfg_k2};
            6'h06: regval = {23'd0, cfg_idelta};
            6'h07: regval = {8'd0, cfg_min_pix};
            6'h08: regval = {8'd0, cfg_max_pix};
            6'h09: regval = cfg_acc_rate[31:0];
            6'h0A: regval = cfg_acc_rate[63:32];
            6'h0B: regval = cfg_corner_rate[31:0];
            6'h0C: regval = cfg_corner_rate[63:32];
            6'h0D: regval = {24'd0, cfg_border};
            6'h10: regval = st_frames;
            6'h11: regval = {16'd0, st_cont0};
            6'h12: regval = {16'd0, st_cont1};
            6'h13: regval = {16'd0, st_cont2};
            6'h14: regval = {16'd0, st_cands};
            6'h15: regval = {20'd0, st_ovf};
            6'h16: regval = st_stalls;
            6'h17: regval = st_lastcyc;
            6'h18: regval = 32'h41455831;
            6'h19: regval = st_err_short;
            6'h1A: regval = st_err_tlast;
            default: regval = 32'd0;
        endcase
        end
    endfunction

    always @(posedge clk) begin
        if (!rst_n) begin
            s_axil_arready <= 1'b0;
            s_axil_rvalid  <= 1'b0;
            s_axil_rdata   <= 32'd0;
            s_axil_rresp   <= 2'b00;
        end else begin
            s_axil_arready <= !s_axil_rvalid && !s_axil_arready;
            if (s_axil_arvalid && s_axil_arready) begin
                s_axil_arready <= 1'b0;
                s_axil_rvalid  <= 1'b1;
                s_axil_rdata   <= rd;
                s_axil_rresp   <= 2'b00;
            end else if (s_axil_rvalid && s_axil_rready) begin
                s_axil_rvalid <= 1'b0;
            end
        end
    end
endmodule
