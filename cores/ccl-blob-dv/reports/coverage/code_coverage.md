# Verilator code coverage (product params, SVA on, merged over volume + random + stream + exhaustive 4x4)

| scope | line hit/points | line % | toggle hit/points | toggle % |
|---|---|---|---|---|
| axil_regs.sv | 48/48 | 100.00 | 509/583 | 87.31 |
| axis_skid.sv | 8/8 | 100.00 | 19/19 | 100.00 |
| cca_core.sv | 84/84 | 100.00 | 1283/1387 | 92.50 |
| ccl_top.sv | 0/0 | 0.00 | 385/427 | 90.16 |
| eof_scanner.sv | 39/39 | 100.00 | 525/536 | 97.95 |
| frame_guard.sv | 35/35 | 100.00 | 192/224 | 85.71 |
| morph_open3.sv | 37/41 | 90.24 | 303/333 | 90.99 |
| record_fifo.sv | 7/7 | 100.00 | 98/98 | 100.00 |
| sdp_ram.sv | 19/20 | 95.00 | 390/394 | 98.98 |
| **total** | 277/282 | **98.23** | 3704/4001 | **92.58** |

## SVA cover properties

| cover | instance | hits |
|---|---|---|
| c_abort | TOP.ccl_top.u_core.u_core_sva.c_abort | 358 |
| c_abort_idle | TOP.ccl_top.u_core.u_core_sva.c_abort_idle | 30 |
| c_chain3 | TOP.ccl_top.u_core.u_core_sva.c_chain3 | 6630 |
| c_discard | TOP.ccl_top.u_core.u_scan.u_scan_sva.c_discard | 169485 |
| c_done | TOP.ccl_top.u_core.u_core_sva.c_done | 80033 |
| c_emit | TOP.ccl_top.u_core.u_scan.u_scan_sva.c_emit | 944805 |
| c_framing | TOP.ccl_top.u_top_sva.c_framing | 753 |
| c_in_bp | TOP.ccl_top.u_top_sva.c_in_bp | 67387601 |
| c_noemit | TOP.ccl_top.u_core.u_scan.u_scan_sva.c_noemit | 476677 |
| c_out_bp | TOP.ccl_top.u_top_sva.c_out_bp | 2831068 |
| c_overflow | TOP.ccl_top.u_core.u_core_sva.c_overflow | 1018711 |
| c_rec_bp | TOP.ccl_top.u_core.u_core_sva.c_rec_bp | 728045 |
| c_stall | TOP.ccl_top.u_core.u_core_sva.c_stall | 76539252 |
| c_union | TOP.ccl_top.u_core.u_core_sva.c_union | 410070 |
| c_zero | TOP.ccl_top.u_core.u_scan.u_scan_sva.c_zero | 1147 |

Unhit covers: none

## Missed points

**axil_regs.sv toggle**: 114:rmux[21], 114:rmux[23], 114:rmux[26], 114:rmux[27], 114:rmux[28], 114:rmux[29], 114:rmux[31], 13:s_axil_bresp[0], 13:s_axil_bresp[1], 19:s_axil_rdata[21], 19:s_axil_rdata[23], 19:s_axil_rdata[26], 19:s_axil_rdata[27], 19:s_axil_rdata[28], 19:s_axil_rdata[29], 19:s_axil_rdata[31], 20:s_axil_rresp[0], 20:s_axil_rresp[1], 33:st_blob_count[12], 33:st_blob_count[13], 33:st_blob_count[14], 33:st_blob_count[15], 34:st_labels_used[12], 34:st_labels_used[13], 34:st_labels_used[14], 34:st_labels_used[15], 35:st_stall_cycles[20], 35:st_stall_cycles[21], 35:st_stall_cycles[22], 35:st_stall_cycles[23], 35:st_stall_cycles[24], 35:st_stall_cycles[25], 35:st_stall_cycles[26], 35:st_stall_cycles[27], 35:st_stall_cycles[28], 35:st_stall_cycles[29], 35:st_stall_cycles[30], 35:st_stall_cycles[31], 40:r_blob[12], 40:r_blob[13]

