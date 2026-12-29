// CSI-2 packet handler (byte clock domain), one packet per HS burst.
// Input: 4-byte words from csi2_merge (i_n valid bytes, i_eob on the last word
// of a burst).  The first word of a burst is the packet header
// {ECC, WC MSB, WC LSB, DI}.
//   stage 1: register the word and its ECC syndrome
//   stage 1b: register the ECC result; classification (combinational)
//   stage 2: state machine on the registered word and decode results
// Behaviour (== golden/csi2.py rx_reference, docs/design-decisions.md section 12):
//   ECC uncorrectable -> ev_ecc_bad, burst ignored; corrected -> ev_ecc_corr
//   accepted header -> ev_pkt; VC != cfg -> ev_vc_skip, ignored
//   FS -> o_fs (frame number = WC), line counter cleared
//   FE -> ev_frame; line count != cfg height -> ev_line_err
//   LS / LE / other short packets (DT <= 0x0F) -> ignored
//   long packet, DT == cfg: WC != expected -> ev_wc_err, ignored; else the
//     payload is streamed out (p_*) and the CRC checked (ev_crc_err, pixels are
//     not recalled); a burst ending before WC + 2 bytes -> ev_trunc; either way
//     o_line_end (with o_trunc) after the last payload byte
//   embedded data (DT 0x12, any WC, v2.1) -> ev_emb; payload on e_valid (never
//     to the unpacker, not a line); CRC checked like a pixel line (ev_crc_err /
//     ev_trunc); o_emb_start (with o_emb_wc) at the header, o_emb_end (with
//     o_emb_ok = CRC good, o_emb_trunc) when the outcome is known
//   long packet, other DT -> ev_unknown_dt, ignored
module csi2_packet (
    input  logic        clk,
    input  logic        rst,
    input  logic        cfg_vcx,          // v2.6: 4-bit VC, 26-bit ECC (UNVERIFIED format, csi2_ecc.sv)
    input  logic [3:0]  cfg_vc,           // [3:2] used only with cfg_vcx
    input  logic [5:0]  cfg_dt,
    input  logic [15:0] cfg_wc,           // expected WC (bytes per line)
    input  logic [12:0] cfg_height,
    input  logic        i_valid,
    input  logic [31:0] i_data,
    input  logic [2:0]  i_n,
    input  logic        i_eob,
    output logic        p_valid,
    output logic [31:0] p_data,
    output logic [2:0]  p_n,
    output logic        o_line_end,
    output logic        o_trunc,
    output logic        o_fs,
    output logic [15:0] o_fno,
    output logic        e_valid,          // embedded-data payload word (data / count on p_data / p_n)
    output logic        o_emb_start,
    output logic [15:0] o_emb_wc,
    output logic        o_emb_end,
    output logic        o_emb_ok,
    output logic        o_emb_trunc,
    output logic        ev_emb,
    output logic        ev_pkt,
    output logic        ev_ecc_corr,
    output logic        ev_ecc_bad,
    output logic        ev_crc_err,
    output logic        ev_unknown_dt,
    output logic        ev_wc_err,
    output logic        ev_trunc,
    output logic        ev_frame,
    output logic        ev_vc_skip,
    output logic        ev_line_err
);
    // ---------------- stage 1 ----------------
    logic        v1, eob1, first1, at_start;
    logic [31:0] d1;
    logic [2:0]  n1;
    logic [5:0]  syn_in, syn1;
    logic [5:0]  ecc_calc;
    csi2_ecc_syn u_syn (.h(i_data[23:0]), .e(i_data[29:24]), .vcx_en(cfg_vcx), .vx(i_data[31:30]),
                        .ecc_calc(ecc_calc), .s(syn_in));
    always_ff @(posedge clk) begin
        if (rst) begin
            v1 <= 1'b0; at_start <= 1'b1; first1 <= 1'b0; eob1 <= 1'b0; d1 <= '0; n1 <= '0; syn1 <= '0;
        end else begin
            v1 <= i_valid;
            if (i_valid) begin
                d1 <= i_data; n1 <= i_n; eob1 <= i_eob; first1 <= at_start; syn1 <= syn_in;
                at_start <= i_eob;
            end
        end
    end
    logic [1:0]  est;
    logic [23:0] hc;
    // ECC: syndrome registered with stage 1, correction here (csi2_ecc = csi2_ecc_syn + csi2_ecc_cor,
    // the composition proven SEC-DED in formal/csi2_ecc.sby)
    logic [1:0]  vxc, vxb;               // corrected VCX (0 without cfg_vcx)
    csi2_ecc_cor u_cor (.h(d1[23:0]), .s(syn1), .vcx_en(cfg_vcx), .vx(d1[31:30]), .status(est), .hc(hc), .vxc(vxc));

    // ---------------- stage 1b: register the ECC result (timing, bug_log #37) ----------------
    logic        vb, eobb, firstb;
    logic [31:0] db;
    logic [2:0]  nbb;
    logic [1:0]  estb;
    logic [23:0] hcb;
    always_ff @(posedge clk) begin
        if (rst) begin
            vb <= 1'b0; eobb <= 1'b0; firstb <= 1'b0; db <= '0; nbb <= '0; estb <= '0; hcb <= '0;
            vxb <= '0;
        end else begin
            vb <= v1;
            if (v1) begin
                db <= d1; nbb <= n1; eobb <= eob1; firstb <= first1; estb <= est; hcb <= hc;
                vxb <= vxc;
            end
        end
    end

    // ---------------- stage 2 ----------------
    logic        v2, eob2, hdr2;
    logic [31:0] d2;
    logic [2:0]  n2;
    logic [1:0]  st2;
    logic        vc_ok2, fs2, fe2, short2, dt_ok2, wc_ok2, emb2;
    logic [15:0] wc2;
    always_ff @(posedge clk) begin
        if (rst) begin
            v2 <= 1'b0; hdr2 <= 1'b0; eob2 <= 1'b0;
        end else begin
            v2 <= vb;
            if (vb) begin
                d2 <= db; n2 <= nbb; eob2 <= eobb;
                hdr2   <= firstb && (nbb == 3'd4);
                st2    <= estb;
                vc_ok2 <= (hcb[7:6] == cfg_vc[1:0]) && (!cfg_vcx || vxb == cfg_vc[3:2]);
                fs2    <= (hcb[5:0] == 6'h00);
                fe2    <= (hcb[5:0] == 6'h01);
                short2 <= (hcb[5:0] <= 6'h0F);
                dt_ok2 <= (hcb[5:0] == cfg_dt);
                emb2   <= (hcb[5:0] == 6'h12);
                wc_ok2 <= (hcb[23:8] == cfg_wc);
                wc2    <= hcb[23:8];
            end
        end
    end
    /* verilator lint_off UNUSEDSIGNAL */
    logic [5:0] ecc_calc_u;
    /* verilator lint_on UNUSEDSIGNAL */
    assign ecc_calc_u = ecc_calc;

    // ---------------- state machine ----------------
    localparam [1:0] S_HDR = 2'd0, S_PAY = 2'd1, S_SKIP = 2'd2;
    logic [1:0]  state;
    logic [15:0] rem, crc, crc_n, rem_n, crc_rx;
    logic        rem_ge4, chk_pend, pemb, chk_emb, chk1_emb;
    logic [1:0]  got;
    logic [7:0]  crc_lo, crc_hi;
    logic [12:0] lines;
    logic [2:0]  pay_n;
    logic [2:0]  left;
    logic [7:0]  b0, b1, nlo, nhi;
    logic [1:0]  ngot;
    always_comb begin
        // rem >= 4 is a registered flag, so this is a 3-bit compare (timing, bug_log #37)
        pay_n = (rem_ge4 || rem[2:0] >= n2) ? n2 : rem[2:0];
        // while rem >= 4 every word carries 4 bytes (a shorter word is the last of the burst, after
        // which rem is not used): rem - 4 is a decrement of rem[15:2] straight from the register
        rem_n = rem_ge4 ? {rem[15:2] - 14'd1, rem[1:0]} : (rem - {13'd0, pay_n});
        left  = n2 - pay_n;
        b0 = d2[8*pay_n +: 8];
        b1 = (pay_n == 3'd3) ? d2[31:24] : d2[8*(pay_n+3'd1) +: 8];
        nlo = crc_lo; nhi = crc_hi; ngot = got;
        if (got == 2'd0) begin
            if (left >= 3'd1) begin nlo = b0; ngot = 2'd1; end
            if (left >= 3'd2) begin nhi = b1; ngot = 2'd2; end
        end else if (got == 2'd1) begin
            if (left >= 3'd1) begin nhi = d2[7:0]; ngot = 2'd2; end
        end
    end
    // the CRC runs behind the payload (registered word + byte count, timing bug_log #37). It is
    // linear with no final XOR: crc(c, d) = crc(c, 0) ^ crc(0, d), so the data term is computed and
    // registered first (gq) and the loop only holds the 16-bit state term (bug_log #39). Both are
    // csi2_crc, the module proven equal to the bit-serial CRC (formal/csi2_crc.sby).
    // It is compared three clocks after the last CRC byte, when it holds the final value.
    logic        cq_v, chk0, chk1, gv;
    logic [31:0] cq_d;
    logic [2:0]  cq_n, gn;
    logic [15:0] gq, gq_n, fq_n;
    csi2_crc #(.NB(4)) u_crc_d (.c(16'h0000), .d(cq_d), .n(cq_n), .q(gq_n));
    csi2_crc #(.NB(4)) u_crc_c (.c(crc), .d(32'd0), .n(gn), .q(fq_n));
    assign crc_n = fq_n ^ gq;

    always_ff @(posedge clk) begin
        if (rst) begin
            state <= S_HDR; lines <= '0; o_fno <= '0;
            {p_valid, o_line_end, o_trunc, o_fs} <= '0;
            {ev_pkt, ev_ecc_corr, ev_ecc_bad, ev_crc_err, ev_unknown_dt, ev_wc_err, ev_trunc, ev_frame,
             ev_vc_skip, ev_line_err} <= '0;
            {e_valid, o_emb_start, o_emb_end, o_emb_ok, o_emb_trunc, ev_emb} <= '0;
            o_emb_wc <= '0; pemb <= 1'b0; chk_emb <= 1'b0; chk1_emb <= 1'b0;
            rem <= '0; crc <= 16'hFFFF; got <= '0; crc_lo <= '0; crc_hi <= '0; p_data <= '0; p_n <= '0;
            rem_ge4 <= 1'b0; chk_pend <= 1'b0; crc_rx <= '0; cq_v <= 1'b0; cq_d <= '0; cq_n <= '0; chk1 <= 1'b0;
            chk0 <= 1'b0; gv <= 1'b0; gq <= '0; gn <= '0;
        end else begin
            {p_valid, o_line_end, o_trunc, o_fs} <= '0;
            {ev_pkt, ev_ecc_corr, ev_ecc_bad, ev_crc_err, ev_unknown_dt, ev_wc_err, ev_trunc, ev_frame,
             ev_vc_skip, ev_line_err} <= '0;
            {e_valid, o_emb_start, o_emb_end, o_emb_ok, o_emb_trunc, ev_emb} <= '0;
            // CRC pipeline
            cq_v <= 1'b0;
            gv <= cq_v;
            if (cq_v) begin gq <= gq_n; gn <= cq_n; end
            if (gv) crc <= crc_n;
            chk0 <= 1'b0;
            chk1 <= 1'b0;
            if (chk_pend) begin chk_pend <= 1'b0; chk0 <= 1'b1; end
            if (chk0) begin chk1 <= 1'b1; chk1_emb <= chk_emb; end
            if (chk1) begin
                ev_crc_err <= (crc != crc_rx);
                if (chk1_emb) begin o_emb_end <= 1'b1; o_emb_ok <= (crc == crc_rx); end
            end
            if (v2) begin
                case (state)
                    S_HDR: begin
                        if (!hdr2) begin
                            state <= eob2 ? S_HDR : S_SKIP;          // runt burst: no complete header
                        end else if (st2 == 2'd2) begin
                            ev_ecc_bad <= 1'b1;
                            state <= eob2 ? S_HDR : S_SKIP;
                        end else begin
                            ev_pkt <= 1'b1;
                            ev_ecc_corr <= (st2 == 2'd1);
                            state <= eob2 ? S_HDR : S_SKIP;
                            if (!vc_ok2) begin
                                ev_vc_skip <= 1'b1;
                            end else if (fs2) begin
                                o_fs <= 1'b1; o_fno <= wc2; lines <= '0;
                            end else if (fe2) begin
                                ev_frame <= 1'b1;
                                ev_line_err <= (lines != cfg_height);
                            end else if (short2) begin
                                // LS / LE / generic short packet: ignored
                            end else if (emb2 && !dt_ok2) begin
                                ev_emb <= 1'b1;
                                o_emb_start <= 1'b1; o_emb_wc <= wc2;
                                if (eob2) begin
                                    ev_trunc <= 1'b1;                // header only
                                    o_emb_end <= 1'b1; o_emb_trunc <= 1'b1;
                                end else begin
                                    state <= S_PAY; pemb <= 1'b1;
                                    rem <= wc2; rem_ge4 <= (wc2 >= 16'd4); crc <= 16'hFFFF; got <= 2'd0;
                                end
                            end else if (!dt_ok2) begin
                                ev_unknown_dt <= 1'b1;
                            end else if (!wc_ok2) begin
                                ev_wc_err <= 1'b1;
                            end else if (eob2) begin
                                ev_trunc <= 1'b1;                    // header only
                                o_line_end <= 1'b1; o_trunc <= 1'b1;
                                lines <= lines + 13'd1;
                            end else begin
                                state <= S_PAY; pemb <= 1'b0;
                                rem <= wc2; rem_ge4 <= (wc2 >= 16'd4); crc <= 16'hFFFF; got <= 2'd0;
                            end
                        end
                    end
                    S_PAY: begin
                        p_valid <= (pay_n != 3'd0) && !pemb;
                        e_valid <= (pay_n != 3'd0) && pemb;
                        p_data  <= d2;
                        p_n     <= pay_n;
                        rem     <= rem_n;
                        rem_ge4 <= rem_ge4 && (rem[15:2] != 14'd1);   // still >= 4 after this word
                        cq_v    <= (pay_n != 3'd0);
                        cq_d    <= d2;
                        cq_n    <= pay_n;
                        got     <= ngot; crc_lo <= nlo; crc_hi <= nhi;
                        if (ngot == 2'd2) begin
                            chk_pend <= 1'b1; chk_emb <= pemb;
                            crc_rx <= {nhi, nlo};
                            if (!pemb) begin
                                o_line_end <= 1'b1;
                                lines <= lines + 13'd1;
                            end
                            state <= eob2 ? S_HDR : S_SKIP;
                        end else if (eob2) begin
                            ev_trunc <= 1'b1;
                            if (pemb) begin
                                o_emb_end <= 1'b1; o_emb_trunc <= 1'b1;
                            end else begin
                                o_line_end <= 1'b1; o_trunc <= 1'b1;
                                lines <= lines + 13'd1;
                            end
                            state <= S_HDR;
                        end
                    end
                    default: if (eob2) state <= S_HDR;
                endcase
            end
        end
    end
endmodule
