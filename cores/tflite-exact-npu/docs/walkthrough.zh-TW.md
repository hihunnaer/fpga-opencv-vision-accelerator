# 程式碼導讀

建議講解順序：**整數契約 → 編譯器 → 硬體資料路徑 → 控制 → 驗證**。每段都附上檔案位置和一個可以當場講的數字。

---

## 0. 一句話先講清楚

「我把 TFLite 的 .tflite 檔直接編譯成描述子和權重映像，丟進自己寫的 8×8 INT8 加速器。
兩個不同的網路跑在同一份 RTL 上，每個 logit 都和 TFLite 官方參考核心（BUILTIN_REF）逐位元相同；
每一層的硬體週期計數器也和編譯器的週期模型一個 cycle 都不差。」

---

## 1. 整數契約：`golden/int_ref.py`

- `ppu()`：`x = acc + bias`，接著依 `mode` 走兩條路：
  - CONV 用「雙重捨入」：`srdhm()` 先做 rounding doubling high multiply，`rdpot()` 再做 rounding right shift。
  - FC 用「單次捨入」：`(x*M + 2^(30+rs)) >> (31+rs)`。
  - 最後加 `zp_out`，夾在 `[act_min, 127]`。
- 為什麼要分兩種：用 `golden/rounding_ablation.py` 實測（規格書寫的是預期，實際以量測為準）。CONV 改成單次捨入會錯 578/20,000 個 logits，FC 改成雙重捨入會錯 11 個。
- 全部用 int64 並檢查 dtype。原因是 NumPy 2 的 weak-scalar 型別提升可能讓 uint8 運算悄悄溢位。
- 閘門 `golden/tflite_selfcheck.py`：
  - 和 `tf.lite.Interpreter(..., BUILTIN_REF)` 比對全部測試影像，0 筆不一致。
  - 前 50 張影像的每一個中間張量也比對（`experimental_preserve_all_tensors=True`）。
  - 順便量出 TFLite 自己和自己不一致的程度：XNNPACK 和 REF 差 579 個 logits。

**實作重點：**輸入 zero point 是 -128，所以 `q - zp = q + 128` 恰好是 uint8。硬體因此做的是 u8×s8 乘法，不需要 `Σw·zp` 修正項；SAME padding 補的值也就是 0。

## 2. 編譯器：`compiler/`

| 檔案 | 做什麼 |
|---|---|
| `tflite_parser.py` | 用 TF 內附的 `schema_py_generated` 解析 flatbuffer。只接受凍結的 op 集合（CONV 3×3 s1、MAXPOOL 2×2、RESHAPE、FC）；不符合的直接丟出清楚的錯誤，例如 zp_in ≠ -128、權重不對稱、sh > 0、pool 前後量化參數不同。 |
| `emit.py` | 記憶體規劃（ping-pong A/B bank），打包描述子（128 b，欄位見 spec §3）、權重 tile（8×8 int8，array-row 順序）和參數（bias、M、rs）。 |
| `tiled_exec.py` | 直接解碼「二進位映像」，照 RTL 的迴圈順序（N-tile → M-chunk → K-tile → m）執行。不看 RTL 也能驗證編譯器的打包和位址計算。 |
| `cycle_model.py` | 逐狀態鏡像 sequencer FSM 的週期模型，不是手算公式。 |

**實作重點：**HWC8 排列是 `(y*W+x)*CG + cg`，和 TFLite NHWC flatten 的順序一致，所以 FC 權重不需要重排（PyTorch 的 CHW 就需要）。

## 3. 資料路徑：`rtl/`

1. `mac_array_a.sv`（Variant A，廣播式）
   - row = 8 個輸入 lane，column = 8 個輸出通道。
   - u8×s8 乘積**先暫存**，再進 3 級管線化加法樹，輸出 s20 部分和。
   - 有 active 和 shadow 兩組權重暫存器：計算 tile k 時同時載入 tile k+1。
