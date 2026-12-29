// ECP5 D-PHY HS receive front end (v2.0, P&R only - NOT tested on hardware).
// Clock lane (DDR bit clock / 2) -> ECLKSYNCB -> ECLK; CLKDIVF /2 -> SCLK.
// Each data lane: IDDRX2F (1:4 gearing, Q0 = earliest bit), two SCLK words
// combined into one 8-bit deserializer word (bit j = j-th bit received) with a
// strobe every second SCLK (o_ce), which csi2_rx consumes as lane_ce.
// LP mode / hs_active: in a real design the LP receivers are separate LVCMOS
// inputs on the same balls (resistor network, cf. XAPP894 for Zynq-7000);
// here hs_active per lane is an input pin.
// Yosys 0.33 has no IDDRX4B (1:8) model, so the open-tool build uses 1:4 and
// the receiver's byte domain runs at SCLK = 2 x byte rate.
module dphy_rx_ecp5 (
    input  logic       clk_lane,        // HS clock lane (DDR: bit rate / 2)
    input  logic [3:0] d_lane,
    input  logic [3:0] hs_in,
    output logic       sclk,
    output logic [31:0] o_data,
    output logic [3:0] o_hs,
    output logic       o_ce
);
    logic eclk;
    ECLKSYNCB u_es (.ECLKI(clk_lane), .STOP(1'b0), .ECLKO(eclk));
    CLKDIVF #(.DIV("2.0")) u_div (.CLKI(eclk), .RST(1'b0), .ALIGNWD(1'b0), .CDIVX(sclk));

    logic [15:0] q;                      // 4 lanes x 4 bits per SCLK
    genvar g;
    generate
        for (g = 0; g < 4; g = g + 1) begin : ln
            IDDRX2F u_dd (.D(d_lane[g]), .SCLK(sclk), .ECLK(eclk), .RST(1'b0), .ALIGNWD(1'b0),
                          .Q0(q[4*g]), .Q1(q[4*g+1]), .Q2(q[4*g+2]), .Q3(q[4*g+3]));
        end
    endgenerate

    logic        ph;
    logic [15:0] q_prev;
    logic [3:0]  hs_q;
    always_ff @(posedge sclk) begin
        ph     <= ~ph;
        q_prev <= q;
        hs_q   <= hs_in;
        o_ce   <= ph;
        if (ph) begin
            o_data <= {q[15:12], q_prev[15:12], q[11:8], q_prev[11:8], q[7:4], q_prev[7:4], q[3:0], q_prev[3:0]};
            o_hs   <= hs_q;
        end
    end
endmodule
