/* verilator lint_off DECLFILENAME */
// ULX3S DVI demo around haar_top (instantiated unmodified).  Board-independent part: the
// three clocks come in from outside (PLL on the board, the testbench in simulation).
//
//   clk50 (detector domain)
//     demo_cfg_seq  : replays Config(W,H).csr_writes(bank=0) from ROM over AXI4-Lite
//                     (tables, registers, CTRL = enable | commit) once after reset
//     demo_stream   : streams the test image from ROM port A as AXI4-Stream video, forever
//     haar_top      : the detector
//     demo_overlay  : record FIFO (512 x 32), then per frame: clear the back overlay bank,
//                     draw every raw window as a 1-pixel rectangle outline (display-only
//                     integer scale approximation, see gen_demo_data.py), swap banks on the
//                     trailer record
//   clk25 (pixel domain)
//     demo_video    : 640x480@60 timing, image ROM port B + overlay read (2x upscale),
//                     gray image with green rectangles, three TMDS encoders
//   clk125
//     tmds_serializer : 2 bits per lane per cycle for the ODDRX1F outputs
//
// Clock-domain crossings (all clocks come from one PLL, but no phase relation is assumed):
//   * image ROM and overlay bitmap: true dual-port EBR, one port per clock domain;
//     the overlay is double-buffered: the drawer writes only the back bank and the display
//     reads only the front bank, the bank index crosses as single-bit levels through 2-flop
//     synchronizers in both directions (request: front_50 -> sync -> adopted at the display's
//     vertical sync -> disp_bank_25 -> sync -> drawer may then reuse the old front bank).
//   * TMDS words 25 -> 125 MHz: toggle synchronizer + stable data capture (dvi_tx.sv).
//   * LEDs: 50 MHz status bits drive LEDs directly (no logic in another domain).
// SPDX-License-Identifier: MIT

module demo_sync2 (
  input  logic clk,
  input  logic d,
  output logic q
);
  (* ASYNC_REG = "TRUE" *) logic s1, s2;
  initial begin s1 = 1'b0; s2 = 1'b0; end
  always_ff @(posedge clk) begin s1 <= d; s2 <= s1; end
  assign q = s2;
endmodule

// Reset synchronizer: asynchronous assert, synchronous release (4 flops).
module demo_rst_sync (
  input  logic clk,
  input  logic arst,
  output logic rst
);
  logic [3:0] r;
  initial r = 4'hf;
  always_ff @(posedge clk or posedge arst) begin
    if (arst) r <= 4'hf;
    else      r <= {r[2:0], 1'b0};
  end
  assign rst = r[3];
endmodule

// Test image, read by two clock domains (maps onto true-dual-port DP16KD as a ROM).
// Read latency 2 on both ports: the EBR output register, then a register after the
// EBR-select multiplexer (the image spans ~34 EBRs; without it the mux limited clk50).
module demo_img_rom #(
  parameter integer N  = 76800,
  parameter integer AW = 17,
  parameter         HEX = ""
) (
  input  logic          clka,
  input  logic [AW-1:0] addra,
  output logic [7:0]    qa,
  input  logic          clkb,
  input  logic [AW-1:0] addrb,
  output logic [7:0]    qb
);
  logic [7:0] rom [0:N-1];
  logic [7:0] ra, rb;
  initial $readmemh(HEX, rom);
  always_ff @(posedge clka) begin ra <= rom[addra]; qa <= ra; end
  always_ff @(posedge clkb) begin rb <= rom[addrb]; qb <= rb; end
endmodule