2. `acc_unit.sv`
   - 1024×256 b 的累加 SRAM，做 read-modify-write，第一個 K-tile 時清零。
   - 最後一個 K-tile 的結果不寫回，直接送 PPU（fused drain）。
3. `ppu.sv`
   - 8 條 lane，8 級管線。
   - 33×31 乘法拆成 4 個 MULT18X18D（`x` 拆成 16+17 bit、`M` 拆成 14+17 bit），最後組回 64-bit。
4. `sequencer.sv`
   - 描述子讀取、im2col 位址產生（超出邊界的位置送 zero word）、KT_MIN bubble、pool 位址產生、效能計數器。
5. `img_loader.sv` / `result_unit.sv` / `axil_regs.sv`
   - AXI4-Stream 影像輸入（TUSER=SOF、TLAST=EOL）。
   - argmax（同分取最小 index）和結果串流。
   - AXI4-Lite 間接記憶體視窗和計數器。
6. `npu_top.sv`
   - 全域 clock enable：`ce = !(res_tvalid && !res_tready)`。結果端一被 back-pressure，整個核心一起停住。

**時序重點（npu_top 檔頭）：**

| 週期 | 發生什麼 |
|---|---|
| i | sequencer 算出 im2col / pool 位址 |
| i+1 | issue 暫存器（stage I）直接驅動 ASRAM 讀位址 |
| i+3 | 資料進陣列 |
| i+7 | 部分和出來 |
| i+9 | 寫回 ACC 或進 PPU |
| i+17 | 寫回目的 bank（B：i+29） |

**實作重點：**
- s20 部分和的上界是 8×255×127 = 259,080 < 2¹⁹。
- 之前的探測版本把乘法器直接接 32-bit 加法鏈，Fmax 只有 62.8 MHz；所以這版先暫存乘積，部分和也縮成 s20。

## 4. 週期模型和實測計數器

- 每個 block（nt, chunk）的週期數：`8 + Σ_{kt<KT-1} max(Mc, 8) + Mc + 17`（B：+29）。
- 每一層再加 4 個 cycle 讀描述子。
- Net-M（交付版 B）共 10,879 cycles。tap packing 之前是 16,367，其中 conv1 佔 7,097，因為 Cin = 1，只用到 1/8 的 lane。現在 `img_loader.sv` 用兩行 line buffer 把 9 個 tap 塞進 2 個 word（描述子 0 的 bit 10），conv1 降到 1,609，和模型預測一樣。
- `PERF_LAYER[l]` 和模型完全相等：兩個程式、單層隨機測試（含 40 組 packed conv1）、20 個動物園模型，全部 0 差異。
- FC 層因為 M = 1，週期數由權重載入決定：每個 K-tile 至少 8 cycles。

## 5. 驗證

| 層級 | 檔案 | 數字 |
|---|---|---|
| PPU | `tb/cocotb/test_ppu.py` | 131,072 組（含 32,709 個剛好 .5 的情況） |
| 陣列極值 | `tb/cocotb/test_array.py` | {0,255}×{-127,127} |
| GEMM | `tb/cocotb/test_gemm.py` | M,N,K ∈ [1,96]，43,813 個輸出 |
| 單層隨機 | `tb/gen_oneshot.py` + `npu_sim --oneshot-tests` | 240 + 9 個大尺寸 |
| 全網路 | `npu_sim --prog --prog2` | 2×2,000 張，隨機 TVALID/TREADY，換程式不 reset |
| 中間張量 | `--readback 50` | 300 + 200 層 0 差異 |
| 外部 oracle | `scripts/summary.py` | RTL 輸出直接和 TFLite REF 比對 |

**實作重點（怎麼證明測試真的會抓錯）：**故意做 mutation。
- 把 RDPOT 的 `>` 改成 `>=`，cocotb 抓到 77 筆錯誤。
- 把 KT_MIN 從 8 改成 7，單層測試出現 41 筆資料錯誤和 62 筆週期錯誤，Net-M 100 張全錯。
