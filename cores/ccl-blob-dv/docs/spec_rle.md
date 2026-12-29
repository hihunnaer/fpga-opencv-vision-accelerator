# v2.1 specification: 2 pixels / clock run-length blob analyzer (`rtl/rle/`)

Status: implemented; bit-exact model `golden/rle_model.py` (records, order, labels, STALL_CYCLES, and a cycle model
of the input handshake). Acceptance numbers: `reports/rle/*.md`, summary rows `rle:` in
`reports/verification_closure.md`. 繁體中文摘要在文末。

The run-length (RLE) variant accepts **two pixels per clock** and produces exactly the v1 record stream
(`docs/spec.md` 1.1): the same 5-beat blob records in the same order (increasing root label = raster order of each
blob's first pixel) and the same 2-beat EOF marker. It is equal to `cv2.connectedComponentsWithStats`
(8-connectivity) like v1.

## 0. Design choice: based on the v1 core (`cca_core.sv`), not on the label-recycling core
* The v1 core's merger table, 121-bit feature word, feature merge, union / flush / find micro-ops and the
  **unchanged** `eof_scanner.sv` give a byte-identical record stream and the same emission order without new
  output logic. Union by smaller root keeps the root of every blob = the label of its raster-first run, so the
  order equals v1's (checked on 400 images against the v1 model, and on every volume frame against the RLE model).
* The rc core emits blobs at row ends from a free list; its order and its verification (live-label bound, pending
  release) would have to be re-derived for runs, which is a larger and riskier change for no throughput gain: the
  run labeller is limited by unions / finds per run, not by label memory.
* Run labelling allocates one label per run that has no 8-overlapping run in the previous row, which is never more
  than v1 allocates per pixel (v1 also allocates for a run whose overlap starts right of s+1). So the 4,095-label
  capacity of the v1 FT covers every frame v1 covers.
* **No v1 module is modified.** Reused unchanged: `sdp_ram`, `axis_skid`, `record_fifo`, `fwft_fifo`, `eof_scanner`,
  `axil_regs`. New: `rle_guard`, `rle_runs`, `cca_rle_core`, `rle_top` (in `rtl/rle/`, outside the `rtl/*.sv` glob
  of the v1 builds).

## 1. Top level `rle_top`
```
s_axis (16 b) -> rle_guard (2-px binarize, framing) -> axis_skid -> rle_runs -> run FIFO (fwft_fifo, 2^RUN_AW)
              -> cca_rle_core (+ eof_scanner) -> record_fifo -> m_axis_blob (32 b)     s_axil -> axil_regs
```
Parameters: `MAX_W` (1024, power of two >= 4), `MAX_LABELS` (4096), `FIFO_DEPTH` (32, record FIFO), `RUN_AW` (9: 512
run entries). Input `TDATA[7:0]` = pixel x = 2k, `TDATA[15:8]` = pixel x = 2k+1 of the row; TUSER = SOF on the first
beat of the frame, TLAST on the last beat of each row. A row of width W is **ceil(W/2) beats**.

**Odd widths:** the high pixel of the last beat of every row lies outside the image; its value is ignored (forced
to background by `rle_guard`, SVA `a_odd_pad`). Every width 1..MAX_W is supported.

**Differences to the v1 `ccl_top` contract (`docs/spec.md`)**
| item | v1 | RLE |
|---|---|---|
| input | 8 b, 1 px / beat | 16 b, 2 px / beat (above) |
| MORPH_EN (0x0C) | 3x3 opening | **not supported**: writes are ignored, reads return 0 |
| VERSION (0x30) | 0x43434C01 | 0x524C4532 ("RLE2") |
| LABELS_USED / marker labels_used | labels allocated per pixel | labels allocated per run (section 4.2), <= v1 |
| overflow | > 4,095 pixel labels | > 4,095 run labels (records suppressed, as in v1) |
| STALL_CYCLES (0x24) | core input-ready-low cycles | labeller work cycles (section 4.4) |
Everything else (record format and order, marker, frame_id, framing errors and aborts, one frame in flight, config
latched at the SOF arm cycle, W1C STATUS, register map) is the v1 contract.

## 2. `rle_guard`
`rtl/frame_guard.sv` with two pixels per beat: the same states (IDLE / FRAME / DROP), arm cycle, one frame in flight,
mid-frame SOF -> abort beat, early / late TLAST (against the beat count ceil(W/2)) -> abort + DROP, stray beats.
Binarize per pixel: `MASK_MODE ? d[0] : (d > THRESH) ^ POLARITY`.

## 3. `rle_runs` (run extractor)
Accepts one beat per clock whenever the run FIFO has space. Keeps the open run (start, sum of x, sum of y). Per beat
(pixels a at x, b at x+1) at most one FIFO entry `{abort, eof, eor, extra, rv, s, e, sx, sy}`:
* c1 = open run and !a: run [s, x-1]; c2 = a and !b: run ending at x; c3 = b and EOL: run ending at x+1;
* `rv` = c1 | c2 | c3 (first completed run); `extra` = c1 & c3: a second run, always the single pixel W-1 (pattern
  `..1 | 0 1` at the row end), rebuilt by the labeller from WIDTH and the row;
* every EOL beat pushes an entry (eor; eof on the last row), also without a run; an abort beat pushes `abort` and
  clears the extractor.
sx = sum of x, sy = y * length, accumulated by additions (no multiplier); SVA `a_entry_run` checks both sums exactly.

## 4. `cca_rle_core` (run-based union-find, 8-connectivity)
### 4.1 Storage
MT (MAX_LABELS x LW) and FT (MAX_LABELS x 121 b) exactly as v1; run table PR (MAX_W x {s, e, label}, SDP) holding the
previous row's runs (bank pb) and the current row's runs (bank !pb), swapped at every row end. All RAM writes
serialised by one FSM.
### 4.2 Labelling rule (per run R = [s, e] of row y)
A head register H = PR[j] walks the previous row's runs in order:
* `H.e + 1 < s`: H is left of R and of every later run: advance (j++);
* `H.s <= e + 1`: overlap. root(H) by find (cached with H; first-hop compression as v1). First overlap: label =
  root(H); a further overlapping run with another root: union `MT[hi] = lo`, `FT[lo] = merge(FT[lo], FT[hi])`,
  label = lo. Keep H for the next run iff `H.e > e`, else advance;
* otherwise: finalise. No overlap: allocate `n = next_label++` (`MT[n] = n`, `FT[n] = run`); else flush the run into
  `FT[label]`. Write {s, e, label} to the current row's bank.
Labels allocated = runs without an 8-overlapping run in the previous row (`count_run_labels`, the harness's
`rle_count_labels`). Overflow: a run that needs a label while all MAX_LABELS-1 are used is dropped, the frame is
flagged, no records are emitted, labels_used = MAX_LABELS-1 (v1 semantics).
### 4.3 End of frame
After the eof entry (or an abort entry) the v1 `eof_scanner` emits roots with area >= MIN_AREA in increasing label
order, clears MT / FT, and pushes the marker.
### 4.4 Cycle costs and STALL_CYCLES
Per entry: 1 pop cycle (state IDLE) + work cycles: compare 1 per visit, advance 2, find hops + 3, union 4, allocate
1, flush 3, row end 2 (1 on the last row). STALL_CYCLES = the frame's work cycles (states other than IDLE and the
scan wait). It is independent of input / output timing and predicted exactly by `rle_label()`.

