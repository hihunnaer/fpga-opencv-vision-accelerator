# Code coverage of the new modules (label recycling + iCE40 demo; Verilator, SVA on)

| file | line hit/points | line % | toggle hit/points | toggle % |
|---|---|---|---|---|
| axil_regs_rc.sv | 49/49 | 100.0 | 559/679 | 82.33 |
| cca_core_rc.sv | 125/125 | 100.0 | 1664/1793 | 92.81 |
| ccl_top_rc.sv | 0/0 | 0.0 | 410/475 | 86.32 |
| fwft_fifo.sv | 10/10 | 100.0 | 128/128 | 100.0 |
| ice40_vga_core.sv | 59/60 | 98.33 | 339/515 | 65.83 |
| spram16k.sv | 5/5 | 100.0 | 48/48 | 100.0 |
| spram_pair.sv | 3/3 | 100.0 | 82/82 | 100.0 |
| vga_overlay.sv | 45/46 | 97.83 | 568/646 | 87.93 |
| vga_pattern.sv | 61/63 | 96.83 | 260/276 | 94.2 |
| **total** | 357/361 | **98.89** | 4058/4642 | **87.42** |

Pass criterion: line >= 98 % and every rc cover hit. Toggle target 90 %: NOT MET (reported, not gating). Of the 584 unhit toggle points, 459 are bits of status counters / config registers above the range the runs can reach (32-bit blob / allocation / stall counters, 16-bit demo counters, WIDTH/HEIGHT above MAX_W); excluding them toggle would be 97.01 % (informational only, not the criterion).

## SVA cover properties (tb/sva/ccl_sva_rc.sv)

| cover | hits |
|---|---|
| c_rc_abort_idle | 62 |
| c_rc_abort_mid | 555 |
| c_rc_alloc | 2640488 |
| c_rc_blobs_64k | 2 |
| c_rc_cand_dup | 104350 |
| c_rc_cand_nonroot | 372408 |
| c_rc_cand_open | 10757958 |
| c_rc_compress | 11560 |
| c_rc_done | 148644 |
| c_rc_emit_mid | 1850274 |
| c_rc_emit_vrow | 179519 |
| c_rc_filtered | 89763 |
| c_rc_framing | 1115 |
| c_rc_in_bp | 149180998 |
| c_rc_out_bp | 39114122 |
| c_rc_overflow | 2056 |
| c_rc_peak_bound | 18374 |
| c_rc_rec_bp | 19845681 |
| c_rc_recycle | 1966212 |
| c_rc_release | 215526 |
| c_rc_release_eof | 18361 |
| c_rc_stall_in | 156014147 |
| c_rc_union | 484604 |

Unhit covers: none

## Missed points

**axil_regs_rc.sv toggle**: 118:rmux[23], 118:rmux[26], 118:rmux[27], 118:rmux[28], 118:rmux[29], 118:rmux[31], 15:s_axil_bresp[0], 15:s_axil_bresp[1], 21:s_axil_rdata[23], 21:s_axil_rdata[26], 21:s_axil_rdata[27], 21:s_axil_rdata[28], 21:s_axil_rdata[29], 21:s_axil_rdata[31], 22:s_axil_rresp[0], 22:s_axil_rresp[1], 35:st_blob_count[17], 35:st_blob_count[19], 35:st_blob_count[20], 35:st_blob_count[21], 35:st_blob_count[22], 35:st_blob_count[23], 35:st_blob_count[24], 35:st_blob_count[25], 35:st_blob_count[26], 35:st_blob_count[27], 35:st_blob_count[28], 35:st_blob_count[29], 35:st_blob_count[30], 35:st_blob_count[31], 36:st_peak_live[10], 36:st_peak_live[11], 36:st_peak_live[12], 36:st_peak_live[13], 36:st_peak_live[14], 36:st_peak_live[15], 37:st_allocs[17], 37:st_allocs[19], 37:st_allocs[20], 37:st_allocs[21], 37:st_allocs[22], 37:st_allocs[23], 37:st_allocs[24], 37:st_allocs[25], 37:st_allocs[26], 37:st_allocs[27], 37:st_allocs[28], 37:st_allocs[29], 37:st_allocs[30], 37:st_allocs[31], 38:st_stall_cycles[22], 38:st_stall_cycles[23], 38:st_stall_cycles[24], 38:st_stall_cycles[25], 38:st_stall_cycles[26], 38:st_stall_cycles[27], 38:st_stall_cycles[28], 38:st_stall_cycles[29], 38:st_stall_cycles[30], 38:st_stall_cycles[31]

