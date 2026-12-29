//      // verilator_coverage annotation
        // npu_top: INT8 CNN accelerator.
        // ARRAY_VARIANT selects the MAC array: 0 = Variant A (broadcast + adder trees, ARRAY_LAT 4,
        // default), 1 = Variant B (weight-stationary systolic, ARRAY_LAT 16). The default comes from
        // `NPU_ARRAY_VARIANT (e.g. -DNPU_ARRAY_VARIANT=1) or is 0. Only the array and the sideband
        // delay differ; with B, WRITE_LAT below grows by 12 (i+29), see compiler/cycle_model.py.
        // Single clock, synchronous reset, global clock enable ce = !(res_tvalid && !res_tready).
        //
        // Datapath timing (issue cycle i of an activation, i = sequencer state cycle):
        //   i    sequencer computes the im2col / pool address, issue sideband (combinational)
        //   i+1  issue register (stage I): per-bank ASRAM raddr/re, WSRAM/PSRAM raddr straight from flops
        //   i+2  ASRAM data, zero-pad mux -> act register
        //   i+3  array input (+ w_swap)     i+7  psum valid (ARRAY_LAT = 4) -> ACC read address
        //   i+8  ACC data, sum register     i+9  ACC write (non-last K-tile) or PPU input (last K-tile)
        //   i+17 PPU output -> dst write (ASRAM bank or logit buffer)       (WRITE_LAT = 17, B: 29)
        // Every sequencer -> datapath signal goes through stage I, so the relative timing of weight
        // loads, swaps, activations and PSRAM loads is unchanged (KT_MIN / P_PRO unchanged); only the
        // issue -> write latency (D_ISSUE 2 -> 3) grows by 1, and the pool issue -> write latency by 2
        // (POOL_LAT 2 -> 4: stage I plus the stage-P read-data register in front of the max compare).
        `ifndef NPU_ARRAY_VARIANT
        `define NPU_ARRAY_VARIANT 0
        `endif
        // COLS (design-space sweep, default 8): output-channel lanes of the MAC array = PPU lanes =
        // N-tile width. ROWS stays 8, so the HWC8 activation layout is unchanged. WSRAM words are
        // COLS bytes wide, PSRAM holds COLS entries per N-tile (COLS = 16: two banks, even / odd
        // entry, so the 8-cycle prologue still loads all 16), ASRAM banks are asram_bank (sdp_ram.sv).
        // Variant B: ARRAY_LAT = 8 + COLS. Set with -DNPU_COLS=4|8|16.
        `ifndef NPU_COLS
        `define NPU_COLS 8
        `endif
        module npu_top #(
            parameter int ARRAY_VARIANT = `NPU_ARRAY_VARIANT,
            parameter int COLS          = `NPU_COLS
        ) (
            input  logic         clk,
            input  logic         rst,
            // AXI4-Lite
            input  logic [7:0]   s_axil_awaddr,
            input  logic         s_axil_awvalid,
            output logic         s_axil_awready,
            input  logic [31:0]  s_axil_wdata,
            input  logic [3:0]   s_axil_wstrb,
            input  logic         s_axil_wvalid,
            output logic         s_axil_wready,
            output logic [1:0]   s_axil_bresp,
            output logic         s_axil_bvalid,
            input  logic         s_axil_bready,
            input  logic [7:0]   s_axil_araddr,
            input  logic         s_axil_arvalid,
            output logic         s_axil_arready,
            output logic [31:0]  s_axil_rdata,
            output logic [1:0]   s_axil_rresp,
            output logic         s_axil_rvalid,
            input  logic         s_axil_rready,
            // image stream
            input  logic [7:0]   s_axis_img_tdata,
            input  logic         s_axis_img_tvalid,
            output logic         s_axis_img_tready,
            input  logic         s_axis_img_tlast,
            input  logic [0:0]   s_axis_img_tuser,
            // result stream
            output logic [31:0]  m_axis_res_tdata,
            output logic         m_axis_res_tvalid,
            input  logic         m_axis_res_tready,
            output logic         m_axis_res_tlast,
            output logic         irq,
            // v2.1 AXI4 master to DRAM (64-bit data, INCR bursts, one burst outstanding; ARSIZE/AWSIZE = 8 bytes)
            output logic [31:0]  m_axi_araddr,
            output logic [7:0]   m_axi_arlen,
            output logic         m_axi_arvalid,
            input  logic         m_axi_arready,
            input  logic [63:0]  m_axi_rdata,
            input  logic         m_axi_rvalid,
            output logic         m_axi_rready,
            output logic [31:0]  m_axi_awaddr,
            output logic [7:0]   m_axi_awlen,
            output logic         m_axi_awvalid,
            input  logic         m_axi_awready,
            output logic [63:0]  m_axi_wdata,
            output logic         m_axi_wvalid,
            input  logic         m_axi_wready,
            output logic         m_axi_wlast,
            input  logic         m_axi_bvalid,
            output logic         m_axi_bready,
            // debug
            output logic [63:0]  dbg_pe_active,
            output logic [3:0]   dbg_layer,
            output logic         dbg_tile0_issue
        );
            localparam int ARRAY_LAT = (ARRAY_VARIANT == 1) ? 8 + COLS : 4;
            localparam int CW = COLS * 8;     // WSRAM word / PPU output vector width
            localparam int PPU_LAT   = 8;
        
            logic ce;
            assign ce = !(m_axis_res_tvalid && !m_axis_res_tready);
        
            // ------------------------------------------------------------ AXI regs
            logic ctrl_run, soft_reset, oneshot;
            logic [10:0] num_layers;
            logic busy, done_pulse;
            logic mem_we, mem_re;
            logic [2:0] mem_sel;
            logic [13:0] mem_addr;   // v2.2: 14 bits (bit 13 = EXP tables in the VPU table window)
            logic [127:0] mem_wdata, mem_rdata;
            logic [31:0] perf_total, perf_mac, perf_wload, perf_ppu, perf_pool, img_count;
            logic [511:0] perf_layer;
            logic ld_err;
        
            axil_regs u_regs (
                .clk(clk), .rst(rst),
                .s_axil_awaddr(s_axil_awaddr), .s_axil_awvalid(s_axil_awvalid), .s_axil_awready(s_axil_awready),
                .s_axil_wdata(s_axil_wdata), .s_axil_wstrb(s_axil_wstrb), .s_axil_wvalid(s_axil_wvalid),
                .s_axil_wready(s_axil_wready), .s_axil_bresp(s_axil_bresp), .s_axil_bvalid(s_axil_bvalid),
                .s_axil_bready(s_axil_bready), .s_axil_araddr(s_axil_araddr), .s_axil_arvalid(s_axil_arvalid),
                .s_axil_arready(s_axil_arready), .s_axil_rdata(s_axil_rdata), .s_axil_rresp(s_axil_rresp),
                .s_axil_rvalid(s_axil_rvalid), .s_axil_rready(s_axil_rready),
                .ctrl_run(ctrl_run), .soft_reset(soft_reset), .oneshot(oneshot), .num_layers(num_layers), .irq(irq),
                .busy(busy), .done_set(done_pulse && ce && !crst), .err_set(ld_err && ce && !crst), .err_code_in(4'd1),
                .mem_we(mem_we), .mem_re(mem_re), .mem_sel(mem_sel), .mem_addr(mem_addr),
                .mem_wdata(mem_wdata), .mem_rdata(mem_rdata),
                .perf_total(perf_total), .perf_mac(perf_mac), .perf_wload(perf_wload), .perf_ppu(perf_ppu),
                .perf_pool(perf_pool), .img_count(img_count), .perf_layer(perf_layer)
            );
        
            // Core reset: registered (rst || SOFT_RESET), so the high-fanout reset / clock-enable nets
            // start at a flop instead of the rst pin + a LUT. The FSMs therefore reset one cycle after
            // the CTRL write; during that cycle (crst = 1) the externally visible effects of the old
            // state are masked below (image TREADY, result TVALID/TLAST, DONE/ERROR set), and axil_regs
            // accepts no AXI transaction in the soft_reset and crst cycles (AWREADY/WREADY/ARREADY low),
            // so a host access issued after the CTRL write's B response never sees the stale BUSY.
            // Together this matches the unregistered reset (tested in REGTEST soft-reset cases).
            logic crst;
 10627892     always_ff @(posedge clk) crst <= rst || soft_reset;
        
            // ------------------------------------------------------------ sequencer
            logic desc_re; logic [9:0] desc_raddr; logic [255:0] desc_rdata; logic [127:0] desc_lo, desc_hi;
            // *_c: combinational sequencer outputs (issue cycle i); registered in stage I below
            logic ws_re_c; logic [12:0] ws_raddr_c; logic [2:0] ws_row_c; logic [CW-1:0] ws_rdata;
            logic ps_re_c; logic [10:0] ps_raddr_c; logic [2:0] ps_lane_c; logic ps_hi_c, ps_bc_c, ps_tmpl_c;
            logic add_issue_c, add_sec_c, add_bc_c; logic [1:0] alu_op;
            // v2.0 VPU sideband and WCOPY commands
            logic v_issue_c, v_first_c, v_last_c, v_blast_c; logic [2:0] v_kind_c, v_lane_c; logic [3:0] v_nl_c;
            logic [10:0] v_dst_c;
            logic wc_wr_c, wc_cw_c, wc_pw_c; logic [2:0] wc_r_c; logic [12:0] wc_waddr_c; logic [10:0] wc_paddr_c;
            logic [4:0] lut_slot; logic [1:0] exp_slot; logic mean_axis, wc_trans; logic [8:0] wc_zpa; logic [7:0] wc_negzw;
            logic img_patch; logic [3:0] img_psz;
            logic plr_we; logic [9:0] plr_waddr; logic [31:0] plr_wdata;
            // v2.1 DMA
            logic dma_push, dma_full; logic [53:0] dma_cmd; logic [2:0] dma_cnt;
            logic dsw_we; logic [1:0] dsw_mem; logic [12:0] dsw_addr; logic [63:0] dsw_data; logic [3:0] dsw_phi;
            logic dsr_re, dsr_bank; logic [10:0] dsr_addr; logic [63:0] dsr_data;
            logic [(COLS == 16 ? 136 : 68)-1:0] ps_rdata;   // COLS 16: {odd entry, even entry}
            logic src_re_c; logic [10:0] src_raddr_c; logic src_bank_c;
            logic act_issue_c, act_zero_c, act_first_c, act_last_c, act_blast_c, w_swap_issue_c;
            logic [7:0] pad_byte;
            logic [9:0] act_acc_addr_c; logic [10:0] act_dst_addr_c;
            logic pool_issue_c, pool_first_c, pool_last_c, pool_blast_c; logic [10:0] pool_dst_addr_c;
            logic dbg_tile0_c;
            logic wr_last, dst_half, dst_two;
            logic [1:0] dst_sel; logic rmode; logic [7:0] zp_out, act_min; logic [4:0] n_classes;
            logic img_active, img_started, img_done, img_packed, img_pad; logic [7:0] img_h, img_w;
            logic res_start, res_done;
        
            sequencer #(.COLS(COLS)) u_seq (
                .clk(clk), .rst(crst), .ce(ce),
                .run(ctrl_run), .oneshot(oneshot), .num_layers(num_layers), .busy(busy), .done_pulse(done_pulse),
                .desc_re(desc_re), .desc_raddr(desc_raddr), .desc_rdata(desc_rdata),
                .ws_re(ws_re_c), .ws_raddr(ws_raddr_c), .ws_row(ws_row_c),
                .ps_re(ps_re_c), .ps_raddr(ps_raddr_c), .ps_lane(ps_lane_c), .ps_hi(ps_hi_c),
                .ps_bc(ps_bc_c), .ps_tmpl(ps_tmpl_c),
                .add_issue(add_issue_c), .add_sec(add_sec_c), .add_bc(add_bc_c), .alu_op(alu_op),
                .v_issue(v_issue_c), .v_kind(v_kind_c), .v_first(v_first_c), .v_last(v_last_c), .v_blast(v_blast_c),
                .v_lane(v_lane_c), .v_nl(v_nl_c), .v_dst(v_dst_c),
                .wc_wr(wc_wr_c), .wc_cw(wc_cw_c), .wc_r(wc_r_c), .wc_waddr(wc_waddr_c), .wc_pw(wc_pw_c), .wc_paddr(wc_paddr_c),
                .lut_slot(lut_slot), .exp_slot(exp_slot), .mean_axis(mean_axis), .wc_trans(wc_trans), .wc_zpa(wc_zpa),
                .wc_negzw(wc_negzw),
                .src_re(src_re_c), .src_raddr(src_raddr_c), .src_bank(src_bank_c),
                .act_issue(act_issue_c), .act_zero(act_zero_c), .pad_byte(pad_byte), .act_first(act_first_c), .act_last(act_last_c),
                .act_blast(act_blast_c), .act_acc_addr(act_acc_addr_c), .act_dst_addr(act_dst_addr_c),
                .w_swap_issue(w_swap_issue_c),
                .pool_issue(pool_issue_c), .pool_first(pool_first_c), .pool_last(pool_last_c), .pool_blast(pool_blast_c),
                .pool_dst_addr(pool_dst_addr_c), .wr_last(wr_last), .dst_half(dst_half), .dst_two(dst_two),
                .dst_sel(dst_sel), .rmode(rmode), .zp_out(zp_out), .act_min(act_min), .n_classes(n_classes),
                .img_active(img_active), .img_h(img_h), .img_w(img_w),
                .img_packed(img_packed), .img_pad(img_pad), .img_patch(img_patch), .img_psz(img_psz),
                .img_started(img_started), .img_done(img_done),
                .res_start(res_start), .res_done(res_done),
                .perf_total(perf_total), .perf_mac(perf_mac), .perf_wload(perf_wload), .perf_ppu(perf_ppu),
                .perf_pool(perf_pool), .img_count(img_count), .perf_layer(perf_layer),
                .plr_we(plr_we), .plr_waddr(plr_waddr), .plr_wdata(plr_wdata),
                .dma_push(dma_push), .dma_cmd(dma_cmd), .dma_full(dma_full), .dma_cnt(dma_cnt),
                .dbg_layer(dbg_layer), .dbg_tile0(dbg_tile0_c)
            );
        
            // ------------------------------------------------------------ v2.1 DMA engine
            dma_engine u_dma (
                .clk(clk), .rst(crst), .ce(ce),
                .cmd_push(ce && dma_push), .cmd(dma_cmd), .full(dma_full), .cnt(dma_cnt),
                .m_araddr(m_axi_araddr), .m_arlen(m_axi_arlen), .m_arvalid(m_axi_arvalid), .m_arready(m_axi_arready),
                .m_rdata(m_axi_rdata), .m_rvalid(m_axi_rvalid), .m_rready(m_axi_rready),
                .m_awaddr(m_axi_awaddr), .m_awlen(m_axi_awlen), .m_awvalid(m_axi_awvalid), .m_awready(m_axi_awready),
                .m_wdata(m_axi_wdata), .m_wvalid(m_axi_wvalid), .m_wready(m_axi_wready), .m_wlast(m_axi_wlast),
                .m_bvalid(m_axi_bvalid), .m_bready(m_axi_bready),
                .sw_we(dsw_we), .sw_mem(dsw_mem), .sw_addr(dsw_addr), .sw_data(dsw_data), .sw_phi(dsw_phi),
                .sr_re(dsr_re), .sr_bank(dsr_bank), .sr_addr(dsr_addr), .sr_data(dsr_data)
            );
            logic dma_a_we, dma_b_we, dma_w_we, dma_p_we;
            assign dma_a_we = dsw_we && dsw_mem == 2'd0;
            assign dma_b_we = dsw_we && dsw_mem == 2'd1;
            assign dma_w_we = dsw_we && dsw_mem == 2'd2;
            assign dma_p_we = dsw_we && dsw_mem == 2'd3;
            logic dsr_bank_q;
 310101     always_ff @(posedge clk) if (ce && dsr_re) dsr_bank_q <= dsr_bank;
        
            // ------------------------------------------------------------ stage I (i+1): issue register
            // The im2col / pool address adders end here; the RAM read addresses come straight from
            // these flops (ASRAM: one raddr/re register per bank, only the AXI window mux follows).
            logic ws_re, ps_re, a_re_i, b_re_i, src_bank;
            logic [12:0] ws_raddr; logic [2:0] ws_row; logic [10:0] ps_raddr; logic [2:0] ps_lane; logic ps_hi, ps_bc, ps_tmpl;
            logic add_issue, add_sec, add_bc;
            logic v_issue, v_first, v_last, v_blast; logic [2:0] v_kind, v_lane; logic [3:0] v_nl; logic [10:0] v_dst;
            logic wc_wr, wc_cw, wc_pw; logic [2:0] wc_r; logic [12:0] wc_waddr; logic [10:0] wc_paddr;
            logic [10:0] a_raddr_i, b_raddr_i;
            logic act_issue, act_zero, act_first, act_last, act_blast, w_swap_issue;
            logic [9:0] act_acc_addr; logic [10:0] act_dst_addr;
            logic pool_issue, pool_first, pool_last, pool_blast; logic [10:0] pool_dst_addr;
 10627892     always_ff @(posedge clk) begin
 000066         if (crst) begin
 000066             ws_re <= 1'b0; ps_re <= 1'b0; a_re_i <= 1'b0; b_re_i <= 1'b0;
 000066             act_issue <= 1'b0; w_swap_issue <= 1'b0; pool_issue <= 1'b0; dbg_tile0_issue <= 1'b0;
 000066             add_issue <= 1'b0; v_issue <= 1'b0; wc_wr <= 1'b0; wc_cw <= 1'b0; wc_pw <= 1'b0;
 000528         end else if (ce) begin
 10627298             ws_re <= ws_re_c; ps_re <= ps_re_c;
 10627298             a_re_i <= src_re_c && !src_bank_c; b_re_i <= src_re_c && src_bank_c;
 10627298             act_issue <= act_issue_c; w_swap_issue <= w_swap_issue_c; pool_issue <= pool_issue_c;
 10627298             add_issue <= add_issue_c; v_issue <= v_issue_c;
 10627298             wc_wr <= wc_wr_c; wc_cw <= wc_cw_c; wc_pw <= wc_pw_c;
 10627298             dbg_tile0_issue <= dbg_tile0_c;
                end
            end
 10627892     always_ff @(posedge clk) begin
 000528         if (ce) begin
 10627364             ws_raddr <= ws_raddr_c; ws_row <= ws_row_c; ps_raddr <= ps_raddr_c; ps_lane <= ps_lane_c;
 10627364             ps_hi <= ps_hi_c; add_sec <= add_sec_c; add_bc <= add_bc_c; ps_bc <= ps_bc_c; ps_tmpl <= ps_tmpl_c;
 10627364             v_kind <= v_kind_c; v_first <= v_first_c; v_last <= v_last_c; v_blast <= v_blast_c;
 10627364             v_lane <= v_lane_c; v_nl <= v_nl_c; v_dst <= v_dst_c;
 10627364             wc_r <= wc_r_c; wc_waddr <= wc_waddr_c; wc_paddr <= wc_paddr_c;
                    // separate enables keep yosys opt_merge from folding the two bank registers
 3372279             if (!src_bank_c) a_raddr_i <= src_raddr_c;
 3372279             if (src_bank_c)  b_raddr_i <= src_raddr_c;
 10627364             src_bank <= src_bank_c;
 10627364             act_zero <= act_zero_c; act_first <= act_first_c; act_last <= act_last_c;
 10627364             act_blast <= act_blast_c; act_acc_addr <= act_acc_addr_c; act_dst_addr <= act_dst_addr_c;
 10627364             pool_first <= pool_first_c; pool_last <= pool_last_c; pool_blast <= pool_blast_c;
 10627364             pool_dst_addr <= pool_dst_addr_c;
                end
            end
        
            // ------------------------------------------------------------ image loader
            logic ld_we; logic [10:0] ld_waddr; logic [63:0] ld_wdata;
            img_loader u_ld (
                .clk(clk), .rst(crst), .ce(ce), .active(img_active && !crst), .img_h(img_h), .img_w(img_w),
                .packed_taps(img_packed), .img_pad(img_pad), .patch_mode(img_patch), .patch_p(img_psz),
                .s_tdata(s_axis_img_tdata), .s_tvalid(s_axis_img_tvalid), .s_tlast(s_axis_img_tlast),
                .s_tuser(s_axis_img_tuser[0]), .s_tready(s_axis_img_tready),
                .we(ld_we), .waddr(ld_waddr), .wdata(ld_wdata), .started(img_started), .done(img_done), .err(ld_err)
            );
        
            // ------------------------------------------------------------ memories
            // AXI window accesses only happen while !busy (enforced in axil_regs), when the
            // core issues nothing, so a simple OR/priority mux is sufficient.
            // v2.0 windows: 5 = DESC high half, 6 = per-layer cycle counts (read), 7 = VPU tables (write: < 8192 LUT
            // byte, 8192.. EXP word; v2.2)
            logic axi_desc_we, axi_ws_we, axi_ps_we, axi_a_we, axi_b_we, axi_deschi_we, axi_tab_we;
            logic axi_desc_re, axi_ws_re, axi_ps_re, axi_a_re, axi_b_re, axi_deschi_re, axi_plr_re;
 000003     always_comb begin
 000003         axi_desc_we = mem_we && (mem_sel == 3'd2);
 000003         axi_ws_we   = mem_we && (mem_sel == 3'd0);
 000003         axi_ps_we   = mem_we && (mem_sel == 3'd1);
 000003         axi_a_we    = mem_we && (mem_sel == 3'd3);
 000003         axi_b_we    = mem_we && (mem_sel == 3'd4);
 000003         axi_deschi_we = mem_we && (mem_sel == 3'd5);
 000003         axi_tab_we  = mem_we && (mem_sel == 3'd7);
 000003         axi_desc_re = mem_re && (mem_sel == 3'd2);
 000003         axi_ws_re   = mem_re && (mem_sel == 3'd0);
 000003         axi_ps_re   = mem_re && (mem_sel == 3'd1);
 000003         axi_a_re    = mem_re && (mem_sel == 3'd3);
 000003         axi_b_re    = mem_re && (mem_sel == 3'd4);
 000003         axi_deschi_re = mem_re && (mem_sel == 3'd5);
 000003         axi_plr_re  = mem_re && (mem_sel == 3'd6);
            end
        
            // v2.1: 1,024 descriptors (DESC 1024 x 256 b) and 1,024 per-layer cycle counters
            sdp_ram #(.DW(128), .AW(10)) u_desc (
                .clk(clk), .we(axi_desc_we), .waddr(mem_addr[9:0]), .wdata(mem_wdata),
                .re(axi_desc_re || (ce && desc_re)), .raddr(axi_desc_re ? mem_addr[9:0] : desc_raddr), .rdata(desc_lo)
            );
            sdp_ram #(.DW(128), .AW(10)) u_desc_hi (
                .clk(clk), .we(axi_deschi_we), .waddr(mem_addr[9:0]), .wdata(mem_wdata),
                .re(axi_deschi_re || (ce && desc_re)), .raddr(axi_deschi_re ? mem_addr[9:0] : desc_raddr), .rdata(desc_hi)
            );
            assign desc_rdata = {desc_hi, desc_lo};
            logic [31:0] plr_rdata;
            sdp_ram #(.DW(32), .AW(10)) u_perf_layers (
                .clk(clk), .we(plr_we), .waddr(plr_waddr), .wdata(plr_wdata),
                .re(axi_plr_re), .raddr(mem_addr[9:0]), .rdata(plr_rdata)
            );
            // WSRAM / PSRAM: AXI window or the WCOPY layer's writes (never in the same cycle: AXI only while idle)
            logic vws_we, vps_we; logic [12:0] vws_waddr; logic [63:0] vws_wdata; logic [10:0] vps_waddr; logic [67:0] vps_wdata;
            logic [CW-1:0] ws_wd;
            generate
                if (COLS == 8) begin : g_wsw8
                    assign ws_wd = axi_ws_we ? mem_wdata[CW-1:0] : (vws_we ? vws_wdata : dsw_data);
                end else begin : g_wswn
                    assign ws_wd = mem_wdata[CW-1:0];
                    /* verilator lint_off UNUSEDSIGNAL */
                    logic unused_vws;
                    assign unused_vws = ^vws_wdata;   // DMA into WSRAM is COLS = 8 only (compiler)
                    /* verilator lint_on UNUSEDSIGNAL */
                end
            endgenerate
            sdp_ram #(.DW(CW), .AW(13)) u_wsram (
                .clk(clk), .we(axi_ws_we || vws_we || (ce && dma_w_we)),
                .waddr(axi_ws_we ? mem_addr[12:0] : (vws_we ? vws_waddr : dsw_addr)), .wdata(ws_wd),
                .re(axi_ws_re || (ce && ws_re)), .raddr(axi_ws_re ? mem_addr[12:0] : ws_raddr), .rdata(ws_rdata)
            );
            logic [67:0] ps_win;   // AXI window view of the PSRAM entry at mem_addr
            generate
                if (COLS == 16) begin : g_ps16
                    // entry e lives in bank e[0] at e[6:1]; the sequencer's ps_raddr is the pair index
                    /* verilator lint_off UNUSEDSIGNAL */
                    logic unused_pr;
                    assign unused_pr = ps_raddr[10] ^ vps_we ^ (^vps_waddr) ^ (^vps_wdata) ^ dma_p_we ^ (^dsw_phi);
                    /* verilator lint_on UNUSEDSIGNAL */
                    logic [67:0] ps_e, ps_o;
                    sdp_ram #(.DW(68), .AW(10)) u_psram_e (
                        .clk(clk), .we(axi_ps_we && !mem_addr[0]), .waddr(mem_addr[10:1]), .wdata(mem_wdata[67:0]),
                        .re(axi_ps_re || (ce && ps_re)), .raddr(axi_ps_re ? mem_addr[10:1] : ps_raddr[9:0]), .rdata(ps_e)
                    );
                    sdp_ram #(.DW(68), .AW(10)) u_psram_o (
                        .clk(clk), .we(axi_ps_we && mem_addr[0]), .waddr(mem_addr[10:1]), .wdata(mem_wdata[67:0]),
                        .re(axi_ps_re || (ce && ps_re)), .raddr(axi_ps_re ? mem_addr[10:1] : ps_raddr[9:0]), .rdata(ps_o)
                    );
                    assign ps_rdata = {ps_o, ps_e};
                    assign ps_win   = mem_addr[0] ? ps_o : ps_e;   // mem_addr is static during a window read
                end else begin : g_ps
                    sdp_ram #(.DW(68), .AW(11)) u_psram (
                        .clk(clk), .we(axi_ps_we || vps_we || (ce && dma_p_we)),
                        .waddr(axi_ps_we ? mem_addr[10:0] : (vps_we ? vps_waddr : dsw_addr[10:0])),
                        .wdata(axi_ps_we ? mem_wdata[67:0] : (vps_we ? vps_wdata : {dsw_phi, dsw_data})),
                        .re(axi_ps_re || (ce && ps_re)), .raddr(axi_ps_re ? mem_addr[10:0] : ps_raddr), .rdata(ps_rdata)
                    );
                    assign ps_win = ps_rdata;
                end
            endgenerate
        
            // dst write port (from PPU or pool); COLS 4: byte enables (half word), COLS 16: word pair
            logic dst_we; logic [10:0] dst_waddr; logic [63:0] dst_wdata, dst_wdata2; logic [7:0] dst_wbe;
            logic dst_we2;
            logic [63:0] a_rdata, b_rdata, src_rdata;
            logic a_we, b_we; logic [10:0] a_waddr, b_waddr; logic [63:0] a_wdata, b_wdata;
            logic [7:0] a_wbe, b_wbe; logic a_we2, b_we2;
 000003     always_comb begin
                // v2.1: DMA writes (the compiler never lets them meet a datapath write to the same bank)
 000003         a_we = axi_a_we || (ce && ld_we) || (ce && dma_a_we) || (ce && dst_we && dst_sel == 2'd0);
 000003         a_waddr = axi_a_we ? mem_addr[10:0] : (ld_we ? ld_waddr : (dma_a_we ? dsw_addr[10:0] : dst_waddr));
 000003         a_wdata = axi_a_we ? mem_wdata[63:0] : (ld_we ? ld_wdata : (dma_a_we ? dsw_data : dst_wdata));
 000003         a_wbe   = (axi_a_we || ld_we || dma_a_we) ? 8'hFF : dst_wbe;
 000003         a_we2   = !axi_a_we && !ld_we && !dma_a_we && ce && dst_we2 && dst_sel == 2'd0;
 000003         b_we = axi_b_we || (ce && dma_b_we) || (ce && dst_we && dst_sel == 2'd1);
 000003         b_waddr = axi_b_we ? mem_addr[10:0] : (dma_b_we ? dsw_addr[10:0] : dst_waddr);
 000003         b_wdata = axi_b_we ? mem_wdata[63:0] : (dma_b_we ? dsw_data : dst_wdata);
 000003         b_wbe   = (axi_b_we || dma_b_we) ? 8'hFF : dst_wbe;
 000003         b_we2   = !axi_b_we && !dma_b_we && ce && dst_we2 && dst_sel == 2'd1;
            end
            asram_bank #(.COLS(COLS)) u_asram_a (
                .clk(clk), .we(a_we), .waddr(a_waddr), .wdata(a_wdata), .wbe(a_wbe), .we2(a_we2), .wdata2(dst_wdata2),
                .re(axi_a_re || (ce && a_re_i) || (dsr_re && !dsr_bank)),
                .raddr(axi_a_re ? mem_addr[10:0] : ((dsr_re && !dsr_bank) ? dsr_addr : a_raddr_i)), .rdata(a_rdata)
            );
            asram_bank #(.COLS(COLS)) u_asram_b (
                .clk(clk), .we(b_we), .waddr(b_waddr), .wdata(b_wdata), .wbe(b_wbe), .we2(b_we2), .wdata2(dst_wdata2),
                .re(axi_b_re || (ce && b_re_i) || (dsr_re && dsr_bank)),
                .raddr(axi_b_re ? mem_addr[10:0] : ((dsr_re && dsr_bank) ? dsr_addr : b_raddr_i)), .rdata(b_rdata)
            );
        
            // AXI read data mux (mem_sel is static during a window read)
 000003     always_comb begin
 000003         mem_rdata = 128'd0;
 000003         case (mem_sel)
 650442             3'd0:    mem_rdata[CW-1:0] = ws_rdata;
 081350             3'd1:    mem_rdata = {60'd0, ps_win};
 031489             3'd2:    mem_rdata = desc_lo;
 3264190             3'd3:    mem_rdata = {64'd0, a_rdata};
 3437699             3'd4:    mem_rdata = {64'd0, b_rdata};
 1764591             3'd5:    mem_rdata = desc_hi;
 009636             3'd6:    mem_rdata = {96'd0, plr_rdata};
 1388498             default: mem_rdata = 128'd0;
                endcase
            end
        
            // ------------------------------------------------------------ stage A (i+2): RAM data
            logic sa_act, sa_zero, sa_swap, sa_first, sa_last, sa_blast, sa_bank;
            logic [9:0] sa_acc; logic [10:0] sa_dst;
            logic sa_pool, sa_pfirst, sa_plast, sa_pblast; logic [10:0] sa_pdst;
            logic wl_valid; logic [2:0] wl_row;
            logic pl_valid; logic [2:0] pl_lane; logic pl_hi, pl_bc, pl_tmpl;
            logic sa_add, sa_asec, sa_abc;
            logic sa_v, sa_vfirst, sa_vlast, sa_vblast; logic [2:0] sa_vkind, sa_vlane; logic [3:0] sa_vnl; logic [10:0] sa_vdst;
 10627892     always_ff @(posedge clk) begin
 000066         if (crst) begin
 000066             sa_act <= 1'b0; sa_swap <= 1'b0; sa_pool <= 1'b0; wl_valid <= 1'b0; pl_valid <= 1'b0;
 000066             sa_add <= 1'b0; sa_v <= 1'b0;
 000528         end else if (ce) begin
 10627298             sa_act <= act_issue; sa_swap <= w_swap_issue; sa_pool <= pool_issue;
 10627298             sa_add <= add_issue; sa_v <= v_issue;
 10627298             wl_valid <= ws_re; pl_valid <= ps_re;
                end
            end
 10627892     always_ff @(posedge clk) begin
 000528         if (ce) begin
 10627364             sa_zero <= act_zero; sa_first <= act_first; sa_last <= act_last; sa_blast <= act_blast;
 10627364             sa_acc <= act_acc_addr; sa_dst <= act_dst_addr; sa_bank <= src_bank;
 10627364             sa_pfirst <= pool_first; sa_plast <= pool_last; sa_pblast <= pool_blast; sa_pdst <= pool_dst_addr;
 10627364             wl_row <= ws_row; pl_lane <= ps_lane; pl_hi <= ps_hi; sa_asec <= add_sec; sa_abc <= add_bc;
 10627364             pl_bc <= ps_bc; pl_tmpl <= ps_tmpl;
 10627364             sa_vkind <= v_kind; sa_vfirst <= v_first; sa_vlast <= v_last; sa_vblast <= v_blast;
 10627364             sa_vlane <= v_lane; sa_vnl <= v_nl; sa_vdst <= v_dst;
                end
            end
            assign src_rdata = sa_bank ? b_rdata : a_rdata;
            assign dsr_data = dsr_bank_q ? b_rdata : a_rdata;
        
            // ------------------------------------------------------------ PPU parameter registers
            // lane g is loaded from PSRAM read pl_lane = g (COLS 16: pair g/2, bank g%2; COLS 4: the
            // prologue reads 8 entries, lanes 4..7 do not exist and those reads are ignored)
            logic [COLS*32-1:0] p_bias; logic [COLS*31-1:0] p_mult; logic [COLS*5-1:0] p_rs;
            genvar g;
            generate
                for (g = 0; g < COLS; g = g + 1) begin : g_par
                    localparam int PB = (COLS == 16) ? (g % 2) * 68 : 0;
                    /* verilator lint_off WIDTHTRUNC */
                    localparam logic [2:0] PL = (COLS == 16) ? g / 2 : g;
                    /* verilator lint_on WIDTHTRUNC */
 85023136             always_ff @(posedge clk) begin
 186752                 if (ce && pl_valid && !pl_tmpl && (pl_bc || (!pl_hi && pl_lane == PL))) begin
 186752                     p_bias[g*32 +: 32] <= ps_rdata[PB +: 32];
 186752                     p_mult[g*31 +: 31] <= ps_rdata[PB + 32 +: 31];
 186752                     p_rs[g*5 +: 5]     <= ps_rdata[PB + 63 +: 5];
                        end
                    end
                end
            endgenerate
        
            // ADD input parameters (v1.4): PSRAM entries p_base+8 / +9 = {c (s32, low 10 bits used), M, rs}
            logic [9:0] add_c1, add_c2; logic [30:0] add_m1, add_m2; logic [4:0] add_rs1, add_rs2;
 10627892     always_ff @(posedge clk) begin
 002169         if (ce && pl_valid && pl_hi && pl_lane == 3'd0) begin
 002169             add_c1 <= ps_rdata[9:0]; add_m1 <= ps_rdata[62:32]; add_rs1 <= ps_rdata[67:63];
                end
 002169         if (ce && pl_valid && pl_hi && pl_lane == 3'd1) begin
 002169             add_c2 <= ps_rdata[9:0]; add_m2 <= ps_rdata[62:32]; add_rs2 <= ps_rdata[67:63];
                end
            end
        
            // ------------------------------------------------------------ stage B (i+3): array input
            logic sb_act, sb_swap; logic [63:0] sb_word;
            localparam int SW = 1 + 1 + 1 + 10 + 11;   // first, last, blast, acc addr, dst addr
            logic [SW-1:0] sb_side;
 10627892     always_ff @(posedge clk) begin
 000066         if (crst) begin
 000066             sb_act <= 1'b0; sb_swap <= 1'b0;
 000528         end else if (ce) begin
 10627298             sb_act <= sa_act; sb_swap <= sa_swap;
                end
            end
 10627892     always_ff @(posedge clk) begin
 000528         if (ce) begin
 10627364             sb_word <= sa_zero ? {8{pad_byte}} : src_rdata;   // v2.2: TFLite pads with the input zero point
 10627364             sb_side <= {sa_first, sa_last, sa_blast, sa_acc, sa_dst};
                end
            end
        
            logic psum_valid; logic [COLS*20-1:0] psum; logic [COLS*8-1:0] pe_all;
            generate
                if (COLS >= 8) begin : g_dbg_pe
                    assign dbg_pe_active = pe_all[63:0];
                end else begin : g_dbg_pe_n
                    assign dbg_pe_active = {{(64 - COLS * 8){1'b0}}, pe_all};
                end
            endgenerate
            /* verilator lint_off UNUSEDSIGNAL */
            logic unused_pe_hi;   // COLS 16: only the first 64 PE activity bits reach the debug port
            assign unused_pe_hi = ^pe_all;
            /* verilator lint_on UNUSEDSIGNAL */
            generate
                if (ARRAY_VARIANT == 1) begin : g_arr_b
                    mac_array_b #(.LAT(ARRAY_LAT), .COLS(COLS)) u_array (
                        .clk(clk), .rst(crst), .ce(ce),
                        .act_valid(sb_act), .act_in(sb_word),
                        .wl_valid(wl_valid), .wl_row(wl_row), .wl_data(ws_rdata),
                        .w_swap(sb_swap),
                        .psum_valid(psum_valid), .psum_out(psum), .pe_active(pe_all)
                    );
                end else begin : g_arr_a
                    mac_array_a #(.LAT(ARRAY_LAT), .COLS(COLS)) u_array (
                        .clk(clk), .rst(crst), .ce(ce),
                        .act_valid(sb_act), .act_in(sb_word),
                        .wl_valid(wl_valid), .wl_row(wl_row), .wl_data(ws_rdata),
                        .w_swap(sb_swap),
                        .psum_valid(psum_valid), .psum_out(psum), .pe_active(pe_all)
                    );
                end
            endgenerate
        
            // sideband delay matching the array latency
            logic [SW-1:0] side_d [0:ARRAY_LAT-1];
 10627892     always_ff @(posedge clk) begin
 000528         if (ce) begin
 10627364             side_d[0] <= sb_side;
 10627364             for (int k = 1; k < ARRAY_LAT; k++) side_d[k] <= side_d[k-1];
                end
            end
            logic p_first, p_last, p_blast; logic [9:0] p_acc; logic [10:0] p_dst;
            assign {p_first, p_last, p_blast, p_acc, p_dst} = side_d[ARRAY_LAT-1];
        
            // ------------------------------------------------------------ ACC read-modify-write
            logic s2_v, s2_blast; logic [10:0] s2_dst; logic [COLS*32-1:0] s2_sum;
            acc_unit #(.SW(12), .COLS(COLS)) u_acc (
                .clk(clk), .rst(crst), .ce(ce),
                .in_valid(psum_valid), .in_psum(psum), .in_first(p_first), .in_last(p_last), .in_addr(p_acc),
                .in_side({p_blast, p_dst}),
                .out_valid(s2_v), .out_sum(s2_sum), .out_side({s2_blast, s2_dst})
            );
        
            // ------------------------------------------------------------ ADD unit (v1.4)
            // input: stage-P read data (i+3) of the two operand reads; output: s32 sums into the PPU
            logic pr_add, pr_asec;
            logic pr_pool, pr_first, pr_last, pr_blast; logic [10:0] pr_dst; logic [63:0] pr_data;   // stage P (MAXPOOL / ADD)
            logic pr_v, pr_vfirst, pr_vlast, pr_vblast; logic [2:0] pr_vkind, pr_vlane; logic [3:0] pr_vnl; logic [10:0] pr_vdst;
            logic add_vo; logic [255:0] add_sum; logic add_blast; logic [10:0] add_dst;
            // v2.0: vpu_alu = the v1.4 ADD input stage plus SUB and MUL (alu_op 0 for every v1.4 ADD)
            vpu_alu #(.SW(12)) u_add (
                .clk(clk), .rst(crst), .ce(ce), .op(alu_op),
                .in_valid(pr_add), .in_sec(pr_asec), .in_data(pr_data), .in_side({pr_blast, pr_dst}),
                .c1(add_c1), .m1(add_m1), .rs1(add_rs1), .c2(add_c2), .m2(add_m2), .rs2(add_rs2),
                .out_valid(add_vo), .out_sum(add_sum), .out_side({add_blast, add_dst})
            );
            // v2.0 vector unit
            logic vd_we, vd_blast, mean_v, mean_blast; logic [10:0] vd_addr, mean_dst; logic [63:0] vd_data;
            logic [255:0] mean_acc;
            vpu_core u_vpu (
                .clk(clk), .rst(crst), .ce(ce),
                .lut_slot(lut_slot), .exp_slot(exp_slot), .mean_axis(mean_axis), .wc_trans(wc_trans), .wc_zpa(wc_zpa),
                .wc_negzw(wc_negzw),
                .tab_we(axi_tab_we), .tab_waddr(mem_addr), .tab_wdata(mem_wdata[31:0]),
                .tmpl_v(pl_valid && pl_tmpl), .ps_rdata(ps_rdata[67:0]),
                .v_valid(pr_v), .v_kind(pr_vkind), .v_first(pr_vfirst), .v_last(pr_vlast), .v_blast(pr_vblast),
                .v_lane(pr_vlane), .v_nl(pr_vnl), .v_dst(pr_vdst), .data(pr_data),
                .wc_wr(wc_wr), .wc_cw(wc_cw), .wc_r(wc_r), .wc_waddr(wc_waddr), .wc_pw(wc_pw), .wc_paddr(wc_paddr),
                .dst_we(vd_we), .dst_addr(vd_addr), .dst_data(vd_data), .dst_blast(vd_blast),
                .mean_v(mean_v), .mean_acc(mean_acc), .mean_blast(mean_blast), .mean_dst(mean_dst),
                .ws_we(vws_we), .ws_waddr(vws_waddr), .ws_wdata(vws_wdata),
                .ps_we(vps_we), .ps_waddr(vps_waddr), .ps_wdata(vps_wdata)
            );
            logic ppu_in_v; logic [COLS*32-1:0] ppu_in_acc;
            logic ppu_in_blast; logic [10:0] ppu_in_dst;
            generate
                if (COLS == 8) begin : g_add8
                    assign ppu_in_v = s2_v || add_vo || mean_v;
                    assign ppu_in_acc = add_vo ? add_sum : (mean_v ? mean_acc : s2_sum);
                    assign ppu_in_blast = add_vo ? add_blast : (mean_v ? mean_blast : s2_blast);
                    assign ppu_in_dst = add_vo ? add_dst : (mean_v ? mean_dst : s2_dst);
                end else begin : g_addn
                    // ADD / DW / v2.0 ops are COLS = 8 only (the compiler refuses them for other COLS)
                    /* verilator lint_off UNUSEDSIGNAL */
                    logic unused_add;
                    assign unused_add = add_vo ^ (^add_sum) ^ add_blast ^ (^add_dst) ^ mean_v ^ (^mean_acc) ^ mean_blast ^
                                        (^mean_dst);
                    /* verilator lint_on UNUSEDSIGNAL */
                    assign ppu_in_v = s2_v;
                    assign ppu_in_acc = s2_sum;
                    assign ppu_in_blast = s2_blast;
                    assign ppu_in_dst = s2_dst;
                end
            endgenerate
        
            // ------------------------------------------------------------ PPU
            logic ppu_vo; logic [CW-1:0] q_s8, q_u8;
            ppu #(.COLS(COLS)) u_ppu (
                .clk(clk), .rst(crst), .ce(ce), .in_valid(ppu_in_v), .acc(ppu_in_acc),
                .bias(p_bias), .mult(p_mult), .rs(p_rs), .mode({COLS{rmode}}),
                .zp_out({COLS{zp_out}}), .act_min({COLS{act_min}}),
                .out_valid(ppu_vo), .q_s8(q_s8), .q_u8(q_u8)
            );
            logic [11:0] pside_d [0:PPU_LAT-1];   // blast, dst addr
 10627892     always_ff @(posedge clk) begin
 000528         if (ce) begin
 10627364             pside_d[0] <= {ppu_in_blast, ppu_in_dst};
 10627364             for (int k = 1; k < PPU_LAT; k++) pside_d[k] <= pside_d[k-1];
                end
            end
            logic q_blast; logic [10:0] q_dst;
            assign {q_blast, q_dst} = pside_d[PPU_LAT-1];
        
            // ------------------------------------------------------------ MAXPOOL datapath
            // stage P (i+3): the ASRAM read data is registered before the lane-wise compare, so the
            // BRAM clock-to-out (~5.8 ns on ECP5 -6) does not feed the 8-bit compare + max mux.
 10627892     always_ff @(posedge clk) begin
 000066         if (crst) begin
 000066             pr_pool <= 1'b0; pr_add <= 1'b0; pr_v <= 1'b0;
 000528         end else if (ce) begin
 10627298             pr_pool <= sa_pool; pr_add <= sa_add; pr_v <= sa_v;
                end
            end
 10627892     always_ff @(posedge clk) begin
 000528         if (ce) begin
 10627364             pr_asec <= sa_asec;
 10627364             pr_first <= sa_pfirst; pr_last <= sa_plast; pr_blast <= sa_pblast; pr_dst <= sa_pdst;
                    // v2.0 BIN operand 2 with one value per row: lane 0 broadcast to all lanes
 10627364             pr_data <= (sa_add && sa_abc) ? {8{src_rdata[7:0]}} : src_rdata;
 10627364             pr_vkind <= sa_vkind; pr_vfirst <= sa_vfirst; pr_vlast <= sa_vlast; pr_vblast <= sa_vblast;
 10627364             pr_vlane <= sa_vlane; pr_vnl <= sa_vnl; pr_vdst <= sa_vdst;
                end
            end
            logic [63:0] pmax, pmax_n;
            logic pw_v, pw_blast; logic [10:0] pw_addr; logic [63:0] pw_data;
            generate
                for (g = 0; g < 8; g = g + 1) begin : g_pmax
                    assign pmax_n[g*8 +: 8] = (pr_first || pr_data[g*8 +: 8] > pmax[g*8 +: 8]) ?
                                              pr_data[g*8 +: 8] : pmax[g*8 +: 8];
                end
            endgenerate
 10627892     always_ff @(posedge clk) begin
 000066         if (crst) pw_v <= 1'b0;
 000528         else if (ce) pw_v <= pr_pool && pr_last;
            end
 10627892     always_ff @(posedge clk) begin
 000528         if (ce) begin
 180864             if (pr_pool) pmax <= pmax_n;
 10627364             pw_data <= pmax_n; pw_addr <= pr_dst; pw_blast <= pr_blast;
                end
            end
        
            // ------------------------------------------------------------ dst write
            // dst_half / dst_two are block constants of the sequencer (stable until the block's last write)
            logic [63:0] q_w0, q_w1; logic [7:0] q_be;
            generate
                if (COLS == 16) begin : g_q16
                    assign q_w0 = q_u8[63:0]; assign q_w1 = q_u8[127:64]; assign q_be = 8'hFF;
                end else if (COLS == 4) begin : g_q4
                    assign q_w0 = {q_u8, q_u8}; assign q_w1 = 64'd0; assign q_be = dst_half ? 8'hF0 : 8'h0F;
                end else begin : g_q8
                    assign q_w0 = q_u8; assign q_w1 = 64'd0; assign q_be = 8'hFF;
                end
            endgenerate
 000003     always_comb begin
 000003         dst_we     = ppu_vo || pw_v || vd_we;
 000003         dst_waddr  = ppu_vo ? q_dst : (vd_we ? vd_addr : pw_addr);
 000003         dst_wdata  = ppu_vo ? q_w0 : (vd_we ? vd_data : pw_data);
 000003         dst_wbe    = ppu_vo ? q_be : 8'hFF;
 000003         dst_we2    = ppu_vo && dst_two;
 000003         dst_wdata2 = q_w1;
 000003         wr_last    = (ppu_vo && q_blast) || (pw_v && pw_blast) || (vd_we && vd_blast);
            end
        
            // ------------------------------------------------------------ result
            // crst masks the packet in the cycle before the registered reset takes effect (see crst)
            logic res_tvalid, res_tlast;
            assign m_axis_res_tvalid = res_tvalid && !crst;
            assign m_axis_res_tlast  = res_tlast && !crst;
            // logit vector position: COLS 8: word q_dst[0]; COLS 4: {word, half}; COLS 16: always 0
            logic [1:0] lw_pos;
            assign lw_pos = (COLS == 4) ? {q_dst[0], dst_half} : ((COLS == 16) ? 2'd0 : {1'b0, q_dst[0]});
            result_unit #(.COLS(COLS)) u_res (
                .clk(clk), .rst(crst), .ce(ce),
                .lw_en(ppu_vo && dst_sel == 2'd2 && q_dst[10:1] == 10'd0), .lw_pos(lw_pos), .lw_data(q_s8),
                .start(res_start), .n_classes(n_classes), .done(res_done),
                .m_tdata(m_axis_res_tdata), .m_tvalid(res_tvalid), .m_tlast(res_tlast),
                .m_tready(m_axis_res_tready)
            );
        endmodule
        
