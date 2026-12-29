// AXI4-Lite register bank (32-bit data, 8-bit byte address).
//   0x00 VERSION         RO  0x5347_4D01 ("SGM" v1)
//   0x04 CTRL            RW  [0] ENABLE (reset 1)
//   0x08 STATUS          W1C sticky: [0] early SOF  [1] short line  [2] long line
//                            [3] data before SOF  [4] WIDTH/HEIGHT clamped  [5] P1/P2 clamped
//   0x0C WIDTH           RW  clamped to [MIN_W, 2^AW]   (flag STATUS[4])
//   0x10 HEIGHT          RW  clamped to [1, 2047]       (flag STATUS[4])
//   0x14 P1              RW  clamped to <= 63           (flag STATUS[5])
//   0x18 P2              RW  clamped to <= 39           (flag STATUS[5])  -> 6-bit L bound
//   0x1C D               RO  synthesis parameter
//   0x20 MEDIAN_EN       RW  [0]
//   0x24 INVALIDATE_LEFT RW  [0] (reset 1)
//   0x28 FRAMES          RO  output frames completed
//   0x2C CYCLES          RO  clock cycles of the last frame (first tick -> last output)
//   0x30 PATHS           RO  synthesis parameter
// WIDTH/HEIGHT/P1/P2/MEDIAN_EN/INVALIDATE_LEFT are latched by the datapath at each SOF.
module axil_regs #(
    parameter D = 64,
    parameter PATHS = 4,
    parameter MIN_W = 16,
    parameter MAX_W = 1024,
    parameter LRU = 0,
    parameter SUBPIX = 0
) (
    input  wire        clk,
    input  wire        rst,
    input  wire [7:0]  awaddr,
    input  wire        awvalid,
    output wire        awready,
    input  wire [31:0] wdata,
    input  wire [3:0]  wstrb,
    input  wire        wvalid,
    output wire        wready,
    output wire [1:0]  bresp,
    output reg         bvalid,
    input  wire        bready,
    input  wire [7:0]  araddr,
    input  wire        arvalid,
    output wire        arready,
    output reg  [31:0] rdata,
    output wire [1:0]  rresp,
    output reg         rvalid,
    input  wire        rready,
    // to / from the datapath
    output reg         enable,
    output reg  [10:0] width,
    output reg  [11:0] height,
    output reg  [5:0]  p1,
    output reg  [5:0]  p2,
    output reg         median_en,
    output reg         inval_en,
    output reg         lr_en,        // 0x34 LR_CTRL[0]   (LRU builds only, else reads 0)
    output reg  [2:0]  lr_thr,       // 0x34 LR_CTRL[3:1]
    output reg  [6:0]  uniq,         // 0x38 UNIQ, percent, clamped to <= 99
    input  wire [3:0]  err_set,     // pulses: early SOF, short, long, no SOF
    input  wire        frame_done,
    input  wire [31:0] last_cycles
);
    reg [5:0]  status;
    reg [31:0] frames;
    wire wr = awvalid && wvalid && !bvalid;
    assign awready = wr;
    assign wready  = wr;
    assign bresp   = 2'b00;
    assign arready = !rvalid;
    assign rresp   = 2'b00;
    wire [31:0] wd = wdata;   // full-word writes; wstrb is accepted and ignored
    reg [5:0] set_cfg;
    always @* begin
        set_cfg = 6'd0;
        if (wr) begin
            if (awaddr[7:2] == 6'h03 && (wd < MIN_W || wd > MAX_W)) set_cfg[4] = 1'b1;
            if (awaddr[7:2] == 6'h04 && (wd < 1 || wd > 2047))      set_cfg[4] = 1'b1;
            if (awaddr[7:2] == 6'h05 && wd > 63)                    set_cfg[5] = 1'b1;
            if (awaddr[7:2] == 6'h06 && wd > 39)                    set_cfg[5] = 1'b1;
        end
    end

    always @(posedge clk) begin
        if (rst) begin
            enable <= 1'b1; width <= 11'd640; height <= 12'd480;
            p1 <= 6'd4; p2 <= 6'd24; median_en <= 1'b0; inval_en <= 1'b1;
            lr_en <= 1'b0; lr_thr <= 3'd1; uniq <= 7'd0;
            status <= 6'd0; frames <= 32'd0; bvalid <= 1'b0; rvalid <= 1'b0; rdata <= 32'd0;
        end else begin
            if (bvalid && bready) bvalid <= 1'b0;
            if (wr) begin
                bvalid <= 1'b1;
                case (awaddr[7:2])
                    6'h01: enable <= wd[0];
                    6'h03: begin
                        if (wd < MIN_W)      width <= MIN_W[10:0];
                        else if (wd > MAX_W) width <= MAX_W[10:0];
                        else width <= wd[10:0];
                    end
                    6'h04: begin
                        if (wd < 1)          height <= 12'd1;
                        else if (wd > 2047)  height <= 12'd2047;
                        else height <= wd[11:0];
                    end
                    6'h05: begin
                        if (wd > 63) p1 <= 6'd63;
                        else p1 <= wd[5:0];
                    end
                    6'h06: begin
                        if (wd > 39) p2 <= 6'd39;
                        else p2 <= wd[5:0];
                    end
                    6'h08: median_en <= wd[0];
                    6'h09: inval_en <= wd[0];
                    6'h0D: if (LRU != 0) begin lr_en <= wd[0]; lr_thr <= wd[3:1]; end
                    6'h0E: if (LRU != 0) uniq <= (wd > 99) ? 7'd99 : wd[6:0];
                    default: ;
                endcase
            end
            // sticky status: set has priority over the W1C clear in the same cycle
            status <= ((wr && awaddr[7:2] == 6'h02) ? (status & ~wd[5:0]) : status)
                      | {2'b00, err_set} | set_cfg;
            if (frame_done) frames <= frames + 32'd1;
            if (rvalid && rready) rvalid <= 1'b0;
            if (arvalid && !rvalid) begin
                rvalid <= 1'b1;
                case (araddr[7:2])
                    6'h00: rdata <= 32'h5347_4D01;
                    6'h01: rdata <= {31'd0, enable};
                    6'h02: rdata <= {26'd0, status};
                    6'h03: rdata <= {21'd0, width};
                    6'h04: rdata <= {20'd0, height};
                    6'h05: rdata <= {26'd0, p1};
                    6'h06: rdata <= {26'd0, p2};
                    6'h07: rdata <= D;
                    6'h08: rdata <= {31'd0, median_en};
                    6'h09: rdata <= {31'd0, inval_en};
                    6'h0A: rdata <= frames;
                    6'h0B: rdata <= last_cycles;
                    6'h0C: rdata <= PATHS;
                    6'h0D: rdata <= {28'd0, lr_thr, lr_en};
                    6'h0E: rdata <= {25'd0, uniq};
                    6'h0F: rdata <= {30'd0, SUBPIX[0], LRU[0]};   // FEATURES (read-only)
                    default: rdata <= 32'd0;
                endcase
            end
        end
    end
endmodule
