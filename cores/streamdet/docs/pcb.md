# Stretch 6: PCB defect inspection (reference + test, 2 input channels)

Results: [reports/pcb.md](../reports/pcb.md). Commands: `make data-pcb`, `make train-pcb`, `make export-pcb`,
`make train-pcb-baseline`, `make export-pcb-baseline`, `make eval-pcb`, `make gen-pcb`, `make test-pcb`,
`make syn-pcb`, `make demo-pcb` (`make pcb` = gen + test + syn + demo). None of them is part of `make all`;
the original flow, its tops (`rtl/generated/F*`, `F4_320`, `nano`, `*_ovl`) and its reports are unchanged
(regenerating every existing top leaves `git diff rtl/generated` empty).

## 1. What changes and what does not

| | original | stretch 6 (PCB) |
|---|---|---|
| task | find digits / shapes in one image | find **defects** in a *test* board image by comparing it with a *reference* (golden-board) image |
| input | 8-bit grey, `s_axis_tdata[7:0]` | **two 8-bit images per pixel position**: `s_axis_tdata[7:0]` = reference, `[15:8]` = test (§3) |
| frame size | 128x128 (MAX_W = 128) | **256x256** (MAX_W = 256; any legal 16..256 x 16..512) |
| network | 1→8→16→32→32→12 | **2**→8→16→32→32→12 (`golden.PCB_LAYERS`): only L1's CIN changes |
| classes | 10 | 7 defect classes (§2) in the 10 class channels (channels 7..9 are trained to "no object") |
| arithmetic, head, peak rule, packet, CSR map, protocol errors | contract §2–§6 | **unchanged** |
| RTL | `rtl/generated/F4` | `rtl/generated/F4_pcb` = `gen_rtl.py --model model/pcb_int.npz --pcb --F 4 --max-w 256`; same modules, `sd_in_stage #(.PXW(16))`, `sd_conv3x3 #(.CIN(2))` |

## 2. Data: procedural PCB pairs (`python/streamdet/pcb.py`)

No downloads; everything is generated. A random board layout is drawn on a 4x super-sampled canvas:
an optional copper pour along one edge (with stitching vias), SMD footprints (two facing rows of
rectangular pads, most with an outgoing trace), through-hole pads with drill holes, parallel buses
(where shorts happen) and loose traces, all with 45/90 degree bends, widths 1.8–3.6 px and a per-board
copper clearance of 2.5–4 px (checked on a net-id raster while routing), traces optionally ending in vias.

Defect classes (inspired by the public DeepPCB taxonomy; all injected procedurally into a copy of the layout):

| id | class | how it is injected |
|---|---|---|
| 0 | open | gap of 2–5 px cut across a trace |
| 1 | short | 1.2–2.6 px bridge from a trace to the nearest copper of another net (gap 2–13 px) |
| 2 | mousebite | 2–4 bites (radius 0.7–1.4 px, traces ≥ 2.4 px wide) out of one edge of a trace (v2.1: the v2.0 enlargement to 0.9–1.6 px / ≥ 2.6 px was re-decided on `pcb_val` and reverted, reports/pcb.md) |
| 3 | spur | 3–7 px protrusion from a trace edge that stays ≥ 2.5 px away from other copper |
| 4 | copper | isolated irregular copper blob (radius 2–5 px) on bare substrate |
| 5 | pinhole | hole (radius 1–2.2 px) inside a copper area, away from edges and drills |
| 6 | missing_hole | the drill hole of a via / through-hole pad is absent |

Both images are rendered from the (super-sampled) copper and drill canvases with independent "captures":
substrate U[25,80] with smooth texture, copper +U[80,150] with ±10 % smooth variation, drills near black,
anti-aliased edges, illumination gradient, Gaussian blur σ U[0.3,0.9], noise σ U[1.5,4.5] and a few low-contrast
dust specks. The **test** image additionally gets a different gain (±10 %), offset (±10) and gradient, and is
**misregistered** by a sub-pixel shift of U[−1.5, 1.5] px per axis (0.25 px steps). These nuisance differences are
everywhere along every edge (the unregistered |ref − test| image is full of edge residue), so a detector has to
learn *which* differences are defects.

GT box = bounding box of the changed copper (or of the absent drill) in test-image coordinates, grown by a 3 px
margin per side and at least 8 px wide/high — annotation boxes are generous, as in DeepPCB, because a bare
3x3 px gap is not a meaningful box. Defects lie ≥ 3 px inside the image and their centres are ≥ 24 px apart, so no
two fall into 3x3-neighbouring cells (the class-agnostic NMS of contract §3 cannot merge two GT defects).

| set | pairs | size | defects / pair | pair seeds | use |
|---|---|---|---|---|---|
| `pcb_train` | 8,000 | **128x128** | 1–4 (2.50 on average) | 1,000,000 + i | training |
| `pcb_val` | 1,000 | 256x256 | 0–8 (3,936 defects) | 2,000,000 + i | **all** model selection: generator variant, epochs / checkpoint, THRESH, baseline levels |
| `pcb_test` | 1,000 | 256x256 | 0–8 (4,032 defects, 271–763 per class) | 3,000,000 + i | quality numbers; evaluated **once** (`eval_pcb --final`) |
| `pcb_hw` | 48 | 256x256 | 0–8 | 4,000,000 + i | RTL regression / demo only |

