# Formal verification: bit_packer + byte_stuffer

Tool: SymbiYosys built from the `yosys-0.33` tag, apt Yosys 0.33 / yosys-abc / z3. Harness: `formal/fv_packer_stuffer.sv`.

Properties (clocked immediate assertions, reset assumed in the first cycle, unconstrained legal symbol source with AXI hold, arbitrary output stalls):
- P1 bits in == bits out: (bits accepted + pad bits) == 8 x bytes emitted + bits still in the accumulator (mod 256)
- P2 the 64-bit accumulator never holds more than 63 bits
- P3 every 0xFF produced inside the scan is followed by 0x00
- P4 no loss or duplication: the de-stuffed output equals the packer byte stream, in order, including the `last` flag
- P6 bit values: an arbitrary input bit (chosen at an arbitrary time, anyseq) is tracked through the accumulator and must be emitted with the same value at the right position, and is never dropped
- P7 every padding bit of the final byte is 1
- P5 AXI4-Stream payload stable while TVALID && !TREADY (packer and stuffer outputs)

| engine | design | expected | result | seconds |
|---|---|---|---|---|
| abc pdr (prove) | real RTL | PASS | PASS | 285 |
| smtbmc z3 (BMC depth 8, cross-check) | real RTL | PASS | PASS | 1642 |
| abc pdr (prove) | mutant: 0xFF not stuffed | FAIL | FAIL | 7 |
| abc pdr (prove) | mutant: packer loses 8 bits | FAIL | FAIL | 5 |
| abc pdr (prove) | mutant: pads with 0-bits | FAIL | FAIL | 2 |
| abc pdr (prove) | mutant: flips bit 0 of every full byte | FAIL | FAIL | 2 |

Overall: PASS (pdr is an unbounded proof; the mutants show the properties are not vacuous).
