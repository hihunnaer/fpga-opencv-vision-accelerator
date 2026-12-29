// h264_bs_ctrl.sv -- macroblock "stage B": syntax / entropy coding.
// Consumes level packets written by h264_mb_core, emits:
//   per picture: SPS, PPS, IDR slice header      (start codes + NAL headers bypass EP)
//   per MB     : I16x16: mb_type, intra_chroma_pred_mode, mb_qp_delta, CAVLC residual blocks
//                I_NxN : mb_type 0, 16 x prev_intra4x4_pred_mode_flag / rem_intra4x4_pred_mode,
//                        intra_chroma_pred_mode, coded_block_pattern me(v) (Table 9-4),
//                        mb_qp_delta if cbp != 0, 16-coefficient luma blocks of the coded 8x8s
//                or I_PCM (mb_type 25 + alignment + 384 raw samples)
//   end        : rbsp_slice_trailing_bits, TLAST on the last byte of the picture
// The nC context (TotalCoeff of neighbouring blocks) lives here.
module h264_bs_ctrl #(
    parameter int MAX_W = 2048
) (
    input  logic        clk,
    input  logic        rst_n,
    input  logic [1:0]  pkt_full,
    input  logic [152:0] pkt_meta0,
    input  logic [152:0] pkt_meta1,
    output logic        pkt_release,
    output logic        pkt_rel_bank,
    output logic        lbb_bank,
    output logic [6:0]  lbb_addr,
    input  logic [51:0] lbb_data,
    // Annex-B byte stream
    output logic [7:0]  m_tdata,
    output logic        m_tvalid,
    input  logic        m_tready,
    output logic        m_tlast,
    output logic        busy
);
    localparam int MAX_WMB = MAX_W / 16;

    localparam logic [4:0] B_IDLE = 5'd0, B_HDR = 5'd1, B_MBRD = 5'd2, B_MBHDR = 5'd3,
                           B_PCMRD = 5'd4, B_PCMWR = 5'd5, B_SEL = 5'd6, B_LD = 5'd7,
                           B_START = 5'd8, B_WAIT = 5'd9, B_MBEND = 5'd10, B_TRAIL = 5'd11,
                           B_SEL0 = 5'd12, B_PCMRD2 = 5'd13, B_RUNT = 5'd14;
    // CABAC (v2.0)
    localparam logic [4:0] B_CALIGN = 5'd16, B_CMB = 5'd17, B_CPA = 5'd18, B_CPR = 5'd19, B_CEND = 5'd20,
                           B_CAL0 = 5'd21, B_CDR = 5'd22, B_CZ0 = 5'd23, B_CZ1 = 5'd24, B_C03 = 5'd25,
                           B_CEOP = 5'd26;
    logic [4:0] st;
    logic       rb;
    logic       rel_q;
    // packet metadata / full flags registered (timing); the full flag is delayed one
    // extra cycle so the registered metadata of a newly published packet is valid first
    logic [152:0] meta;
    logic [1:0]  full_q;
    always_ff @(posedge clk) begin
        meta   <= rb ? pkt_meta1 : pkt_meta0;
        full_q <= rst_n ? (pkt_full & {2{1'b1}}) : 2'b00;
    end
    // meta fields
    logic        m_dbk, m_first, m_last, m_pcm, m_cbpl, m_i4;
    logic [1:0]  m_cbpc, m_cmode, m_lmode;
    logic [7:0]  m_mbx, m_mby, m_w, m_h;
    logic [5:0]  m_qp;
    logic [3:0]  m_cbpl4;          // coded luma 8x8 blocks (I_NxN; I16: all = m_cbpl)
    logic [63:0] m_mcode;          // I_NxN: {prev_intra4x4_pred_mode_flag, rem[2:0]} per 4x4 block
    logic [2:0]  m_crop_r, m_crop_b; // SPS frame_crop_right/bottom_offset (Stretch 3)
    logic        m_isp, m_idrid, m_skip;   // P picture, idr_pic_id, P_Skip MB (Stretch 6)
    logic [3:0]  m_fnum;
    logic [7:0]  m_mvdx, m_mvdy;           // mvd in quarter samples (signed)
    logic        m_cab;                    // CABAC picture (v2.0)
    logic [1:0]  m_cidc;                   // cabac_init_idc of a P slice
    // multi-slice (v2.1): first / last MB of a slice, MB row above in the same slice
    // (m_first / m_last stay the first / last MB of the picture)
    logic        m_sfirst, m_slast, m_topav;
    assign {m_sfirst, m_slast, m_topav, m_cidc, m_cab, m_isp, m_idrid, m_fnum, m_skip, m_mvdx, m_mvdy, m_crop_r, m_crop_b, m_mcode, m_i4, m_cbpl4, m_dbk, m_first, m_last, m_pcm, m_cbpc, m_cbpl, m_cmode, m_lmode,
            m_mbx, m_mby, m_w, m_h, m_qp} = meta;
    // coded_block_pattern -> codeNum for Intra_4x4 (Table 9-4, chroma_format_idc 1)
    function automatic [5:0] cbp2code(input logic [5:0] c);
        case (c)
            6'd0: cbp2code = 6'd3; 6'd1: cbp2code = 6'd29; 6'd2: cbp2code = 6'd30; 6'd3: cbp2code = 6'd17; 6'd4: cbp2code = 6'd31; 6'd5: cbp2code = 6'd18;
            6'd6: cbp2code = 6'd37; 6'd7: cbp2code = 6'd8; 6'd8: cbp2code = 6'd32; 6'd9: cbp2code = 6'd38; 6'd10: cbp2code = 6'd19; 6'd11: cbp2code = 6'd9;
            6'd12: cbp2code = 6'd20; 6'd13: cbp2code = 6'd10; 6'd14: cbp2code = 6'd11; 6'd15: cbp2code = 6'd2; 6'd16: cbp2code = 6'd16; 6'd17: cbp2code = 6'd33;
            6'd18: cbp2code = 6'd34; 6'd19: cbp2code = 6'd21; 6'd20: cbp2code = 6'd35; 6'd21: cbp2code = 6'd22; 6'd22: cbp2code = 6'd39; 6'd23: cbp2code = 6'd4;
            6'd24: cbp2code = 6'd36; 6'd25: cbp2code = 6'd40; 6'd26: cbp2code = 6'd23; 6'd27: cbp2code = 6'd5; 6'd28: cbp2code = 6'd24; 6'd29: cbp2code = 6'd6;
            6'd30: cbp2code = 6'd7; 6'd31: cbp2code = 6'd1; 6'd32: cbp2code = 6'd41; 6'd33: cbp2code = 6'd42; 6'd34: cbp2code = 6'd43; 6'd35: cbp2code = 6'd25;
            6'd36: cbp2code = 6'd44; 6'd37: cbp2code = 6'd26; 6'd38: cbp2code = 6'd46; 6'd39: cbp2code = 6'd12; 6'd40: cbp2code = 6'd45; 6'd41: cbp2code = 6'd47;
            6'd42: cbp2code = 6'd27; 6'd43: cbp2code = 6'd13; 6'd44: cbp2code = 6'd28; 6'd45: cbp2code = 6'd14; 6'd46: cbp2code = 6'd15; 6'd47: cbp2code = 6'd0;
            default: cbp2code = 6'd0;
        endcase
    endfunction
    logic [5:0] cbp6, cbp_code;
    logic [4:0] mb_type;                 // I16x16 mb_type
    assign mb_type = 5'd1 + 5'(m_lmode) + 5'({m_cbpc, 2'b00}) + (m_cbpl ? 5'd12 : 5'd0);
    assign cbp6 = {m_cbpc, m_cbpl4};
    always_ff @(posedge clk) cbp_code <= cbp2code(cbp6);   // meta is stable for many cycles before use
    // coded_block_pattern -> codeNum for Inter (Table 9-4)
    function automatic [5:0] cbp2code_inter(input logic [5:0] c);
        case (c)
            6'd0: cbp2code_inter = 6'd0; 6'd1: cbp2code_inter = 6'd2; 6'd2: cbp2code_inter = 6'd3; 6'd3: cbp2code_inter = 6'd7; 6'd4: cbp2code_inter = 6'd4; 6'd5: cbp2code_inter = 6'd8;
            6'd6: cbp2code_inter = 6'd17; 6'd7: cbp2code_inter = 6'd13; 6'd8: cbp2code_inter = 6'd5; 6'd9: cbp2code_inter = 6'd18; 6'd10: cbp2code_inter = 6'd9; 6'd11: cbp2code_inter = 6'd14;
            6'd12: cbp2code_inter = 6'd10; 6'd13: cbp2code_inter = 6'd15; 6'd14: cbp2code_inter = 6'd16; 6'd15: cbp2code_inter = 6'd11; 6'd16: cbp2code_inter = 6'd1; 6'd17: cbp2code_inter = 6'd32;
            6'd18: cbp2code_inter = 6'd33; 6'd19: cbp2code_inter = 6'd36; 6'd20: cbp2code_inter = 6'd34; 6'd21: cbp2code_inter = 6'd37; 6'd22: cbp2code_inter = 6'd44; 6'd23: cbp2code_inter = 6'd40;
            6'd24: cbp2code_inter = 6'd35; 6'd25: cbp2code_inter = 6'd45; 6'd26: cbp2code_inter = 6'd38; 6'd27: cbp2code_inter = 6'd41; 6'd28: cbp2code_inter = 6'd39; 6'd29: cbp2code_inter = 6'd42;
            6'd30: cbp2code_inter = 6'd43; 6'd31: cbp2code_inter = 6'd19; 6'd32: cbp2code_inter = 6'd6; 6'd33: cbp2code_inter = 6'd24; 6'd34: cbp2code_inter = 6'd25; 6'd35: cbp2code_inter = 6'd20;
            6'd36: cbp2code_inter = 6'd26; 6'd37: cbp2code_inter = 6'd21; 6'd38: cbp2code_inter = 6'd46; 6'd39: cbp2code_inter = 6'd28; 6'd40: cbp2code_inter = 6'd27; 6'd41: cbp2code_inter = 6'd47;
            6'd42: cbp2code_inter = 6'd22; 6'd43: cbp2code_inter = 6'd29; 6'd44: cbp2code_inter = 6'd23; 6'd45: cbp2code_inter = 6'd30; 6'd46: cbp2code_inter = 6'd31; 6'd47: cbp2code_inter = 6'd12;
            default: cbp2code_inter = 6'd0;
        endcase
    endfunction
    logic [5:0] cbpi_code;
    always_ff @(posedge clk) cbpi_code <= cbp2code_inter(cbp6);
    // se(v) -> ue code number: v > 0 -> 2v - 1, else -2v
    function automatic [16:0] se2ue(input logic [7:0] v);
        se2ue = v[7] ? 17'({1'b0, 8'(-v), 1'b0}) : (v == 8'd0 ? 17'd0 : 17'({1'b0, v, 1'b0}) - 17'd1);
    endfunction
    logic [15:0] srun;                     // pending mb_skip_run

    // ------------------------------------------------------------------ command interface to packer
    logic        c_valid, c_ready, c_align, c_ep, c_last;
    logic [5:0]  c_len;
    logic [31:0] c_bits;
    // CABAC
    logic        eng_init, cm_start, eop, eng_sel, drained;
    logic        e_ov, e_idle, e_osovf, cm_pcm_req, cm_done;
    logic [5:0]  e_olen;
    logic [31:0] e_obits, e_bins;
    logic [6:0]  cm_lb_addr;
    logic [2:0]  bitpos, pad;
    logic [31:0] rb_bits, ins_cnt;
    logic [37:0] nal_bytes;
    logic [31:0] acc_bins;          // bins of the picture's finished CABAC slices (+ the current one at B_CZ0)
    logic [37:0] acc_bytes;         // their VCL NAL unit bytes
    logic        pic_end;           // the slice that just ended is the picture's last (latched at B_MBEND)
    logic [47:0] zw_lhs, zw_rhs;
    logic        zw_any, zw_more;
    logic        cq_push;

    // Exp-Golomb
    // SPS / slice-header ue(v) fields: per-picture constants from the packet metadata, each with its
    // own registered encoder (timing: keeps the Exp-Golomb logic out of the hs -> command path)
    logic [16:0] se_qp;
    logic [5:0]  egl_w, egl_h, egl_id, egl_qp, egl_w_r, egl_h_r, egl_id_r, egl_qp_r;
    logic [31:0] egb_w, egb_h, egb_id, egb_qp, egb_w_r, egb_h_r, egb_id_r, egb_qp_r;
    h264_expgolomb u_eg_w  (.code_num(17'(m_w) - 17'd1), .len(egl_w),  .bits(egb_w));
    h264_expgolomb u_eg_h  (.code_num(17'(m_h) - 17'd1), .len(egl_h),  .bits(egb_h));
    h264_expgolomb u_eg_id (.code_num(17'(m_idrid)),     .len(egl_id), .bits(egb_id));
    h264_expgolomb u_eg_qp (.code_num(se_qp),            .len(egl_qp), .bits(egb_qp));
    // first_mb_in_slice = mby * PicWidthInMbs (slices are whole MB rows); product and code registered
    // (2 cycles after the metadata; the header reaches this field >= 3 cycles after B_IDLE)
    logic [16:0] fm_r;
    logic [5:0]  egl_fm, egl_fm_r;
    logic [31:0] egb_fm, egb_fm_r;
    h264_expgolomb u_eg_fm (.code_num(fm_r), .len(egl_fm), .bits(egb_fm));
    always_ff @(posedge clk) begin
        egl_w_r <= egl_w; egb_w_r <= egb_w; egl_h_r <= egl_h; egb_h_r <= egb_h;
        egl_id_r <= egl_id; egb_id_r <= egb_id; egl_qp_r <= egl_qp; egb_qp_r <= egb_qp;
        fm_r <= 17'(m_mby) * 17'(m_w);
        egl_fm_r <= egl_fm; egb_fm_r <= egb_fm;
    end
    // per-MB header codes from the (stable) packet metadata, registered (timing: keeps the
    // Exp-Golomb encoders out of the MB-header command path)
    logic [5:0]  egl_mbt, egl_cm, egl_cbp, egl_mbt_r, egl_cm_r, egl_cbp_r;
    logic [31:0] egb_mbt, egb_cm, egb_cbp, egb_mbt_r, egb_cm_r, egb_cbp_r;
    h264_expgolomb u_eg_mbt (.code_num(17'(mb_type)),  .len(egl_mbt), .bits(egb_mbt));
    h264_expgolomb u_eg_cm  (.code_num(17'(m_cmode)),  .len(egl_cm),  .bits(egb_cm));
    h264_expgolomb u_eg_cbp (.code_num(17'(cbp_code)), .len(egl_cbp), .bits(egb_cbp));
    logic [5:0]  egl_mvx, egl_mvy, egl_cbpi, egl_run, egl_mvx_r, egl_mvy_r, egl_cbpi_r, egl_run_r;
    logic [31:0] egb_mvx, egb_mvy, egb_cbpi, egb_run, egb_mvx_r, egb_mvy_r, egb_cbpi_r, egb_run_r;
    h264_expgolomb u_eg_mvx (.code_num(se2ue(m_mvdx)), .len(egl_mvx), .bits(egb_mvx));
    h264_expgolomb u_eg_mvy (.code_num(se2ue(m_mvdy)), .len(egl_mvy), .bits(egb_mvy));
    h264_expgolomb u_eg_cbpi (.code_num(17'(cbpi_code)), .len(egl_cbpi), .bits(egb_cbpi));
    h264_expgolomb u_eg_run (.code_num(17'(srun)), .len(egl_run), .bits(egb_run));
    always_ff @(posedge clk) begin
        egl_mvx_r <= egl_mvx; egb_mvx_r <= egb_mvx; egl_mvy_r <= egl_mvy; egb_mvy_r <= egb_mvy;
        egl_cbpi_r <= egl_cbpi; egb_cbpi_r <= egb_cbpi; egl_run_r <= egl_run; egb_run_r <= egb_run;
    end
    always_ff @(posedge clk) begin
        egl_mbt_r <= egl_mbt; egb_mbt_r <= egb_mbt;
        egl_cm_r  <= egl_cm;  egb_cm_r  <= egb_cm;
        egl_cbp_r <= egl_cbp; egb_cbp_r <= egb_cbp;
    end

    // CAVLC block encoder
    logic        cv_start, cv_busy, cv_done;
    logic [16*16-1:0] cv_coefs;
    logic [4:0]  cv_max;
    logic [5:0]  cv_nc;
    logic        cv_valid, cv_ready;
    logic [5:0]  cv_len;
    logic [31:0] cv_bits;
    logic [4:0]  cv_tc;
    h264_cavlc_blk u_cavlc (.clk(clk), .rst_n(rst_n), .start(cv_start), .coefs(cv_coefs), .max_num(cv_max),
                            .nc(cv_nc), .code_valid(cv_valid), .code_ready(cv_ready), .code_len(cv_len),
                            .code_bits(cv_bits), .busy(cv_busy), .done(cv_done), .total_coeff(cv_tc));

    // ------------------------------------------------------------------ nC context
    logic [79:0] cur_tc_y;      // 16 x 5, index r*4+c
    logic [39:0] cur_tc_c;      // [comp*4 + r*2 + c] x 5
    logic [19:0] left_tc_y;     // rows 0..3 of column 3 of the left MB
    logic [19:0] left_tc_c;     // [comp*2 + r]
    logic [39:0] top_tc;        // {cr c1,c0, cb c1,c0, y c3..c0} of the MB above (bottom row)
    logic [39:0] ttc_mem [0:MAX_WMB-1];
    logic [39:0] ttc_q;
    logic        ttc_we;
    always_ff @(posedge clk) begin
        if (ttc_we) ttc_mem[m_mbx[6:0]] <= {cur_tc_c[39:35], cur_tc_c[34:30], cur_tc_c[19:15], cur_tc_c[14:10],
                                           cur_tc_y[79:60]};
        ttc_q <= ttc_mem[m_mbx[6:0]];
    end

    // ------------------------------------------------------------------ block sequencing
    logic [4:0]  bi;            // 0 luma DC, 1..16 luma AC, 17..18 chroma DC, 19..26 chroma AC
    logic        b_en_c;
    logic [6:0]  b_base_c;
    logic [2:0]  b_nw_c;
    logic [4:0]  b_max_c;
    logic [1:0]  b_r_c, b_c_c;
    logic        b_chroma_c, b_comp_c, b_cdc_c, b_ldc_c, b_i4_c;
    always_comb begin
        logic [3:0] lb;
        logic [2:0] j;
        lb = 4'(bi - 5'd1);
        j  = 3'(bi - 5'd19);
        b_en_c = 1'b0; b_base_c = '0; b_nw_c = 3'd4; b_max_c = 5'd15; b_r_c = '0; b_c_c = '0;
        b_chroma_c = 1'b0; b_comp_c = 1'b0; b_cdc_c = 1'b0; b_ldc_c = 1'b0; b_i4_c = 1'b0;
        if (bi == 5'd0) begin
            b_en_c = !m_i4 && !m_isp; b_base_c = 7'd64; b_max_c = 5'd16; b_ldc_c = 1'b1;
        end else if (bi <= 5'd16) begin
            b_en_c = (m_i4 || m_isp) ? m_cbpl4[lb[3:2]] : m_cbpl; b_base_c = 7'({lb, 2'b00});
            b_i4_c = m_i4 || m_isp; if (m_i4 || m_isp) b_max_c = 5'd16;
            b_r_c = {lb[3], lb[1]}; b_c_c = {lb[2], lb[0]};
        end else if (bi <= 5'd18) begin
            b_en_c = (m_cbpc != 2'd0); b_comp_c = bi[0] ? 1'b0 : 1'b1;   // 17 -> Cb, 18 -> Cr
            b_base_c = b_comp_c ? 7'd69 : 7'd68; b_nw_c = 3'd1; b_max_c = 5'd4; b_cdc_c = 1'b1; b_chroma_c = 1'b1;
        end else begin
            b_en_c = (m_cbpc == 2'd2); b_comp_c = j[2]; b_chroma_c = 1'b1;
            b_base_c = 7'd70 + 7'({j, 2'b00});
            b_r_c = {1'b0, j[1]}; b_c_c = {1'b0, j[0]};
        end
    end

    // block decode is registered (bi -> b_*) to keep it off the CAVLC start path
    logic        b_en;
    logic [6:0]  b_base;
    logic [2:0]  b_nw;
    logic [4:0]  b_max;
    logic [1:0]  b_r, b_c;
    logic        b_chroma, b_comp, b_cdc, b_ldc, b_i4;
    always_ff @(posedge clk) begin
        b_i4 <= b_i4_c;
        b_en <= b_en_c; b_base <= b_base_c; b_nw <= b_nw_c; b_max <= b_max_c; b_r <= b_r_c; b_c <= b_c_c;
        b_chroma <= b_chroma_c; b_comp <= b_comp_c; b_cdc <= b_cdc_c; b_ldc <= b_ldc_c;
    end
    // 5-bit lane selectors written as explicit muxes (a variable idx*5 part-select
    // made Yosys build a multiplier on the critical path)
    function automatic [4:0] sel16(input logic [79:0] v, input logic [3:0] i);
        begin
            sel16 = '0;
            for (int k = 0; k < 16; k++) if (i == 4'(k)) sel16 = v[k*5 +: 5];
        end
    endfunction
    function automatic [4:0] sel8(input logic [39:0] v, input logic [2:0] i);
        begin
            sel8 = '0;
            for (int k = 0; k < 8; k++) if (i == 3'(k)) sel8 = v[k*5 +: 5];
        end
    endfunction

    // neighbour TotalCoeff for the current block
    logic [5:0] nc_c;
    always_comb begin
        logic [4:0] na, nb;
        logic       aa, ab;
        na = '0; nb = '0;
        if (!b_chroma) begin
            aa = (b_c != 2'd0) || (m_mbx != 8'd0);
            ab = (b_r != 2'd0) || m_topav;
            if (b_c != 2'd0) na = sel16(cur_tc_y, {b_r, b_c} - 4'd1);
            else             na = sel8({20'd0, left_tc_y}, {1'b0, b_r});
            if (b_r != 2'd0) nb = sel16(cur_tc_y, {b_r, b_c} - 4'd4);
            else             nb = sel8(top_tc, {1'b0, b_c});
        end else begin
            aa = (b_c[0]) || (m_mbx != 8'd0);
            ab = (b_r[0]) || m_topav;
            if (b_c[0]) na = sel8(cur_tc_c, {b_comp, b_r[0], 1'b0});
            else        na = sel8({20'd0, left_tc_c}, {1'b0, b_comp, b_r[0]});
            if (b_r[0]) nb = sel8(cur_tc_c, {b_comp, 1'b0, b_c[0]});
            else        nb = sel8(top_tc, {1'b1, b_comp, b_c[0]});
        end
        if (b_cdc) nc_c = 6'h3f;   // -1
        else if (aa && ab) nc_c = 6'((6'(na) + 6'(nb) + 6'd1) >> 1);
        else if (aa) nc_c = 6'(na);
        else if (ab) nc_c = 6'(nb);
        else nc_c = 6'd0;
    end

    // coefficient load (raster lanes) and scan reorder
    logic [16*13-1:0] raster;
    localparam logic [63:0] ZZ = {4'd15, 4'd14, 4'd11, 4'd7, 4'd10, 4'd13, 4'd12, 4'd9,
                                  4'd6, 4'd3, 4'd2, 4'd5, 4'd8, 4'd4, 4'd1, 4'd0};  // ZZ[k] at [k*4 +: 4]
    always_comb begin
        cv_coefs = '0;
        for (int k = 0; k < 16; k++) begin
            logic [3:0] src;
            src = '0;
            if (b_cdc) begin
                if (k < 4) cv_coefs[k*16 +: 16] = 16'($signed(raster[k*13 +: 13]));
            end else if (b_ldc || b_i4) begin      // all 16 coefficients from scan position 0
                src = ZZ[k*4 +: 4];
                cv_coefs[k*16 +: 16] = 16'($signed(raster[src*13 +: 13]));
            end else if (k < 15) begin
                src = ZZ[(k+1)*4 +: 4];
                cv_coefs[k*16 +: 16] = 16'($signed(raster[src*13 +: 13]));
            end
        end
    end
    assign cv_max = b_max;
    logic [5:0] nc_r;
    always_ff @(posedge clk) nc_r <= nc_c;     // stable: B_LD lasts >= 2 cycles before B_START
    assign cv_nc  = nc_r;

    // ------------------------------------------------------------------ header micro-sequence
    logic [4:0] hs;            // header step
    logic [6:0] ld_cnt;
    logic       ld_v;
    logic [1:0] ld_i;
    logic [6:0] pi;            // PCM word index
    // level-buffer read data registered before use (timing)
    logic [51:0] lbb_q;
    logic        ld_v2;
    logic [1:0]  ld_i2;
    always_ff @(posedge clk) begin
        lbb_q <= lbb_data;
        ld_v2 <= rst_n && ld_v && (st == B_LD);
        ld_i2 <= ld_i[1:0];
    end
    logic [4:0] mh;            // MB header step

    // level_idc from picture size (MaxFS of Table A-1), same rule as golden level_idc()
    logic [15:0] nmbs;
    logic [7:0]  lvl_r;
    always_ff @(posedge clk) begin
        nmbs <= 16'(m_w) * 16'(m_h);
        if (nmbs <= 16'd1620 && m_w <= 8'd113 && m_h <= 8'd113) lvl_r <= 8'd30;   // A.3.1: dims <= sqrt(8*MaxFS)
        else if (nmbs <= 16'd3600) lvl_r <= 8'd31;
        else if (nmbs <= 16'd5120) lvl_r <= 8'd32;
        else if (nmbs <= 16'd8192) lvl_r <= 8'd40;
        else                       lvl_r <= 8'd51;
    end
    // SPS tail: '11' + frame_cropping_flag [+ ue(0) ue(right) ue(0) ue(bottom)] + '0' (vui) + '1' (stop)
    function automatic [9:0] ue7(input logic [2:0] n);      // {len[3:0], code[5:0]} of ue(n), n <= 7
        logic [3:0] v;
        begin
            v = 4'(n) + 4'd1;
            if (v[3])      ue7 = {4'd7, 6'(v)};
            else if (v[2]) ue7 = {4'd5, 6'(v)};
            else if (v[1]) ue7 = {4'd3, 6'(v)};
            else           ue7 = {4'd1, 6'(v)};
        end
    endfunction
    logic [5:0]  crop_len;
    logic [31:0] crop_bits;
    always_ff @(posedge clk) begin
        logic [9:0]  ur, ub;
        logic [31:0] acc;
        ur = ue7(m_crop_r); ub = ue7(m_crop_b);
        if (m_crop_r == 3'd0 && m_crop_b == 3'd0) begin
            crop_len <= 6'd5; crop_bits <= 32'b11001;
        end else begin
            acc = 32'b1111;                                   // '11', cropping flag 1, ue(0) left
            acc = (acc << ur[9:6]) | 32'(ur[5:0]);
            acc = (acc << 1) | 32'd1;                         // ue(0) top
            acc = (acc << ub[9:6]) | 32'(ub[5:0]);
            acc = (acc << 2) | 32'b01;                        // vui 0, stop bit
            crop_len  <= 6'd7 + 6'(ur[9:6]) + 6'(ub[9:6]);      // 4 + 1 + 2 fixed bits
            crop_bits <= acc;
        end
    end
    assign se_qp = (m_qp > 6'd26) ? (17'({m_qp - 6'd26, 1'b0}) - 17'd1) : 17'({6'd26 - m_qp, 1'b0});

    always_comb begin
        c_valid = 1'b0; c_len = '0; c_bits = '0; c_align = 1'b0; c_ep = 1'b1; c_last = 1'b0;
        cv_ready = 1'b0;
        case (st)
            B_HDR: begin
                c_valid = 1'b1;
                case (hs)
                    5'd0, 5'd7, 5'd10: begin c_len = 6'd32; c_bits = 32'h0000_0001; c_ep = 1'b0; end
                    5'd1:  begin c_len = 6'd8;  c_bits = 32'h67; c_ep = 1'b0; end
                    5'd2:  begin c_len = 6'd24; c_bits = m_cab ? {8'd0, 8'h4D, 8'h40, lvl_r}     // profile 77 (Main), cs1=1
                                                                  : {8'd0, 8'h42, 8'h80, lvl_r}; end  // profile 66, cs0=1, level
                    5'd3:  begin c_len = 6'd9;  c_bits = 32'b110110100; end    // sps_id, log2_max_fn-4, poc_type 2, max_ref 1, gaps 0
                    5'd4:  begin c_len = egl_w_r; c_bits = egb_w_r; end
                    5'd5:  begin c_len = egl_h_r; c_bits = egb_h_r; end
                    // frame_mbs_only, direct_8x8, frame_cropping_flag (+ 4 offsets), vui 0, stop bit
                    5'd6:  begin c_len = crop_len; c_bits = crop_bits; c_align = 1'b1; end
                    5'd8:  begin c_len = 6'd8;  c_bits = 32'h68; c_ep = 1'b0; end
                    5'd9:  begin c_len = 6'd24; c_bits = m_cab ? 32'hEE3C80 : 32'hCE3C80; end   // complete PPS rbsp (entropy_coding_mode_flag)
                    5'd23: begin c_len = (m_cidc == 2'd0) ? 6'd1 : 6'd3; c_bits = (m_cidc == 2'd0) ? 32'd1 : 32'(m_cidc) + 32'd1; end  // cabac_init_idc ue(v)
                    5'd11: begin c_len = 6'd8;  c_bits = 32'h65; c_ep = 1'b0; end
                    5'd12, 5'd19: begin c_len = egl_fm_r; c_bits = egb_fm_r; end    // first_mb_in_slice ue(v)
                    5'd24: begin c_len = 6'd12; c_bits = 32'b000100010000; end   // slice_type 7, pps 0, frame_num 0000
                    5'd13: begin c_len = egl_id_r; c_bits = egb_id_r; end
                    5'd14: begin c_len = 6'd2;  c_bits = 32'b00; end           // no_output_of_prior_pics, long_term_ref
                    5'd15, 5'd22: begin c_len = egl_qp_r; c_bits = egb_qp_r; end
                    // P slice (Stretch 6): start code, NAL (ref_idc 2, type 1), first_mb ue(v) (step 19),
                    // slice_type ue(5) pps ue(0) (step 25), frame_num u(4), override 0, list modification 0,
                    // adaptive marking 0
                    5'd17: begin c_len = 6'd32; c_bits = 32'h0000_0001; c_ep = 1'b0; end
                    5'd18: begin c_len = 6'd8;  c_bits = 32'h41; c_ep = 1'b0; end
                    5'd25: begin c_len = 6'd6;  c_bits = 32'b001101; end
                    5'd20: begin c_len = 6'd4;  c_bits = 32'(m_fnum); end
                    5'd21: begin c_len = 6'd3;  c_bits = 32'b000; end
                    // disable_deblocking_filter_idc: 0 -> ue(0) se(0) se(0) = '111'; 1 -> ue(1) = '010'
                    default: begin c_len = 6'd3; c_bits = m_dbk ? 32'b111 : 32'b010; end
                endcase
            end
            B_RUNT: begin               // trailing mb_skip_run of a P picture
                c_valid = 1'b1; c_len = egl_run_r; c_bits = egb_run_r;
            end
            B_MBHDR: begin
                c_valid = 1'b1;
                if (m_isp) begin
                    // 0: mb_skip_run; I_PCM: 1: ue(30) + alignment; P_L0_16x16: 1: mb_type ue(0),
                    // 2/3: se(mvd x/y), 4: cbp me(v) (Inter), 5: mb_qp_delta if cbp != 0
                    case (mh)
                        5'd0: begin c_len = egl_run_r; c_bits = egb_run_r; end
                        5'd1: if (m_pcm) begin c_len = 6'd9; c_bits = 32'b000011111; c_align = 1'b1; end
                              else begin c_len = 6'd1; c_bits = 32'd1; end
                        5'd2: begin c_len = egl_mvx_r; c_bits = egb_mvx_r; end
                        5'd3: begin c_len = egl_mvy_r; c_bits = egb_mvy_r; end
                        5'd4: begin c_len = egl_cbpi_r; c_bits = egb_cbpi_r; end
                        default: begin c_len = 6'd1; c_bits = 32'd1; end
                    endcase
                end else if (m_pcm) begin
                    c_len = 6'd9; c_bits = 32'b000011010; c_align = 1'b1;     // ue(25) + pcm_alignment_zero_bits
                end else begin
                    if (!m_i4) begin
                        case (mh)
                            5'd0: begin c_len = egl_mbt_r; c_bits = egb_mbt_r; end
                            5'd1: begin c_len = egl_cm_r;  c_bits = egb_cm_r;  end
                            default: begin c_len = 6'd1; c_bits = 32'd1; end     // mb_qp_delta = 0
                        endcase
                    end else begin
                        // 0: mb_type ue(0); 1..16: pred-mode flag (+ rem); 17: chroma mode;
                        // 18: cbp me(v); 19: mb_qp_delta (only if cbp != 0)
                        if (mh == 5'd0 || mh == 5'd19) begin c_len = 6'd1; c_bits = 32'd1; end
                        else if (mh <= 5'd16) begin
                            logic [3:0] mc;
                            mc = '0;
                            for (int k = 0; k < 16; k++) if (mh == 5'(k + 1)) mc = m_mcode[k*4 +: 4];
                            if (mc[3]) begin c_len = 6'd1; c_bits = 32'd1; end
                            else       begin c_len = 6'd4; c_bits = 32'(mc[2:0]); end
                        end else if (mh == 5'd17) begin c_len = egl_cm_r; c_bits = egb_cm_r; end
                        else begin c_len = egl_cbp_r; c_bits = egb_cbp_r; end
                    end
                end
            end
            B_PCMWR: begin
                c_valid = 1'b1; c_len = 6'd32;
                c_bits = {lbb_q[7:0], lbb_q[20:13], lbb_q[33:26], lbb_q[46:39]};
            end
            B_WAIT: begin
                c_valid = cv_valid; c_len = cv_len; c_bits = cv_bits; cv_ready = c_ready;
            end
            B_TRAIL: begin
                c_valid = 1'b1; c_len = 6'd1; c_bits = 32'd1; c_align = 1'b1; c_last = pic_end;  // TLAST: picture end
            end
            // CABAC: cabac_alignment_one_bits / pcm_alignment_zero_bits / rbsp_alignment_zero_bits
            B_CALIGN: begin c_valid = !pu_v && (pad != 3'd0); c_len = 6'(pad); c_bits = 32'hff; end
            B_CPA, B_CAL0: begin c_valid = !pu_v && (pad != 3'd0); c_len = 6'(pad); c_bits = 32'd0; end
            B_CZ1: begin c_valid = zw_more; c_len = 6'd16; c_bits = 32'd0; end      // cabac_zero_word
            B_C03: begin c_valid = 1'b1; c_len = 6'd8; c_bits = 32'h03; c_ep = 1'b0; end  // final 0x03 of the NAL unit
            default: ;
        endcase
        // CABAC engine output (MB states; the engine is idle in every other state)
        if (m_cab && eng_sel) begin
            c_valid = e_ov; c_len = e_olen; c_bits = e_obits; c_ep = 1'b1; c_align = 1'b0; c_last = 1'b0;
        end
    end

    assign lbb_bank = rb;
    always_comb begin
        lbb_addr = '0;
        if (st == B_PCMRD || st == B_PCMRD2 || st == B_PCMWR) lbb_addr = pi;
        else if (st == B_LD) lbb_addr = b_base + ld_cnt;
        else if (st == B_CMB) lbb_addr = cm_lb_addr;
    end
    assign cv_start = (st == B_START);
    assign ttc_we   = (st == B_MBEND);

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            st <= B_IDLE; rb <= 1'b0; rel_q <= 1'b0; hs <= '0; srun <= '0; mh <= '0; pi <= '0; bi <= '0;
            eng_init <= 1'b0; cm_start <= 1'b0; eop <= 1'b0;
            pic_end <= 1'b0; acc_bins <= '0; acc_bytes <= '0;
            ld_cnt <= '0; ld_v <= 1'b0; ld_i <= '0;
            pkt_release <= 1'b0; pkt_rel_bank <= 1'b0;
            cur_tc_y <= '0; cur_tc_c <= '0; left_tc_y <= '0; left_tc_c <= '0; top_tc <= '0;
            raster <= '0;
        end else begin
            pkt_release <= 1'b0;
            rel_q <= pkt_release;
            eng_init <= 1'b0; cm_start <= 1'b0; eop <= 1'b0;
            case (st)
                B_IDLE: if (full_q[rb] && pkt_full[rb] && !pkt_release && !rel_q) begin
                    // picture start: SPS + PPS + slice header (IDR) / slice header (P); a later slice
                    // of the picture: its slice header only (IDR: from the start code, step 10)
                    hs <= m_isp ? 5'd17 : (m_first ? 5'd0 : 5'd10);
                    if (m_sfirst && m_cab) eng_init <= 1'b1;  // context initialisation runs during the header
                    if (m_sfirst) srun <= '0;
                    if (m_first) begin acc_bins <= '0; acc_bytes <= '0; end
                    st <= m_sfirst ? B_HDR : B_MBRD;
                end
                B_HDR: if (c_ready) begin
                    hs <= (hs == 5'd21) ? (m_cab ? 5'd23 : 5'd22) : hs + 5'd1;
                    if (hs == 5'd23) hs <= 5'd22;           // P + CABAC: cabac_init_idc before slice_qp_delta
                    if (hs == 5'd16) st <= m_cab ? B_CALIGN : B_MBRD;   // IDR: SPS, PPS, slice header done
                    if (hs == 5'd22) hs <= 5'd16;           // P: deblocking-filter field (step 16) last
                    if (hs == 5'd12) hs <= 5'd24;           // first_mb_in_slice, then slice_type ... frame_num
                    if (hs == 5'd24) hs <= 5'd13;
                    if (hs == 5'd19) hs <= 5'd25;
                    if (hs == 5'd25) hs <= 5'd20;
                end
                B_MBRD: begin           // ttc_q valid next cycle
                    mh <= '0;
                    cur_tc_y <= '0; cur_tc_c <= '0;
                    if (m_cab) begin
                        cm_start <= 1'b1;
                        st <= B_CMB;
                    end else if (m_isp && m_skip) begin              // P_Skip: no syntax, counts in mb_skip_run
                        srun <= srun + 16'd1;
                        st <= B_MBEND;
                    end else st <= B_MBHDR;
                end
                B_MBHDR: begin
                    if (mh == 5'd0) top_tc <= ttc_q;
                    if (c_ready) begin
                        mh <= mh + 5'd1;
                        if (m_isp && mh == 5'd0) srun <= '0;
                        if (m_pcm && (!m_isp || mh == 5'd1)) begin
                            pi <= '0;
                            st <= B_PCMRD;
                        end else if (m_isp ? (!m_pcm && (mh == 5'd5 || (mh == 5'd4 && cbp6 == 6'd0)))
                                           : (m_i4 ? (mh == 5'd19 || (mh == 5'd18 && cbp6 == 6'd0)) : (mh == 5'd2))) begin
                            bi <= '0;
                            cur_tc_y <= '0; cur_tc_c <= '0;
                            st <= B_SEL0;
                        end
                    end
                end
                B_PCMRD: st <= B_PCMRD2;
                B_PCMRD2: st <= B_PCMWR;       // lbb_q (registered RAM data) valid
                B_PCMWR: if (c_ready) begin
                    if (pi == 7'd95) begin
                        cur_tc_y <= {16{5'd16}}; cur_tc_c <= {8{5'd16}};
                        st <= m_cab ? B_CPR : B_MBEND;
                    end else begin
                        pi <= pi + 7'd1;
                        st <= B_PCMRD;
                    end
                end
                B_SEL0: st <= B_SEL;       // registered block decode settles
                B_SEL: begin
                    if (bi == 5'd27) st <= B_MBEND;
                    else if (!b_en) begin bi <= bi + 5'd1; st <= B_SEL0; end
                    else begin
                        ld_cnt <= '0; ld_v <= 1'b0; raster <= '0;   // ld_v2 is 0 here (B_LD not active)
                        st <= B_LD;
                    end
                end
                B_LD: begin
                    if (ld_cnt < 7'(b_nw)) ld_cnt <= ld_cnt + 7'd1;
                    ld_v <= (ld_cnt < 7'(b_nw)); ld_i <= ld_cnt[1:0];
                    if (ld_v2) begin
                        for (int e = 0; e < 4; e++)
                            if (ld_i2 == 2'(e))
                                for (int k = 0; k < 4; k++)
                                    raster[(e*4+k)*13 +: 13] <= lbb_q[k*13 +: 13];
                        if (3'(ld_i2) == b_nw - 3'd1) st <= B_START;
                    end
                end
                B_START: st <= B_WAIT;
                B_WAIT: if (cv_done) begin
                    for (int k = 0; k < 16; k++)
                        if (!b_chroma && !b_ldc && {b_r, b_c} == 4'(k)) cur_tc_y[k*5 +: 5] <= cv_tc;
                    for (int k = 0; k < 8; k++)
                        if (b_chroma && !b_cdc && {b_comp, b_r[0], b_c[0]} == 3'(k)) cur_tc_c[k*5 +: 5] <= cv_tc;
                    bi <= bi + 5'd1;
                    st <= B_SEL0;
                end
                B_MBEND: begin
                    left_tc_y <= {cur_tc_y[79:75], cur_tc_y[59:55], cur_tc_y[39:35], cur_tc_y[19:15]};
                    left_tc_c <= {cur_tc_c[39:35], cur_tc_c[29:25], cur_tc_c[19:15], cur_tc_c[9:5]};
                    pkt_release <= 1'b1; pkt_rel_bank <= rb;
                    rb <= ~rb;                  // the metadata now switches to the next packet:
                    pic_end <= m_last;          // keep "last MB of the picture" for the slice-end states
                    st <= m_slast ? (m_cab ? B_CEND : ((m_isp && srun != 16'd0) ? B_RUNT : B_TRAIL)) : B_IDLE;
                end
                // ---------------- CABAC
                B_CALIGN: if (!pu_v && (c_ready || pad == 3'd0)) st <= B_MBRD;
                B_CMB: begin
                    if (cm_pcm_req && e_idle && !cm_start) st <= B_CPA;     // EncodeFlush done: write the samples
                    if (cm_done) st <= B_MBEND;
                end
                B_CPA: if (!pu_v && (c_ready || pad == 3'd0)) begin pi <= '0; st <= B_PCMRD; end
                B_CPR: st <= B_CMB;                     // engine re-initialised, binarizer continues (end_of_slice_flag)
                B_CEND: if (e_idle) st <= B_CAL0;       // EncodeFlush of end_of_slice_flag done
                B_CAL0: if (!pu_v && (c_ready || pad == 3'd0)) st <= B_CDR;
                B_CDR: if (drained) begin               // every slice byte went through emulation prevention
                    // the picture's bins and VCL NAL bytes so far (7.4.2.10 bounds the whole picture;
                    // the cabac_zero_words go to its last slice)
                    acc_bins  <= acc_bins + e_bins;
                    acc_bytes <= acc_bytes + nal_bytes;
                    st <= pic_end ? B_CZ0 : B_IDLE;
                end
                B_CZ0: begin
                    // BinCountsInNALunits <= 32/3 * NumBytesInVclNALunits + RawMbBits * PicSizeInMbs / 32 (x 96)
                    zw_lhs <= 48'({acc_bins, 6'd0}) + 48'({acc_bins, 5'd0});
                    zw_rhs <= {acc_bytes, 10'd0} + 48'({nmbs, 13'd0}) + 48'({nmbs, 10'd0});
                    zw_any <= 1'b0;
                    st <= B_CZ1;
                end
                B_CZ1: begin
                    if (!zw_more) st <= zw_any ? B_C03 : B_CEOP;
                    else if (c_ready) begin zw_rhs <= zw_rhs + 48'd3072; zw_any <= 1'b1; end
                end
                B_C03: if (c_ready) st <= B_CEOP;
                B_CEOP: if (drained && !e_ep_ov) begin eop <= 1'b1; st <= B_IDLE; end
                B_RUNT: if (c_ready) begin srun <= '0; st <= B_TRAIL; end
                B_TRAIL: if (c_ready) st <= B_IDLE;
                default: st <= B_IDLE;
            endcase
        end
    end

    // ------------------------------------------------------------------ packer + emulation prevention
    logic [7:0] pk_data;
    logic       pk_valid, pk_ready, pk_ep, pk_last;
    // 2-entry command FIFO: registers everything in front of the packer
    logic [40:0] cq0, cq1;          // {last, ep, align, len[5:0], bits[31:0]}
    logic [1:0]  cq_n;
    logic        cq_pop, pk_in_ready;
    assign c_ready = (cq_n != 2'd2);
    assign cq_push = c_valid && c_ready;
    assign cq_pop  = (cq_n != 2'd0) && pk_in_ready;
    always_ff @(posedge clk) begin
        if (!rst_n) begin
            cq_n <= '0; cq0 <= '0; cq1 <= '0;
        end else begin
            case ({cq_push, cq_pop})
                2'b10: begin
                    if (cq_n == 2'd0) cq0 <= {c_last, c_ep, c_align, c_len, c_bits};
                    else cq1 <= {c_last, c_ep, c_align, c_len, c_bits};
                    cq_n <= cq_n + 2'd1;
                end
                2'b01: begin cq0 <= cq1; cq_n <= cq_n - 2'd1; end
                2'b11: begin
                    if (cq_n == 2'd1) cq0 <= {c_last, c_ep, c_align, c_len, c_bits};
                    else begin cq0 <= cq1; cq1 <= {c_last, c_ep, c_align, c_len, c_bits}; end
                end
                default: ;
            endcase
        end
    end
    logic pk_idle, ep_ins;
    h264_bit_packer u_pk (.clk(clk), .rst_n(rst_n),
                          .in_valid(cq_n != 2'd0), .in_ready(pk_in_ready), .in_len(cq0[37:32]), .in_bits(cq0[31:0]),
                          .in_align(cq0[38]), .in_ep(cq0[39]), .in_last(cq0[40]),
                          .out_valid(pk_valid), .out_ready(pk_ready), .out_data(pk_data),
                          .out_ep(pk_ep), .out_last(pk_last), .idle(pk_idle));
    logic       e_ep_ov, e_ep_or, e_ep_ol;
    logic [7:0] e_ep_od;
    h264_ep_insert u_ep (.clk(clk), .rst_n(rst_n),
                         .in_valid(pk_valid), .in_ready(pk_ready), .in_data(pk_data), .in_ep(pk_ep),
                         .in_last(pk_last),
                         .out_valid(e_ep_ov), .out_ready(e_ep_or), .out_data(e_ep_od), .out_last(e_ep_ol), .ins(ep_ins));
    // TLAST holder: the newest byte is held until the next one arrives or the end of the picture is
    // known (CAVLC: the packer's last flag; CABAC: eop after the optional cabac_zero_words)
    logic       h_v, h_eop;
    logic [7:0] h_d;
    assign m_tvalid = h_v && (e_ep_ov || h_eop);
    assign m_tdata  = h_d;
    assign m_tlast  = h_eop;
    assign e_ep_or  = !h_v || (m_tvalid && m_tready);
    always_ff @(posedge clk) begin
        if (!rst_n) begin
            h_v <= 1'b0; h_eop <= 1'b0;
        end else begin
            if (m_tvalid && m_tready) begin h_v <= 1'b0; h_eop <= 1'b0; end
            if (e_ep_ov && e_ep_or) begin h_v <= 1'b1; h_d <= e_ep_od; h_eop <= e_ep_ol; end
            if (eop) h_eop <= 1'b1;
        end
    end
    assign drained = (cq_n == 2'd0) && pk_idle && !pk_valid;

    // bit position (mod 8) and RBSP length of the current NAL unit, emulation-prevention bytes in it.
    // Updated one cycle after the push (timing: c_len comes from the header muxes / Exp-Golomb); the
    // padding states wait while an update is pending (pu_v).
    logic       pu_v, pu_al, pu_ep;
    logic [5:0] pu_len;
    always_ff @(posedge clk) begin
        if (!rst_n) begin
            bitpos <= '0; rb_bits <= '0; ins_cnt <= '0; pu_v <= 1'b0;
        end else begin
            pu_v <= cq_push; pu_len <= c_len; pu_al <= c_align; pu_ep <= c_ep;
            if (pu_v) begin
                logic [2:0] np;
                np = bitpos + 3'(pu_len);
                bitpos <= pu_al ? 3'd0 : np;
                if (!pu_ep) rb_bits <= '0;
                else begin
                    logic [2:0] pz;
                    pz = 3'd0 - np;
                    rb_bits <= rb_bits + 32'(pu_len) + (pu_al ? 32'(pz) : 32'd0);
                end
            end
            if (pk_valid && pk_ready && !pk_ep) ins_cnt <= '0;
            else if (ep_ins) ins_cnt <= ins_cnt + 32'd1;
        end
    end
    assign pad = 3'd0 - bitpos;
    assign nal_bytes = 38'd1 + 38'(rb_bits[31:3]) + 38'(ins_cnt);
    assign zw_more = (zw_lhs > zw_rhs);

    // ------------------------------------------------------------------ CABAC engine + binarizer
    logic        cb_v, cb_r, cb_val;
    logic [1:0]  cb_k;
    logic [8:0]  cb_c;
    assign eng_sel = !(st == B_HDR || st == B_CALIGN || st == B_CPA || st == B_PCMRD || st == B_PCMRD2 ||
                       st == B_PCMWR || st == B_CAL0 || st == B_CZ1 || st == B_C03);
    h264_cabac_engine u_eng (.clk(clk), .rst_n(rst_n), .init_go(eng_init), .init_qp(m_qp),
                             .init_tab(m_isp ? m_cidc : 2'd3), .eng_reinit(st == B_CPR),
                             .b_valid(cb_v), .b_ready(cb_r), .b_kind(cb_k), .b_ctx(cb_c), .b_val(cb_val),
                             .o_valid(e_ov), .o_ready(c_ready && m_cab && eng_sel), .o_len(e_olen), .o_bits(e_obits),
                             .idle(e_idle), .bin_cnt(e_bins), .os_ovf(e_osovf));
    h264_cabac_mb #(.MAX_W(MAX_W)) u_cmb (.clk(clk), .rst_n(rst_n), .start(cm_start),
                             .isp(m_isp), .skip(m_skip), .pcm(m_pcm), .i4(m_i4), .cbpl(m_cbpl), .cbpl4(m_cbpl4),
                             .cbpc(m_cbpc), .cmode(m_cmode), .lmode(m_lmode), .mcode(m_mcode), .mvdx(m_mvdx),
                             .mvdy(m_mvdy), .mbx(m_mbx), .topav(m_topav), .last_mb(m_slast),
                             .lb_addr(cm_lb_addr), .lb_data(lbb_data),
                             .b_valid(cb_v), .b_ready(cb_r), .b_kind(cb_k), .b_ctx(cb_c), .b_val(cb_val),
                             .pcm_req(cm_pcm_req), .pcm_done(st == B_CPR), .done(cm_done));

    assign busy = (st != B_IDLE) || (cq_n != 2'd0) || pk_valid || e_ep_ov || h_v || !e_idle;

    logic unused;
    assign unused = ^{e_osovf, cv_busy, m_h[0], m_mby[7], m_mbx[7]};
endmodule
