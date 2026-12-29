// fbe_ingress -- AXI4-Stream video slave, protocol checks and padded-raster
// generation (docs/spec.md sections 2, 5.3, 5.4).
//
// States: WAIT_SOF -> START -> FRAME -> DRAIN -> FOOTER -> WAIT_SOF
//                               FRAME -> ABORT -> FOOTER(4'hE) -> WAIT_SOF
//
// Timing structure (75 MHz on ECP5-6):
//   * s_axis enters a 2-entry skid buffer; s_axis_tready is a register bit (no
//     combinational path from tvalid/tuser/tlast).  All protocol decisions are made on
//     the skid head (hv/hd/hu/hl); "consumed" below means popped from the skid.
//   * The raster position flags (real column/row, x == W-1, x == Wp-1, y == Hp-1,
//     origin) are registers updated together with px/py from per-frame constants
//     computed in START, so adv only depends on a few flag bits.
//
// * WAIT_SOF: tuser=0 beats are consumed and discarded (ERR_NO_SOF unless we are
//   discarding the tail of an aborted frame: "quiet" mode).  A tuser=1 beat with a
//   legal W/H is NOT consumed here: `sof` shadows the config, the next cycle
//   (START) pulses `clr`, and the beat is consumed as pixel (0,0) in FRAME.
//   A tuser=1 beat with illegal W/H is consumed, ERR_CFG is set, and an aborted
//   footer with zero counts is emitted; the rest of that frame is discarded quietly.
// * FRAME: walks the padded raster Wp x Hp (Wp = W+PADX, Hp = H+PADY).  Real
//   positions need a beat; virtual positions (x >= W or y >= H) are always available
//   and carry pixel 0.
//   adv = pixel_available && !stall   (stall = output FIFO almost full, registered)
// * Errors (checked on the head beat at a real position, only when it would be taken):
//     tuser=1 at a position other than (0,0) -> ERR_SOF_EARLY, beat NOT consumed
//     tlast=1 at x <  W-1                       -> ERR_EOL_EARLY, beat consumed
//     tlast=0 at x == W-1                       -> ERR_EOL_LATE,  beat consumed
//   -> ABORT (1 cycle: clr pulse + kp FIFO flush) -> FOOTER with tag 4'hE.
// * DRAIN: after the last padded pin, wait for the top (drain_done).
// * FOOTER: wait for room in the output FIFO, push the footer (1 cycle).
`default_nettype none

module fbe_ingress #(
  parameter MAX_W = 1280,
  parameter MAX_H = 1024,
  parameter PADX  = 16,
  parameter PADY  = 1
) (
  input  wire        clk,
  input  wire        rst_n,
  // AXI4-Stream slave
  input  wire [7:0]  s_axis_tdata,
  input  wire        s_axis_tvalid,
  output wire        s_axis_tready,
  input  wire        s_axis_tuser,
  input  wire        s_axis_tlast,
  // configuration
  input  wire        live_cfg_ok,   // registers hold a legal W/H (checked at SOF)
  input  wire [10:0] cfg_w,         // shadowed (valid from START on)
  input  wire [10:0] cfg_h,
  // back-pressure / handshakes with the top
  input  wire        stall,         // output FIFO almost full
  input  wire        drain_done,    // kp FIFO empty and datapath idle
  input  wire        footer_room,   // output FIFO not full
  // raster
  output reg         adv,
  output wire [7:0]  pix,
  output reg  [10:0] px,
  output reg  [10:0] py,
  // control
  output reg         sof,           // SOF accepted (shadow config, reset counters)
  output reg         clr,           // pipeline clear (START / ABORT)
  output reg         flush,         // kp FIFO flush (ABORT)
  output wire        in_drain,
  output reg         footer_push,
  output reg         footer_abort,  // tag of the footer: 1 = 4'hE
  output reg  [4:0]  err_set        // [0] EOL_EARLY [1] EOL_LATE [2] SOF_EARLY [3] NO_SOF [4] CFG
);

  localparam [2:0] S_WAIT  = 3'd0,
                   S_START = 3'd1,
                   S_FRAME = 3'd2,
                   S_DRAIN = 3'd3,
                   S_ABORT = 3'd4,
                   S_FOOT  = 3'd5;

  // ------------------------------------------------------------ input skid buffer
  reg  [9:0] e0, e1;        // {tlast, tuser, tdata}
  reg  [1:0] scnt;          // 0..2 entries
  reg        take;          // pop the head (from the FSM below)
  wire       hv = (scnt != 2'd0);
  wire [7:0] hd = e0[7:0];
  wire       hu = e0[8];
  wire       hl = e0[9];
  wire [9:0] s_in = {s_axis_tlast, s_axis_tuser, s_axis_tdata};
  wire       s_hs = s_axis_tvalid && !scnt[1];

  assign s_axis_tready = !scnt[1];

  always @(posedge clk) begin
    if (!rst_n) begin
      scnt <= 2'd0;
    end else begin
      scnt <= scnt + {1'b0, s_hs} - {1'b0, take};
    end
  end

  always @(posedge clk) begin
    if (take) begin
      // (s_hs implies scnt < 2, so nothing is pushed behind a full skid)
      if (scnt == 2'd2) e0 <= e1;
      else              e0 <= s_in;             // scnt == 1 (only used if s_hs)
    end else if (s_hs) begin
      if (scnt == 2'd0) e0 <= s_in;
      else              e1 <= s_in;
    end
  end

  // ------------------------------------------------------------ state / position
  reg [2:0]  state /* verilator public_flat_rd */;   // read by tb/sys harness (reset tests)
  reg        quiet;       // discard without ERR_NO_SOF (tail of an aborted frame)
  reg        abort_tag;   // footer tag of the current frame
  // per-frame constants (computed in START from the shadowed W/H)
  reg [10:0] k_wm2, k_wpm2, k_hm1, k_hpm2;
  // position flags of the current (px, py)
  reg        rx, ry, xe, xl, yl, org;

  wire real_pos = rx && ry;
  wire e_sof  = hu && !org;
  wire e_eole = hl && !xe;
  wire e_eoll = !hl && xe;

  assign pix      = real_pos ? hd : 8'd0;
  assign in_drain = (state == S_DRAIN);

  // ------------------------------------------------------------ combinational
  reg [2:0] state_n;
  always @(*) begin
    take          = 1'b0;
    adv           = 1'b0;
    sof           = 1'b0;
    clr           = 1'b0;
    flush         = 1'b0;
    footer_push   = 1'b0;
    footer_abort  = abort_tag;
    err_set       = 5'd0;
    state_n       = state;
    case (state)
      S_WAIT: begin
        if (hv) begin
          if (hu) begin
            sof = 1'b1;
            if (live_cfg_ok) begin
              state_n = S_START;                 // beat consumed later as (0,0)
            end else begin
              take       = 1'b1;                 // discard SOF beat
              err_set[4] = 1'b1;
              state_n    = S_FOOT;
            end
          end else begin
            take       = 1'b1;
            err_set[3] = !quiet;
          end
        end
      end
      S_START: begin
        clr     = 1'b1;
        state_n = S_FRAME;
      end
      S_FRAME: begin
        if (real_pos) begin
          if (hv && e_sof) begin
            err_set[2] = 1'b1;
            state_n    = S_ABORT;                // beat stays for the next frame
          end else if (hv && !stall) begin
            take = 1'b1;
            if (e_eole) begin
              err_set[0] = 1'b1;
              state_n    = S_ABORT;
            end else if (e_eoll) begin
              err_set[1] = 1'b1;
              state_n    = S_ABORT;
            end else begin
              adv = 1'b1;
            end
          end
        end else begin
          adv = !stall;
        end
        if (adv && xl && yl)
          state_n = S_DRAIN;
      end
      S_DRAIN: begin
        if (drain_done)
          state_n = S_FOOT;
      end
      S_ABORT: begin
        clr     = 1'b1;
        flush   = 1'b1;
        state_n = S_FOOT;
      end
      S_FOOT: begin
        if (footer_room) begin
          footer_push = 1'b1;
          state_n     = S_WAIT;
        end
      end
      default: state_n = S_WAIT;
    endcase
  end

  // ------------------------------------------------------------ sequential
  always @(posedge clk) begin
    if (!rst_n) begin
      state     <= S_WAIT;
      quiet     <= 1'b0;
      abort_tag <= 1'b0;
      px        <= 11'd0;
      py        <= 11'd0;
      rx <= 1'b1; ry <= 1'b1; xe <= 1'b0; xl <= 1'b0; yl <= 1'b0; org <= 1'b1;
    end else begin
      state <= state_n;
      if (state == S_WAIT && sof) begin
        abort_tag <= !live_cfg_ok;
        quiet     <= !live_cfg_ok;
      end
      if (state == S_START) begin
        px  <= 11'd0;
        py  <= 11'd0;
        rx  <= 1'b1;
        ry  <= 1'b1;
        xe  <= 1'b0;                  // W >= 7
        xl  <= 1'b0;                  // Wp >= 23
        yl  <= 1'b0;                  // Hp >= 8
        org <= 1'b1;
      end else if (adv) begin
        org <= 1'b0;
        if (xl) begin
          px <= 11'd0;
          py <= py + 11'd1;
          rx <= 1'b1;
          xe <= 1'b0;
          xl <= 1'b0;
          ry <= ry && (py != k_hm1);
          yl <= (py == k_hpm2);
        end else begin
          px <= px + 11'd1;
          rx <= rx && !xe;
          xe <= (px == k_wm2);
          xl <= (px == k_wpm2);
        end
      end
      if (state == S_FRAME && state_n == S_ABORT) begin
        abort_tag <= 1'b1;
        quiet     <= !e_sof;   // early SOF: the head beat is a real SOF
      end
    end
  end

  // per-frame constants: cfg_w/cfg_h are shadowed at the end of the WAIT cycle with
  // sof=1, so they are valid in START; the constants are used from FRAME on.
  always @(posedge clk) begin
    if (state == S_START) begin
      k_wm2  <= cfg_w - 11'd2;
      k_wpm2 <= cfg_w + PADX - 2;
      k_hm1  <= cfg_h - 11'd1;
      k_hpm2 <= cfg_h + PADY - 2;
    end
  end

endmodule

`default_nettype wire
