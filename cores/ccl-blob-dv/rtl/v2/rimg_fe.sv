// rimg_fe: range-image front end (docs/spec_v2.md 3-5); bit-exact model golden/rimg_model.py fe_frame().
//
// Input: transposed range image as AXI4-Stream video: one stream row = one azimuth column of RINGS beats
// (ring 0 first, TLAST on ring RINGS-1), TUSER = SOF on column 0 ring 0, COLS rows per frame.
// TDATA[15:0] = range (2 mm units, 0 = no return), TDATA[23:16] = intensity (unused).
// Framing is taken from internal counters; a TUSER/TLAST that disagrees with them raises err_sof / err_eol
// (sticky STATUS bits) and is otherwise ignored (no resynchronisation; docs/spec_v2.md 3.3).
//
// 10-stage pipeline with one global clock enable ce = !v8 || m_ready (stall pipeline, bubbles kept):
//   S1 ring ROM (cos, sin Q1.15) + azimuth ROM (EBR, registered read)      S2 r*cos, r*sin
//   S3 rho = (r*cos)>>15, z = ((r*sin)>>>15) + H_SENSOR (2 mm units)         S4 rho*TAN_ALPHA, rho*0.2, z*0.2
//   SQ P = z*1024 - rho*T, Q = z*1024 + rho*T, seed test |z| <= Z_TOL, z <= Z_MAX_GND (no ground state used)
//   SC (v2.1) slope / kerb tests against the stored ground pixel and against the pixel decided in this cycle
//   S5 ground segmentation (sequential along the column) -> class; rho_cm, z_cm
//   S6 x/y products; neighbour selection (left = previous ring, up = line buffer, wrap = column-0 buffer)
//   S7 link products min*A, max*B                                           S8 compares -> {obst, ll, lu, lw}
// Ground: seed = first valid ring with |z| <= Z_TOL; then a valid pixel is ground iff, relative to the
// previous ground pixel, d_rho > 0 and |d_z|*1024 <= d_rho*TAN_ALPHA_Q10 (evaluated as
// P <= P_g && Q >= Q_g with P = z*1024 - rho*T, Q = z*1024 + rho*T: exact, |a| <= b <=> a <= b && -a <= b;
// the loop is three parallel compares, timing fix BUG-20) and z <= Z_MAX_GND.
// Link (Bogoslavskyi angle criterion without atan): min(r1,r2)*A > max(r1,r2)*B, A/B in Q2.14 per direction;
// v2.1: the up / wrap A is per ring (rimg_aup_rom, exact inter-beam angle) when CTRL.UP_RING = 1.
module rimg_fe #(
    parameter int RINGS = 32,
    parameter int COLS  = 1024
) (
    input  logic               clk,
    input  logic               rst,
    input  logic               s_valid,
    output logic               s_ready,
    input  logic [23:0]        s_data,
    input  logic               s_sof,
    input  logic               s_eol,
    input  logic               hold00,        // do not accept pixel (0,0) (previous frame still in flight)
    output logic               acc00,         // pixel (0,0) accepted this cycle
    output logic               err_sof,
    output logic               err_eol,
    // frame config (latched by the top in the acc00 cycle)
    input  logic               cfg_wrap_en,
    input  logic signed [15:0] cfg_h,
    input  logic [15:0]        cfg_z_tol,
    input  logic signed [15:0] cfg_z_max,
    input  logic [11:0]        cfg_tan,
    input  logic [15:0]        cfg_al,
    input  logic [15:0]        cfg_bl,
    input  logic [15:0]        cfg_au,
    input  logic [15:0]        cfg_bu,
    input  logic               cfg_up_ring,   // v2.1: up / wrap A per ring from rimg_aup_rom (exact psi)
    input  logic [15:0]        cfg_kerb_h,    // v2.1 kerb step: |d_z| <= KERB_H,
    input  logic [15:0]        cfg_kerb_drho, //   KERB_DRHO_MIN <= d_rho <= KERB_DRHO (2 mm units)
    input  logic [15:0]        cfg_kerb_dmin,
    // to the core
    output logic               m_valid,
    input  logic               m_ready,
    output logic               m_obst,
    output logic               m_ll,
    output logic               m_lu,
    output logic               m_lw,
    output logic [1:0]         m_cls,
    output logic signed [15:0] m_px,
    output logic signed [15:0] m_py,
    output logic signed [15:0] m_pz
);
    localparam int XB = (RINGS > 1) ? $clog2(RINGS) : 1;
    localparam int YB = (COLS > 1) ? $clog2(COLS) : 1;

    logic ce;
    logic v1, v2, v3, v4, vq, v5, v6, v7, v8;
    assign ce = !v8 || m_ready;

    // ------------------------------------------------------------------ input counters
    logic [XB-1:0] ix;
    logic [YB-1:0] iy;
    wire at00 = (ix == '0) && (iy == '0);
    assign s_ready = ce && !(at00 && hold00);
    wire   in_acc  = s_valid && s_ready;
    assign acc00   = in_acc && at00;
    assign err_sof = in_acc && (s_sof != at00);
    assign err_eol = in_acc && (s_eol != (ix == XB'(RINGS - 1)));

    // ------------------------------------------------------------------ ROMs
    logic signed [15:0] rc_c, rc_s, ca1, sa1;
    rimg_ring_rom u_rr (.a(ix), .c(rc_c), .s(rc_s));
    rimg_az_rom   u_ar (.clk(clk), .ce(ce), .a(iy), .c(ca1), .s(sa1));

    // ------------------------------------------------------------------ pipeline registers
    logic [15:0]        r1, r2, r3, r4, r5;
    logic [XB-1:0]      x1, x2, x3, x4, x5;
    logic [YB-1:0]      y1, y2, y3, y4, y5;
    logic [15:0]        cr1;
    logic signed [15:0] sr1;
    logic signed [15:0] ca2, sa2, ca3, sa3, ca4, sa4, ca5, sa5;
    logic [31:0]        pr2;
    logic signed [32:0] ps2;
    logic [15:0]        rho3, rho4;
    logic signed [17:0] z3, z4;
    logic [27:0]        rt4;
    logic [28:0]        rcp4;
    logic signed [31:0] zcp4;
    // SQ stage (between S4 and S5)
    logic [15:0]        rhoq, rq;
    logic [XB-1:0]      xq;
    logic [YB-1:0]      yq;
    logic signed [15:0] caq, saq;
    logic [28:0]        rcpq;
    logic signed [31:0] zcpq;
    logic signed [29:0] pq, qq;
    logic               sokq, zmxq, vldq;
    logic signed [17:0] zq;                      // z of the SQ stage (kerb test, v2.1)
    // SC stage (v2.1 item 1, between SQ and S5): every compare of the ground recurrence for this pixel, against
    // both possible bases -- the stored ground pixel (old) and the pixel being decided in this cycle (new) -- so
    // that the S5 loop is only a 2:1 select on the previous decision (g_upd) plus the AND/OR of the results.
    logic               vc;
    logic [15:0]        rhoc, rc;
    logic [XB-1:0]      xc;
    logic [YB-1:0]      yc;
    logic signed [15:0] cac, sac;
    logic [28:0]        rcpc;
    logic signed [31:0] zcpc;
    logic signed [29:0] pc, qc;
    logic               sokc, vldc;
    logic [16:0]        rloc, rhic;               // kerb bounds of this pixel as a ground candidate
    logic signed [18:0] zloc, zhic;
    logic               slo_c, sln_c, kbo_c, kbn_c;   // slope / kerb-bound tests vs old / new base
    logic               g_upd;                    // the pixel decided in the previous cycle became ground
    logic [1:0]         cls5, cls6, cls7;
    logic [13:0]        rcm5;
    logic signed [15:0] zcm5, zcm6, zcm7, px7, py7;
    logic signed [30:0] pxp6, pyp6;
    // neighbour pairs (S6) and products (S7)
    logic [15:0]        mnl6, mxl6, mnu6, mxu6, mnw6, mxw6;
    logic               okl6, oku6, okw6, okl7, oku7, okw7;
    logic [31:0]        pal7, pbl7, pau7, pbu7, paw7, pbw7;
    // ground state
    logic               g_seed;
    logic [15:0]        g_rho;
    logic signed [29:0] g_p, g_q;
    // kerb step bounds relative to the stored ground pixel (v2.1), precomputed when it is stored so that the
    // loop stays a set of parallel compares: rho in [g_rho + KERB_DRHO_MIN, g_rho + KERB_DRHO], z in [z_g -/+ KERB_H]
    logic [16:0]        g_rlo, g_rhi;
    logic signed [18:0] g_zlo, g_zhi;
    logic               g_kerb;                  // the stored ground pixel was accepted by the kerb rule alone
    // neighbour state
    logic [15:0]        lft_r;
    logic               lft_o;
    logic [16:0]        lbuf [0:RINGS-1];
    logic [16:0]        r0buf [0:RINGS-1];
    // per-ring up / wrap A (v2.1): combinational case ROM on the S5 ring index, registered in S6
    logic [15:0]        aup5, au6;
    rimg_aup_rom u_au (.a(x5), .q(aup5));

    // SQ: everything of the ground test that does not depend on the previous ground pixel
    wire signed [29:0]  zk4     = {{2{z4[17]}}, z4, 10'd0};
    wire signed [29:0]  rts4    = $signed({2'b00, rt4});
    wire [17:0]         az4     = z4[17] ? 18'(-z4) : 18'(z4);
    // SC: the ground tests of the SQ pixel against the stored ground pixel (old base, valid if the pixel now in SC
    // does not become ground) and against the SC pixel (new base, valid if it does); pure compares of registers
    wire                slo_q   = (rhoq > g_rho) && (pq <= g_p) && (qq >= g_q) && zmxq;
    wire                sln_q   = (rhoq > rhoc) && (pq <= pc) && (qq >= qc) && zmxq;
    wire                kbo_q   = (rhoq > g_rho) && ({1'b0, rhoq} >= g_rlo) && ({1'b0, rhoq} <= g_rhi)
                                  && (19'(zq) >= g_zlo) && (19'(zq) <= g_zhi) && zmxq;
    wire                kbn_q   = (rhoq > rhoc) && ({1'b0, rhoq} >= rloc) && ({1'b0, rhoq} <= rhic)
                                  && (19'(zq) >= zloc) && (19'(zq) <= zhic) && zmxq;
    // S5 ground decision (loop: select the precomputed tests by the previous decision)
    wire                seededq = (xc != '0) && g_seed;     // column start: no seed yet
    wire                slope5  = g_upd ? sln_c : slo_c;
    wire                kerb5   = !g_kerb && (g_upd ? kbn_c : kbo_c);
    wire                chain5  = slope5 || kerb5;
    wire                gnd5    = vldc && (seededq ? chain5 : sokc);
    wire [1:0]          cls5_nx = !vldc ? 2'd0 : gnd5 ? 2'd1 : 2'd2;

    // S6 neighbours (cls5 / r5 / x5 / y5 are the S5 output registers)
    wire                o5    = (cls5 == 2'd2);
    wire [16:0]         up5   = lbuf[x5];
    wire [16:0]         w05   = r0buf[x5];
    function automatic [15:0] mn16(input [15:0] a, input [15:0] b); mn16 = (a < b) ? a : b; endfunction
    function automatic [15:0] mx16(input [15:0] a, input [15:0] b); mx16 = (a < b) ? b : a; endfunction

    always_ff @(posedge clk) begin
        if (rst) begin
            ix <= '0; iy <= '0;
            // every pipeline valid bit, incl. vq of the SQ stage (BUG-21: vq was missing, a reset with pixels
            // in flight leaked one stale pixel into the core and misaligned every later frame)
            v1 <= 1'b0; v2 <= 1'b0; v3 <= 1'b0; v4 <= 1'b0; vq <= 1'b0; vc <= 1'b0; v5 <= 1'b0; v6 <= 1'b0; v7 <= 1'b0;
            v8 <= 1'b0;
            g_seed <= 1'b0; g_rho <= '0; g_p <= '0; g_q <= '0; lft_r <= '0; lft_o <= 1'b0;
            g_rlo <= '0; g_rhi <= '0; g_zlo <= '0; g_zhi <= '0; g_kerb <= 1'b0; g_upd <= 1'b0;
        end else if (ce) begin
            v1 <= in_acc; v2 <= v1; v3 <= v2; v4 <= v3; vq <= v4; vc <= vq; v5 <= vc; v6 <= v5; v7 <= v6; v8 <= v7;
            g_upd <= vc && gnd5;
            if (in_acc) begin
                if (ix == XB'(RINGS - 1)) begin
                    ix <= '0;
                    iy <= (iy == YB'(COLS - 1)) ? '0 : iy + 1'b1;
                end else ix <= ix + 1'b1;
            end
            if (vc) begin
                g_seed <= gnd5 || seededq;
                if (gnd5) begin g_rho <= rhoc; g_p <= pc; g_q <= qc; end
                if (gnd5) begin
                    g_rlo  <= rloc; g_rhi <= rhic; g_zlo <= zloc; g_zhi <= zhic;
                    g_kerb <= seededq && !slope5;      // accepted by the kerb rule alone
                end
            end
            if (v5) begin lft_r <= r5; lft_o <= o5; end
        end
    end

    // datapath registers (no reset needed: qualified by v*)
    always_ff @(posedge clk) begin
        if (ce) begin
            // S1
            r1 <= s_data[15:0]; x1 <= ix; y1 <= iy; cr1 <= rc_c; sr1 <= rc_s;
            // S2
            pr2 <= r1 * cr1;
            ps2 <= $signed({1'b0, r1}) * sr1;
            r2 <= r1; x2 <= x1; y2 <= y1; ca2 <= ca1; sa2 <= sa1;
            // S3
            rho3 <= pr2[30:15];
            z3   <= 18'(ps2 >>> 15) + 18'(cfg_h);
            r3 <= r2; x3 <= x2; y3 <= y2; ca3 <= ca2; sa3 <= sa2;
            // S4
            rt4  <= rho3 * cfg_tan;
            rcp4 <= rho3 * 13'd6554;
            zcp4 <= z3 * $signed(14'sd6554);
            rho4 <= rho3; z4 <= z3; r4 <= r3; x4 <= x3; y4 <= y3; ca4 <= ca3; sa4 <= sa3;
            // SQ
            pq <= zk4 - rts4; qq <= zk4 + rts4;
            sokq <= (az4 <= {2'b0, cfg_z_tol});
            zmxq <= (z4 <= 18'(cfg_z_max));
            vldq <= (r4 != '0);
            zq   <= z4;
            rhoq <= rho4; rq <= r4; xq <= x4; yq <= y4; caq <= ca4; saq <= sa4; rcpq <= rcp4; zcpq <= zcp4;
            // SC
            slo_c <= slo_q; sln_c <= sln_q; kbo_c <= kbo_q; kbn_c <= kbn_q;
            rloc <= {1'b0, rhoq} + {1'b0, cfg_kerb_dmin};
            rhic <= {1'b0, rhoq} + {1'b0, cfg_kerb_drho};
            zloc <= 19'(zq) - $signed({3'b000, cfg_kerb_h});
            zhic <= 19'(zq) + $signed({3'b000, cfg_kerb_h});
            pc <= pq; qc <= qq; sokc <= sokq; vldc <= vldq;
            rhoc <= rhoq; rc <= rq; xc <= xq; yc <= yq; cac <= caq; sac <= saq; rcpc <= rcpq; zcpc <= zcpq;
            // S5
            cls5 <= cls5_nx;
            rcm5 <= rcpc[28:15];
            zcm5 <= 16'(zcpc >>> 15);
            r5 <= rc; x5 <= xc; y5 <= yc; ca5 <= cac; sa5 <= sac;
            // S6
            pxp6 <= $signed({1'b0, rcm5}) * ca5;
            pyp6 <= $signed({1'b0, rcm5}) * sa5;
            zcm6 <= zcm5; cls6 <= cls5;
            mnl6 <= mn16(r5, lft_r); mxl6 <= mx16(r5, lft_r);
            mnu6 <= mn16(r5, up5[15:0]); mxu6 <= mx16(r5, up5[15:0]);
            mnw6 <= mn16(r5, w05[15:0]); mxw6 <= mx16(r5, w05[15:0]);
            au6  <= cfg_up_ring ? aup5 : cfg_au;     // A of the up / wrap test for this ring
            okl6 <= o5 && (x5 != '0) && lft_o;
            oku6 <= o5 && (y5 != '0) && up5[16];
            okw6 <= o5 && cfg_wrap_en && (COLS > 1) && (y5 == YB'(COLS - 1)) && w05[16];
            if (v5) begin
                lbuf[x5] <= {o5, r5};
                if (y5 == '0) r0buf[x5] <= {o5, r5};
            end
            // S7
            pal7 <= mnl6 * cfg_al; pbl7 <= mxl6 * cfg_bl;
            pau7 <= mnu6 * au6; pbu7 <= mxu6 * cfg_bu;
            paw7 <= mnw6 * au6; pbw7 <= mxw6 * cfg_bu;
            okl7 <= okl6; oku7 <= oku6; okw7 <= okw6;
            px7 <= 16'(pxp6 >>> 15); py7 <= 16'(pyp6 >>> 15); zcm7 <= zcm6; cls7 <= cls6;
            // S8
            m_cls  <= cls7;
            m_obst <= (cls7 == 2'd2);
            m_ll   <= okl7 && (pal7 > pbl7);
            m_lu   <= oku7 && (pau7 > pbu7);
            m_lw   <= okw7 && (paw7 > pbw7);
            m_px <= px7; m_py <= py7; m_pz <= zcm7;
        end
    end
    assign m_valid = v8;
    wire unused_ok = &{1'b0, s_data[23:16], pr2[31], pr2[14:0], ps2[32], rcpc[14:0]};
endmodule
