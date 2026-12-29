# Packet format v2 (v2.2 parts A and B): files that changed because of the format

> Archived verification record. See [current checks](../PUBLIC_STATUS.md) for tests completed after the signed-clamp correction.

**Since v2.2b every generated top, the nano top included, emits v2** (part B section at the end). The part A
text below describes the state after part A, when the nano top still sent v1.

The m_axis_det detection beat changed from v1 (`[63:62]=01`, 10-bit frame_id, 10-bit w/h) to v2 (`[63:62]=11`,
2-bit version = 2, 4-bit frame tag, 3-bit dx/dy, 9-bit w/h), and the footer gained a 4-bit version (= 2) in bits
[31:28] that v1 defines as 0 (docs/contract.md §4.4). Every generated F-top (F2/F4/F8/F16, F4_ovl/F16_ovl, F4_320,
F4_pcb) emits v2; the nano top keeps v1. This file lists every golden / expected-output artefact that had to
change, and why. "Format" = changed only because of the packet layout; "model" = changed because the MNIST model
was retrained with the 14-channel offset head (new weights, THRESH −135 → −118); "head" = changed because the head
has 14 channels.

## Golden model and decoders (python/streamdet)

| file / function | change | reason |
|---|---|---|
| `golden.det_beat`, `footer_beat` | new `pkt` argument; v2 layout | format |
| `golden.decode_beat` | now strict and versioned: `pkt=1` (v1 only), `pkt=2` (v2 only), `None` (auto); raises `PacketError` on unknown types / versions / non-zero reserved bits. **v2.1 behaviour:** returned `{"type": "bad"}` for types 00/11 and ignored footer bits [31:0] — it never mis-decoded a v2 detection (type 11 → "bad"), and decoded a v2 footer to the same frame_id / det_count / DROPPED | format (old-decoder rejection, tests `python/tests/test_packet.py`) |
| `golden.decode_beats`, `decode_stream` (new) | per-beat decode with the footer's frame_id attached to detections (v2 beats carry only the 4-bit tag); stream checks (tag, det_count, TLAST, one version) | format |
| `golden.peaks` | `pkt` argument: v2 clamps w/h to 511 and adds dx/dy (offset codes; 4 for a 12-channel head) | format + head |
| `golden.frame_beats`, `expected_output` | `pkt` argument (default: v2 for a 14-channel head, v1 for 12) | format |
| `golden.overlay_box` / `overlay_frame` | box centre = decoded centre `(8c + dx, 8r + dy)` | head (offset) |
| `golden.LAYERS` | L5 32→14; `LAYERS_V1` = the 12-channel network; `layers_of` picks by the head shape | head |
| `golden.random_model` | 14-channel head by default; offset channels scaled/centred so that all codes 0..7 occur | head |
| `metrics.peaks_fast`, `match_centre`, `det_box` | decoded centre | head (offset) |

## Expected outputs of the verification flows (all regenerated, none hand-edited)

| artefact | change | reason |
|---|---|---|
| `build/vec/*/exp_out.bin` (system regression vectors, `make_vectors.py`) | every detection beat and footer | format + model |
| `build/vec/*/exp_head.bin` | 14 int16 per head cell instead of 12 | head + model |
| `build/ovl_vec/*/exp_vid.bin` (overlay regression) | boxes drawn at the offset centre | model + offset |
| `build/vec_shapes/*_pkt_2`, `build/vec_pcb/*_pkt_2` (F4_320 / F4_pcb vectors) | detection beats and footers re-encoded as v2 (same detections: 12-channel models, dx = dy = 4); new directory names (`--pkt 2`) | format only |
| nano vectors (`run_nano.py`) | unchanged (v1) | — |
| cocotb `test_sd_peak_fmt` (expectations computed by `golden.frame_beats`) | new configs peak_fmt_v2 (14 ch, v2) and peak_fmt_v2c (12 ch, v2); peak_fmt (v1) unchanged | format + head |
| cocotb `test_sd_overlay` | random offset codes per record, `golden.overlay_frame` centres | offset |
| cocotb `test_top_smoke` | expectations from `golden.frame_beats` of the regenerated tops | format + model |
| formal `fv_peak.sv` reference | w/h clamp parameter, offset-code reference and assertion (`FV_V2`), new tasks `bmc_v2e22/32`, mutants `mut_ofs_swap/_clamp/_wh1023` | format + head |
| `tb/verilator/tb_top.cpp` | head width taken from the Verilated port (12 or 14 channels) | head |

## Generated RTL / ROMs and committed reports

| artefact | change | reason |
|---|---|---|
| `rtl/generated/F2, F4, F8, F16, F4_ovl, F16_ovl` (top, ROM hex, params.json) | new weights, L5 14 channels (fold 448 @F16 / 224 @F4), `sd_peak #(NCH=14, WH_MAX=511)`, `sd_det_fmt #(PKT=2)`, CSR VERSION 0x00020000, overlay delay line 9,600 px / ring 35 bit, `params.json` `pkt`, `head_channels` | format + model + head |
| `rtl/generated/F4_320`, `F4_pcb` (top + params.json only, ROMs unchanged) | packet v2 with dx = dy = 4, `WH_MAX=511`, VERSION 0x00020000 | format only |
| `rtl/generated/nano` (top + params.json) | `sd_det_fmt` gets constant `s_dx/s_dy = 4` (PKT = 1, v1 beats unchanged), params.json `pkt: 1` | port only |
| `model/streamdet_int.{npz,json}`, `model/streamdet_qat.pt` | retrained with the offset head | model |
| `reports/regression.*`, `latency.*`, `fifo_occupancy.md`, `mutation.md`, `onnx_crosscheck.*`, `detection_quality.*`, `map_mnist.*`, `overlay_regression.*`, `overlay_mutation.md`, `shapes_regression.*`, `pcb_regression.*`, `static_checks.md`, `formal.md`, `demo.md` and the demo images | regenerated | format + model |
| `reports/resources.*`, `sweep.*`, `overlay.md` synthesis numbers, `shapes_resources.*`, `pcb_resources.*` | **not** regenerated (no P&R in part A; see STATUS) | — |

