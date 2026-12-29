// iCE40 UP5K (SG48) top of the VGA60 blob-overlay demo (docs/spec_rc.md 7). Board assumptions (iCEBreaker-like):
// 12 MHz oscillator, active-low user button, VGA on a 12-bit RGB PMOD. One clock domain: SB_PLL40_PAD makes the
// pixel clock 12 MHz * 67 / 32 = 25.125 MHz (VGA nominal 25.175 MHz, -0.2 %, within monitor tolerance); the CCL
// core runs on the same clock (its Fmax on UP5K is ~26 MHz, so a faster core clock is not available).
// Without SYNTHESIS (Verilator lint / simulation) the PLL is bypassed: clk_12m is used as the pixel clock.
module ice40_vga_top (
    input  logic       clk_12m,
    input  logic       btn_n,        // reset, active low
    input  logic [1:0] sw,           // pattern select (internal pull-ups on the board)
    output logic       vga_hs,
    output logic       vga_vs,
    output logic [3:0] vga_r,
    output logic [3:0] vga_g,
    output logic [3:0] vga_b,
    output logic       led_drop_n,   // red LED: a frame was dropped (pixel FIFO overflow) since reset
    output logic       led_late_n    // green LED: an overlay was late since reset
);
    logic clk, pll_lock;
`ifdef SYNTHESIS
    SB_PLL40_PAD #(
        .FEEDBACK_PATH("SIMPLE"), .DIVR(4'b0000), .DIVF(7'b1000010), .DIVQ(3'b101), .FILTER_RANGE(3'b001)
    ) u_pll (
        .PACKAGEPIN(clk_12m), .PLLOUTGLOBAL(clk), .LOCK(pll_lock), .RESETB(1'b1), .BYPASS(1'b0),
        .PLLOUTCORE(), .EXTFEEDBACK(1'b0), .DYNAMICDELAY(8'd0), .LATCHINPUTVALUE(1'b0), .SDI(1'b0), .SCLK(1'b0),
        .SDO());
`else
    assign clk = clk_12m;
    assign pll_lock = 1'b1;
`endif
    // synchronous reset: iCE40 flip-flops power up at 0, so reset is held until three clean cycles with the PLL
    // locked and the button released have been shifted in
    logic [2:0] rdy_sh;
    always_ff @(posedge clk) rdy_sh <= {rdy_sh[1:0], pll_lock && btn_n};
    wire rst = !(&rdy_sh);

    logic [15:0] st_drop, st_skip, st_late, st_box_drop, st_markers, st_ferr, m_lsm;
    logic        m_push, m_fg, m_fed, m_rv, m_rl, m_fd;
    logic [31:0] m_rd, m_stall;
    logic [12:0] m_fpk;
    ice40_vga_core u_core (
        .clk(clk), .rst(rst), .sel(sw), .dbg_hold(2'b00), .vga_hs(vga_hs), .vga_vs(vga_vs), .vga_r(vga_r), .vga_g(vga_g),
        .vga_b(vga_b), .mon_push(m_push), .mon_fg(m_fg), .mon_frame_fed(m_fed), .mon_rv(m_rv), .mon_rd(m_rd),
        .mon_rl(m_rl), .mon_frame_done(m_fd), .mon_stall(m_stall), .mon_line_stall_max(m_lsm),
        .mon_fifo_peak(m_fpk), .st_drop(st_drop), .st_skip(st_skip), .st_late(st_late),
        .st_box_drop(st_box_drop), .st_markers(st_markers), .st_ferr(st_ferr));
    // monitors are for simulation only (removed by synthesis)
    wire unused_ok = &{1'b0, m_push, m_fg, m_fed, m_rv, m_rd, m_rl, m_fd, m_stall, m_lsm, m_fpk, st_box_drop,
                       st_markers, st_ferr};
    always_ff @(posedge clk) begin
        led_drop_n <= !((st_drop != 16'd0) || (st_skip != 16'd0));
        led_late_n <= !(st_late != 16'd0);
    end
endmodule
