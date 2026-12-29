// haar-exact top level.
//   s_axis : 8-bit gray video, TUSER[0]=SOF on the first pixel, TLAST=EOL, raster order
//   m_axis : 32-bit detection records (see driver/haar_driver.py):
//            window  [31]=0 [29:24]=scale [23:12]=y [11:0]=x   (scaled-image coordinates)
//            trailer [31]=1 [23:0]=number of window records; TLAST=1
//            TUSER[0]=1 on the first record of every frame
//   s_axil : AXI4-Lite CSR. Configuration is committed as a whole set (CTRL.commit) and
//            takes effect at the next SOF; tables are double-buffered (see README).
//            After reset no configuration is active (1x1 frames, no scales) until a commit.
// SPDX-License-Identifier: MIT
module haar_top #(
  parameter integer MAX_W   = 320,
  parameter integer MAX_H   = 240,
  parameter integer NENG    = 4,
  parameter integer NCOPY   = 2,
  parameter integer SHARE   = 2,
  parameter integer QD      = 64,
  parameter integer COEF_AW = 13,
  parameter         ROM_FILE = "rtl/gen/cascade_rom.hex"
) (
  input  logic         clk,
  input  logic         rst,
  // video in
  input  logic [7:0]   s_axis_tdata,
  input  logic         s_axis_tvalid,
  output logic         s_axis_tready,
  input  logic         s_axis_tlast,
  input  logic [0:0]   s_axis_tuser,
  // detections out
  output logic [31:0]  m_axis_tdata,
  output logic         m_axis_tvalid,
  input  logic         m_axis_tready,
  output logic         m_axis_tlast,
  output logic [0:0]   m_axis_tuser,
  // CSR
  input  logic [17:0]  s_axil_awaddr,
  input  logic         s_axil_awvalid,
  output logic         s_axil_awready,
  input  logic [31:0]  s_axil_wdata,
  input  logic [3:0]   s_axil_wstrb,
  input  logic         s_axil_wvalid,
  output logic         s_axil_wready,
  output logic [1:0]   s_axil_bresp,
  output logic         s_axil_bvalid,
  input  logic         s_axil_bready,
  input  logic [17:0]  s_axil_araddr,
  input  logic         s_axil_arvalid,
  output logic         s_axil_arready,
  output logic [31:0]  s_axil_rdata,
  output logic [1:0]   s_axil_rresp,
  output logic         s_axil_rvalid,
  input  logic         s_axil_rready
);
  localparam integer ROWLEN = MAX_W + 1;
  localparam integer BAND_DEPTH = 32 * ROWLEN;
  localparam integer BAW  = $clog2(BAND_DEPTH);
  localparam integer FBAW = $clog2(MAX_W * MAX_H);
  localparam integer TW   = $clog2(QD);
  localparam [31:0]  VERSION = {8'd1, NENG[7:0], NCOPY[3:0], SHARE[3:0], 8'd0};
  // CAPS (0x2C): [11:0] MAX_W, [23:12] MAX_H, [27:24] COEF_AW-8 (coef entries per bank = 2^COEF_AW), [31:28] 64 scales max (code 6)
  localparam [31:0]  CAPS = {4'd6, 4'(COEF_AW - 8), 12'(MAX_H), 12'(MAX_W)};

  // ------------------------------------------------------------------ CSR
  logic        c_enable, c_bank, c_clear_pulse, c_commit, commit_ack;
  logic [10:0] c_w, c_h;
  logic [6:0]  c_nscales;
  logic [4:0]  c_max_stages;
  logic [31:0] c_nf_thr;
  logic        st_we, cf_we;
  logic [8:0]  st_waddr;
  logic [31:0] st_wdata;
  logic [COEF_AW:0] cf_waddr;
  logic [20:0] cf_wdata;
  logic [32*16-1:0] stat_regs;
  logic [25*32-1:0] stat_exit;
  logic [31:0] st_passed;

  haar_csr #(.COEF_AW(COEF_AW), .VERSION(VERSION), .CAPS(CAPS)) u_csr (
    .clk(clk), .rst(rst),
    .s_axil_awaddr(s_axil_awaddr), .s_axil_awvalid(s_axil_awvalid), .s_axil_awready(s_axil_awready),
    .s_axil_wdata(s_axil_wdata), .s_axil_wstrb(s_axil_wstrb), .s_axil_wvalid(s_axil_wvalid),
    .s_axil_wready(s_axil_wready), .s_axil_bresp(s_axil_bresp), .s_axil_bvalid(s_axil_bvalid),
    .s_axil_bready(s_axil_bready), .s_axil_araddr(s_axil_araddr), .s_axil_arvalid(s_axil_arvalid),
    .s_axil_arready(s_axil_arready), .s_axil_rdata(s_axil_rdata), .s_axil_rresp(s_axil_rresp),
    .s_axil_rvalid(s_axil_rvalid), .s_axil_rready(s_axil_rready),
    .cfg_enable(c_enable), .cfg_bank(c_bank), .cfg_clear_pulse(c_clear_pulse), .cfg_commit(c_commit), .commit_ack(commit_ack), .cfg_w(c_w), .cfg_h(c_h),
    .cfg_nscales(c_nscales), .cfg_max_stages(c_max_stages), .cfg_nf_thr(c_nf_thr),
    .st_we(st_we), .st_waddr(st_waddr), .st_wdata(st_wdata),
    .cf_we(cf_we), .cf_waddr(cf_waddr), .cf_wdata(cf_wdata),
    .stat_regs(stat_regs), .stat_exit(stat_exit), .stat_passed(st_passed));

  // ------------------------------------------------------------------ input / frame control
  typedef enum logic [1:0] { I_WAIT, I_FILL, I_PROC } istate_t;
  istate_t ist;
  logic [10:0] a_w, a_h;          // active (shadowed) configuration
  logic [6:0]  a_nscales;
  logic [4:0]  a_max_stages;
  logic [31:0] a_nf_thr;
  logic        a_bank;
  logic [10:0] in_x, in_y;
  logic [FBAW-1:0] in_addr;
  logic        frame_start, prod_start, frame_done;
  logic [31:0] frame_count, cyc, frame_cycles, errors;
  logic        beat;
  logic        cfg_ok;
  logic        sof_beat;        // a beat with TUSER[0]: starts (or restarts) a frame
  logic        commit;          // the committed register set is loaded at this SOF
  logic [10:0] e_w, e_h;        // effective W/H of the frame that starts at this SOF

  assign s_axis_tready = (ist == I_FILL) || (ist == I_WAIT && c_enable);
  assign beat     = s_axis_tvalid && s_axis_tready;
  assign sof_beat = beat && s_axis_tuser[0];
  assign cfg_ok   = (c_w != 11'd0) && (c_w <= MAX_W[10:0]) && (c_h != 11'd0) && (c_h <= MAX_H[10:0]) &&
                    (c_nscales <= 7'd64);
  // Configuration takes effect only at an SOF and only as a complete set: the driver writes
  // all registers / the idle table bank, then sets CTRL.commit; the next SOF (also an SOF that
  // restarts a partial frame) loads the whole set and clears the pending flag (commit_ack).
  assign commit      = sof_beat && c_commit;
  assign commit_ack  = commit;
  assign frame_start = sof_beat;
  assign e_w = commit ? (cfg_ok ? c_w : 11'd1) : a_w;
  assign e_h = commit ? (cfg_ok ? c_h : 11'd1) : a_h;

  logic fb_we;
  logic [FBAW-1:0] fb_waddr;
  logic [7:0] fb_wdata;
  assign fb_we    = beat && ((ist == I_FILL) || s_axis_tuser[0]);
  assign fb_waddr = (s_axis_tuser[0]) ? '0 : in_addr;
  assign fb_wdata = s_axis_tdata;

  always_ff @(posedge clk) begin
    if (rst) begin
      ist <= I_WAIT;
      in_x <= 11'd0; in_y <= 11'd0; in_addr <= '0;
      frame_count <= 32'd0; cyc <= 32'd0; frame_cycles <= 32'd0; errors <= 32'd0;
      prod_start <= 1'b0;
      a_w <= 11'd1; a_h <= 11'd1; a_nscales <= 7'd0; a_max_stages <= 5'd25; a_nf_thr <= 32'd23425600;
      a_bank <= 1'b0;
    end else begin
      prod_start <= 1'b0;
      cyc <= cyc + 32'd1;
      if (commit) begin
        a_w <= e_w;
        a_h <= e_h;
        a_nscales <= cfg_ok ? c_nscales : 7'd0;
        a_max_stages <= c_max_stages;
        // the exact rsqrt needs nf > 2^24; any smaller threshold is raised to 2^24
        a_nf_thr <= (c_nf_thr < 32'd16777216) ? 32'd16777216 : c_nf_thr;
        a_bank <= c_bank;
        if (!cfg_ok) errors[3] <= 1'b1;
      end
      if (c_clear_pulse) errors <= 32'd0;
      if (sof_beat) begin
        cyc <= 32'd1;
        if (ist == I_FILL) errors[0] <= 1'b1;                     // SOF inside a frame: restart
        // first pixel of the (re)started frame
        in_addr <= 1;
        in_x <= 11'd1;
        in_y <= 11'd0;
        ist <= I_FILL;
        if (e_w == 11'd1) begin
          in_x <= 11'd0;
          in_y <= 11'd1;
          if (!s_axis_tlast) errors[2] <= 1'b1;
          if (e_h == 11'd1) begin ist <= I_PROC; prod_start <= 1'b1; end
        end else if (s_axis_tlast) errors[1] <= 1'b1;
      end else begin
        case (ist)
          I_WAIT: begin
            if (beat) errors[4] <= 1'b1;                          // data before SOF (dropped)
          end
          I_FILL: begin
            if (beat) begin
              in_addr <= in_addr + 1'b1;
              if (s_axis_tlast && in_x != a_w - 11'd1) errors[1] <= 1'b1;  // early EOL
              if (!s_axis_tlast && in_x == a_w - 11'd1) errors[2] <= 1'b1; // missing EOL
              if (in_x == a_w - 11'd1) begin
                in_x <= 11'd0;
                in_y <= in_y + 11'd1;
                if (in_y == a_h - 11'd1) begin
                  ist <= I_PROC;
                  prod_start <= 1'b1;
                end
              end else begin
                in_x <= in_x + 11'd1;
              end
            end
          end
          I_PROC: begin
            if (frame_done) begin
              ist <= I_WAIT;
              frame_count <= frame_count + 32'd1;
              frame_cycles <= cyc;
            end
          end
          default: ist <= I_WAIT;
        endcase
      end
    end
  end


  // ------------------------------------------------------------------ frame buffer
  logic [FBAW-1:0] fb_ra, fb_rb;
  logic [7:0] fb_da, fb_db;
  haar_ram_rw_r #(.DW(8), .DEPTH(MAX_W * MAX_H), .AW(FBAW)) u_fb (
    .clk(clk), .we_a(fb_we), .addr_a(fb_we ? fb_waddr : fb_ra), .wd_a(fb_wdata), .rd_a(fb_da),
    .addr_b(fb_rb), .rd_b(fb_db));

  // ------------------------------------------------------------------ tables
  logic [8:0]  st_raddr;
  logic [31:0] st_rdata;
  logic [COEF_AW:0] cf_raddr;
  logic [20:0] cf_rdata;
  haar_ram_sdp #(.DW(32), .DEPTH(512), .AW(9)) u_stab (
    .clk(clk), .we(st_we), .waddr(st_waddr), .wdata(st_wdata), .raddr(st_raddr), .rdata(st_rdata));
  haar_ram_sdp #(.DW(21), .DEPTH(2 << COEF_AW), .AW(COEF_AW + 1)) u_coef (
    .clk(clk), .we(cf_we), .waddr(cf_waddr), .wdata(cf_wdata), .raddr(cf_raddr), .rdata(cf_rdata));

  // ------------------------------------------------------------------ producer
  logic           bw_en, bw_en_next;
  logic [BAW-1:0] bw_addr;
  logic [17:0]    bw_data;
  logic           push_v, push_adj;
  logic [5:0]     push_scale;
  logic [10:0]    push_x, push_y;
  logic [15:0]    push_g, g_done, q_oldest_g;
  logic [31:0]    push_vnf;
  logic [TW:0]    q_count;
  logic           q_empty, prod_done;
  logic [31:0]    st_positions, st_varpass, st_pstall;

  haar_producer #(.MAX_W(MAX_W), .MAX_H(MAX_H), .FBAW(FBAW), .BAW(BAW), .COEF_AW(COEF_AW),
                  .QD(QD), .TW(TW)) u_prod (
    .clk(clk), .rst(rst), .start(prod_start),
    .cfg_w(a_w), .cfg_h(a_h), .cfg_nscales(a_nscales), .cfg_nf_thr(a_nf_thr), .cfg_bank(a_bank),
    .st_raddr(st_raddr), .st_rdata(st_rdata), .cf_raddr(cf_raddr), .cf_rdata(cf_rdata),
    .fb_addr_a(fb_ra), .fb_addr_b(fb_rb), .fb_data_a(fb_da), .fb_data_b(fb_db),
    .bw_en(bw_en), .bw_en_next(bw_en_next), .bw_addr(bw_addr), .bw_data(bw_data),
    .push_v(push_v), .push_scale(push_scale), .push_x(push_x), .push_y(push_y), .push_g(push_g),
    .push_vnf(push_vnf), .push_adj(push_adj), .q_count(q_count), .q_empty(q_empty),
    .q_oldest_g(q_oldest_g), .g_done(g_done), .done(prod_done),
    .st_positions(st_positions), .st_varpass(st_varpass), .st_stall(st_pstall));

  // ------------------------------------------------------------------ window queue
  logic [NENG-1:0]    eng_busy, eng_start, eng_kill;
  logic [NENG*TW-1:0] eng_tag, rep_tag;
  logic [TW-1:0]      start_tag;
  logic [10:0]        start_x;
  logic [15:0]        start_g;
  logic [31:0]        start_vnf;
  logic [NENG-1:0]    rep_s0_v, rep_s0_rej, rep_done_v, rep_pass;
  logic [NENG*5-1:0]  rep_exit;
  logic [31:0]        st_killed, st_skipped;

  haar_wq #(.NENG(NENG), .QD(QD), .TW(TW)) u_wq (
    .clk(clk), .rst(rst), .frame_start(frame_start),
    .push_v(push_v), .push_scale(push_scale), .push_x(push_x), .push_y(push_y), .push_g(push_g),
    .push_vnf(push_vnf), .push_adj(push_adj), .count(q_count), .q_empty(q_empty), .oldest_g(q_oldest_g),
    .g_done(g_done), .producer_done(prod_done && (ist == I_PROC) && !prod_start),
    .eng_busy(eng_busy), .eng_tag(eng_tag), .eng_start(eng_start), .start_tag(start_tag),
    .start_x(start_x), .start_g(start_g), .start_vnf(start_vnf), .eng_kill(eng_kill),
    .rep_s0_v(rep_s0_v), .rep_s0_rej(rep_s0_rej), .rep_done_v(rep_done_v), .rep_pass(rep_pass),
    .rep_exit(rep_exit), .rep_tag(rep_tag),
    .out_v(m_axis_tvalid), .out_data(m_axis_tdata), .out_last(m_axis_tlast), .out_user(m_axis_tuser[0]),
    .out_ready(m_axis_tready), .frame_done(frame_done),
    .st_passed(st_passed), .st_killed(st_killed), .st_skipped(st_skipped), .st_exit(stat_exit));

  // ------------------------------------------------------------------ ROM
  logic [NENG-1:0]     rom_req, rom_gnt, rom_rvalid;
  logic [NENG*12-1:0]  rom_addr;
  logic [NENG*159-1:0] rom_rdata;
  haar_rom_arb #(.NENG(NENG), .SHARE(SHARE), .ROM_FILE(ROM_FILE)) u_rom (
    .clk(clk), .rst(rst), .req(rom_req), .addr(rom_addr), .gnt(rom_gnt), .rvalid(rom_rvalid),
    .rdata(rom_rdata));

  // ------------------------------------------------------------------ engines + band copies
  logic [NENG-1:0] st_stump, st_istall;
  genvar e, c;
  generate
    for (e = 0; e < NENG; e = e + 1) begin : g_eng
      logic [2*NCOPY*BAW-1:0] baddr;
      logic [2*NCOPY*18-1:0]  bdata;
      for (c = 0; c < NCOPY; c = c + 1) begin : g_copy
        haar_ram_rw_r #(.DW(18), .DEPTH(BAND_DEPTH), .AW(BAW)) u_band (
          .clk(clk), .we_a(bw_en), .addr_a(bw_en ? bw_addr : baddr[(2*c)*BAW +: BAW]),
          .wd_a(bw_data), .rd_a(bdata[(2*c)*18 +: 18]),
          .addr_b(baddr[(2*c+1)*BAW +: BAW]), .rd_b(bdata[(2*c+1)*18 +: 18]));
      end
      haar_engine #(.NCOPY(NCOPY), .ROWLEN(ROWLEN), .BAW(BAW), .TW(TW)) u_eng (
        .clk(clk), .rst(rst),
        .start(eng_start[e]), .start_tag(start_tag), .start_x(start_x), .start_g(start_g),
        .start_vnf(start_vnf), .kill(eng_kill[e]), .max_stages(a_max_stages),
        .busy(eng_busy[e]), .cur_tag(eng_tag[e*TW +: TW]),
        .rom_req(rom_req[e]), .rom_addr(rom_addr[e*12 +: 12]), .rom_gnt(rom_gnt[e]),
        .rom_rvalid(rom_rvalid[e]), .rom_rdata(rom_rdata[e*159 +: 159]),
        .band_stall(bw_en_next), .b_addr(baddr), .b_data(bdata),
        .rep_s0_v(rep_s0_v[e]), .rep_s0_rej(rep_s0_rej[e]), .rep_done_v(rep_done_v[e]),
        .rep_pass(rep_pass[e]), .rep_exit(rep_exit[e*5 +: 5]), .rep_tag(rep_tag[e*TW +: TW]),
        .stat_stump(st_stump[e]), .stat_issue_stall(st_istall[e]));
    end
  endgenerate

  // ------------------------------------------------------------------ statistics
  logic [31:0] s_stall_eng, s_stumps, s_out_stall, s_eng_busy;
  function automatic [3:0] popc(input [NENG-1:0] v);
    integer i;
    begin
      popc = 4'd0;
      for (i = 0; i < NENG; i = i + 1) popc = popc + {3'd0, v[i]};
    end
  endfunction
  always_ff @(posedge clk) begin
    if (rst || frame_start) begin
      s_stall_eng <= 32'd0; s_stumps <= 32'd0; s_out_stall <= 32'd0; s_eng_busy <= 32'd0;
    end else begin
      s_stall_eng <= s_stall_eng + {28'd0, popc(st_istall)};
      s_stumps    <= s_stumps + {28'd0, popc(st_stump)};
      s_eng_busy  <= s_eng_busy + {28'd0, popc(eng_busy)};
      if (m_axis_tvalid && !m_axis_tready) s_out_stall <= s_out_stall + 32'd1;
    end
  end
  assign stat_regs = {
    32'd0,                                   // 0x7C
    32'd0,                                   // 0x78
    s_eng_busy,                              // 0x74
    st_skipped,                              // 0x70
    st_killed,                               // 0x6C
    st_pstall,                               // 0x68
    s_out_stall,                             // 0x64
    s_stumps,                                // 0x60
    {28'd0, a_bank, c_commit, ist == I_FILL, ist != I_WAIT},   // 0x5C STATUS
    errors,                                  // 0x58
    s_stall_eng,                             // 0x54
    st_passed,                               // 0x50
    st_varpass,                              // 0x4C
    st_positions,                            // 0x48
    frame_cycles,                            // 0x44
    frame_count                              // 0x40
  };
endmodule
