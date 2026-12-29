// AXI4-Lite registers of the rectification front end (offset 0x100 in stereo_top).
//   0x00 VERSION   RO  0x5245_4301 ("REC" v1)
//   0x04 CTRL      RW  [0] ENABLE (reset 1)
//   0x08 STATUS    W1C sticky: [0] early SOF  [1] short row  [2] long row  [3] data before SOF
//                      [4] configuration clamped  [5] line-window miss (U too small or map reach > N)
//                      [6] frame needs more than 2^NA map nodes (picture invalid)
//   0x0C WIDTH     RW  clamped to [16, 2^AW]
//   0x10 HEIGHT    RW  clamped to [1, 2047]
//   0x14 ROWS_UP   RW  U = max over the frame of (y - lowest source row), clamped to <= N-3
//   0x18 GEOMETRY  RO  {node address bits[23:16], log2 N[15:8], log2 cell[7:0]}
//   0x1C MAP_ADDR  RW  [15] camera (1 = right), [NA-1:0] node index = gy * NODES_X + gx
//   0x20 MAP_DATA  WO  {dy[15:0], dx[15:0]} signed 1/32 px; MAP_ADDR increments after each write
//   0x24 FRAMES    RO  frames completed
// WIDTH/HEIGHT/ROWS_UP are sampled when a frame STARTS, i.e. when its SOF is taken and the previous frame has
// finished. Like the node map (read during the whole frame), change them only while no frame is in flight.
module rect_regs #(
    parameter G = 4,
    parameter LOGN = 5,
    parameter AW = 10,
    parameter NA = 11
) (
    input  wire        clk,
    input  wire        rst,
    input  wire [7:0]  awaddr,
    input  wire        awvalid,
    output wire        awready,
    input  wire [31:0] wdata,
    input  wire        wvalid,
    output wire        wready,
    output reg         bvalid,
    input  wire        bready,
    input  wire [7:0]  araddr,
    input  wire        arvalid,
    output wire        arready,
    output reg  [31:0] rdata,
    output reg         rvalid,
    input  wire        rready,
    output reg         enable,
    output reg  [10:0] width,
    output reg  [11:0] height,
    output reg  [LOGN-1:0] rows_up,
    output wire [1:0]  nwe,
    output wire [NA-1:0] nwaddr,
    output wire [31:0] nwdata,
    input  wire [5:0]  err_set,
    input  wire        frame_done
);
    localparam MAX_W = 1 << AW;
    localparam MAX_U = (1 << LOGN) - 3;
    reg [6:0]    status;
    reg [31:0]   frames;
    reg          cam;
    reg [NA-1:0] maddr;
    wire [31:0]  wd = wdata;
    wire wr = awvalid && wvalid && !bvalid;
    assign awready = wr;
    assign wready  = wr;
    assign arready = !rvalid;
    wire mwr = wr && (awaddr[7:2] == 6'h08);
    assign nwe    = {mwr && cam, mwr && !cam};
    assign nwaddr = maddr;
    assign nwdata = wd;
    wire bad_w = (wd < 32'd16) || (wd > MAX_W);
    wire bad_h = (wd < 32'd1) || (wd > 32'd2047);
    wire bad_u = (wd > MAX_U);
    wire clamp = wr && ((awaddr[7:2] == 6'h03 && bad_w) || (awaddr[7:2] == 6'h04 && bad_h)
                        || (awaddr[7:2] == 6'h05 && bad_u));

    always @(posedge clk) begin
        if (rst) begin
            enable <= 1'b1; width <= 11'd640; height <= 12'd480; rows_up <= {LOGN{1'b0}};
            status <= 7'd0; frames <= 32'd0; cam <= 1'b0; maddr <= {NA{1'b0}};
            bvalid <= 1'b0; rvalid <= 1'b0; rdata <= 32'd0;
        end else begin
            if (bvalid && bready) bvalid <= 1'b0;
            if (wr) begin
                bvalid <= 1'b1;
                case (awaddr[7:2])
                    6'h01: enable <= wd[0];
                    6'h03: width  <= (wd < 32'd16) ? 11'd16 : (wd > MAX_W) ? MAX_W[10:0] : wd[10:0];
                    6'h04: height <= (wd < 32'd1) ? 12'd1 : (wd > 32'd2047) ? 12'd2047 : wd[11:0];
                    6'h05: rows_up <= bad_u ? MAX_U[LOGN-1:0] : wd[LOGN-1:0];
                    6'h07: begin cam <= wd[15]; maddr <= wd[NA-1:0]; end
                    6'h08: maddr <= maddr + {{(NA-1){1'b0}}, 1'b1};
                    default: ;
                endcase
            end
            status <= ((wr && awaddr[7:2] == 6'h02) ? (status & ~wd[6:0]) : status)
                      | {err_set[5:4], clamp, err_set[3:0]};
            if (frame_done) frames <= frames + 32'd1;
            if (rvalid && rready) rvalid <= 1'b0;
            if (arvalid && !rvalid) begin
                rvalid <= 1'b1;
                case (araddr[7:2])
                    6'h00: rdata <= 32'h5245_4301;
                    6'h01: rdata <= {31'd0, enable};
                    6'h02: rdata <= {25'd0, status};
                    6'h03: rdata <= {21'd0, width};
                    6'h04: rdata <= {20'd0, height};
                    6'h05: rdata <= {{(32-LOGN){1'b0}}, rows_up};
                    6'h06: rdata <= {8'd0, NA[7:0], LOGN[7:0], G[7:0]};
                    6'h07: rdata <= {16'd0, cam, {(15-NA){1'b0}}, maddr};
                    6'h09: rdata <= frames;
                    default: rdata <= 32'd0;
                endcase
            end
        end
    end
endmodule
