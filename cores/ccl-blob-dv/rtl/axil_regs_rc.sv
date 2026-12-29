// AXI4-Lite register bank of ccl_top_rc (32-bit), register map in docs/spec_rc.md 1.2.
// Copy of rtl/axil_regs.sv (v1, unchanged) with: BLOB_COUNT 32 bit, LABELS_USED = peak live labels,
// new RO register ALLOCS (0x34, label allocations of the last frame), VERSION 0x43434C02.
// One outstanding transaction per channel; AW and W may arrive in any order.
module axil_regs_rc (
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
    output logic [7:0]  reg_thresh,
    output logic        reg_polarity,
    output logic        reg_mask_mode,
    output logic        reg_morph_en,
    output logic [20:0] reg_min_area,
    output logic [15:0] reg_width,
    output logic [15:0] reg_height,
    // status inputs
    input  logic        frame_done,
    input  logic [31:0] st_blob_count,
    input  logic [15:0] st_peak_live,
    input  logic [31:0] st_allocs,
    input  logic [31:0] st_stall_cycles,
    input  logic        st_overflow,
    input  logic        framing_err_pulse
);
    localparam logic [31:0] VERSION = 32'h43434C02;
    logic [31:0] r_blob, r_allocs;
    logic [15:0] r_labels;
    logic [31:0] r_stall, r_frames;
    logic        s_framing, s_ovf;

    // write channel
    logic       aw_hold, w_hold;
    logic [7:0] aw_addr;
    logic [31:0] w_data;
    logic [3:0] w_strb;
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

    wire [31:0] wm_thresh = wmask({24'd0, reg_thresh}, wd, ws);
    wire [31:0] wm_area   = wmask({11'd0, reg_min_area}, wd, ws);
    wire [31:0] wm_width  = wmask({16'd0, reg_width}, wd, ws);
    wire [31:0] wm_height = wmask({16'd0, reg_height}, wd, ws);
    wire unused_ok = &{1'b0, s_axil_araddr[1:0], wa[1:0], wm_thresh[31:8], wm_area[31:21],
                       wm_width[31:16], wm_height[31:16]};

    always_ff @(posedge clk) begin
        if (rst) begin
            aw_hold <= 1'b0; w_hold <= 1'b0; aw_addr <= '0; w_data <= '0; w_strb <= '0;
            s_axil_bvalid <= 1'b0;
            reg_thresh <= 8'd127; reg_polarity <= 1'b0; reg_mask_mode <= 1'b0; reg_morph_en <= 1'b0;
            reg_min_area <= '0; reg_width <= 16'd64; reg_height <= 16'd64;
            r_blob <= '0; r_allocs <= '0; r_labels <= '0; r_stall <= '0; r_frames <= '0; s_framing <= 1'b0; s_ovf <= 1'b0;
        end else begin
            if (s_axil_bvalid && s_axil_bready) s_axil_bvalid <= 1'b0;
            if (do_write) begin
                aw_hold <= 1'b0; w_hold <= 1'b0; s_axil_bvalid <= 1'b1;
            end else begin
                if (s_axil_awvalid && s_axil_awready) begin aw_hold <= 1'b1; aw_addr <= s_axil_awaddr; end
                if (s_axil_wvalid && s_axil_wready) begin w_hold <= 1'b1; w_data <= s_axil_wdata; w_strb <= s_axil_wstrb; end
            end
            // status capture (before W1C so a same-cycle event is not lost)
            if (frame_done) begin
                r_blob <= st_blob_count; r_labels <= st_peak_live; r_allocs <= st_allocs; r_stall <= st_stall_cycles;
                r_frames <= r_frames + 1'b1;
            end
            if (do_write) begin
                case (wa[7:2])
                    6'h00: reg_thresh    <= wm_thresh[7:0];
                    6'h01: reg_polarity  <= ws[0] ? wd[0] : reg_polarity;
                    6'h02: reg_mask_mode <= ws[0] ? wd[0] : reg_mask_mode;
                    6'h03: reg_morph_en  <= ws[0] ? wd[0] : reg_morph_en;
                    6'h04: reg_min_area  <= wm_area[20:0];
                    6'h05: reg_width     <= wm_width[15:0];
                    6'h06: reg_height    <= wm_height[15:0];
                    default: ;
                endcase
            end
            s_framing <= (s_framing && !(do_write && wa[7:2] == 6'h0B && ws[0] && wd[0])) || framing_err_pulse;
            s_ovf     <= (s_ovf && !(do_write && wa[7:2] == 6'h0B && ws[0] && wd[1])) || (frame_done && st_overflow);
        end
    end

    // read channel
    logic [31:0] rmux;
    always_comb begin
        case (s_axil_araddr[7:2])
            6'h00: rmux = {24'd0, reg_thresh};
            6'h01: rmux = {31'd0, reg_polarity};
            6'h02: rmux = {31'd0, reg_mask_mode};
            6'h03: rmux = {31'd0, reg_morph_en};
            6'h04: rmux = {11'd0, reg_min_area};
            6'h05: rmux = {16'd0, reg_width};
            6'h06: rmux = {16'd0, reg_height};
            6'h07: rmux = r_blob;
            6'h08: rmux = {16'd0, r_labels};
            6'h09: rmux = r_stall;
            6'h0A: rmux = r_frames;
            6'h0B: rmux = {30'd0, s_ovf, s_framing};
            6'h0C: rmux = VERSION;
            6'h0D: rmux = r_allocs;
            default: rmux = 32'd0;   // unmapped -> 0 (hit by the harness --regtest mode)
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