// Replays the driver's CSR write list: segment k = NWRITES_k consecutive word addresses from
// SEG start address, data words in order from DATA ROM.  One write at a time (AW and W
// together, then B).
module demo_cfg_seq #(
  parameter integer N    = 5697,
  parameter integer NSEG = 4,
  parameter         DATA_HEX = "",
  parameter         SEG_HEX  = ""
) (
  input  logic        clk,
  input  logic        rst,
  output logic [17:0] awaddr,
  output logic        awvalid,
  input  logic        awready,
  output logic [31:0] wdata,
  output logic        wvalid,
  input  logic        wready,
  input  logic        bvalid,
  output logic        bready,
  output logic        done,
  output logic [15:0] nwrites
);
  localparam integer DAW = $clog2(N);
  logic [31:0] rom [0:N-1];
  logic [33:0] seg [0:NSEG-1];
  initial $readmemh(DATA_HEX, rom);
  initial $readmemh(SEG_HEX, seg);

  typedef enum logic [2:0] { S_SEG, S_RD, S_RD2, S_WR, S_B, S_DONE } st_t;
  st_t st;
  logic [DAW-1:0] ptr;
  logic [31:0]    q0, q;
  logic [3:0]     si;
  logic [15:0]    left;
  logic [17:0]    addr;
  logic           aw_ok, w_ok;

  // read latency 2: EBR output register, then a register after the EBR-select mux
  // (the 11-EBR mux fed haar_csr -> coefficient RAM write data combinationally)
  always_ff @(posedge clk) begin q0 <= rom[ptr]; q <= q0; end

  assign awaddr  = addr;
  assign wdata   = q;
  assign awvalid = (st == S_WR) && !aw_ok;
  assign wvalid  = (st == S_WR) && !w_ok;
  assign bready  = (st == S_B);

  always_ff @(posedge clk) begin
    if (rst) begin
      st <= S_SEG; ptr <= '0; si <= 4'd0; left <= 16'd0; addr <= 18'd0;
      aw_ok <= 1'b0; w_ok <= 1'b0; done <= 1'b0; nwrites <= 16'd0;
    end else begin
      case (st)
        S_SEG: begin
          if (si == 4'(NSEG)) st <= S_DONE;
          else begin
            addr <= seg[si[$clog2(NSEG)-1:0]][33:16];
            left <= seg[si[$clog2(NSEG)-1:0]][15:0];
            st   <= S_RD;
          end
        end
        S_RD: st <= S_RD2;               // ptr stable: q0 = rom[ptr] at the end of this cycle,
        S_RD2: begin                     // q = rom[ptr] at the end of this one
          aw_ok <= 1'b0; w_ok <= 1'b0;
          st <= S_WR;
        end
        S_WR: begin
          if (awvalid && awready) aw_ok <= 1'b1;
          if (wvalid && wready)   w_ok  <= 1'b1;
          if ((aw_ok || awready) && (w_ok || wready)) st <= S_B;
        end
        S_B: begin
          if (bvalid) begin
            nwrites <= nwrites + 16'd1;
            ptr  <= ptr + 1'b1;
            addr <= addr + 18'd4;
            left <= left - 16'd1;
            if (left == 16'd1) begin si <= si + 4'd1; st <= S_SEG; end
            else st <= S_RD;
          end
        end
        default: done <= 1'b1;
      endcase
    end
  end
endmodule

// Streams the W x H image forever: TUSER[0] on pixel 0, TLAST at the end of every line.
// The ROM has a read latency of 2; reads are issued only when the 4-entry output FIFO has
// room for them (credit = entries + reads in flight), so TREADY back-pressure never loses
// data, and TDATA/TUSER/TLAST come straight from registers.
module demo_stream #(
  parameter integer W  = 320,
  parameter integer H  = 240,
  parameter integer AW = 17
) (
  input  logic          clk,
  input  logic          rst,
  output logic [AW-1:0] rom_addr,
  input  logic [7:0]    rom_q,
  output logic [7:0]    tdata,
  output logic          tvalid,
  input  logic          tready,
  output logic          tlast,
  output logic          tuser
);
  logic [AW-1:0] addr;
  logic [10:0]   x;
  logic          issue, beat;
  logic [1:0]    iv;               // read issued 1 / 2 cycles ago
  logic [1:0]    ilast, iuser;     // sideband of those reads
  logic [9:0]    fd [0:3];         // {user, last, data}
  logic [1:0]    wp, rp;
  logic [2:0]    cnt;
  assign beat     = tvalid && tready;
  assign issue    = ({1'b0, cnt} + {3'd0, iv[0]} + {3'd0, iv[1]}) < 4'd4;
  assign rom_addr = addr;
  assign tvalid   = (cnt != 3'd0);
  assign {tuser, tlast, tdata} = fd[rp];
  always_ff @(posedge clk) begin
    if (rst) begin
      addr <= '0; x <= 11'd0; iv <= 2'b00; wp <= 2'd0; rp <= 2'd0; cnt <= 3'd0;
    end else begin
      iv    <= {iv[0], issue};
      ilast <= {ilast[0], x == 11'(W - 1)};
      iuser <= {iuser[0], addr == '0};
      if (issue) begin
        addr <= (addr == AW'(W * H - 1)) ? '0 : addr + 1'b1;
        x    <= (x == 11'(W - 1)) ? 11'd0 : x + 11'd1;
      end
      if (iv[1]) begin
        fd[wp] <= {iuser[1], ilast[1], rom_q};
        wp <= wp + 2'd1;
      end
      if (beat) rp <= rp + 2'd1;
      cnt <= cnt + {2'd0, iv[1]} - {2'd0, beat};
    end
  end
endmodule

// Detection records -> overlay bitmap (clk50 side).  Bitmap: 2 banks x W*H bits, bank b at
// b*W*H, pixel (x, y) at y*W + x.  `front` is the bank holding the last complete frame.
module demo_overlay #(
  parameter integer W  = 320,
  parameter integer H  = 240,
  parameter integer NSCALES = 25,
  parameter integer OAW = 18,
  parameter         SCL_HEX = ""
) (
  input  logic           clk,
  input  logic           rst,
  // detection records (AXI4-Stream from haar_top)
  input  logic [31:0]    rec_data,
  input  logic           rec_valid,
  output logic           rec_ready,
  // bank handshake
  output logic           front,         // to the pixel domain (level)
  input  logic           disp_bank_s,   // pixel domain's displayed bank, synchronized
  // bitmap write port
  output logic           ov_we,
  output logic [OAW-1:0] ov_waddr,
  output logic           ov_wdata,
  // status
  output logic           frame_tgl,     // toggles on every trailer
  output logic [23:0]    last_count,    // window records of the last frame
  output logic [15:0]    frames
);
  localparam integer N = W * H;
  localparam integer SCQ_FRAC = 13;

  // ---------------- record FIFO (one EBR)
  logic [31:0] fmem [0:511];
  logic [9:0]  wp, rp;
  logic        empty, full, pop;
  logic [31:0] fq;
  assign empty = (wp == rp);
  assign full  = (wp - rp) == 10'd512;
  assign rec_ready = !full;
  always_ff @(posedge clk) begin
    if (rec_valid && !full) fmem[wp[8:0]] <= rec_data;
    if (pop) fq <= fmem[rp[8:0]];
  end

  // ---------------- display-only scale lookup {sc_q[16:0], win[8:0]}
  logic [25:0] scl [0:NSCALES-1];
  initial $readmemh(SCL_HEX, scl);

  typedef enum logic [2:0] { S_WAITB, S_CLR, S_POP, S_DEC, S_MUL, S_RND, S_X0, S_DRAW } st_t;
  st_t st;
  logic [OAW-1:0] clr;
  logic [5:0]  sidx;
  logic [16:0] scq;
  logic [8:0]  win;
  logic [11:0] rx, ry;
  logic [28:0] px_m, py_m;
  logic [9:0]  x0, y0;
  logic [8:0]  i;
  logic [1:0]  ph;
  assign pop = (st == S_POP) && !empty;

  // pixel of the current outline step (comb), clipped to the image
  logic [9:0] dx, dy;
  always_comb begin
    case (ph)
      2'd0:    begin dx = x0 + 10'(i);       dy = y0;                 end
      2'd1:    begin dx = x0 + 10'(i);       dy = y0 + 10'(win) - 1'b1; end
      2'd2:    begin dx = x0;                dy = y0 + 10'(i);        end
      default: begin dx = x0 + 10'(win) - 1'b1; dy = y0 + 10'(i);     end
    endcase
  end

  // write pipeline: stage 1 = coordinates, stage 2 = address (bitmap port registers it again)
  logic       p1_v, p1_d, p1_clr;
  logic [9:0] p1_x, p1_y;
  logic [OAW-1:0] p1_ca;
  logic [OAW-1:0] base_back;
  assign base_back = front ? '0 : OAW'(N);

  always_ff @(posedge clk) begin
    p1_v <= 1'b0; p1_clr <= 1'b0;
    ov_we <= 1'b0;
    if (rst) begin
      st <= S_WAITB; front <= 1'b0; rp <= 10'd0; wp <= 10'd0;
      frame_tgl <= 1'b0; last_count <= 24'd0; frames <= 16'd0; clr <= '0;
    end else begin
      if (rec_valid && !full) wp <= wp + 10'd1;
      if (pop) rp <= rp + 10'd1;
      // stage 2: bitmap write
      if (p1_v) begin
        ov_we    <= p1_clr || (p1_x < 10'(W) && p1_y < 10'(H));
        ov_waddr <= p1_clr ? p1_ca : base_back + OAW'(p1_y) * OAW'(W) + OAW'(p1_x);
        ov_wdata <= p1_d;
      end
      case (st)
        S_WAITB: begin                   // the display must have adopted `front` first
          clr <= '0;
          if (disp_bank_s == front) st <= S_CLR;
        end
        S_CLR: begin
          p1_v <= 1'b1; p1_clr <= 1'b1; p1_d <= 1'b0; p1_ca <= base_back + clr;
          clr <= clr + 1'b1;
          if (clr == OAW'(N - 1)) st <= S_POP;
        end
        S_POP: if (!empty) st <= S_DEC;
        S_DEC: begin
          if (fq[31]) begin              // trailer: frame complete -> show it
            front <= !front;
            last_count <= fq[23:0];
            frame_tgl <= !frame_tgl;
            frames <= frames + 16'd1;
            st <= S_WAITB;
          end else begin
            sidx <= fq[29:24];
            rx <= fq[11:0];
            ry <= fq[23:12];
            st <= S_MUL;
          end
        end
        S_MUL: begin
          scq  <= scl[sidx[$clog2(NSCALES)-1:0]][25:9];
          win  <= scl[sidx[$clog2(NSCALES)-1:0]][8:0];
          st   <= S_RND;
        end
        S_RND: begin
          px_m <= 29'(rx) * 29'(scq);    // round(x * sc) with sc ~ scq / 2^13 (display only)
          py_m <= 29'(ry) * 29'(scq);
          st <= S_X0;
        end
        S_X0: begin
          x0 <= 10'((px_m + 29'(1 << (SCQ_FRAC - 1))) >> SCQ_FRAC);
          y0 <= 10'((py_m + 29'(1 << (SCQ_FRAC - 1))) >> SCQ_FRAC);
          i <= 9'd0; ph <= 2'd0;
          st <= S_DRAW;
        end
        S_DRAW: begin                    // 4 outline pixels per i: top, bottom, left, right
          p1_v <= 1'b1; p1_d <= 1'b1; p1_x <= dx; p1_y <= dy;
          ph <= ph + 2'd1;
          if (ph == 2'd3) begin
            if (i == win - 9'd1) st <= S_POP;
            i <= i + 9'd1;
          end
        end
        default: st <= S_WAITB;
      endcase
    end
  end
endmodule

// 640x480@60 (800x525 total, negative syncs) at a 25 MHz pixel clock; the W x H image is shown
// 2x upscaled at the top-left (320x240 fills the screen), gray, overlay pixels green.
module demo_video #(
  parameter integer W  = 320,
  parameter integer H  = 240,
  parameter integer AW = 17,
  parameter integer OAW = 18
) (
  input  logic           clk,
  input  logic           rst,
  output logic [AW-1:0]  img_addr,
  input  logic [7:0]     img_q,
  output logic [OAW-1:0] ov_raddr,
  input  logic           ov_q,
  input  logic           front_s,       // drawer's front bank, synchronized
  output logic           disp_bank,
  output logic [29:0]    words,         // {red, green, blue} TMDS
  output logic           tgl
);
  localparam integer N = W * H;
  logic [9:0] hc, vc;
  logic [AW-1:0] rbase;
  logic de0, hs0, vs0, img0, de1, hs1, vs1, img1, de2, hs2, vs2, img2, ov_q2;
  assign de0  = (hc < 10'd640) && (vc < 10'd480);
  assign hs0  = !((hc >= 10'd656) && (hc < 10'd752));
  assign vs0  = !((vc >= 10'd490) && (vc < 10'd492));
  assign img0 = (hc < 10'(2 * W)) && (vc < 10'(2 * H));
  assign img_addr = rbase + AW'(hc[9:1]);
  assign ov_raddr = (disp_bank ? OAW'(N) : '0) + OAW'(rbase) + OAW'(hc[9:1]);

  always_ff @(posedge clk) begin
    if (rst) begin
      hc <= 10'd0; vc <= 10'd0; rbase <= '0; disp_bank <= 1'b0; tgl <= 1'b0;
      de1 <= 1'b0; hs1 <= 1'b1; vs1 <= 1'b1; img1 <= 1'b0;
      de2 <= 1'b0; hs2 <= 1'b1; vs2 <= 1'b1; img2 <= 1'b0;
    end else begin
      tgl <= !tgl;
      if (hc == 10'd799) begin
        hc <= 10'd0;
        if (vc == 10'd524) begin vc <= 10'd0; rbase <= '0; end
        else begin
          vc <= vc + 10'd1;
          if (vc[0] && vc < 10'(2 * H)) rbase <= rbase + AW'(W);
        end
      end else hc <= hc + 10'd1;
      // the displayed overlay bank changes only during vertical blanking
      if (vc == 10'd490 && hc == 10'd0) disp_bank <= front_s;
      de1 <= de0; hs1 <= hs0; vs1 <= vs0; img1 <= img0;
      de2 <= de1; hs2 <= hs1; vs2 <= vs1; img2 <= img1;
    end
  end
  // image ROM latency 2, overlay bitmap latency 1 (+1 register here)
  always_ff @(posedge clk) ov_q2 <= ov_q;

  logic [7:0] r, g, b;
  always_comb begin
    if (!img2)      begin r = 8'd0;  g = 8'd0;   b = 8'd0;  end
    else if (ov_q2) begin r = 8'd0;  g = 8'd255; b = 8'd0;  end
    else            begin r = img_q; g = img_q;  b = img_q; end
  end
  tmds_enc u_b (.clk(clk), .rst(rst), .de(de2), .c({vs2, hs2}), .d(b), .q(words[9:0]));
  tmds_enc u_g (.clk(clk), .rst(rst), .de(de2), .c(2'b00),      .d(g), .q(words[19:10]));
  tmds_enc u_r (.clk(clk), .rst(rst), .de(de2), .c(2'b00),      .d(r), .q(words[29:20]));
endmodule

module haar_demo #(
  parameter integer W = 320,
  parameter integer H = 240,
  parameter integer NSCALES = 25,
  parameter integer NWRITES = 5697,
  parameter integer NSEG = 4,
  parameter         IMG_HEX  = "",
  parameter         DATA_HEX = "",
  parameter         SEG_HEX  = "",
  parameter         SCL_HEX  = "",
  parameter         ROM_FILE = "rtl/gen/cascade_rom.hex",
  parameter integer NENG = 2,
  parameter integer NCOPY = 2,
  parameter integer MAX_W = 320,
  parameter integer MAX_H = 240,
  parameter integer COEF_AW = 13
) (
  input  logic        clk25,
  input  logic        clk50,
  input  logic        clk125,
  input  logic        arst,          // asynchronous reset (PLL not locked)
  output logic [3:0]  tmds_d0,       // clk125 domain, to ODDRX1F D0 / D1, lanes {clk, r, g, b}
  output logic [3:0]  tmds_d1,
  output logic [7:0]  led,
  // observation (simulation)
  output logic        dbg_wr,
  output logic [17:0] dbg_wr_addr,
  output logic [31:0] dbg_wr_data,
  output logic        dbg_rec,
  output logic [31:0] dbg_rec_data,
  output logic        dbg_cfg_done,
  output logic [15:0] dbg_frames,
  output logic        dbg_disp_bank
);
  localparam integer N   = W * H;
  localparam integer AW  = $clog2(N);
  localparam integer OAW = $clog2(2 * N);

  logic rst50, rst25;
  demo_rst_sync u_rs50 (.clk(clk50), .arst(arst), .rst(rst50));
  demo_rst_sync u_rs25 (.clk(clk25), .arst(arst), .rst(rst25));

  // ---------------- image ROM (port A: detector stream, port B: display)
  logic [AW-1:0] sa, va;
  logic [7:0]    sq, vq;
  demo_img_rom #(.N(N), .AW(AW), .HEX(IMG_HEX)) u_img (
    .clka(clk50), .addra(sa), .qa(sq), .clkb(clk25), .addrb(va), .qb(vq));

  // ---------------- detector domain
  logic [7:0]  s_tdata;
  logic        s_tvalid, s_tready, s_tlast, s_tuser;
  logic [31:0] m_tdata;
  logic        m_tvalid, m_tready, m_tlast, m_tuser;
  logic [17:0] awaddr;
  logic        awvalid, awready, wvalid, wready, bvalid, bready;
  logic [31:0] wdata;
  logic [1:0]  bresp, rresp;
  logic        arready, rvalid;
  logic [31:0] rdata;
  logic        cfg_done;
  logic [15:0] nwr;

  demo_cfg_seq #(.N(NWRITES), .NSEG(NSEG), .DATA_HEX(DATA_HEX), .SEG_HEX(SEG_HEX)) u_seq (
    .clk(clk50), .rst(rst50), .awaddr(awaddr), .awvalid(awvalid), .awready(awready),
    .wdata(wdata), .wvalid(wvalid), .wready(wready), .bvalid(bvalid), .bready(bready),
    .done(cfg_done), .nwrites(nwr));

  demo_stream #(.W(W), .H(H), .AW(AW)) u_stream (
    .clk(clk50), .rst(rst50), .rom_addr(sa), .rom_q(sq),
    .tdata(s_tdata), .tvalid(s_tvalid), .tready(s_tready), .tlast(s_tlast), .tuser(s_tuser));

  haar_top #(.MAX_W(MAX_W), .MAX_H(MAX_H), .NENG(NENG), .NCOPY(NCOPY), .COEF_AW(COEF_AW),
             .ROM_FILE(ROM_FILE)) u_haar (
    .clk(clk50), .rst(rst50),
    .s_axis_tdata(s_tdata), .s_axis_tvalid(s_tvalid), .s_axis_tready(s_tready),
    .s_axis_tlast(s_tlast), .s_axis_tuser(s_tuser),
    .m_axis_tdata(m_tdata), .m_axis_tvalid(m_tvalid), .m_axis_tready(m_tready),
    .m_axis_tlast(m_tlast), .m_axis_tuser(m_tuser),
    .s_axil_awaddr(awaddr), .s_axil_awvalid(awvalid), .s_axil_awready(awready),
    .s_axil_wdata(wdata), .s_axil_wstrb(4'hf), .s_axil_wvalid(wvalid), .s_axil_wready(wready),
    .s_axil_bresp(bresp), .s_axil_bvalid(bvalid), .s_axil_bready(bready),
    .s_axil_araddr(18'd0), .s_axil_arvalid(1'b0), .s_axil_arready(arready),
    .s_axil_rdata(rdata), .s_axil_rresp(rresp), .s_axil_rvalid(rvalid), .s_axil_rready(1'b1));

  logic        front, disp_bank, disp_bank_s50, front_s25;
  logic        ov_we, ov_wd, ov_q;
  logic [OAW-1:0] ov_wa, ov_ra;
  logic        ftgl;
  logic [23:0] lcount;
  logic [15:0] frames;

  demo_overlay #(.W(W), .H(H), .NSCALES(NSCALES), .OAW(OAW), .SCL_HEX(SCL_HEX)) u_ov (
    .clk(clk50), .rst(rst50), .rec_data(m_tdata), .rec_valid(m_tvalid), .rec_ready(m_tready),
    .front(front), .disp_bank_s(disp_bank_s50), .ov_we(ov_we), .ov_waddr(ov_wa), .ov_wdata(ov_wd),
    .frame_tgl(ftgl), .last_count(lcount), .frames(frames));

  // overlay bitmap: write port clk50, read port clk25
  (* no_rw_check *) logic ovm [0:2*N-1];
`ifndef SYNTHESIS
  initial for (int k = 0; k < 2 * N; k++) ovm[k] = 1'b0;   // EBR content is 0 after configuration
`endif
  always_ff @(posedge clk50) if (ov_we) ovm[ov_wa] <= ov_wd;
  always_ff @(posedge clk25) ov_q <= ovm[ov_ra];

  demo_sync2 u_s1 (.clk(clk50), .d(disp_bank), .q(disp_bank_s50));
  demo_sync2 u_s2 (.clk(clk25), .d(front),     .q(front_s25));

  // ---------------- pixel domain
  logic [29:0] words;
  logic        tgl;
  demo_video #(.W(W), .H(H), .AW(AW), .OAW(OAW)) u_vid (
    .clk(clk25), .rst(rst25), .img_addr(va), .img_q(vq), .ov_raddr(ov_ra), .ov_q(ov_q),
    .front_s(front_s25), .disp_bank(disp_bank), .words(words), .tgl(tgl));

  // ---------------- 5x domain
  tmds_serializer u_ser (.clk5(clk125), .words(words), .tgl(tgl), .d0(tmds_d0), .d1(tmds_d1));

  // ---------------- status (all clk50 registers)
  // led[0] configuration written, led[1] a detector frame completed (toggles per frame),
  // led[7:2] number of raw windows in the last frame (saturated at 63)
  always_ff @(posedge clk50) begin
    led[0]   <= cfg_done;
    led[1]   <= ftgl;
    led[7:2] <= (lcount > 24'd63) ? 6'd63 : lcount[5:0];
  end

  assign dbg_wr        = bvalid && bready;     // write response: AW/W of this write completed
  assign dbg_wr_addr   = awaddr;
  assign dbg_wr_data   = wdata;
  assign dbg_rec       = m_tvalid && m_tready;
  assign dbg_rec_data  = m_tdata;
  assign dbg_cfg_done  = cfg_done;
  assign dbg_frames    = frames;
  assign dbg_disp_bank = disp_bank;
  /* verilator lint_off UNUSEDSIGNAL */
  logic unused;
  assign unused = ^{m_tlast, m_tuser, bresp, rresp, arready, rvalid, rdata, nwr};
  /* verilator lint_on UNUSEDSIGNAL */
endmodule
