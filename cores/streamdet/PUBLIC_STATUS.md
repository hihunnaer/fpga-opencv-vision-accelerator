# StreamDet verification record

This snapshot includes the updated PCB detector, matching quantization and weight ROMs, and the extended FIFO and nano formal harnesses. The PCB checkpoint was selected using validation data. The [selection record](reports/pcb_selection.md) documents earlier looks at the test set.

## Signed output correction

The 16-bit output lane used a negated sized cast for its lower limit. With Yosys 0.33 a zero accumulator produced 0x8000 after the five-stage pipeline. The [production lane](rtl/sd_conv_requant.sv) now explicitly sign-extends 16'h8000. This change applies to all generated heads.

| Check | Result on this source |
|---|---|
| `make test-requant` | Yosys SAT proved signed saturation for every possible R4 result in both the 50-bit and 34-bit paths. Icarus also checked 632 directed and pseudorandom inputs per configuration against an independent 64-bit reference, in both RTL and generic gate netlists. |
| `make test-requant-exhaustive` | The nano Yosys word-level netlist matched the reference for all 131,072 signed accumulator values × 14 head ROM entries, plus the 632 common vectors. |
| SymbiYosys negative controls | Both the deliberately zero-extended minimum and the dropped rounding bit produced counterexamples at step 6. |
| `make test-py` | 18 tests passed, including missing-seed and failed-routing checks using synthetic logs. |
| `make static` | Six Verilator and Yosys checks passed for F16 and F4. |
| `make test-sys J=2` | [62/62 system runs passed](reports/regression.md) across F16 and F4. In 186,768,185 clocks the test compared 24,380 output beats and 270,834 head cells with zero mismatches. FIFO and 128×128 latency gates passed. |
| `make static-ovl` | Eight checks passed for the two overlay variants. |
| `make gen gen-pcb gen-nano` | Generated designs and ROMs reproduced the bundled files. |
| `make onnx` | 200 scenes, 716,800 head values, zero mismatches against ONNX Runtime. See [cross-check](reports/onnx_crosscheck.md). |
| `make eval` | Integer detector on 1,000 held-out synthetic digit scenes, center F1 0.9418 against a 0.90 gate and VOC mAP@0.5 of 0.9335. |

The [latency report](reports/latency.md) gives time-based maxima of 30.93 lines at F16 and 31.30 at F4 for the gated 128×128 input. The separate 16×256 F4 measurement reached 40.45 lines, exceeding 40 by 0.45. The specification applies that gate to 128×128 only.

An additional exploratory seven-step whole-lane Yosys SAT check used the [formal reference](formal/fv_requant.sv) with the nano head configuration and a fixed first-cycle multiplier. It succeeded for M0 = 107. M0 = 27,378 reached the solver's 25-second limit, and the remaining multiplier cases were not completed. This is an incomplete formal result. The separate exhaustive simulation above finished for every ROM entry.

The completed all-input SAT proofs isolate the saturation stage. Arithmetic before that stage is covered by simulation. The exhaustive sweep applies to the nano head's shipped multipliers and shift of 15. Restoring the old negated cast in a test copy made the R5 proof fail. Generic gate simulation does not establish timing or behavior on a board.

Tools used include Yosys 0.33, Icarus 12.0, Verilator 5.020, Python 3.12 and [the pinned dependencies](requirements.txt). The locally available MNIST arrays matched both SHA-256 digests in the download script. The tests used the shipped model without retraining. Earlier reports and engineering notes are historical context except where verified above. Earlier physical estimates are invalid because their netlists used the wrong clamp.

## iCE40 implementation scope

Yosys 0.33 completed `synth_ice40 -dsp -abc9 -dff` on the corrected UP5K nano design. The cell summary lists 3,313 SB_LUT4, 22 SB_RAM40_4K and 6 SB_MAC16. Nextpnr packed 5,191 of 5,280 logic cells (98%). These figures come from synthesis and packing only. All three 24 MHz routing checks remain unverified. Seed 1 was stopped during placement after iteration 8. Seeds 2 and 3 were not run.

To collect every seed independently, regenerate the nano design and give each run its own output directory.

```sh
make gen-nano
for seed in 1 2 3; do
    OUT="build/syn_nano_$seed" syn/synth_ice40.sh rtl/generated/nano "$seed"
done
```

## Reproduction and remaining checks

Run the [quick start](README.md) first. To reproduce the two negative controls with SymbiYosys and Z3, run the following commands separately. Both mutants should return status FAIL with an assertion counterexample.

```sh
formal/run_formal.sh --mutants-only
cd formal
sby -f -d ../build/formal/mut_min requant.sby mut_min
sby -f -d ../build/formal/mut_round requant.sby mut_round
```

For a complete verification run, use a clean working copy with the data prepared, cocotb, Yosys, nextpnr, Project Trellis and IceStorm. From the StreamDet directory, `make all FAST=1` runs the baseline using the committed model and includes unit, system and synthesis checks. The extended formal suite requires SymbiYosys and Z3. Run `make formal` and `make mutate-variants` separately. The full formal suite, including the end-to-end `prove_l4` induction task, remains unverified on this snapshot.

The ECP5 timing gate requires all three seeds at 50 MHz for each of F16, F4, F4_320 and F4_pcb. Rebuild each design before collecting logs. The reporting steps for the shapes and PCB tops compare against freshly generated reference results.

```sh
make syn reports
make syn-shapes
make syn-pcb
for design in F16 F4 F4_320 F4_pcb; do
    syn/pnr_seeds.sh "build/syn/$design" 1 2 3
done
python3 syn/pnr_gate.py
```

No complete clean-room run, ECP5 timing closure, full variant regression, Vivado/Vitis run or physical-board test is claimed here.