**cca_core_rc.sv toggle**: 111:ft_wd[59], 111:ft_q[59], 148:feat[59], 156:run_sx[19], 160:u_hiq[116], 160:u_hiq[117], 160:u_hiq[118], 160:u_hiq[119], 160:u_hiq[120], 160:u_hiq[55], 160:u_hiq[56], 160:u_hiq[57], 160:u_hiq[58], 160:u_hiq[59], 160:u_loq[120], 160:u_loq[59], 167:stall_cnt[22], 167:stall_cnt[23], 167:stall_cnt[24], 167:stall_cnt[25], 167:stall_cnt[26], 167:stall_cnt[27], 167:stall_cnt[28], 167:stall_cnt[29], 167:stall_cnt[30], 167:stall_cnt[31], 167:blob_cnt[19], 167:blob_cnt[20], 167:blob_cnt[21], 167:blob_cnt[22], 167:blob_cnt[23], 167:blob_cnt[24], 167:blob_cnt[25], 167:blob_cnt[26], 167:blob_cnt[27], 167:blob_cnt[28], 167:blob_cnt[29], 167:blob_cnt[30], 167:blob_cnt[31], 167:alloc_cnt[19], 167:alloc_cnt[20], 167:alloc_cnt[21], 167:alloc_cnt[22], 167:alloc_cnt[23], 167:alloc_cnt[24], 167:alloc_cnt[25], 167:alloc_cnt[26], 167:alloc_cnt[27], 167:alloc_cnt[28], 167:alloc_cnt[29], 167:alloc_cnt[30], 167:alloc_cnt[31], 189:x17[10], 189:x17[11], 189:x17[12], 189:x17[13], 189:x17[14], 189:x17[15], 189:x17[16], 244:run_feat[111]

**ccl_top_rc.sv toggle**: 126:unused_ok, 30:s_axil_bresp[0], 30:s_axil_bresp[1], 36:s_axil_rdata[23], 36:s_axil_rdata[26], 36:s_axil_rdata[27], 36:s_axil_rdata[28], 36:s_axil_rdata[29], 36:s_axil_rdata[31], 37:s_axil_rresp[0], 37:s_axil_rresp[1], 45:cfg_w[11], 45:cfg_w[12], 45:cfg_w[13], 45:cfg_w[14], 45:cfg_w[15], 45:cfg_h[11], 45:cfg_h[12], 45:cfg_h[13], 45:cfg_h[14], 45:cfg_h[15], 49:st_blob_count[17], 49:st_blob_count[19], 49:st_blob_count[20], 49:st_blob_count[21], 49:st_blob_count[22], 49:st_blob_count[23], 49:st_blob_count[24], 49:st_blob_count[25], 49:st_blob_count[26], 49:st_blob_count[27], 49:st_blob_count[28], 49:st_blob_count[29], 49:st_blob_count[30], 49:st_blob_count[31], 49:st_allocs[17], 49:st_allocs[19], 49:st_allocs[20], 49:st_allocs[21], 49:st_allocs[22], 49:st_allocs[23], 49:st_allocs[24], 49:st_allocs[25], 49:st_allocs[26], 49:st_allocs[27], 49:st_allocs[28], 49:st_allocs[29], 49:st_allocs[30], 49:st_allocs[31], 50:st_peak_live[10], 50:st_peak_live[11], 50:st_peak_live[12], 50:st_peak_live[13], 50:st_peak_live[14], 50:st_peak_live[15], 51:st_stall_cycles[22], 51:st_stall_cycles[23], 51:st_stall_cycles[24], 51:st_stall_cycles[25], 51:st_stall_cycles[26]

