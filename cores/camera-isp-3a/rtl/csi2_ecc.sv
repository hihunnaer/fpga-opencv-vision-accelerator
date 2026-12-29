// CSI-2 v1.x packet header ECC (Hamming SEC-DED over 24 bits), combinational.
//   h[7:0] = DI, h[15:8] = WC LSB, h[23:16] = WC MSB, e = received ECC[5:0]
//   P0..P5 as in the CSI-2 specification; identical to the independent open
//   implementation gatecat/CSI2Rx (formerly daveshah1/CSI2Rx),
//   vhdl_rx/mipi-csi-rx/csi_rx_hdr_ecc.vhd @ 582f870d (docs/csi2.md).
//   status: 0 = no error, 1 = single-bit error corrected (data or ECC bit),
//           2 = uncorrectable (two or more bits)
// Proven in formal/csi2_ecc.sby: every 1-bit error in the 30 transmitted bits
// is corrected and every 2-bit error is detected, for every header.
//
// vcx_en = 1 (v2.6): virtual channel extension, 26-bit header {vx, h}; vx = ECC
// byte bits [7:6] = D25:D24 = VC[3:2].
// *** UNVERIFIED WIRE FORMAT ***  The ECC columns of D24 / D25 are INFERRED, not
// taken from the CSI-2 specification or any public source: D24 = 0x3D, D25 = 0x3E.
// The v1.x code uses 24 of the 26 six-bit columns of weight 3 / 5, so these two
// are the only ones left; which bit gets which is a guess (it continues D20..D23).
// If the real assignment is the other way round, VCX 0 and 3 still work and
// every error-free VCX 1 / 2 header is uncorrectable, i.e. dropped and counted in
// ECC_BAD (proven in formal/csi2_ecc_vcx.sby; with an additional bit error such a
// header could be miscorrected).  docs/csi2.md, "VCX".
// vcx_en = 0: vx is ignored and the behaviour is the 24-bit code above.
module csi2_ecc (
    input  logic [23:0] h,
    input  logic [5:0]  e,
    input  logic        vcx_en,
    input  logic [1:0]  vx,
    output logic [5:0]  ecc_calc,
    output logic [1:0]  status,
    output logic [23:0] hc,
    output logic [1:0]  vxc             // corrected VCX (0 when vcx_en = 0)
);
    logic [5:0] s;
    csi2_ecc_syn u_syn (.h(h), .e(e), .vcx_en(vcx_en), .vx(vx), .ecc_calc(ecc_calc), .s(s));
    csi2_ecc_cor u_cor (.h(h), .s(s), .vcx_en(vcx_en), .vx(vx), .status(status), .hc(hc), .vxc(vxc));
endmodule

// syndrome: s = ECC(h) ^ e (the packet handler registers it between the two halves)
/* verilator lint_off DECLFILENAME */
module csi2_ecc_syn (
    input  logic [23:0] h,
    input  logic [5:0]  e,
    input  logic        vcx_en,
    input  logic [1:0]  vx,
    output logic [5:0]  ecc_calc,
    output logic [5:0]  s
);
    // D24 = 0x3D (P0, P2..P5), D25 = 0x3E (P1..P5): inferred, UNVERIFIED (see the header)
    logic x24, x25, x2;
    assign x24 = vcx_en & vx[0];
    assign x25 = vcx_en & vx[1];
    assign x2  = x24 ^ x25;
    assign ecc_calc[0] = h[0]^h[1]^h[2]^h[4]^h[5]^h[7]^h[10]^h[11]^h[13]^h[16]^h[20]^h[21]^h[22]^h[23]^x24;
    assign ecc_calc[1] = h[0]^h[1]^h[3]^h[4]^h[6]^h[8]^h[10]^h[12]^h[14]^h[17]^h[20]^h[21]^h[22]^h[23]^x25;
    assign ecc_calc[2] = h[0]^h[2]^h[3]^h[5]^h[6]^h[9]^h[11]^h[12]^h[15]^h[18]^h[20]^h[21]^h[22]^x2;
    assign ecc_calc[3] = h[1]^h[2]^h[3]^h[7]^h[8]^h[9]^h[13]^h[14]^h[15]^h[19]^h[20]^h[21]^h[23]^x2;
    assign ecc_calc[4] = h[4]^h[5]^h[6]^h[7]^h[8]^h[9]^h[16]^h[17]^h[18]^h[19]^h[20]^h[22]^h[23]^x2;
    assign ecc_calc[5] = h[10]^h[11]^h[12]^h[13]^h[14]^h[15]^h[16]^h[17]^h[18]^h[19]^h[21]^h[22]^h[23]^x2;
    assign s = ecc_calc ^ e;
endmodule

// corrector: a syndrome equal to the column of data bit i flips bit i; a single-bit syndrome is
// an error in an ECC bit (data intact); anything else is uncorrectable
module csi2_ecc_cor (
    input  logic [23:0] h,
    input  logic [5:0]  s,
    input  logic        vcx_en,
    input  logic [1:0]  vx,
    output logic [1:0]  status,
    output logic [23:0] hc,
    output logic [1:0]  vxc
);
    logic [1:0] hitx;                    // error in D24 / D25 (vcx_en only; else uncorrectable)
    assign hitx = {vcx_en && (s == 6'h3E), vcx_en && (s == 6'h3D)};
    assign vxc  = (vx & {2{vcx_en}}) ^ hitx;
    logic [23:0] hit;
    integer i;
    function automatic [5:0] col_of(input integer k);
        logic [23:0] one;
        one = 24'd1 << k;
        col_of[0] = one[0]^one[1]^one[2]^one[4]^one[5]^one[7]^one[10]^one[11]^one[13]^one[16]^one[20]^one[21]^one[22]^one[23];
        col_of[1] = one[0]^one[1]^one[3]^one[4]^one[6]^one[8]^one[10]^one[12]^one[14]^one[17]^one[20]^one[21]^one[22]^one[23];
        col_of[2] = one[0]^one[2]^one[3]^one[5]^one[6]^one[9]^one[11]^one[12]^one[15]^one[18]^one[20]^one[21]^one[22];
        col_of[3] = one[1]^one[2]^one[3]^one[7]^one[8]^one[9]^one[13]^one[14]^one[15]^one[19]^one[20]^one[21]^one[23];
        col_of[4] = one[4]^one[5]^one[6]^one[7]^one[8]^one[9]^one[16]^one[17]^one[18]^one[19]^one[20]^one[22]^one[23];
        col_of[5] = one[10]^one[11]^one[12]^one[13]^one[14]^one[15]^one[16]^one[17]^one[18]^one[19]^one[21]^one[22]^one[23];
    endfunction
    always_comb begin
        for (i = 0; i < 24; i = i + 1) hit[i] = (s == col_of(i));
        hc = h ^ hit;
        if (s == 6'd0)
            status = 2'd0;
        else if ((|hit) || (|hitx) || (s == 6'd1) || (s == 6'd2) || (s == 6'd4) || (s == 6'd8) || (s == 6'd16) || (s == 6'd32))
            status = 2'd1;
        else
            status = 2'd2;
    end
endmodule
/* verilator lint_on DECLFILENAME */