v2.1 clean protocol: pair i of a split is `make_pair(np.random.default_rng(SEED_BASE + i))`; the seed ranges are
disjoint by construction (every split has < 10⁶ pairs), the generator additionally checks that no image pair
occurs twice within or across splits (SHA-1 of the bytes; 0 duplicates) and writes
`build/data/pcb_manifest.json` (seeds, sizes, class counts, digests). v2.0 used one seed per split
(6161 / 7171 / 8181), 400 val pairs and `pcb_hw` = the first 48 test pairs.

As in stretch 5 the network is trained on smaller images than it runs on (fully convolutional; cheaper SGD
steps on CPU) and evaluated at 256x256. Data format: `images (N, 2, H, W)`, channel 0 = reference, 1 = test.
"short" is the rarest class (271 test defects) because it needs a neighbouring net within reach.

## 3. Input encoding (contract §4.1 for the PCB top)

`s_axis_video` of the PCB top is **16 bits wide**: one beat = one pixel position of *both* images,
`TDATA[7:0]` = reference pixel, `TDATA[15:8]` = test pixel (`golden.pack_px16` / `unpack_px16`). `TUSER[0]` =
SOF on (0,0), `TLAST` = EOL on column W−1, raster order — the UG934 conventions and every protocol-error rule of
contract §4.2 are unchanged (`sd_in_stage` only looks at TUSER/TLAST; zero-fill fills both channels with 0).
Inside the pipeline the pixel vector convention of contract §4.3 already covers it: channel c at `data[8c +: 8]`,
i.e. channel 0 = reference, channel 1 = test, which is exactly the network's input channel order.

Why one interleaved 16-bit stream rather than two 8-bit streams: the two images must be consumed in lock-step
(the conv window needs both pixels of a position at the same time); a single stream makes that a property of the
interface, needs no second skid buffer / protocol checker / resynchronisation logic, and a frame-level error
(early EOL, mid-frame SOF) can never desynchronise the two images. The cost is that the *source* (camera + DMA
from the reference store) has to interleave the two images; on a real AOI line the reference is a stored image
that a DMA reads in raster order next to the camera stream. Any 16-bit-per-pixel AXI4-Stream video IP (e.g. YUV
4:2:2 at 16 bpp) carries the same beat format.

## 4. Model and training