## 5. Throughput and cycle model
The input path (guard, skid, extractor) accepts **one beat = 2 pixels per clock**; it stalls only when the 512-entry
run FIFO is full, i.e. when the labeller (>= 1 + work cycles per entry) falls behind for long enough. Frames whose
labelling keeps up are accepted at 2 px/clk without a stall cycle (odd widths: W pixels per ceil(W/2) beats).
`rle_model.pipeline_cycles()` simulates the skid buffer, the FIFO pointers / output register and the labeller busy
time cycle by cycle and predicts, for a frame fed back to back (TVALID = 1, no output back-pressure), the number of
input stall cycles and the accept span exactly (`scripts/rle_volume.py` pass 2 compares every well-formed volume
frame). The end-of-frame scan (2 cycles per label + 5 per emitted blob + marker) is not overlapped with the next
frame (one frame in flight, as v1).

## 6. Verification gates (`make rle`)
| gate | where |
|---|---|
| model == OpenCV (400 images, odd widths), order == v1 model, labels == run count | `scripts/rle_gate.py` |
| exhaustive back-to-back without reset, SVA on: 3x3, 4x4 (+ random handshakes), 5x4, 6x4, 3x5, 7x3, 8x3, 1x20, 20x1, 5x5; 4-entry run FIFO 4x4 / 5x4 / 6x4; undersized label table 4x4 | `scripts/exhaustive.py --report reports/rle/exhaustive` |
| volume vs OpenCV + model (order, labels, overflow, STALL_CYCLES), random TVALID / TREADY; throughput vs cycle model | `scripts/rle_volume.py` |
| SVA 0 failures, every cover hit; line >= 98 %, toggle reported | `tb/sva/rle_sva.sv`, `scripts/rle_coverage.sh` |
| formal BMC (complete frames) + covers | `formal/rle/` |
| mutation >= 95 % of non-equivalent killed, equivalents argued | `mutation/run_mutants_rle.py`, `mutation/equivalent_rle.md` |
| lint, 0 latches | `make rle_lint` |
| ECP5 LFE5U-85F-6 >= 75 MHz on 5 seeds without --timing-allow-fail | `scripts/rle_ppa.sh` |

## 7. Formal model
`formal/rle/rle_formal.sv`: `rle_runs -> fwft_fifo -> cca_rle_core + eof_scanner` at MAX_W = 4 with symbolic images
(every image of the size), two pixels per beat as the guard delivers them. Properties R1 (union-find invariants
against a shadow MT), R2 (per frame: blob count == 8-connected components computed in the harness, sums of area /
sum_x / sum_y, labels_used, overflow), R3 (record / marker format, boxes inside the frame, ymin non-decreasing),
R4 (completion bound). The guard, registers and record FIFO are verified by simulation only.

---

## 繁體中文摘要

v2.1 的 RLE 版本每個時脈吃 **2 個像素**（16-bit AXI4-Stream，低位元組是 x = 2k、高位元組是 x = 2k+1；一列
ceil(W/2) 拍，奇數寬度時每列最後一拍的高位像素是填充值，硬體強制當背景）。二值化與 v1 相同；**不支援 3x3 opening**
（MORPH_EN 寫入無效、讀回 0）。前端把像素轉成 run（每拍最多一筆 FIFO 項目），run 標記器以「上一列 run 表 + head
暫存器」做 8 連通的 union-find，MT/FT、合併、find 的 path compression、union／flush 微操作與 EOF 掃描器全部沿用
v1（v1 檔案一行都沒改），所以輸出紀錄格式與順序跟 v1 完全相同，也等於 cv2.connectedComponentsWithStats。
差異：VERSION = 0x524C4532、LABELS_USED 計的是 run 的 label 數（≤ v1）、STALL_CYCLES 是標記器的工作 cycle 數。
只要標記器跟得上（512 筆 run FIFO 不滿），輸入每個時脈收 2 個像素、不停頓；`rle_model.pipeline_cycles()` 逐 cycle
模擬 skid、FIFO 與標記器，精確預測連續輸入時的停頓 cycle 數。
