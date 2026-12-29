// G1 (formal): CSI-2 header ECC is SEC-DED for every header.
// Free inputs: any 24-bit header h, any two distinct positions a, b < 30 in the
// transmitted 30 bits {ECC[5:0], h[23:0]}.  The transmitter's ECC is computed
// here independently (P0..P5 equations, as in the specification).
//   no error      -> status 0 and hc == h
//   1 bit (a)     -> status 1 and hc == h   (corrected, whether a data or an ECC bit)
//   2 bits (a, b) -> status 2               (detected)
// Combinational: the solver proves the assertions for all 2^24 x 30 x 29 inputs.
// v2.6: this is the default mode, vcx_en = 0.  The received ECC byte bits [7:6] (vx) are free
// inputs, so the proof also shows they are ignored; for any received header (r[23:0]) the two
// syndromes the VCX mode adds (0x3D, 0x3E; syndrome = r[29:24]) stay uncorrectable, as before v2.6.
module csi2_ecc_props (
    input logic [1:0]  vx,
    input logic [29:0] r,
    input logic [23:0] h,
    input logic [4:0]  a,
    input logic [4:0]  b
);
    logic [5:0] e;
    always_comb begin
        e[0] = h[0]^h[1]^h[2]^h[4]^h[5]^h[7]^h[10]^h[11]^h[13]^h[16]^h[20]^h[21]^h[22]^h[23];
        e[1] = h[0]^h[1]^h[3]^h[4]^h[6]^h[8]^h[10]^h[12]^h[14]^h[17]^h[20]^h[21]^h[22]^h[23];
        e[2] = h[0]^h[2]^h[3]^h[5]^h[6]^h[9]^h[11]^h[12]^h[15]^h[18]^h[20]^h[21]^h[22];
        e[3] = h[1]^h[2]^h[3]^h[7]^h[8]^h[9]^h[13]^h[14]^h[15]^h[19]^h[20]^h[21]^h[23];
        e[4] = h[4]^h[5]^h[6]^h[7]^h[8]^h[9]^h[16]^h[17]^h[18]^h[19]^h[20]^h[22]^h[23];
        e[5] = h[10]^h[11]^h[12]^h[13]^h[14]^h[15]^h[16]^h[17]^h[18]^h[19]^h[21]^h[22]^h[23];
    end
    logic [29:0] w0, w1, w2;
    assign w0 = {e, h};
    assign w1 = w0 ^ (30'd1 << a);
    assign w2 = w1 ^ (30'd1 << b);

    logic [5:0]  c0, c1, c2;
    logic [1:0]  s0, s1, s2;
    logic [23:0] h0, h1, h2;
    logic [1:0]  x0, x1, x2;
    csi2_ecc u0 (.h(w0[23:0]), .e(w0[29:24]), .vcx_en(1'b0), .vx(vx), .ecc_calc(c0), .status(s0), .hc(h0), .vxc(x0));
    csi2_ecc u1 (.h(w1[23:0]), .e(w1[29:24]), .vcx_en(1'b0), .vx(vx), .ecc_calc(c1), .status(s1), .hc(h1), .vxc(x1));
    csi2_ecc u2 (.h(w2[23:0]), .e(w2[29:24]), .vcx_en(1'b0), .vx(vx), .ecc_calc(c2), .status(s2), .hc(h2), .vxc(x2));
    // corrector alone, any received header with any syndrome
    logic [1:0]  sr, xr;
    logic [23:0] hr;
    csi2_ecc_cor ur (.h(r[23:0]), .s(r[29:24]), .vcx_en(1'b0), .vx(vx), .status(sr), .hc(hr), .vxc(xr));

    always_comb begin
        assert (x0 == 2'd0 && x1 == 2'd0 && x2 == 2'd0 && xr == 2'd0);
        if (r[29:24] == 6'h3D || r[29:24] == 6'h3E) assert (sr == 2'd2 && hr == r[23:0]);
        assume (a < 5'd30);
        assume (b < 5'd30);
        assume (a != b);
        assert (c0 == e);
        assert (s0 == 2'd0 && h0 == h);
        assert (s1 == 2'd1 && h1 == h);
        assert (s2 == 2'd2);
    end
endmodule
