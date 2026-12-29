# Formal verification (Stretch 5 + v2.0 CABAC G5)

The CABAC arithmetic encoder is checked in two parts whose interface is the per-cycle event summary: `cabac_arith_complete` proves (without depth bound) that the per-bin datapath writes the bits of the standard's bit-serial encoder and that every summary satisfies tail < 2^tl; `cabac_out_bmc` proves (bounded) that h264_cabac_out turns any summaries obeying that contract into exactly those bits. The context RAM forwarding between them is covered by the unit / system simulations. A whole-engine harness (`tb/formal/fv_cabac_engine.sv`) found bug_log #29 but does not prove in useful time.

Yosys 0.33 `sat` (MiniSAT) on the flattened netlist: bounded model checking and temporal (k-)induction. SymbiYosys is not installed here; `sat -tempinduct` is the same method. Harnesses: `tb/formal/`. Run: `make formal`.

| check | result | time | what is proved |
|---|---|---|---|
| `ep_insert_induction` | **PROVED** | 0 s | UNBOUNDED (k-induction): no 00 00 00/01/02 on the output; every 00 00 03 followed by a byte <= 3; de-emulated output == input bytes (+ TLAST on the same byte); <= 2 bytes in flight |
| `ep_insert_bmc40` | **PROVED** | 13 s | bounded, 40 cycles from reset (same properties, any valid/ready/data/last sequence) |
| `bit_packer_bmc` | **PROVED** | 192 s | bounded, 10 cycles from reset, symbolic bit position K: every output bit == the command bit (or alignment zero) at that stream position, out_ep of the completing command, out_last on the final byte, no premature byte; any 0..32-bit commands, any valid/ready |
| `expgolomb_all` | **PROVED** | 0 s | complete (combinational): ue(v) codeword correct for all 2^17 code_num |
| `cavlc_bmc` | **PROVED** | 425 s | bounded: every block with <= 4 nonzero coefficients (any positions, any level within the contract |level| <= 2063, incl. escapes), max_num 4/15/16, any nC: codeword lengths 1..32, terminates within 24 cycles, TotalCoeff, number of codewords == token + levels + total_zeros + run_befores |
| `cabac_arith_complete` | **PROVED** | 52 s | COMPLETE (combinational, every state with 256 <= codIRange <= 510, codILow + codIRange <= 1024, every context state / bin kind / value, bitsOutstanding 0..7 in, firstBitFlag): the per-bin datapath of h264_cabac_engine (S2 range/low/RenormE, S3 PutBit events; EncodeFlush in two cycles) writes the same bits as one EncodeDecision / EncodeBypass / EncodeTerminate / EncodeFlush of the standard, same bitsOutstanding / firstBitFlag / codIRange / codILow afterwards; the invariant is inductive |
| `cabac_out_bmc` | **PROVED** | 174 s | bounded, 9 cycles (7 after the preload; depth 11 did not finish in 100 min) from ANY bitsOutstanding (OSW = 10 instance) / firstBitFlag, symbolic bit position K: the command stream of h264_cabac_out (bitsOutstanding accumulation, record FIFO, expander, output register) == the PutBit expansion of its event summaries; same bit count when idle; no FIFO / counter overflow; any summaries the engine protocol allows, any back-pressure, re-initialisation |

Planted mutants (each must make its check fail):

| check | mutation | caught |
|---|---|---|
| `cabac_arith_complete` | `                else if (l[8]) l[8] = 1'b0; ->                 else if (l[8]) l[8] = 1'b1;` | yes |
| `cabac_arith_complete` | `hp = 1'b1; b0 = bt[i]; pre = ol; -> hp = 1'b1; b0 = bt[i]; pre = 3'd0;` | yes |
| `cabac_out_bmc` | `os_n  = hp4 ? OSW'(post4) : sum4[OSW-1:0]; -> os_n  = hp4 ? OSW'(0) : sum4[OSW-1:0];` | yes |
| `cabac_out_bmc` | `if (reinit) begin os <= '0; first <= 1'b1; end -> if (reinit) begin os <= '0; first <= 1'b0; end` | yes |
| `cabac_out_bmc` | `                if (e_run >= OSW'(32)) begin x_len = 6'd32; x_bits = e_b0 ? 32'd0 : 32'hffff_ffff; end ->                 if (1'b1) begin x_len = 6'd32; x_bits = e_b0 ? 32'd0 : 32'hffff_ffff; end` | yes |
| `ep_insert_bmc40` | `(in_data <= 8'd3) -> (in_data <= 8'd2)` | yes |
| `ep_insert_bmc40` | `zc        <= (pend_d == 8'd0) ? 2'd1 : 2'd0; -> zc        <= 2'd0;` | yes |
| `bit_packer_bmc` | `if (src_align && rem_n == 6'd0) cnt_sum = (cnt_sum + 5'd7) & 5'h18; -> if (src_align && rem_n == 6'd0) cnt_sum = (cnt_sum + 5'd8) & 5'h18;` | yes |
| `expgolomb_all` | `for (int i = 1; i < 18; i++) -> for (int i = 1; i < 17; i++)` | yes |
