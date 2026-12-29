# Code coverage of the run-length modules (rtl/rle/; Verilator, SVA on)

| file | line hit/points | line % | toggle hit/points | toggle % |
|---|---|---|---|---|
| cca_rle_core.sv | 69/71 | 97.18 | 1402/1481 | 94.67 |
| rle_guard.sv | 35/35 | 100.0 | 208/248 | 83.87 |
| rle_runs.sv | 12/12 | 100.0 | 347/384 | 90.36 |
| rle_top.sv | 4/4 | 100.0 | 540/585 | 92.31 |
| **total** | 120/122 | **98.36** | 2497/2698 | **92.55** |

Line coverage raw **98.36 %** (target 98 %: met); waived as unreachable: ['cca_rle_core.sv:80:elsif', 'cca_rle_core.sv:82:if'] (the area == 0 branches of ft_merge; both call sites pass live feature words, asserted by a_merge_nz_un / a_merge_nz_fl in every SVA run); after the waiver **100.0 %**.

Pass criterion: line after the waiver >= 98 % and every rle cover hit. Toggle target 90 %: met (reported, not gating). Of the 201 unhit toggle points, 61 are bits of status counters / config registers above the range the runs can reach (32-bit stall counter, 16-bit status / config fields); excluding them toggle would be 94.69 % (informational only, not the criterion).

## SVA cover properties (tb/sva/rle_sva.sv)

| cover | hits |
|---|---|
| c_alloc | 1867708 |
| c_discard | 240448 |
| c_emit | 1193405 |
| c_fifo_full | 51461764 |
| c_find_comp | 526 |
| c_find_hop | 74910 |
| c_flush | 12883946 |
| c_framing | 1697 |
| c_in_bp | 93485021 |
| c_left | 2063143 |
| c_noemit | 433855 |
| c_odd_eol | 175922 |
| c_out_bp | 22339498 |
| c_overflow | 718794 |
| c_ovl_adv | 11444833 |
| c_ovl_keep | 4957385 |
| c_pop_abort | 893 |
| c_pop_eor | 423738 |
| c_pop_extra | 116648 |
| c_pop_run | 14273064 |
| c_pop_run_eor | 964088 |
| c_rec_bp | 18306402 |
| c_skid_full | 82882051 |
| c_two_px | 57051289 |
| c_union | 346708 |
| c_zero | 1715 |

Unhit covers: none

## Missed points

**cca_rle_core.sv line**: 80:elsif, 82:if

**cca_rle_core.sv toggle**: 113:j[9], 120:rsx[19], 125:u_hiq[116], 125:u_hiq[117], 125:u_hiq[118], 125:u_hiq[119], 125:u_hiq[120], 125:u_hiq[55], 125:u_hiq[56], 125:u_hiq[57], 125:u_hiq[58], 125:u_hiq[59], 125:u_loq[120], 125:u_loq[59], 128:stall_cnt[21], 128:stall_cnt[22], 128:stall_cnt[23], 128:stall_cnt[24], 128:stall_cnt[25], 128:stall_cnt[26], 128:stall_cnt[27], 128:stall_cnt[28], 128:stall_cnt[29], 128:stall_cnt[30], 128:stall_cnt[31], 138:e_sx[19], 153:run_feat[111], 153:run_feat[112], 153:run_feat[113], 153:run_feat[114], 153:run_feat[115], 153:run_feat[116], 153:run_feat[117], 153:run_feat[118], 153:run_feat[119], 153:run_feat[120], 153:run_feat[49], 153:run_feat[50], 153:run_feat[51], 153:run_feat[52], 153:run_feat[53], 153:run_feat[54], 153:run_feat[55], 153:run_feat[56], 153:run_feat[57], 153:run_feat[58], 153:run_feat[59], 162:sc_blobs[12], 162:sc_blobs[13], 162:sc_blobs[14], 162:sc_blobs[15], 28:f_data[39], 30:cfg_w[11], 30:cfg_w[12], 30:cfg_w[13], 30:cfg_w[14], 30:cfg_w[15], 354:unused_ok, 39:st_blob_count[12], 39:st_blob_count[13]

**rle_guard.sv toggle**: 29:cfg_w[11], 29:cfg_w[12], 29:cfg_w[13], 29:cfg_w[14], 29:cfg_w[15], 46:gx[10], 46:gx[11], 46:gx[12], 46:gx[13], 46:gx[14], 46:gx[15], 46:gx[9], 46:gy[10], 46:gy[11], 46:gy[12], 46:gy[13], 46:gy[14], 46:gy[15], 46:cfg_h[11], 46:cfg_h[12], 46:cfg_h[13], 46:cfg_h[14], 46:cfg_h[15], 46:cfg_wb1[10], 46:cfg_wb1[11], 46:cfg_wb1[12], 46:cfg_wb1[13], 46:cfg_wb1[14], 46:cfg_wb1[15], 46:cfg_wb1[9], 50:w_clamped[11], 50:w_clamped[12], 50:w_clamped[13], 50:w_clamped[14], 50:w_clamped[15], 50:h_clamped[11], 50:h_clamped[12], 50:h_clamped[13], 50:h_clamped[14], 50:h_clamped[15]

**rle_runs.sv toggle**: 25:o_data[39], 31:x[0], 32:rsx[19], 40:xr[0], 40:xr[10], 40:xr[11], 40:xr[12], 40:xr[13], 40:xr[14], 40:xr[15], 40:xr[16], 40:xr[17], 40:xr[18], 40:xr[19], 41:x1r[10], 41:x1r[11], 41:x1r[12], 41:x1r[13], 41:x1r[14], 41:x1r[15], 41:x1r[16], 41:x1r[17], 41:x1r[18], 41:x1r[19], 42:yr[10], 42:yr[11], 42:yr[12], 42:yr[13], 42:yr[14], 42:yr[15], 42:yr[16], 42:yr[17], 42:yr[18], 42:yr[19], 45:sx_a[19], 49:sx_b[19], 53:o_sx[19]

**rle_top.sv toggle**: 104:q_data[39], 104:f_data[39], 132:unused_ok, 32:s_axil_bresp[0], 32:s_axil_bresp[1], 38:s_axil_rdata[21], 38:s_axil_rdata[23], 38:s_axil_rdata[24], 38:s_axil_rdata[26], 38:s_axil_rdata[27], 38:s_axil_rdata[29], 38:s_axil_rdata[31], 39:s_axil_rresp[0], 39:s_axil_rresp[1], 51:cfg_w[11], 51:cfg_w[12], 51:cfg_w[13], 51:cfg_w[14], 51:cfg_w[15], 54:st_blob_count[12], 54:st_blob_count[13], 54:st_blob_count[14], 54:st_blob_count[15], 54:st_labels_used[12], 54:st_labels_used[13], 54:st_labels_used[14], 54:st_labels_used[15], 55:st_stall_cycles[21], 55:st_stall_cycles[22], 55:st_stall_cycles[23], 55:st_stall_cycles[24], 55:st_stall_cycles[25], 55:st_stall_cycles[26], 55:st_stall_cycles[27], 55:st_stall_cycles[28], 55:st_stall_cycles[29], 55:st_stall_cycles[30], 55:st_stall_cycles[31], 57:regs_rdata[21], 57:regs_rdata[23], 57:regs_rdata[26], 57:regs_rdata[27], 57:regs_rdata[28], 57:regs_rdata[29], 57:regs_rdata[31]