**cca_core.sv toggle**: 123:run_sx[19], 127:u_hiq[116], 127:u_hiq[117], 127:u_hiq[118], 127:u_hiq[119], 127:u_hiq[120], 127:u_hiq[24], 127:u_hiq[25], 127:u_hiq[26], 127:u_hiq[27], 127:u_hiq[28], 127:u_hiq[29], 127:u_hiq[55], 127:u_hiq[56], 127:u_hiq[57], 127:u_hiq[58], 127:u_hiq[59], 127:u_loq[120], 127:u_loq[29], 127:u_loq[59], 134:stall_cnt[20], 134:stall_cnt[21], 134:stall_cnt[22], 134:stall_cnt[23], 134:stall_cnt[24], 134:stall_cnt[25], 134:stall_cnt[26], 134:stall_cnt[27], 134:stall_cnt[28], 134:stall_cnt[29], 134:stall_cnt[30], 134:stall_cnt[31], 153:x17[10], 153:x17[11], 153:x17[12], 153:x17[13], 153:x17[14], 153:x17[15], 153:x17[16], 168:sc_blobs[12]

**ccl_top.sv toggle**: 122:unused_ok, 27:s_axil_bresp[0], 27:s_axil_bresp[1], 33:s_axil_rdata[21], 33:s_axil_rdata[23], 33:s_axil_rdata[26], 33:s_axil_rdata[27], 33:s_axil_rdata[28], 33:s_axil_rdata[29], 33:s_axil_rdata[31], 34:s_axil_rresp[0], 34:s_axil_rresp[1], 42:cfg_w[11], 42:cfg_w[12], 42:cfg_w[13], 42:cfg_w[14], 42:cfg_w[15], 42:cfg_h[11], 42:cfg_h[12], 42:cfg_h[13], 42:cfg_h[14], 42:cfg_h[15], 46:st_blob_count[12], 46:st_blob_count[13], 46:st_blob_count[14], 46:st_blob_count[15], 46:st_labels_used[12], 46:st_labels_used[13], 46:st_labels_used[14], 46:st_labels_used[15], 47:st_stall_cycles[20], 47:st_stall_cycles[21], 47:st_stall_cycles[22], 47:st_stall_cycles[23], 47:st_stall_cycles[24], 47:st_stall_cycles[25], 47:st_stall_cycles[26], 47:st_stall_cycles[27], 47:st_stall_cycles[28], 47:st_stall_cycles[29]

**eof_scanner.sv toggle**: 24:ft_q[29], 24:ft_q[59], 34:blob_count[12], 34:blob_count[13], 34:blob_count[14], 34:blob_count[15], 59:feat[119], 59:feat[29], 59:feat[59], 62:q_area[19], 74:f_h1[9]

**frame_guard.sv toggle**: 40:cfg_w[11], 40:cfg_w[12], 40:cfg_w[13], 40:cfg_w[14], 40:cfg_w[15], 41:cfg_h[11], 41:cfg_h[12], 41:cfg_h[13], 41:cfg_h[14], 41:cfg_h[15], 67:gx[10], 67:gx[11], 67:gx[12], 67:gx[13], 67:gx[14], 67:gx[15], 67:gy[10], 67:gy[11], 67:gy[12], 67:gy[13], 67:gy[14], 67:gy[15], 75:w_clamped[11], 75:w_clamped[12], 75:w_clamped[13], 75:w_clamped[14], 75:w_clamped[15], 75:h_clamped[11], 75:h_clamped[12], 75:h_clamped[13], 75:h_clamped[14], 75:h_clamped[15]

**morph_open3.sv line**: 103:else, 103:if, 105:else, 105:if

**morph_open3.sv toggle**: 161:cfg_w[11], 161:cfg_w[12], 161:cfg_w[13], 161:cfg_w[14], 161:cfg_w[15], 162:cfg_h[11], 162:cfg_h[12], 162:cfg_h[13], 162:cfg_h[14], 162:cfg_h[15], 34:cfg_w[11], 34:cfg_w[12], 34:cfg_w[13], 34:cfg_w[14], 34:cfg_w[15], 34:cfg_w[11], 34:cfg_w[12], 34:cfg_w[13], 34:cfg_w[14], 34:cfg_w[15], 35:cfg_h[11], 35:cfg_h[12], 35:cfg_h[13], 35:cfg_h[14], 35:cfg_h[15], 35:cfg_h[11], 35:cfg_h[12], 35:cfg_h[13], 35:cfg_h[14], 35:cfg_h[15]

**sdp_ram.sv line**: 23:else

**sdp_ram.sv toggle**: 12:wd[29], 12:wd[59], 15:rd[29], 15:rd[59]
