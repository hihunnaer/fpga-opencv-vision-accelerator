// sd_ovl_progress -- grid-row progress of the peak unit for sd_overlay (docs/overlay.md §3).
//
// Output prog_rows = number of grid rows of the frame FOLLOWING the last end-of-frame record that
// was handed over on the peak output (pk_fire && pk_eof), all of whose detection records have
// been handed over as well. It is derived only from handshakes and from one documented property
// of sd_peak (sd_peak.sv header):
//
//   (P) after sd_peak accepts the last cell of head row R (s_eol), the next clock in which it is
//       ready again (s_ready = 1, state S_IN) comes after every detection of grid rows <= R-1 has
//       been decided and loaded into its output register (the end-of-row evaluation of row R-1
//       runs before S_IN). For the last head row the unit goes on to the virtual flush row and
//       the end-of-frame record instead; that row is covered by the end-of-frame record.
//
// So "rows 0..R-1 complete" becomes a candidate at the first clock after that eol accept in
// which hd_ready = 1. It is applied (prog_rows <= R) only in a clock in which the peak output
// register is empty (!pk_valid): then every record loaded before it has been handed over, and
// records loaded later belong to rows >= R. Candidates carry the frame number (hd SOF count) and
// are applied only while that frame is the one after the last handed-over end-of-frame record;
// prog_rows returns to 0 when an end-of-frame record is handed over.
// Any delay of prog_rows is safe (sd_overlay only waits longer); sd_overlay checks in simulation
// that no record of a row < prog_rows ever arrives.
`default_nettype none
module sd_ovl_progress (
    input  wire       clk,
    input  wire       rst_n,
    // head -> peak stream (observed only)
    input  wire       hd_fire,
    input  wire       hd_ready,
    input  wire       hd_sof,
    input  wire       hd_eol,
    // peak output stream (observed only)
    input  wire       pk_valid,
    input  wire       pk_fire,
    input  wire       pk_eof,
    output reg  [7:0] prog_rows
);
    reg [6:0] hd_row;              // head row of the next accepted cell (not used at SOF)
    reg       armed;               // eol cell accepted, waiting for the peak to return to S_IN
    reg [6:0] arm_cnt;             // rows complete once the peak is back (= row of that eol cell)
    reg [3:0] sof_cnt, cur_tag, eof_cnt;
    reg       pend_v;
    reg [3:0] pend_tag;
    reg [6:0] pend_cnt;

    wire       eof_vis = pk_valid && pk_eof;            // end-of-frame record in the peak register
    wire       cand    = armed && hd_ready && !eof_vis;
    wire [6:0] row_now = hd_sof ? 7'd0 : hd_row;

    always @(posedge clk) begin
        if (!rst_n) begin
            hd_row <= '0; armed <= 1'b0; arm_cnt <= '0;
            sof_cnt <= '0; cur_tag <= '0; eof_cnt <= '0;
            pend_v <= 1'b0; pend_tag <= '0; pend_cnt <= '0;
            prog_rows <= '0;
        end else begin
            // apply a pending candidate / end of frame
            if (pk_fire && pk_eof) begin
                eof_cnt   <= eof_cnt + 4'd1;
                prog_rows <= '0;
                if (pend_v && pend_tag == eof_cnt) pend_v <= 1'b0;   // stale (frame ended)
            end else if (pend_v && !pk_valid && pend_tag == eof_cnt) begin
                prog_rows <= {1'b0, pend_cnt};
                pend_v    <= 1'b0;
            end
            // new candidate (overrides an older one of the same or an older frame)
            if (cand) begin
                pend_v   <= 1'b1;
                pend_tag <= cur_tag;
                pend_cnt <= arm_cnt;
                armed    <= 1'b0;
            end else if (eof_vis) begin
                armed <= 1'b0;
            end
            // head stream bookkeeping
            if (hd_fire) begin
                if (hd_sof) begin
                    cur_tag <= sof_cnt;
                    sof_cnt <= sof_cnt + 4'd1;
                end
                if (hd_eol) begin
                    armed   <= 1'b1;
                    arm_cnt <= row_now;
                    hd_row  <= row_now + 7'd1;
                end else begin
                    hd_row  <= row_now;
                end
            end
        end
    end
endmodule
`default_nettype wire