**ice40_vga_core.sv line**: 70:case

**ice40_vga_core.sv toggle**: 124:st_ovf, 125:r_data[28], 125:st_blobs[10], 125:st_blobs[11], 125:st_blobs[12], 125:st_blobs[13], 125:st_blobs[14], 125:st_blobs[15], 125:st_blobs[16], 125:st_blobs[17], 125:st_blobs[18], 125:st_blobs[19], 125:st_blobs[20], 125:st_blobs[21], 125:st_blobs[22], 125:st_blobs[23], 125:st_blobs[24], 125:st_blobs[25], 125:st_blobs[26], 125:st_blobs[27], 125:st_blobs[28], 125:st_blobs[29], 125:st_blobs[30], 125:st_blobs[31], 125:st_blobs[8], 125:st_blobs[9], 125:st_allocs[11], 125:st_allocs[12], 125:st_allocs[13], 125:st_allocs[14], 125:st_allocs[15], 125:st_allocs[16], 125:st_allocs[17], 125:st_allocs[18], 125:st_allocs[19], 125:st_allocs[20], 125:st_allocs[21], 125:st_allocs[22], 125:st_allocs[23], 125:st_allocs[24], 125:st_allocs[25], 125:st_allocs[26], 125:st_allocs[27], 125:st_allocs[28], 125:st_allocs[29], 125:st_allocs[30], 125:st_allocs[31], 125:st_stall[15], 125:st_stall[16], 125:st_stall[17], 125:st_stall[18], 125:st_stall[19], 125:st_stall[20], 125:st_stall[21], 125:st_stall[22], 125:st_stall[23], 125:st_stall[24], 125:st_stall[25], 125:st_stall[26], 125:st_stall[27]

**vga_overlay.sv line**: 143:if

**vga_overlay.sv toggle**: 113:fed[10], 113:fed[11], 113:fed[12], 113:fed[13], 113:fed[14], 113:fed[15], 113:fed[9], 113:markers_drawn[10], 113:markers_drawn[11], 113:markers_drawn[12], 113:markers_drawn[13], 113:markers_drawn[14], 113:markers_drawn[15], 113:markers_drawn[9], 113:discard_to[10], 113:discard_to[11], 113:discard_to[12], 113:discard_to[13], 113:discard_to[14], 113:discard_to[15], 113:discard_to[6], 113:discard_to[7], 113:discard_to[8], 113:discard_to[9], 129:cy_base[0], 129:cy_base[1], 129:cy_base[2], 18:r_data[28], 183:unused_ok, 29:st_late[10], 29:st_late[11], 29:st_late[12], 29:st_late[13], 29:st_late[14], 29:st_late[15], 29:st_late[5], 29:st_late[6], 29:st_late[7], 29:st_late[8], 29:st_late[9], 30:st_box_drop[0], 30:st_box_drop[10], 30:st_box_drop[11], 30:st_box_drop[12], 30:st_box_drop[13], 30:st_box_drop[14], 30:st_box_drop[15], 30:st_box_drop[1], 30:st_box_drop[2], 30:st_box_drop[3], 30:st_box_drop[4], 30:st_box_drop[5], 30:st_box_drop[6], 30:st_box_drop[7], 30:st_box_drop[8], 30:st_box_drop[9], 31:st_markers[10], 31:st_markers[11], 31:st_markers[12], 31:st_markers[13]

**vga_pattern.sv line**: 47:if, 52:if

**vga_pattern.sv toggle**: 17:o_lum[0], 28:ax[0], 28:ax[1], 28:dy[0], 28:dy[9], 28:gx[0], 28:gx[9], 28:gy[9], 30:scroll[9], 65:ddx[10], 66:ddy[10], 66:ddy[9], 77:a_ddx[10], 77:a_ddy[10], 77:a_ddy[9], 82:lum[0]
