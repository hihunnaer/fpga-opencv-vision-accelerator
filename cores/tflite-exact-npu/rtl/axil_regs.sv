// AXI4-Lite slave: control/status, memory windows, perf counters (docs/spec.md section 7).
// One outstanding write and one outstanding read. Not gated by the core clock enable.
// Memory-window accesses while busy: writes ignored, reads return 0, STATUS.error code 2.
// SOFT_RESET: npu_top registers the core reset (crst <= soft_reset), so the core still holds its
// pre-reset state in the cycle after the soft_reset pulse. AWREADY/WREADY/ARREADY are held low
// in the soft_reset cycle and in that crst cycle, so no AXI transaction accepted after the CTRL
// write's B response can observe the stale state (BUSY, window gating).
module axil_regs (
    input  logic         clk,
    input  logic         rst,
    // AXI4-Lite slave
    input  logic [7:0]   s_axil_awaddr,
    input  logic         s_axil_awvalid,
    output logic         s_axil_awready,
    input  logic [31:0]  s_axil_wdata,
    input  logic [3:0]   s_axil_wstrb,
    input  logic         s_axil_wvalid,
    output logic         s_axil_wready,
    output logic [1:0]   s_axil_bresp,
    output logic         s_axil_bvalid,
    input  logic         s_axil_bready,
    input  logic [7:0]   s_axil_araddr,
    input  logic         s_axil_arvalid,
    output logic         s_axil_arready,
    output logic [31:0]  s_axil_rdata,
    output logic [1:0]   s_axil_rresp,
    output logic         s_axil_rvalid,
    input  logic         s_axil_rready,
    // control to core
    output logic         ctrl_run,
    output logic         soft_reset,
    output logic         oneshot,
    output logic [10:0]  num_layers,     // v2.1: 1..1024
    output logic         irq,
    // status from core
    input  logic         busy,
    input  logic         done_set,
    input  logic         err_set,
    input  logic [3:0]   err_code_in,
    // memory window
    output logic         mem_we,
    output logic         mem_re,
    output logic [2:0]   mem_sel,
    output logic [13:0]  mem_addr,       // v2.2: 14 bits (32 LUT slots x 256 = 8192 table bytes below the EXP tables)
    output logic [127:0] mem_wdata,
    input  logic [127:0] mem_rdata,
    // perf
    input  logic [31:0]  perf_total,
    input  logic [31:0]  perf_mac,
    input  logic [31:0]  perf_wload,
    input  logic [31:0]  perf_ppu,
    input  logic [31:0]  perf_pool,
    input  logic [31:0]  img_count,
    input  logic [511:0] perf_layer
);
    logic        irq_en, done_r, err_r;
    logic [3:0]  err_code;
    logic [31:0] wd1, wd2, wd3;
    logic [95:0] rd_hi;
    logic        rd_pend, rd_adv;
    logic        bvalid_r, rvalid_r;
    logic [31:0] rdata_r;

    logic wr_fire, rd_fire;
    logic busy_err_w, busy_err_r;
    logic sr_hold;        // soft_reset delayed by one cycle = the crst cycle in npu_top
    logic rst_quiet;      // core reset still propagating: accept no new AW/W/AR
    always_comb begin
        rst_quiet      = soft_reset || sr_hold;
        wr_fire        = s_axil_awvalid && s_axil_wvalid && !bvalid_r && !rst_quiet;
        rd_fire        = s_axil_arvalid && !rvalid_r && !rd_pend && !rst_quiet;
        s_axil_awready = wr_fire;
        s_axil_wready  = wr_fire;
        s_axil_arready = rd_fire;
        s_axil_bvalid  = bvalid_r;
        s_axil_bresp   = 2'b00;
        s_axil_rvalid  = rvalid_r;
        s_axil_rresp   = 2'b00;
        s_axil_rdata   = rdata_r;
        irq            = done_r && irq_en;
        mem_we         = wr_fire && (s_axil_awaddr == 8'h18) && !busy;
        mem_wdata      = {wd3, wd2, wd1, s_axil_wdata};
        // v2.0: the per-layer cycle RAM (MEM_SEL 6, read only) may be read while busy, like PERF_LAYER[0..15]
        mem_re         = rd_fire && (s_axil_araddr == 8'h28) && (!busy || mem_sel == 3'd6);
        busy_err_w     = wr_fire && (s_axil_awaddr == 8'h18) && busy;
        busy_err_r     = rd_fire && (s_axil_araddr == 8'h28) && busy && (mem_sel != 3'd6);
    end

    logic [31:0] rmux;
    always_comb begin
        rmux = 32'd0;
        case (s_axil_araddr)
            8'h00: rmux = {28'd0, oneshot, irq_en, soft_reset, ctrl_run};
            8'h04: rmux = {20'd0, err_code, 5'd0, err_r, done_r, busy};
            8'h08: rmux = {31'd0, irq};
            8'h0C: rmux = {21'd0, num_layers};
            8'h10: rmux = {29'd0, mem_sel};
            8'h14: rmux = {18'd0, mem_addr};
            8'h2C: rmux = rd_hi[31:0];
            8'h30: rmux = rd_hi[63:32];
            8'h34: rmux = rd_hi[95:64];
            8'h40: rmux = perf_total;
            8'h44: rmux = perf_mac;
            8'h48: rmux = perf_wload;
            8'h4C: rmux = perf_ppu;
            8'h50: rmux = perf_pool;
            8'h54: rmux = img_count;
            default: begin
                if (s_axil_araddr[7:6] == 2'b10) rmux = perf_layer[s_axil_araddr[5:2]*32 +: 32];
            end
        endcase
    end

    always_ff @(posedge clk) begin
        if (rst) begin
            ctrl_run <= 1'b0; soft_reset <= 1'b0; oneshot <= 1'b0; irq_en <= 1'b0;
            num_layers <= 11'd1; mem_sel <= 3'd0; mem_addr <= 14'd0;
            wd1 <= 32'd0; wd2 <= 32'd0; wd3 <= 32'd0; rd_hi <= 96'd0;
            done_r <= 1'b0; err_r <= 1'b0; err_code <= 4'd0;
            bvalid_r <= 1'b0; rvalid_r <= 1'b0; rd_pend <= 1'b0; rd_adv <= 1'b0; rdata_r <= 32'd0;
            sr_hold <= 1'b0;
        end else begin
            sr_hold    <= soft_reset;
            soft_reset <= 1'b0;
            oneshot    <= 1'b0;
            // ---------------- write channel
            if (bvalid_r && s_axil_bready) bvalid_r <= 1'b0;
            if (wr_fire) begin
                bvalid_r <= 1'b1;
                case (s_axil_awaddr)
                    8'h00: begin
                        ctrl_run   <= s_axil_wdata[0];
                        soft_reset <= s_axil_wdata[1];
                        irq_en     <= s_axil_wdata[2];
                        // SOFT_RESET takes precedence: ONESHOT in the same write is ignored
                        // (spec section 7); the pulse would hit the FSM before crst resets it.
                        oneshot    <= s_axil_wdata[3] && !s_axil_wdata[1];
                    end
                    8'h04: begin
                        if (s_axil_wdata[1]) done_r <= 1'b0;
                        if (s_axil_wdata[2]) err_r  <= 1'b0;
                    end
                    8'h0C: num_layers <= s_axil_wdata[10:0];
                    8'h10: mem_sel  <= s_axil_wdata[2:0];
                    8'h14: mem_addr <= s_axil_wdata[13:0];
                    8'h18: if (!busy) mem_addr <= mem_addr + 14'd1;
                    8'h1C: wd1 <= s_axil_wdata;
                    8'h20: wd2 <= s_axil_wdata;
                    8'h24: wd3 <= s_axil_wdata;
                    default: ;
                endcase
            end
            // ---------------- read channel
            if (rvalid_r && s_axil_rready) rvalid_r <= 1'b0;
            if (rd_fire) begin
                if (mem_re) begin
                    rd_pend <= 1'b1;
                    rd_adv  <= !busy;
                end else begin
                    rvalid_r <= 1'b1;
                    rdata_r  <= (s_axil_araddr == 8'h28) ? 32'd0 : rmux;
                end
            end
            if (rd_pend) begin
                rd_pend  <= 1'b0;
                rvalid_r <= 1'b1;
                rdata_r  <= mem_rdata[31:0];
                rd_hi    <= mem_rdata[127:32];
                if (rd_adv) mem_addr <= mem_addr + 14'd1;  // (MEM_SEL 6 while busy: MEM_ADDR does not advance)
            end
            // ---------------- status
            if (done_set) done_r <= 1'b1;
            if (err_set) begin err_r <= 1'b1; err_code <= err_code_in; end
            if (busy_err_w || busy_err_r) begin err_r <= 1'b1; err_code <= 4'd2; end
        end
    end

    // wstrb is accepted but ignored (32-bit registers are written as a whole)
    logic unused_ok;
    assign unused_ok = ^s_axil_wstrb;
endmodule
