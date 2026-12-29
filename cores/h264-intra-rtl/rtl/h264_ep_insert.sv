// h264_ep_insert -- emulation prevention byte insertion (H.264 7.4.1).
//
// For bytes with in_ep=1: when the two preceding ep-bytes were 0x00 and the
// current byte is <= 0x03, an extra 0x03 is emitted first (golden
// `emulation_prevention`). A byte with in_ep=0 passes unchanged and resets the
// zero counter. out_last stays on the original byte, never on the inserted 0x03.
//
// Implementation: a registered output stage plus a one-byte "pending" register.
// When a byte needs an emulation-prevention byte, 0x03 goes to the output
// register and the byte itself is parked in `pend`; in_ready is low while a
// byte is parked, so in_ready never depends on in_data.
module h264_ep_insert (
  input  logic       clk,
  input  logic       rst_n,
  input  logic       in_valid,
  output logic       in_ready,
  input  logic [7:0] in_data,
  input  logic       in_ep,
  input  logic       in_last,
  output logic       out_valid,
  input  logic       out_ready,
  output logic [7:0] out_data,
  output logic       out_last,
  output logic       ins         // an emulation-prevention byte is inserted for the byte accepted now
`ifdef FORMAL
  ,                              // internal state for the induction invariants (tb/formal/fv_ep_insert.sv)
  output logic [1:0] f_zc,
  output logic       f_pend_v,
  output logic [8:0] f_pend
`endif
);

  logic       out_load;
  logic       pend_v;
  logic [7:0] pend_d;
  logic       pend_l;
  logic [1:0] zc;            // consecutive 0x00 ep-bytes, saturating at 2
  logic       need_ep;

`ifdef FORMAL
  assign f_zc = zc;
  assign f_pend_v = pend_v;
  assign f_pend = {pend_l, pend_d};
`endif
  assign out_load = !out_valid || out_ready;
  assign in_ready = out_load && !pend_v;
  assign need_ep  = in_ep && (zc == 2'd2) && (in_data <= 8'd3);
  assign ins      = in_valid && in_ready && need_ep;

  always_ff @(posedge clk) begin
    if (!rst_n) begin
      out_valid <= 1'b0;
      out_data  <= 8'd0;
      out_last  <= 1'b0;
      pend_v    <= 1'b0;
      pend_d    <= 8'd0;
      pend_l    <= 1'b0;
      zc        <= 2'd0;
    end else begin
      if (out_valid && out_ready) out_valid <= 1'b0;
      if (out_load) begin
        if (pend_v) begin
          // parked byte (an ep-byte whose 0x03 was just emitted); zero count restarts
          out_valid <= 1'b1;
          out_data  <= pend_d;
          out_last  <= pend_l;
          pend_v    <= 1'b0;
          zc        <= (pend_d == 8'd0) ? 2'd1 : 2'd0;
        end else if (in_valid) begin
          out_valid <= 1'b1;
          if (need_ep) begin
            out_data <= 8'h03;
            out_last <= 1'b0;
            pend_v   <= 1'b1;
            pend_d   <= in_data;
            pend_l   <= in_last;
            zc       <= 2'd0;
          end else begin
            out_data <= in_data;
            out_last <= in_last;
            if (!in_ep)               zc <= 2'd0;
            else if (in_data != 8'd0) zc <= 2'd0;
            else if (zc != 2'd2)      zc <= zc + 2'd1;
          end
        end
      end
    end
  end

endmodule
