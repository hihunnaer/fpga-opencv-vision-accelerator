// fbe_out -- output serializer (docs/spec.md section 5.1).
//
// Consumes FWFT output-FIFO entries {has_desc, word0[63:0], desc[255:0]} and emits
// 1 beat (word0) or 5 beats (word0, desc[63:0], ..., desc[255:192]).
// TLAST is set on footer beats (word0[63:60] = 4'hF or 4'hE).
// The m_axis outputs come from a registered 2-entry skid buffer, so neither
// m_axis_tvalid/tdata/tlast nor the FIFO read logic depend combinationally on
// m_axis_tready (timing closure).
`default_nettype none

module fbe_out (
  input  wire         clk,
  input  wire         rst_n,
  input  wire [320:0] ent_data,
  input  wire         ent_valid,
  output wire         ent_pop,
  output wire [63:0]  m_axis_tdata,
  output wire         m_axis_tvalid,
  input  wire         m_axis_tready,
  output wire         m_axis_tlast
);

  // ------------------------------------------------------------ serializer
  reg  [2:0]  beat;
  wire        has_desc = ent_data[320];
  wire [63:0] word0    = ent_data[319:256];
  wire        is_foot  = (word0[63:61] == 3'b111);     // 4'hE / 4'hF
  wire        last     = !has_desc || (beat == 3'd4);

  // skid buffer: q0 = head (drives m_axis), q1 = second entry
  reg  [64:0] q0, q1;            // {tlast, tdata}
  reg  [1:0]  qn;                // 0..2 entries
  wire        o_hs   = m_axis_tvalid && m_axis_tready;
  // accept a new beat only if the skid has room even without a pop this cycle
  wire        s_take = ent_valid && !qn[1];

  reg [63:0] tdata;
  always @(*) begin
    case (beat)
      3'd1:    tdata = ent_data[63:0];
      3'd2:    tdata = ent_data[127:64];
      3'd3:    tdata = ent_data[191:128];
      3'd4:    tdata = ent_data[255:192];
      default: tdata = word0;
    endcase
  end
  wire [64:0] s_beat = {is_foot && last, tdata};

  assign ent_pop = s_take && last;

  always @(posedge clk) begin
    if (!rst_n) begin
      beat <= 3'd0;
      qn   <= 2'd0;
    end else begin
      if (s_take)
        beat <= last ? 3'd0 : beat + 3'd1;
      qn <= qn + {1'b0, s_take} - {1'b0, o_hs};
    end
  end

  always @(posedge clk) begin
    if (o_hs) begin
      // (s_take implies qn < 2)
      if (qn == 2'd2) q0 <= q1;
      else            q0 <= s_beat;      // qn == 1 (used only if s_take)
    end else if (s_take) begin
      if (qn == 2'd0) q0 <= s_beat;
      else            q1 <= s_beat;
    end
  end

  assign m_axis_tvalid = (qn != 2'd0);
  assign m_axis_tdata  = q0[63:0];
  assign m_axis_tlast  = q0[64];

endmodule

`default_nettype wire
