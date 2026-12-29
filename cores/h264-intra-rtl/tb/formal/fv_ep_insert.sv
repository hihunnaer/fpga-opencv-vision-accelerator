// Formal harness for h264_ep_insert (Stretch 5), checked with yosys `sat` (BMC + temporal induction).
// Inputs are unconstrained (any valid/ready/data/last sequence) except: in_ep = 1 (RBSP payload,
// the property the stream must satisfy), AXI-style input stability is not needed (the module
// samples on in_valid && in_ready).
// Properties:
//   P1 no start-code emulation: the output never contains 00 00 00, 00 00 01 or 00 00 02
//   P2 every 00 00 03 on the output is followed by a byte <= 03 (03 is only inserted as EPB)
//   P3 lossless: removing every 03 that follows 00 00 from the output gives exactly the input
//      bytes (reference decoder + FIFO of accepted input bytes), out_last on the same byte
//   P4 at most 2 bytes in flight (FIFO never overflows)
module fv_ep_insert (input logic clk);
    (* anyseq *) logic       in_valid, in_last, out_ready;
    (* anyseq *) logic [7:0] in_data;
    logic       rst_n, in_ready, out_valid, out_last;
    logic [7:0] out_data;
    logic       started = 1'b0;   // cycle 0 = reset (explicit init: an uninitialised flop with D = 1 is folded by opt_dff)
    always @(posedge clk) started <= 1'b1;
    assign rst_n = started;

    h264_ep_insert dut (.clk(clk), .rst_n(rst_n), .in_valid(in_valid), .in_ready(in_ready), .in_data(in_data),
                        .in_ep(1'b1), .in_last(in_last), .out_valid(out_valid), .out_ready(out_ready),
                        .out_data(out_data), .out_last(out_last), .f_zc(f_zc), .f_pend_v(f_pend_v), .f_pend(f_pend));
    logic [1:0] f_zc;
    logic       f_pend_v;
    logic [8:0] f_pend;

    wire acc_in  = rst_n && in_valid && in_ready;
    wire acc_out = rst_n && out_valid && out_ready;

    // output history
    logic [7:0] h1, h2;      // previous two output bytes
    logic       pend03;               // previous three output bytes were 00 00 03
    // reference de-emulation + FIFO of accepted input bytes (9 bits: {last, data})
    logic [8:0] f0, f1, f2;
    logic [1:0] fn;
    logic [1:0] dz;                   // reference decoder: consecutive zeros (sat 2)
    wire is_epb = (dz == 2'd2) && (out_data == 8'h03);
    always @(posedge clk) begin
        if (rst_n) begin
            if (acc_out) begin
                assert (!(h2 == 8'h00 && h1 == 8'h00 && out_data <= 8'h02));       // P1
                if (pend03) assert (out_data <= 8'h03);                             // P2
                if (!is_epb) begin
                    assert (fn != 2'd0 || acc_in);                                  // P3: a source byte exists
                    if (fn != 2'd0) assert ({out_last, out_data} == f0);             // P3
                end else
                    assert (!out_last);
            end
            assert (fn <= 2'd2);                                                    // P4
        end
    end
    always @(posedge clk) begin
        if (!rst_n) begin
            h1 <= 8'hff; h2 <= 8'hff; pend03 <= 1'b0; fn <= 2'd0; dz <= 2'd0;
        end else begin
            if (acc_out) begin
                h1 <= out_data; h2 <= h1;
                pend03 <= (h2 == 8'h00 && h1 == 8'h00 && out_data == 8'h03);
                if (is_epb) dz <= 2'd0;
                else dz <= (out_data == 8'h00) ? ((dz == 2'd2) ? 2'd2 : dz + 2'd1) : 2'd0;
            end
            // FIFO: pop on a decoded (non-EPB) output byte, push on an accepted input byte
            case ({acc_in, acc_out && !is_epb})
                2'b10: begin
                    if (fn == 2'd0) f0 <= {in_last, in_data};
                    else if (fn == 2'd1) f1 <= {in_last, in_data};
                    else f2 <= {in_last, in_data};
                    fn <= fn + 2'd1;
                end
                2'b01: begin f0 <= f1; f1 <= f2; fn <= fn - 2'd1; end
                2'b11: begin
                    if (fn == 2'd1) f0 <= {in_last, in_data};
                    else if (fn == 2'd2) begin f0 <= f1; f1 <= {in_last, in_data}; end
                    else begin f0 <= f1; f1 <= f2; f2 <= {in_last, in_data}; end
                end
                default: ;
            endcase
        end
    end
    // ---- inductive invariants (relate DUT state to the reference model; needed for the unbounded proof)
    function automatic [1:0] tz(input logic [7:0] a, input logic [7:0] b);   // trailing zeros of (b, a), sat 2
        tz = (a != 8'h00) ? 2'd0 : ((b != 8'h00) ? 2'd1 : 2'd2);
    endfunction
    always @(posedge clk) if (rst_n) begin
        assert (fn == (f_pend_v ? 2'd1 : 2'(out_valid)));                          // bytes in flight
        assert (dz == tz(h1, h2));                                                  // reference decoder
        assert (f_zc == (out_valid ? (f_pend_v ? 2'd0 : ((out_data != 8'h00) ? 2'd0 : ((h1 != 8'h00) ? 2'd1 : 2'd2)))
                                   : tz(h1, h2)));
        if (f_pend_v) assert (out_valid && out_data == 8'h03 && dz == 2'd2 && f_pend[7:0] <= 8'h03 && f0 == f_pend);
        else if (out_valid) assert (f0 == {out_last, out_data} && !(dz == 2'd2 && out_data <= 8'h03));
        if (pend03) assert (out_valid && !f_pend_v && out_data <= 8'h03);
        assert (pend03 == 1'b0 || dz == 2'd0);
        if (!out_valid) assert (!f_pend_v && !pend03);
    end
endmodule
