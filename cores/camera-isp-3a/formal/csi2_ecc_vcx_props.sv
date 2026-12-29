// v2.6 (formal): VCX mode of the CSI-2 header ECC (26-bit header {vx, h}).
// *** The D24 / D25 columns are INFERRED, not from the specification (rtl/csi2_ecc.sv). ***
// This proves the properties of the code as built; it cannot prove that a real
// sensor uses the same column assignment.
//   w = {vx, e, h}: the 32 transmitted header bits in wire order (ECC byte = {vx, e})
//   no error      -> status 0, header and VCX unchanged
//   1 bit (a)     -> status 1, header and VCX corrected
//   2 bits (a, b) -> status 2
//   VCX = 0       -> the ECC equals the v1.x 24-bit ECC (a v1.x header is accepted)
//   a sender with the two columns swapped, no bit error:
//       VCX 0 / 3 -> status 0 (accepted), VCX 1 / 2 -> status 2 (dropped)
module csi2_ecc_vcx_props (
    input logic [23:0] h,
    input logic [1:0]  vx,
    input logic [4:0]  a,
    input logic [4:0]  b
);
    // independent encoder, written per data bit (column form) instead of per parity bit
    function automatic [5:0] col(input integer i);
        case (i)
            0: col = 6'h07;  1: col = 6'h0B;  2: col = 6'h0D;  3: col = 6'h0E;
            4: col = 6'h13;  5: col = 6'h15;  6: col = 6'h16;  7: col = 6'h19;
            8: col = 6'h1A;  9: col = 6'h1C; 10: col = 6'h23; 11: col = 6'h25;
            12: col = 6'h26; 13: col = 6'h29; 14: col = 6'h2A; 15: col = 6'h2C;
            16: col = 6'h31; 17: col = 6'h32; 18: col = 6'h34; 19: col = 6'h38;
            20: col = 6'h1F; 21: col = 6'h2F; 22: col = 6'h37; 23: col = 6'h3B;
            24: col = 6'h3D;
            default: col = 6'h3E;
        endcase
    endfunction
    logic [25:0] d;
    logic [5:0]  e, e24, esw;
    integer i;
    assign d = {vx, h};
    always_comb begin
        e24 = 6'd0;
        for (i = 0; i < 24; i = i + 1) if (d[i]) e24 = e24 ^ col(i);
        e   = e24 ^ (d[24] ? 6'h3D : 6'h00) ^ (d[25] ? 6'h3E : 6'h00);
        esw = e24 ^ (d[24] ? 6'h3E : 6'h00) ^ (d[25] ? 6'h3D : 6'h00);
    end
    logic [31:0] w0, w1, w2;
    assign w0 = {vx, e, h};
    assign w1 = w0 ^ (32'd1 << a);
    assign w2 = w1 ^ (32'd1 << b);

    logic [5:0]  c0, c1, c2, c3;
    logic [1:0]  s0, s1, s2, s3, x0, x1, x2, x3;
    logic [23:0] h0, h1, h2, h3;
    csi2_ecc u0 (.h(w0[23:0]), .e(w0[29:24]), .vcx_en(1'b1), .vx(w0[31:30]), .ecc_calc(c0), .status(s0), .hc(h0), .vxc(x0));
    csi2_ecc u1 (.h(w1[23:0]), .e(w1[29:24]), .vcx_en(1'b1), .vx(w1[31:30]), .ecc_calc(c1), .status(s1), .hc(h1), .vxc(x1));
    csi2_ecc u2 (.h(w2[23:0]), .e(w2[29:24]), .vcx_en(1'b1), .vx(w2[31:30]), .ecc_calc(c2), .status(s2), .hc(h2), .vxc(x2));
    csi2_ecc u3 (.h(h), .e(esw), .vcx_en(1'b1), .vx(vx), .ecc_calc(c3), .status(s3), .hc(h3), .vxc(x3));

    always_comb begin
        assume (a != b);
        assert (c0 == e);
        assert (s0 == 2'd0 && h0 == h && x0 == vx);
        assert (s1 == 2'd1 && h1 == h && x1 == vx);
        assert (s2 == 2'd2);
        if (vx == 2'd0) assert (c0 == e24);
        if (vx[0] == vx[1]) assert (s3 == 2'd0 && h3 == h && x3 == vx);
        else                assert (s3 == 2'd2);
    end
endmodule
