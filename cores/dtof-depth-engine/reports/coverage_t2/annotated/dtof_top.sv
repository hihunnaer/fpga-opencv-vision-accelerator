//      // verilator_coverage annotation
        // dtof_top — dToF photon-to-depth engine (docs/spec.md).
        //
        //   s_axis_evt -> [binning, pixel/frame tracking, per-pixel cfg packing] -> hist_unit (ping-pong
        //   histogram) -> scan stream -> peak_unit (FIR, argmax, divider, scaler) -> m_axis_depth / m_axis_hist
        //   axil_regs: register map, shadow (staging/active) registers, counters, sticky error flags.
        // Optional scan / peak paths (spec §4.T, §5.T; selected by BPC_P / TOP2_P, default 1 / 0 = the path above):
        //   BPC_P = 4            : hist_unit4 (4 bins per scan beat) -> peak_unit4 (4-lane FIR / argmax); COATES_P = 0
        //   BPC_P = 1, TOP2_P = 1: hist_unit -> coates_unit -> scan_gb14 (1 -> 4 bins per beat) -> peak_unit4
        //   TOP2_P = 1 adds the top-2 peak search (CTRL.bit2): a second depth word per pixel when enabled.
        //
        // The input path has no buffering: s_axis_evt_tready = hist_unit.in_ready, so back-pressure appears
        // only on the first beat of a pixel (bank swap) and during the post-reset clear. The register values
        // applied to the beat on the bus are the *staging* values when that beat is a SOF first beat (the
        // active copy is loaded when it is accepted), otherwise the active ones; hist_unit samples the
        // per-pixel cfg with the TLAST beat, so each pixel carries its own frame's parameters downstream.
        module dtof_top #(
          parameter int LOG2B_P    = 10,
          parameter int OFIFO_LOG2 = 3,
          parameter int COATES_P   = 1,    // 1: optional Coates pile-up correction (CTRL.bit0, SHOTS; spec §4.2a)
          parameter int FOURIER_P  = 0,    // 1: optional compressive Fourier-domain mode (CTRL.bit1; spec §4.F)
          parameter int BPC_P      = 1,    // histogram scan bins per clock: 1 (default) or 4 (needs COATES_P = 0)
          parameter int TOP2_P     = 0     // 1: optional top-2 peak search (CTRL.bit2; spec §4.T)
        ) (
 34771492   input  logic        clk,
 000162   input  logic        rst,
          // AXI4-Lite slave
 012440   input  logic        s_axil_awvalid,
 012521   output logic        s_axil_awready,
 000002   input  logic [7:0]  s_axil_awaddr,
 012440   input  logic        s_axil_wvalid,
 012521   output logic        s_axil_wready,
 002699   input  logic [31:0] s_axil_wdata,
 002294   input  logic [3:0]  s_axil_wstrb,
 012440   output logic        s_axil_bvalid,
 6630607   input  logic        s_axil_bready,
%000000   output logic [1:0]  s_axil_bresp,
 003888   input  logic        s_axil_arvalid,
 003969   output logic        s_axil_arready,
%000000   input  logic [7:0]  s_axil_araddr,
 003888   output logic        s_axil_rvalid,
 6911357   input  logic        s_axil_rready,
 000016   output logic [31:0] s_axil_rdata,
%000000   output logic [1:0]  s_axil_rresp,
          // event input
 006881   input  logic [15:0] s_axis_evt_tdata,
 001172   input  logic        s_axis_evt_tuser,
 041515   input  logic        s_axis_evt_tlast,
 1098426   input  logic        s_axis_evt_tvalid,
 056657   output logic        s_axis_evt_tready,
          // depth output
 012635   output logic [31:0] m_axis_depth_tdata,
 001416   output logic        m_axis_depth_tuser,
 002252   output logic        m_axis_depth_tlast,
 056242   output logic        m_axis_depth_tvalid,
 2337485   input  logic        m_axis_depth_tready,
          // debug histogram output
 000072   output logic [15:0] m_axis_hist_tdata,
 001166   output logic        m_axis_hist_tlast,
 114144   output logic        m_axis_hist_tvalid,
 2244813   input  logic        m_axis_hist_tready
        );
          localparam int CFG_P = 104;                          // fields used by peak_unit
          localparam int CFG_C = (COATES_P != 0) ? 121 : 104;  // + {coates_en, shots[15:0]} for coates_unit
          localparam int CFG_W = CFG_C + ((TOP2_P != 0) ? 1 : 0);   // + top-2 enable (MSB) for peak_unit4
          localparam bit NEWPK = (BPC_P != 1) || (TOP2_P != 0);    // peak_unit4 path
        
          // unsupported parameter combinations stop elaboration (instance of an undefined module)
          generate
            if (!(BPC_P == 1 || BPC_P == 4) || (BPC_P == 4 && COATES_P != 0) || (FOURIER_P != 0 && NEWPK)
                || (BPC_P == 4 && LOG2B_P < 4)) begin : g_bad_params
              dtof_top_unsupported_parameter_combination u_bad ();
            end
          endgenerate
        
          // ---------------------------------------------------------------- input handshake
 041649   logic first_q;                  // next accepted beat is the first beat of a pixel
 001218   logic hu_in_ready, acc, sel_stg, load;
 000081   logic f_first_ok;               // Fourier unit: a first beat may be accepted (1 when FOURIER_P = 0)
 1098426   logic hu_in_valid;              // TVALID as seen by hist_unit: a first beat is held while !f_first_ok
          assign hu_in_valid       = s_axis_evt_tvalid && (!first_q || f_first_ok);
          assign s_axis_evt_tready = hu_in_ready && (!first_q || f_first_ok);
          assign acc     = hu_in_valid && hu_in_ready;
          assign sel_stg = s_axis_evt_tvalid && first_q && s_axis_evt_tuser;
          assign load    = acc && first_q && s_axis_evt_tuser;
        
          // ---------------------------------------------------------------- registers
 000002   logic [11:0] cur_wm1, cur_hm1;
 000132   logic [3:0]  cur_l;
 000008   logic [31:0] cur_taps, cur_tdet;
 000060   logic [15:0] cur_mm, cur_off;
 000034   logic [4:0]  cur_cs;
 000004   logic [23:0] cur_dbg;
 000082   logic        cur_coates;
 000024   logic [15:0] cur_shots;