`train.py --arch pcb --data-prefix pcb_ --aug-per-channel` (`model.PCB_SPECS`): the default network with CIN = 2 in
L1; same QAT recipe (float → fake-quant weights + activations → frozen scales with integer biases, int4 weights,
uint8 activations, round-half-up). Photometric augmentation is drawn **independently per channel** (the two
captures have different gain/offset). Schedule (v2.1, chosen on `pcb_val`): 8,000 pairs, **45 epochs** (4 float,
37 QAT, 4 exact), batch 32, AdamW lr 2e-3 with warm-up and cosine decay, CPU only, 2 torch threads (30 min measured
on a shared 4-vCPU machine). Every exact-epoch checkpoint is saved (`--save-exact-ckpts`) and
`streamdet.select_pcb` copies the one with the best `pcb_val` centre F1 to `model/pcb_qat.pt` (`make train-pcb`).
Export `export.py --data-prefix pcb_` stores the architecture in the integer model (`arch`, `golden.layers_of`),
THRESH = middle of the F1 plateau on `pcb_val` (−63 for the v2.1 12-channel model; **v2.2: 14-channel head with
the centre offset, checkpoint ep 43, THRESH −116**, test-only baseline ep 43 / −122; reports/pcb.md §v2.2;
**v2.5a (current): same recipe with `--seed 1`, checkpoint ep 45, THRESH −102**. It was chosen on val from four
RTL-neutral candidates (stop-gradient offset head `--off-detach`, offset weight 0.25, mousebite focal weight
`--cls-w 2:2.0`, second seed); the test-only baseline is unchanged (reports/pcb.md §v2.5a). **Protocol (v2.1):** every model-selection decision
(generator variant, epochs / checkpoint, THRESH, baseline levels) uses `pcb_val` only; `pcb_test` is evaluated
once by `eval_pcb --final` (one-shot marker `build/pcb/test_eval_once.json`); decision log in reports/pcb.md and
reports/pcb_selection.md. v2.0 (30 epochs, larger mousebites) made two of those decisions after looking at test
results; its numbers are kept in reports/pcb.md under their own heading.

Baselines (§6 of reports/pcb.md):
* **test only**: the identical int4 network with a 1-channel input, same data / schedule / augmentation, trained and
  exported on the test image alone (`--channels 1`), selected the same way on `pcb_val` (`make train-pcb-baseline`).
* **|ref − test|**: no learning — phase-correlation registration (sub-pixel), per-image normalisation, blur σ 1,
  absolute difference, binarisation at the level that maximises class-agnostic AP on `pcb_val`, connected
  components → boxes scored by the peak difference. It has no classes, so it is compared class-agnostically.

## 5. RTL

* `sd_in_stage` got a parameter `PXW` (default 8). The default instance is **formally equivalent** to the original
  module (Yosys `equiv_make` / `equiv_simple -seq 2` / `equiv_induct`: 262 of 262 equivalence cells proven,
  `build/pcb/eqv/equiv.log`), so no existing top changes; the PCB top uses `#(.PXW(16))`.
* `sd_conv3x3` is already parametric in CIN; L1 is instantiated with CIN = 2. Folding (contract §5): at F = 4,
  CIN·COUT = 16 → P = 4 → **SIMD = 2, PE = 2, fold = 4** (= T, 100 % utilisation, 36 MAC/clk in L1 instead of 18).
  FOLD_CFG = 0x04080804.
* L1's three row slots are 16 bit wide (2 channels) x MAX_W; everything after L1 is the original network.
* `gen_rtl.py` derives CIN of L1 from the model (`w1` shape), checks that the rest of the network is the default
  one, widens `s_axis_tdata` / `px_data`, and writes `cin0` and `s_axis_tdata_bits` into `params.json`. `--pcb`
  only selects the default output directory (`rtl/generated/F<F>_pcb`) and, with `--random-seed`, a random
  2-channel model. `--overlay` is refused for 2-channel models (the overlay draws on a grey image).
* Ports: as contract §7 except `input [15:0] s_axis_tdata`. CSR map, packets, `mon_head` unchanged.
* Synthesis wrapper `syn/streamdet_pcb_syn_top.sv` (186 functional pins of 205; `syn/synth_ecp5.sh` and
  `syn/mem_account.py` take it via `SD_WRAP`).

## 6. Verification

`tb/verilator/run_pcb.py` (`make test-pcb`) = the stretch-5 regression matrix on the PCB top: the same harness
`tb_top.cpp` built with `-DSD_PCB` (uint32 beats: pixel16 | sof<<16 | eol<<17), `tb/verilator/build.sh` detects a
2-channel top from `params.json`. `make_vectors.py` switches to 16-bit mode for a 2-channel model: real pairs,
random frames with independent random reference/test bytes, junk and fuzz beats with random 16-bit TDATA, and the
width-independent tests (reset, reset with TVALID held, CSR race, THRESH boundary) with 16-bit frames. Golden:
`golden.frames_from_stream(..., pxbits=16)` + `golden.run_network` on the unpacked (2, H, W) input. SVA bind
widths follow `PXW`. Reports: reports/pcb_regression.md.

## 7. Deviations from the contract / limitations

* Contract §4.1 / §7: `s_axis_tdata` is 16 bit on this top (§3 above); the 8-bit tops are unchanged.
* Contract §1: L1 is 2→8. Seven classes use the first seven of the ten class channels (argmax over all ten as
  in §3; the unused ones are trained toward "no object" and never won an argmax on the test set: 0 of 91,943
  local maxima with the v2.1 model, 0 of 97,542 with v2.2, 0 of 91,853 with v2.5a).
* Timing margin at 50 MHz: v2.2 weights, three seeds 52.87 / 54.20 / 60.65 MHz (worst 6 % margin; the
  critical path was the quasi-static CSR IMG_W → L1 W−1 compare, registered per layer since v2.3). v2.5a weights
  on the v2.3 RTL: 62.54 / 59.43 / 61.07 MHz (worst 19 % margin; reports/pnr_seeds.md).
* The reference image is **streamed**, not stored: the core holds no golden board. A system that compares against
  one stored reference must provide it from external memory in lock-step with the camera (§3). Storing a 256x256
  reference on chip would be a frame buffer (512 kbit), which this design deliberately does not have.
* Registration is not done in hardware: the network tolerates the ±1.5 px misregistration it was trained with;
  larger misalignment (a real AOI line aligns boards mechanically/with fiducials first) is out of scope.
* Box format: up to v2.1 the cell-centre box (no sub-cell offset) capped IoU metrics for these small boxes (oracle
  0.49 at IoU 0.5). Since v2.2 the 14-channel head and packet v2 give a 1-px centre (oracle 1.0 up to IoU 0.8):
  VOC mAP@0.5 0.259 → 0.772, COCO 0.056 → 0.338, at −0.012 centre F1 (mousebite 0.524 → 0.427; reports/pcb.md).
  v2.5a (current model): centre F1 0.837 (−0.006 vs v2.1), VOC 0.800, COCO 0.393, mousebite 0.459. At equal
  training seed the offset head still costs 0.015–0.026 val centre F1 (reports/pcb_selection.md §v2.5a).
* Not done for this top: formal proofs, cocotb unit benches of the 2-channel L1 engine in isolation (it is
  covered bit-exactly at system level), mutation runs, F other than 4.
* The data are synthetic; DeepPCB-style real images (binarised scans) were not used (no downloads), so the
  numbers say nothing about real boards.