## Part B (v2.2b): shapes / PCB / nano models with the offset head, P&R gate

"model" here = the shapes, PCB, PCB test-only and nano models retrained with the 14-channel head (new weights
and THRESH, all chosen on validation sets only).

| artefact | change | reason |
|---|---|---|
| `model/shapes_int.{npz,json}`, `model/shapes_qat.pt` | 14-channel head, THRESH −155 → −148 | model |
| `model/pcb_int.*`, `model/pcb_qat.pt` | 14-channel head, val-selected checkpoint ep 43, THRESH −63 → −116 | model |
| `model/pcb_testonly_int.*`, `model/pcb_testonly_qat.pt` | 14-channel head, ep 43, THRESH −62 → −122 | model |
| `model/nano_int.*`, `model/nano_qat.pt` | **nano moves to packet v2**: arch `nano2` (head 16 → 14), THRESH −174 → −181 | model + format |
| `rtl/generated/F4_320`, `F4_pcb` (ROM hex, `streamdet_top.sv`: `sd_peak #(.NCH(14))`, `mon_head_data` 224 bit, L5 fold, params.json) | regenerated | model + head |
| `rtl/generated/nano` (all files) | `sd_nano_peak #(.NCH(14), .WH_MAX(511))`, `sd_det_fmt #(.PKT(2))` fed by the peak unit's dx/dy, CSR VERSION 0x00020000, `mon_head_data` 224 bit, params.json `pkt: 2` | format + model + head |
| `rtl/sd_nano_peak.sv` | new parameters `NCH` (12 default) / `WH_MAX` (1023 default) and outputs `m_dx/m_dy`; record 40 → 46 bit for NCH = 14. Defaults keep v1 behaviour: the v1 nano top regenerated with the new generator is identical except ROM paths | head (offset) |
| `gen_rtl.py` (nano) | packet chosen from the head width (v1 for 12, v2 for 14 channels); `--pkt 2` allowed with a 14-channel model | format |
| nano vectors (`run_nano.py`, `build/vec_nano/*_pkt_2`) | v2 beats, 14 head channels | format + model |
| `build/vec_shapes/*`, `build/vec_pcb/*` | regenerated (cache key includes the model): v2 beats with real dx/dy, 14 head channels | model + head |
| `tb/verilator/mutate_nano.py` | 3 new mutants (`peak_ofs_swap`, `peak_ofs_clamp`, `peak_wh511`) | offset path |
| `reports/shapes_quality.*`, `shapes_regression.*`, `shapes_resources.*`, `pcb_quality.*`, `pcb_regression.*`, `pcb_resources.*`, `pcb_selection.md`, `nano_regression.*`, `nano_detection_quality.*`, `nano_mutation.*`, `nano.md`, new `nano_map.*`, `resources.*` (+ per-seed table), new `pnr_seeds.*`; `docs/img/demo_shapes.png`, `demo_pcb.png` | regenerated | model + format |
| `eval_pcb.py` | box decoding through `golden.det_centre`, both oracle bounds (v1 / v2), new row "|ref − test| snapped to the v2 offset grid" | head (offset) |
| `build/pcb/test_eval_once.json` (untracked) | second, logged entry (`--rerun-reason "v2.2 offset head, new model ..."`) | protocol |

## v2.5a: PCB model replaced, packet format unchanged

The PCB fix stayed inside the 14-channel / packet-v2 design, so the pre-registered fallback (12-channel PCB default
with dx = dy = 4) was not needed. **Nothing in the packet format, the RTL modules or the generated
`streamdet_top.sv` changes.**

| artefact | change | reason |
|---|---|---|
| `model/pcb_int.*`, `model/pcb_qat.pt` | v2.2 recipe, seed 1, val-selected ep45; THRESH −116 → −102 | model |
| `rtl/generated/F4_pcb/l{1..5}_{w,q}.hex` | regenerated; no `.sv` or `params.json` change | model |
| `reports/pcb_quality.*`, `pcb_regression.*`, `pcb_resources.*`, `pnr_seeds.*` (F4_pcb rows), `pcb_selection.md`, `pcb.md`; `docs/img/demo_pcb.png` | regenerated or extended | model |
| `python/streamdet/train.py`, `model.py` | options `--off-detach`, `--cls-w`; defaults unchanged | candidates (not used by the chosen model) |
| `python/streamdet/diag_pcb.py`, `val_iou_pcb.py` | new val-only diagnosis and IoU tools | protocol |
| `build/pcb/test_eval_once.json` (untracked) | third, logged entry (`--rerun-reason "v2.5 mousebite fix"`) | protocol |