%000000   logic        cur_fourier;
 000053   logic        cur_top2;
 008210   logic        sat_pulse, pix_out;
 000036   logic [2:0]  ev_err;
        
          axil_regs #(.LOG2B_P(LOG2B_P), .AW(8), .COATES_P(COATES_P), .FOURIER_P(FOURIER_P), .BPC_P(BPC_P),
                      .TOP2_P(TOP2_P)) u_regs (
            .clk(clk), .rst(rst),
            .s_axil_awvalid(s_axil_awvalid), .s_axil_awready(s_axil_awready), .s_axil_awaddr(s_axil_awaddr),
            .s_axil_wvalid(s_axil_wvalid), .s_axil_wready(s_axil_wready), .s_axil_wdata(s_axil_wdata),
            .s_axil_wstrb(s_axil_wstrb),
            .s_axil_bvalid(s_axil_bvalid), .s_axil_bready(s_axil_bready), .s_axil_bresp(s_axil_bresp),
            .s_axil_arvalid(s_axil_arvalid), .s_axil_arready(s_axil_arready), .s_axil_araddr(s_axil_araddr),
            .s_axil_rvalid(s_axil_rvalid), .s_axil_rready(s_axil_rready), .s_axil_rdata(s_axil_rdata),
            .s_axil_rresp(s_axil_rresp),
            .sel_stg(sel_stg), .load(load),
            .cur_wm1(cur_wm1), .cur_hm1(cur_hm1), .cur_l(cur_l), .cur_taps(cur_taps), .cur_tdet(cur_tdet),
            .cur_mm(cur_mm), .cur_off(cur_off), .cur_cs(cur_cs), .cur_dbg(cur_dbg),
            .cur_coates(cur_coates), .cur_shots(cur_shots), .cur_fourier(cur_fourier), .cur_top2(cur_top2),
            .ev_frame(load), .ev_photon(acc && s_axis_evt_tdata[15]), .ev_sat(sat_pulse),
            .ev_stall(s_axis_evt_tvalid && !s_axis_evt_tready), .ev_pixel(pix_out), .ev_err(ev_err)
          );
        
          // ---------------------------------------------------------------- binning
 1464599   logic [9:0]         tdc;
 296769   logic [9:0]         bin10;
 296769   logic [LOG2B_P-1:0] bin;
          assign tdc   = s_axis_evt_tdata[9:0];
          assign bin10 = tdc >> (4'd10 - cur_l);
          assign bin   = bin10[LOG2B_P-1:0];
        
          // ---------------------------------------------------------------- pixel / frame tracking
          // per-pixel state (valid while the pixel's beats are being accepted)
 000004   logic [11:0] col_q, col_nxt_q;      // column of current pixel / of the next non-SOF pixel
 000047   logic [24:0] ras_q, ras_nxt_q;      // raster index (bit 24 = beyond 2^24, saturating)
 000740   logic        sof_q;
          // frame state for the error flags
 000002   logic [11:0] frow_q;                // completed rows in the frame (saturates at H-1 + full)
 001077   logic        full_q;                // pixels_in_frame == W_eff*H_eff
 000973   logic        nonempty_q;            // pixels_in_frame > 0
        
 001164   logic        fsof;                  // offered beat is a SOF first beat
 000004   logic [11:0] cur_col;
 000047   logic [24:0] cur_ras;
 001164   logic        cur_sof, eol, dbg_hit;
 000002   logic [11:0] b_frow;
 001073   logic        b_full, b_nonempty;
        
          assign fsof       = first_q && s_axis_evt_tuser;
          assign cur_col    = first_q ? (s_axis_evt_tuser ? 12'd0 : col_nxt_q) : col_q;
          assign cur_ras    = first_q ? (s_axis_evt_tuser ? 25'd0 : ras_nxt_q) : ras_q;
          assign cur_sof    = first_q ? s_axis_evt_tuser : sof_q;
          assign eol        = (cur_col == cur_wm1);
          assign dbg_hit    = (cur_ras == {1'b0, cur_dbg});
          assign b_frow     = fsof ? 12'd0 : frow_q;
          assign b_full     = fsof ? 1'b0  : full_q;
          assign b_nonempty = fsof ? 1'b0  : nonempty_q;
        
          assign ev_err[0] = load && nonempty_q && !full_q;          // short frame
          assign ev_err[1] = acc && s_axis_evt_tlast && b_full;      // overrun
          assign ev_err[2] = acc && !first_q && s_axis_evt_tuser;    // SOF on a non-first beat
        
 17385746   always_ff @(posedge clk) begin
 000405     if (rst) begin
 000405       first_q    <= 1'b1;
 000405       col_q      <= '0;
 000405       col_nxt_q  <= '0;
 000405       ras_q      <= '0;
 000405       ras_nxt_q  <= '0;
 000405       sof_q      <= 1'b0;
 000405       frow_q     <= '0;
 000405       full_q     <= 1'b0;
 000405       nonempty_q <= 1'b0;
 6297100     end else if (acc) begin
 6297100       first_q <= s_axis_evt_tlast;
 6297100       col_q   <= cur_col;
 6297100       ras_q   <= cur_ras;
 6297100       sof_q   <= cur_sof;
 6297100       frow_q     <= b_frow;
 6297100       full_q     <= b_full;
 6297100       nonempty_q <= b_nonempty;
 029946       if (s_axis_evt_tlast) begin
 029946         col_nxt_q  <= eol ? 12'd0 : cur_col + 12'd1;
 029946         ras_nxt_q  <= cur_ras[24] ? cur_ras : cur_ras + 25'd1;
 029946         nonempty_q <= 1'b1;
 009292         if (eol && !b_full) begin
 000601           if (b_frow == cur_hm1) full_q <= 1'b1;
 008691           else                         frow_q <= b_frow + 12'd1;
                end
              end
            end
          end
        
          // per-pixel cfg, sampled by hist_unit with the TLAST beat
 000008   logic [CFG_W-1:0] cfg;
 000008   logic [CFG_P-1:0] cfg_p;
          assign cfg_p = {dbg_hit, eol, cur_sof, cur_cs, cur_off, cur_mm, cur_tdet, cur_taps};
          generate
            if (COATES_P != 0 && TOP2_P != 0) begin : g_cfg_ct
              assign cfg = {cur_top2, cur_coates, cur_shots, cfg_p};
            end else if (COATES_P != 0) begin : g_cfg_c
              assign cfg = {cur_coates, cur_shots, cfg_p};
            end else if (TOP2_P != 0) begin : g_cfg_t
              assign cfg = {cur_top2, cfg_p};
            end else begin : g_cfg
              assign cfg = cfg_p;
            end
            if (TOP2_P == 0) begin : g_cfg_not2
              /* verilator lint_off UNUSEDSIGNAL */
              logic unused_t2;
              assign unused_t2 = cur_top2;
              /* verilator lint_on UNUSEDSIGNAL */
            end
          endgenerate
        
          // ---------------------------------------------------------------- histogram unit
          localparam int SDW = 16 * BPC_P;                      // scan beat: BPC_P bins
 059892   logic               sc_valid, sc_ready, sc_first, sc_last;
 000036   logic [SDW-1:0]     sc_data;
 000004   logic [19:0]        sc_pc;
 000008   logic [CFG_W-1:0]   sc_cfg;
 000132   logic [3:0]         sc_l;
 000162   logic               init_busy;
        
          generate
            if (BPC_P == 4) begin : g_hist4
              hist_unit4 #(.LOG2B_P(LOG2B_P), .CFG_W(CFG_W), .CNT_W(16)) u_hist (
                .clk(clk), .rst(rst),
                .in_valid(hu_in_valid), .in_ready(hu_in_ready), .in_photon(s_axis_evt_tdata[15]),
                .in_bin(bin), .in_last(s_axis_evt_tlast), .in_l(cur_l), .in_cfg(cfg),
                .sc_valid(sc_valid), .sc_ready(sc_ready), .sc_data(sc_data), .sc_first(sc_first),
                .sc_last(sc_last), .sc_pc(sc_pc), .sc_cfg(sc_cfg), .sc_l(sc_l),
                .sat_pulse(sat_pulse), .init_busy(init_busy)
              );
            end else begin : g_hist1
              hist_unit #(.LOG2B_P(LOG2B_P), .CFG_W(CFG_W), .CNT_W(16)) u_hist (
                .clk(clk), .rst(rst),
                .in_valid(hu_in_valid), .in_ready(hu_in_ready), .in_photon(s_axis_evt_tdata[15]),
                .in_bin(bin), .in_last(s_axis_evt_tlast), .in_l(cur_l), .in_cfg(cfg),
                .sc_valid(sc_valid), .sc_ready(sc_ready), .sc_data(sc_data), .sc_first(sc_first),
                .sc_last(sc_last), .sc_pc(sc_pc), .sc_cfg(sc_cfg), .sc_l(sc_l),
                .sat_pulse(sat_pulse), .init_busy(init_busy)
              );
            end
          endgenerate
        
          // ---------------------------------------------------------------- Coates unit (optional)
          // pk_* = scan stream into peak_unit: the hist_unit scan through coates_unit (COATES_P = 1; raw
          // counts pass unchanged for pixels with Coates disabled), or the scan itself (COATES_P = 0).
 059892   logic             pk_valid, pk_ready, pk_first, pk_last;
 000220   logic [SDW-1:0]   pk_data;
 000008   logic [CFG_P-1:0] pk_cfg;
          generate
            if (COATES_P != 0) begin : g_coates
              coates_unit u_coates (
                .clk(clk), .rst(rst),
                .in_valid(sc_valid), .in_ready(sc_ready), .in_data(sc_data), .in_first(sc_first),
                .in_last(sc_last), .in_en(sc_cfg[CFG_P+16]), .in_n(sc_cfg[CFG_P +: 16]),
                .out_valid(pk_valid), .out_ready(pk_ready), .out_data(pk_data), .out_first(pk_first),
                .out_last(pk_last)
              );
              // The side band (sc_pc, sc_cfg, sc_l) is held by hist_unit for the whole scan, and peak_unit
              // latches it with the first beat, which coates_unit emits while the input scan is still
              // running. Only the debug bit is used by peak_unit on every beat (m_axis_hist copy), and the
              // tail of a pixel leaves coates_unit after hist_unit may have moved on: hold it per pixel.
              logic dbg_q;
 17385746       always_ff @(posedge clk) begin
 029946         if (pk_valid && pk_ready && pk_first) dbg_q <= sc_cfg[CFG_P-1];
              end
              assign pk_cfg = {pk_first ? sc_cfg[CFG_P-1] : dbg_q, sc_cfg[CFG_P-2:0]};
            end else begin : g_nocoates
              assign pk_valid = sc_valid;
              assign sc_ready = pk_ready;
              assign pk_data  = sc_data;
              assign pk_first = sc_first;
              assign pk_last  = sc_last;
              assign pk_cfg   = sc_cfg[CFG_P-1:0];
              /* verilator lint_off UNUSEDSIGNAL */
              logic unused_c;
              assign unused_c = ^{cur_coates, cur_shots};
              /* verilator lint_on UNUSEDSIGNAL */
            end
          endgenerate
        
          // ---------------------------------------------------------------- peak unit
          // pk_d* = peak unit's depth stream; with FOURIER_P = 1 it is merged with the Fourier results below
 012635   logic [31:0] pk_dtdata;
 001416   logic        pk_dtuser, pk_dtlast, pk_dtvalid, pk_dtready;
 021328   logic        pk_dsecond;                // the depth beat is a top-2 second word (not a pixel)
          generate
            if (!NEWPK) begin : g_peak1
              peak_unit #(.LOG2B_P(LOG2B_P), .CFG_W(CFG_P), .OFIFO_LOG2(OFIFO_LOG2)) u_peak (
                .clk(clk), .rst(rst),
                .sc_valid(pk_valid), .sc_ready(pk_ready), .sc_data(pk_data), .sc_first(pk_first),
                .sc_last(pk_last), .sc_pc(sc_pc), .sc_cfg(pk_cfg), .sc_l(sc_l),
                .m_depth_tdata(pk_dtdata), .m_depth_tuser(pk_dtuser),
                .m_depth_tlast(pk_dtlast), .m_depth_tvalid(pk_dtvalid),
                .m_depth_tready(pk_dtready),
                .m_hist_tdata(m_axis_hist_tdata), .m_hist_tlast(m_axis_hist_tlast),
                .m_hist_tvalid(m_axis_hist_tvalid), .m_hist_tready(m_axis_hist_tready)
              );
              assign pk_dsecond = 1'b0;
            end else begin : g_peak4
              // 4-bin groups into peak_unit4 (BPC_P = 4: the scan itself; BPC_P = 1: through scan_gb14)
              logic             q_valid, q_ready, q_first, q_last;
              logic [63:0]      q_data;
              logic [19:0]      q_pc;
              logic [CFG_P:0]   q_cfg;
              logic [3:0]       q_l;
              logic [CFG_P:0]   pk_cfg4;
              if (TOP2_P != 0) begin : g_t2cfg
                assign pk_cfg4 = {sc_cfg[CFG_W-1], pk_cfg};
              end else begin : g_not2cfg
                assign pk_cfg4 = {1'b0, pk_cfg};
              end
              if (BPC_P == 4) begin : g_direct
                assign q_valid  = pk_valid;
                assign pk_ready = q_ready;
                assign q_data   = 64'(pk_data);
                assign q_first  = pk_first;
                assign q_last   = pk_last;
                assign q_pc     = sc_pc;
                assign q_cfg    = pk_cfg4;
                assign q_l      = sc_l;
              end else begin : g_gearbox
                scan_gb14 #(.CFG_W(CFG_P + 1)) u_gb (
                  .clk(clk), .rst(rst),
                  .in_valid(pk_valid), .in_ready(pk_ready), .in_data(16'(pk_data)), .in_first(pk_first),
                  .in_last(pk_last), .in_pc(sc_pc), .in_cfg(pk_cfg4), .in_l(sc_l),
                  .out_valid(q_valid), .out_ready(q_ready), .out_data(q_data), .out_first(q_first),
                  .out_last(q_last), .out_pc(q_pc), .out_cfg(q_cfg), .out_l(q_l)
                );
              end
              peak_unit4 #(.LOG2B_P(LOG2B_P), .CFG_W(CFG_P + 1), .OFIFO_LOG2(OFIFO_LOG2), .TOP2_P(TOP2_P)) u_peak (
                .clk(clk), .rst(rst),
                .sc_valid(q_valid), .sc_ready(q_ready), .sc_data(q_data), .sc_first(q_first),
                .sc_last(q_last), .sc_pc(q_pc), .sc_cfg(q_cfg), .sc_l(q_l),
                .m_depth_tdata(pk_dtdata), .m_depth_tuser(pk_dtuser),
                .m_depth_tlast(pk_dtlast), .m_depth_tvalid(pk_dtvalid), .m_depth_tsecond(pk_dsecond),
                .m_depth_tready(pk_dtready),
                .m_hist_tdata(m_axis_hist_tdata), .m_hist_tlast(m_axis_hist_tlast),
                .m_hist_tvalid(m_axis_hist_tvalid), .m_hist_tready(m_axis_hist_tready)
              );
            end
          endgenerate
          generate
            if (TOP2_P != 0) begin : g_pix_t2
              assign pix_out = m_axis_depth_tvalid && m_axis_depth_tready && !pk_dsecond;   // CNT_PIXELS: pixels
            end else begin : g_pix
              assign pix_out = m_axis_depth_tvalid && m_axis_depth_tready;
              /* verilator lint_off UNUSEDSIGNAL */
              logic unused_sec;
              assign unused_sec = pk_dsecond;
              /* verilator lint_on UNUSEDSIGNAL */
            end
          endgenerate
        
          // ---------------------------------------------------------------- Fourier unit (optional)
          // Snoops the accepted input beats; one result per pixel in pixel order. The depth word of a pixel
          // leaves only when its result is at the head of the result FIFO; a Fourier pixel's
          // {valid, conf, depth} come from the result, TUSER/TLAST from peak_unit.
          generate
            if (FOURIER_P != 0) begin : g_fourier
              logic        f_res_valid, f_res_en;
              logic [31:0] f_res_word;
              fourier_unit u_fourier (
                .clk(clk), .rst(rst),
                .in_acc(acc), .in_first(first_q), .in_last(s_axis_evt_tlast), .in_photon(s_axis_evt_tdata[15]),
                .in_tdc(tdc), .in_l(cur_l), .in_en(cur_fourier), .in_tdet(cur_tdet), .in_mm(cur_mm),
                .in_off(cur_off), .in_cs(cur_cs), .first_ok(f_first_ok),
                .res_valid(f_res_valid), .res_ready(m_axis_depth_tready && pk_dtvalid), .res_en(f_res_en),
                .res_word(f_res_word)
              );
              assign m_axis_depth_tvalid = pk_dtvalid && f_res_valid;
              assign pk_dtready          = m_axis_depth_tready && f_res_valid;
              assign m_axis_depth_tdata  = f_res_en ? f_res_word : pk_dtdata;
              assign m_axis_depth_tuser  = pk_dtuser;
              assign m_axis_depth_tlast  = pk_dtlast;
            end else begin : g_nofourier
              assign f_first_ok          = 1'b1;
              assign m_axis_depth_tvalid = pk_dtvalid;
              assign pk_dtready          = m_axis_depth_tready;
              assign m_axis_depth_tdata  = pk_dtdata;
              assign m_axis_depth_tuser  = pk_dtuser;
              assign m_axis_depth_tlast  = pk_dtlast;
              /* verilator lint_off UNUSEDSIGNAL */
              logic unused_f;
              assign unused_f = cur_fourier;
              /* verilator lint_on UNUSEDSIGNAL */
            end
          endgenerate
        
        `ifdef SIM_ASSERT
          always @(posedge clk) begin
            if (!rst) begin
              assert (!(init_busy && hu_in_ready)) else $fatal(1, "dtof_top: input accepted during init");
            end
          end
        `endif
        
          /* verilator lint_off UNUSEDSIGNAL */
 000162   logic unused_ok;
          assign unused_ok = ^{s_axis_evt_tdata[14:10], init_busy};   // reserved TDATA bits
          /* verilator lint_on UNUSEDSIGNAL */
        endmodule
        
