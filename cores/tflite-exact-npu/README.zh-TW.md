# tflite-exact-npu

**這是一個用描述子（descriptor）程式化的 INT8 CNN 加速器：SystemVerilog 寫的 8×8 weight-stationary 脈動陣列，加上一個直接讀入 full-integer `.tflite` 檔的 Python 編譯器。在手寫數字和合成晶圓缺陷兩個分類器上，RTL 輸出的每一個 logit 都和 TensorFlow Lite 官方參考直譯器（`BUILTIN_REF`）逐位元相同；每一層的硬體週期計數器也和編譯器的週期模型完全相等。v2.0：同一份 bitstream 同時跑 CNN 和 Transformer（一個小型 ViT），每一個 logit 都等於 TFLite 參考結果。v2.1：在同一份 bitstream 上跑 MobileNetV2，權重和 activation 都放在 DRAM，經由 DMA、tiling 和 double buffering 搬運，結果逐位元相同，並附上每層的 roofline 分析。v2.2：MobileNetV3-Small（hard-swish、squeeze-and-excite、5x5 depthwise）成為同一份 bitstream 上的第六個程式，結果逐位元相同。**

> **證據範圍**：以下所有結果都來自 RTL 模擬（Verilator、Icarus/cocotb）、Yosys 合成與 nextpnr 佈局繞線報告。「同一份 bitstream」指的是同一套合成後的硬體設定，在模擬中透過 AXI4-Lite 重新載入程式，不重新合成、不 reset。**本設計從未在實體 FPGA 板上執行過**，Vivado / Vitis HLS 腳本也尚未執行（見[誠實的限制](#誠實的限制)）。

[English README](README.md)

| RTL logits == TFLite 參考直譯器（tensorflow-cpu 2.22.0，`BUILTIN_REF`） | 影像數 | 比對 logits | 不一致 logits | 不一致類別 | top-1（RTL = TFLite REF） |
|---|---|---|---|---|---|
| Net-M，MNIST 測試集 | 2,000 | 20,000 | **0** | **0** | 98.75% |
| Net-W，合成晶圓圖 | 2,000 | 18,000 | **0** | **0** | 98.85% |
| Net-DS（v1.4）：depthwise-separable + 殘差 ADD，MNIST | 2,000 | 20,000 | **0** | **0** | 98.10% |
| **Net-ViT（v2.0）：小型 Vision Transformer（attention、softmax、LayerNorm、GELU），MNIST，同一份 bitstream** | 2,000 | 20,000 | **0** | **0** | 97.35% |
| **Net-MBV2（v2.1）：MobileNetV2-0.35，96x96 RGB 合成形狀，權重和 activation 經 DMA 放在 DRAM，同一份 bitstream** | 1,000 | 4,000 | **0** | **0** | 96.10% |
| 兩個隨機 MobileNetV2 變體（v2.1，G3） | 400 | 1,600 | **0** | **0** | — |
| **Net-MBV3（v2.2）：MobileNetV3-Small-0.75（HARD_SWISH、squeeze-and-excite、5x5 depthwise），同一份 bitstream** | 200 | 800 | **0** | **0** | 99.0% |
| 20 個隨機架構 `.tflite`（模型動物園） | 4,000 | 33,000 | **0** | **0** | — |
| 經 AXI 讀回的中間張量（前 50 張，每個 CONV/POOL 層） | 100 | 500 個張量 | **0** | | |
| 每層週期計數器 vs 編譯器週期模型（兩個程式 + 249 個單層測試） | | | **差 0 cycle** | | |

| TFLite 自己和自己不一致（和 `BUILTIN_REF` 比） | Net-M（20,000） | Net-W（18,000） | argmax 改變 |
|---|---|---|---|
| `AUTO`（預設，XNNPACK） | 579 個差 1 LSB | 77 | 0 |
| `BUILTIN_WITHOUT_DEFAULT_DELEGATES` | 13 | 3 | 0 |
| 本 RTL | **0** | **0** | 0 |

![conv2 一個 K-tile 的脈動陣列 PE 活動](docs/img/pe_activity.gif)

*Verilator 測試平台逐 cycle 傾印的 PE 活動點陣圖：weight-stationary 脈動陣列的對角波前，每個 clock 往前推進一條反對角線（`r + c <= t`）。*

> **和 tiny-tpu、Gemmini、NPU-E2E 這類專案的差別**
> 1. **外部 oracle**：那些專案多半只拿作者自己寫的 Python 驗證。這裡直接和 TensorFlow Lite 參考核心比對，也就是工程師本來就信任的 runtime。主要比對是 RTL 輸出直接對 TFLite，不經過我自己的 golden model。
> 2. **週期計數器等於模型**：CONV、MAXPOOL、FC 每一層的硬體計數器都和編譯器的週期模型完全相等，沒有誤差容許範圍。
> 3. **一份 RTL 跑多個程式**：Net-M、Net-W、Net-DS（depthwise-separable + 殘差 ADD）都跑在同一份 RTL 上，每個程式都在前一個之後透過 AXI4-Lite 載入，中間不 reset。另外還有 20 個隨機架構的 `.tflite` 也跑在同一份 RTL 上。

## 架構

```text
AXI4-Lite 32b slave：CTRL(run, soft_reset, irq_en, oneshot) STATUS(busy, done, error) NUM_LAYERS
   MEM_SEL / MEM_ADDR（自動遞增）/ MEM_WDATA0..3 / MEM_RDATA0..3 -> WSRAM、PSRAM、DESC、ASRAM A/B（讀回）
   PERF_TOTAL PERF_MAC_ACTIVE PERF_WLOAD_STALL PERF_PPU PERF_POOL IMG_COUNT PERF_LAYER[0..15]

s_axis_img（8b 像素，TUSER=SOF，TLAST=EOL）-> img_loader -> ASRAM bank A，word (y*W+x) = {56'h0, pixel}

DESC 16 x 128b -> sequencer：N-tile（8 個輸出通道）x M-chunk（<= 1024 像素）x K-tile（ky,kx,cg）x m
                  im2col 位址產生器（padding 位置送 zero word），KT_MIN bubble（權重載入、ACC RMW）
ASRAM 2 x 2048 x 64b（HWC8 ping-pong）--8 x u8--> MAC 陣列 8x8（row = 輸入 lane，col = 輸出通道）
WSRAM 4096 x 64b（8x8 int8 tile）------權重----->  B：weight-stationary 脈動（交付版）| A：廣播 + 加法樹
                                                   | 每 clk 8 x s20 部分和
                                     ACC SRAM 1024 x 256b（8 x s32），read-modify-write，第一個 K-tile 清零
                                                   | 最後一個 K-tile：fused drain，不需要額外一輪
PSRAM 128 x {bias s32, M u31, rs u5} --> PPU 8 lane、8 級：加 bias，33x31 乘法（每 lane 4 個 MULT18X18D），
                                         雙重/單次捨入，+ zp_out，夾在 [act_min,127]，+ 128 -> ASRAM 目的 bank
POOL：4 個 word 逐 lane 取 max -> ASRAM 目的 bank
RESULT：argmax（同分取最小 index）-> m_axis_res 32b：先送類別，再送 sign-extend 後的 int8 logits，最後一拍 TLAST
單一 clock、同步 reset、全域 clock enable：ce = !(m_axis_res_tvalid && !m_axis_res_tready)
```

描述子欄位和完整的軟硬體介面見 [docs/spec.md](docs/spec.md)。

## TFLite INT8 契約

- 每個 CONV/FC 的輸入 zero point 都是 −128，所以 `q − zp = q + 128 = a` 是 **uint8**。資料路徑做 u8×s8，不需要 offset 修正項；SAME padding 補 0。
- 每通道的 requant 參數：`M = round(2^31·frexp(s_in·s_w/s_out))`，`rs = −sh ≥ 0`，以 float64 計算。
- **CONV_2D 雙重捨入**：`RDPOT(SRDHM(x, M), rs)`；**FULLY_CONNECTED 單次捨入**：`(x·M + 2^(30+rs)) >> (31+rs)`。這是實測結果，不是假設（`reports/rounding_ablation.md`）：CONV 改用單次捨入會錯 578/20,000 個 logits，FC 改用雙重捨入會錯 11 個。
- 不符合這些假設的模型，編譯器會直接拒絕，並給出清楚的錯誤訊息。

## 結果

| | float（Keras） | int8 TFLite REF | int8 RTL |
|---|---|---|---|
| Net-M（MNIST，2,000 張測試影像） | 98.75% | 98.75% | **98.75%** |
| Net-W（合成晶圓，2,000 張測試影像） | 98.90% | 98.85% | **98.85%** |

<p><img src="docs/img/confusion_m.png" width="45%"> <img src="docs/img/confusion_w.png" width="45%"></p>

*混淆矩陣由 RTL 的輸出計算。*

![waterfall](docs/img/waterfall.png)

- **Net-M（交付版 B）**：每次推論 10,879 cycles（tap packing 前 16,367），50 MHz 下約每秒 4,596 次推論。
- **conv1**：tap packing 後 1,609 cycles（原本 7,097，MAC 利用率 12.4%，因為 Cin = 1，8 條 lane 只用到 1 條）。image loader 把每個輸出像素的 9 個 tap 寫成 2 個 word，conv1 變成 Cin = 9 的 1x1 層（KT = 2），詳見 [docs/design-decisions.md](docs/design-decisions.md) §6。
- **FC**：M = 1，週期數由權重載入決定。
- **Net-W**：每次推論 8,039 cycles（原本 13,527）。

## 陣列版本：A（廣播式）vs B（脈動式）

| 版本 | Net-M cycles | Net-W cycles | LUT4 | FF | MULT18X18D | DP16KD | Fmax（nextpnr） | 回歸 |
|---|---|---|---|---|---|---|---|---|
| A：廣播 + 管線化加法樹 | 10,771（v1.1：16,259） | 7,979（v1.1：13,467） | 8,477* | 11,339* | 97 | 49 | 67.6 MHz*（1 seed） | 0 不一致 |
| **B：weight-stationary 脈動（交付）** | 10,879（v1.1：16,367） | 8,039（v1.1：13,527） | 8,366（v1.1：7,772） | 14,610（v1.1：14,492） | 97 | 49 | 70.3 / 53.2 / 68.1 MHz（3 seeds；v1.1：66.9 / 73.1 / 71.5） | 0 不一致 |

\* A 版的面積和 Fmax 是 v1 RTL（timing closure 前）的數字；每次 `make all` 只重跑 A 版的回歸（週期數、0 不一致）。

B 的資料流：
- activation 往東走，部分和往南流。
- 輸入做三角形 skew、輸出做 de-skew，每個像素的 8 個部分和在 16 cycles 後一起輸出（A 是 4 cycles）。
- shadow 權重的 swap 沿對角控制鏈傳遞，新 tile 的第一個 activation 抵達某個 PE 時，那個 PE 剛好切換權重。

B 的代價是每個（N-tile, chunk）block 多 12 cycles（Net-M +0.7%），FF 多約 2.5k。在 ECP5 上兩個版本的關鍵路徑都在 sequencer，不在陣列，所以 8×8 規模下脈動陣列的短連線看不出 Fmax 優勢。

## 實作結果（PPA）

ECP5 LFE5U-85F-6（CABGA381），Yosys 0.33 `synth_ecp5` + nextpnr-ecp5 0.6，`rtl/pnr_wrapper.sv`（輸入由 LFSR 驅動，輸出暫存後 XOR 折疊）。以下是交付版 B 由 `make pnr` 產生的結果。

> 本節的兩張表與 timing closure 說明是 **v1.4 的快照**（Net-M / Net-W / Net-DS 時期的硬體）。v2.2 clean room `make all` 的最新數字：P&R 三個 seed 都達到 50 MHz，**53.78 / 53.14 / 56.56 MHz**；P&R 用量 TRELLIS_COMB 29,852、FF 20,320、MULT18X18D 131 / 156、DP16KD 137 / 208（`reports/ppa.md`）；`npu_top` 的 `synth_ecp5`：18,181 LUT4、20,157 FF、131 MULT18X18D、137 DP16KD（`reports/synth_util_b.txt`）。另見下方 v2.0–v2.2 各節。

| 資源（npu_top） | 使用 | LFE5U-85F |
|---|---|---|
| LUT4 | 10,324（v1.3 為 8,366；v1.4 的 ADD 單元與位址偏移約 +1.9k） | 83,640 |
| FF | 16,345（v1.3 為 14,610） | 83,640 |
| MULT18X18D | 113（陣列 64 + PPU 32 + ADD 輸入縮放 16 + 描述子 1） | 156 |
| DP16KD | 49（ACC 佔 15） | 208 |

| nextpnr | seed 1 | seed 2 | seed 3 |
|---|---|---|---|
| **50 MHz 閘門**（不加 `--timing-allow-fail`，v1.4） | **61.0 MHz 通過** | **53.5 MHz 通過** | **54.5 MHz 通過** |
| 75 MHz 嘗試（加 `--timing-allow-fail`） | 61.0 MHz（未達） | 53.5 MHz（未達） | 54.5 MHz（未達） |

- **結果**：v1.4 在三個 seed 上都通過 50 MHz，但餘裕只剩 7–22%；75 MHz 沒達到，最高 61.0 MHz、中位數 54.5 MHz。歷次結果：v1.3 為 70.3 / 53.2 / 68.1、v1.2 為 71.4 / 59.7 / 71.0、v1.1 為 66.9 / 73.1 / 71.5 MHz。ADD 單元、位址偏移和新 op 讓最佳 seed 少了約 10 MHz；較弱的路徑在 image loader 的 tap 輸出邏輯，以及 sequencer 新增的偏移與 op 解碼邏輯。bitstream 由第一個通過的 seed 用 `ecppack` 產生。
- **v1 的問題**：seed 3 的關鍵路徑是一整段組合邏輯，sequencer `cg` → im2col 位址加法 → bank mux → BRAM 讀位址，共 14.8 ns，結果繞線無法收斂。
- **v1.1 的修正**：
  - sequencer 與 RAM 之間加一級 issue 暫存器。
  - pool 讀資料先暫存再比較。
  - PPU 捨入門檻提前一級算好。
  - 核心 reset 改成暫存過的訊號。
- **代價**：每個 block 多 1 cycle，每個 MAXPOOL 多 2 cycles（Net-M +15、Net-W +9）。
- **剩下的關鍵路徑**：AXI 記憶體視窗讀回的 mux，不在推論資料路徑上。

xc7z020 估算（yowasp-yosys `synth_xilinx`，只有合成，不是 Vivado 的結果），v2.2：14,785 LUT、10,832 FF、**131 DSP48E1**、68.5 BRAM36（[reports/xc7z020_estimate.md](reports/xc7z020_estimate.md)；v1.4 為 8,816 LUT、113 DSP48E1、24.5 BRAM36）。

## v2.2：同一份 bitstream 上的 MobileNetV3-Small（Net-MBV3）

**hard-swish、squeeze-and-excite 和 5x5 depthwise 都和 TFLite 逐位元相同，作為同一份 bitstream 上的第六個程式執行。**
- **模型**：`keras.applications.MobileNetV3Small`，alpha 0.75，輸入 96x96 RGB，4 類，在合成形狀資料上從頭訓練。共 108 個 TFLite op：CONV_2D 43、HARD_SWISH 19、MUL 18、DEPTHWISE_CONV_2D 11（其中 8 個是 5x5）、MEAN 10、ADD 6、RESHAPE 1。
- **準確率**：float 98.9%、int8 REF 98.9%；RTL 跑的 200 張是 99.0%，和同一批圖的 REF 相同。
- **新增的硬體**：
  - 5x5 depthwise，每邊 padding 0..2。
  - padding 值欄位：TFLite 用 zero point 做 padding，而 HARD_SWISH 輸出的 zp 是 −122。
  - depthwise 依通道分塊。
  - 32 個查表 slot。
  - MEAN 支援 H × W 走訪。
- **新增的 compiler 步驟**：HARD_SWISH 和純量 MUL 的查表層，以及 squeeze-and-excite 的縮放步驟（向量單元做乘法，C 維向量 broadcast）。

| Net-MBV3 gate | 結果 |
|---|---|
| G1 非退化（100 張測試圖，BUILTIN_REF） | 100 組 logit 向量 100 組互不相同；108 個運算子輸出每一個都至少有 88 種 int8 值（`reports/mbv3_health.md`）；logit scale 0.217 |
| G2 新運算子 vs BUILTIN_REF，每種 1,000 組隨機量化參數（含極端 scale / zero point） | HARD_SWISH（從 TFLite 讀出的表）318,904 個元素、MEAN 32,867 個、broadcast MUL 4,840,669 個：**0 不一致**（`reports/mbv3_ops.md`） |
| G2 整個模型：golden == BUILTIN_REF | 4,000 個 logit（1,000 張）0 不一致；50 張圖的 5,400 個中間 tensor 0 不一致 |
| **G3 RTL == TFLite REF**（200 張，排在 Net-M / W / DS / ViT / MBV2 之後的第六個程式，不重置） | 800 個 logit **0** 不一致；107 個 tensor 每張都比對雜湊（21,400 個），前 50 張逐 byte 讀回（5,350 個）：0 不一致；691 個描述子的週期計數 == 模型 |
| G3 隨機 DRAM 延遲、beat 間隔、stream back-pressure，5 個 seed × 20 張 | logit 和 tensor 完全相同 |

![MobileNetV3 vs MobileNetV2](docs/img/mbv3_vs_mbv2.png)

| 效能（Variant B，DRAM 延遲 20，每 cycle 8 B） | MobileNetV2-0.35 | MobileNetV3-Small-0.75 |
|---|---|---|
| 每次推論 MAC 數 | 10.66 M | 8.38 M |
| 每次推論 cycles（實測 == 模型） | 584,508 | **684,990** |
| 以 P&R 最慢 seed（53.1 MHz）計算的每秒推論數 | 90.9 | **77.6** |
| MAC 使用率 | 28.5% | 19.1% |
| 每次推論 DRAM 流量 | 1.94 MB | 2.50 MB |
| 等 DMA 的 cycles | 27.5% | 34.5% |

MobileNetV3 的時間分布：
- **1x1 層**：44.3%。
- **depthwise**：5x5 佔 21.3%、3x3 佔 7.6%，PE 效率都只有 1/8。
- **squeeze-and-excite**：9 個區塊，佔 **19.9% 的時間和 18.5% 的 DRAM 流量**。MEAN 必須先算完整張圖才能做縮放，所以每張圖要讀兩次。
- **獨立成層的 HARD_SWISH**：佔 **6.7% 的時間和 10.3% 的流量**。

所以 MAC 比較少的架構在這顆 NPU 上反而慢 17%。把查表融合進 PPU 輸出、把 SE 縮放融合進下一層 1x1 的輸入，是實測數據指出的下一步（[design decisions §7f](docs/design-decisions.md)，每層表格見 [`reports/mbv3_perf.md`](reports/mbv3_perf.md)）。

**面積與時序（ECP5 LFE5U-85F，Variant B）。** P&R 三個 seed 都達到 **50 MHz，沒有加 `--timing-allow-fail`：53.8 / 53.1 / 56.6 MHz**（v2.1 是 54.7 / 54.2 / 54.6）。P&R 用量 v2.1 → v2.2：TRELLIS_COMB 29,527 → 29,852，FF 20,290 → 20,320，DP16KD 121 → 137（查表 slot 從 16 個增加到 32 個），MULT18X18D 131 → 131。5x5 depthwise 走訪、padding 值、通道分塊步距和 2-D MEAN 合計約 300 個 LUT。

## v2.1：MobileNetV2，加上 DRAM、DMA 和 double buffering（Net-MBV2）

**真正的行動裝置 CNN 架構，權重和 activation 都放在 DRAM，結果仍和 TFLite 逐位元相同。**
- **模型**：MobileNetV2，寬度 0.35，輸入 96x96 RGB，沿用 keras.applications 的 block 表：
  - inverted residual、ReLU6、stride 2 的 depthwise、SAME padding；
  - global average pool（MEAN）和 FC。
- **資料**：程式產生的 4 類合成形狀（圓、方、三角、無，顏色、大小、位置隨機並加雜訊），沒有下載任何資料集。
- **圖**：共 64 個 TFLite op：CONV_2D 35、DEPTHWISE_CONV_2D 17、ADD 10、MEAN 1、FULLY_CONNECTED 1。這個模型的 converter 沒有產生 PAD、RESHAPE 或 SOFTMAX，網路直接輸出 logit。
- **規模**：41.5 萬個參數，放不進晶片，所以 v2.1 新增了：
  - AXI4 DRAM 介面和 RTL DMA 引擎（依序執行、4 筆指令佇列、每個 burst 最多 256 beats）；
  - compiler 端的列帶（row band）／權重分塊 tiling；
  - double buffering，資料相依以「未完成的 DMA 指令 ≤ n 才開始」表達。
- **準確率**：float 96.6%、int8 TFLite REF 96.1%、RTL 96.1%。
- **同一份 bitstream**：它是**第五個程式**，排在 Net-M、Net-W、Net-DS、Net-ViT 之後，中間不重置。

| Net-MBV2 gate | 結果 |
|---|---|
| G1：golden model == BUILTIN_REF | 4,000 個 logit 0 不一致；50 張圖的 3,200 個中間 tensor 0 不一致；每一類 op 的捨入方式都實測過（`reports/mbv2_rounding.md`） |
| G1：**RTL == TFLite REF**（1,000 張，直接比對） | **0** 個 logit、**0** 個類別不一致 |
| G1：每一層的輸出 tensor（64 個，每張圖都算 64-bit 位置雜湊；前 50 張逐 byte 讀回） | **0** 不一致（64,000 個雜湊 + 3,200 個讀回） |
| G1：每層週期計數器 vs 模型（598 個描述子，其中 441 個是 DMA） | **差 0 cycle** |
| G2：5 個 seed，隨機 DRAM 延遲（每個 burst +0..40）、隨機 beat 間隔、隨機 stream back-pressure | logit 和 tensor 完全相同（5 x 60 張，19,200 個 tensor） |
| G3：兩個隨機 MobileNetV2 變體（寬度 0.75 / 0.25、輸入 64 / 48，深度、expansion、stride 配置都不同），compiler 自動編譯 | 各 200 張，RTL == TFLite REF，週期 == 模型 |
| 其他 DRAM 設定下的週期模型（無預抓；延遲 100、每 cycle 4 B） | 405 / 598 個描述子全部差 0 cycle |
| Variant A（廣播式陣列），50 張 | 逐位元相同，570,068 cycles == 模型 |

![MobileNetV2 roofline](docs/img/mbv2_roofline.png)

| 效能（Variant B，DRAM 延遲 20 cycles，每 cycle 8 B） | 數值 |
|---|---|
| 每次推論 cycles（實測 == 模型） | **584,508** |
| 以 P&R 最慢 seed 的 Fmax（54.2 MHz）計算的每秒推論數 | **92.8** |
| MAC 使用率（10.66 M 次 MAC） | 每 cycle 64 MAC 峰值的 28.5% |
| 每次推論的 DRAM 流量 | 讀 1.40 MB（其中權重 + 參數 0.67 MB），寫 0.54 MB |
| 等 DMA 的 cycles | 27.5% |
| **double buffering 關 → 開** | 668,879 → **584,508 cycles（快 1.14 倍）** |
| 頻寬 8 → 4 → 2 B/cycle | 584,508 → 775,471 → 1,209,359 cycles |
| DRAM 延遲 20 → 100 cycles | 584,508 → 663,917 cycles |

| 層類型 | 層數 | 佔總 cycles | MAC 使用率 |
|---|---|---|---|
| depthwise 3x3（在脈動陣列上用對角 tile） | 17 | **46.5%** | 9.1% |
| 1x1 expand / project / head | 34 | 41.0% | 52.7% |
| stem 3x3 / 2（3 個輸入通道） | 1 | 7.3% | 36.4% |
| ADD / MEAN / FC | 12 | 5.2% | — |

**怎麼讀這張 roofline：**
- 每個 activation 都經過 DRAM，所以 1x1 層落在每個 DRAM byte 做 5–15 次 MAC，就在轉折點（64 MAC / 8 B = 8）附近。
- depthwise 層離兩條屋頂都很遠：它受限的是陣列對應方式（64 個 PE 只用 8 個），不是頻寬。
- 所以下一步該做的兩件事很清楚：做專用的 depthwise 資料路徑（§7c 估計可省約 40% cycles），以及把後段的小 tensor 留在晶片上。

每層效能表：[`reports/mbv2_perf.md`](reports/mbv2_perf.md)。設計取捨（tiling、double buffering、DRAM 頻寬）：[design decisions §7e](docs/design-decisions.md)。描述子欄位和 DMA 時序：[spec §3b](docs/spec.md)。

**面積與時序（ECP5 LFE5U-85F，Variant B）。** P&R 三個 seed 都達到 **50 MHz，沒有加 `--timing-allow-fail`：54.7 / 54.2 / 54.6 MHz**（v2.0 是 56.0 / 51.9 / 54.4）。P&R 用量 v2.0 → v2.1：TRELLIS_COMB 28,556 → 29,527，FF 19,931 → 20,290，DP16KD 112 → 121（DESC 128 → 1,024 x 256 b，每層 cycle RAM 1,024 筆），MULT18X18D 131 → 131。DMA 引擎單獨合成是 301 LUT4 + 61 CCU2C、258 FF、30 個 TRELLIS_DPR16X4（指令佇列和寫入預讀佇列）。

## v2.0：同一份 bitstream 上的小型 Vision Transformer（Net-ViT）

**同一份 bitstream 同時跑 CNN 和 Transformer，每一個 logit 都等於 TFLite 參考結果。**
- **模型**：7x7 patch → 16 個 token，維度 48，2 個 encoder block，2 個 head，MLP 倍率 2，GELU，最後做全域平均池化。LayerNorm 用 `d*d` 手寫，所以 int8 圖裡沒有任何浮點運算。
- **準確率**：浮點 97.40%，int8 TFLite REF 97.35%，RTL 97.35%。
- **執行方式**：它是**第四個程式**，在 Net-M、Net-W、Net-DS 之後透過 AXI 載入，不 reset。

驗證結果：
- **golden model == BUILTIN_REF**：20,000 個 logits 0 不一致；50 張影像、4,200 個中間張量、共 2,476,500 個元素也是 0 不一致。
- **tiled executor == int_ref**：全部 0 不一致。
- **RTL == int_ref == TFLite REF**：2,000 張影像，logit 和類別都 0 不一致。和 TFLite REF 是在 `scripts/summary.py` 裡直接比對。
- **中間張量**：每張 66 個張量，透過 AXI 讀回，0 不一致。
- **週期**：79 層的週期計數器和模型完全相等。
- **新運算的隨機 one-shot 測試**：LUT、ADD、SUB、MUL、MEAN、SOFTMAX、BATCH_MATMUL、strided FC 各 40 個，資料和週期都 0 失敗。
- **cocotb**：VPU 的 ADD/SUB/MUL（含模型實際用到的每一組參數）、14 張 LUT、softmax 倒數單元，全部 0 不一致。
- **CNN 程式週期不變**：Net-M / Net-W / Net-DS / wide Net-M 仍是 10,879 / 8,039 / 12,111 / 27,846。

怎麼對應到硬體：
- **查表**：GELU、RSQRT 在 TFLite 裡是浮點運算算出來的表。我們不重寫這些浮點運算，而是把每個 op 從真實模型切成單一 op 的 `.tflite`，跑完 256 個輸入，**直接讀出 interpreter 的表**。
- **只改 layout，不搬資料**：RESHAPE、TRANSPOSE 只在編譯器裡改 index map，不產生任何 descriptor。
- **逐 token 的 FC**：就是原本的 1x1 層，輸入 zero point 併進 bias。
- **BATCH_MATMUL**：新增 `WCOPY` 層，把 K（8x8 轉置）或 V 搬成權重 tile，再上脈動陣列。zero point 精確修正：常數 −zp tile 讓陣列自己算列和項，行和項由 WCOPY 寫入 per-column bias。
- **向量單元**：softmax、LayerNorm、GELU、殘差放在陣列旁的 8-lane 向量單元上。

| Net-ViT（Variant B） | cycles = 模型 | 佔比 |
|---|---|---|
| 陣列上的 FC + patch embedding | 13,430 | 49% |
| attention：WCOPY + Q·Kᵀ / A·V | 3,756 | 14% |
| 向量單元上的 softmax | 3,360 | 12% |
| 向量單元上的 LayerNorm / 殘差 / GELU | 7,079 | 26% |
| **合計** | **27,625**（50 MHz 時每秒 1,810 次推論） | |

單一 head 的 Q·Kᵀ 陣列利用率是 35.6%，因為有一半的 K-tile 是 zero-point 修正；把 WCOPY 也算進來是 21%。

## v1.4：depthwise-separable + 殘差 ADD（Net-DS）

Net-DS 的架構：Conv3x3(1→16)+ReLU、MaxPool、**DepthwiseConv3x3(16)**+ReLU、**Conv1x1(16→16)**、**ADD**（pool 輸出 + 1x1 輸出）+ReLU、MaxPool、FC(784→10)。
- **準確率**：浮點 97.95%、int8 TFLite REF 98.10%、RTL 98.10%。
- **執行方式**：它是同一個 bitstream 上的**第三個程式**，在 Net-M、Net-W 之後透過 AXI 載入，不 reset。
- **驗證**：
  - int_ref == REF：20,000 個 logits 和 1,294,100 個中間張量元素都是 0 不一致。
  - RTL == REF：20,000 個 logits 0 不一致，讀回的 300 層中間張量也是 0 不一致。
  - 400 組隨機單層測試和 102,400 組 cocotb ADD 測試都是 0 不一致。

| Net-DS 層（B 版） | 實測 cycles = 模型 | 有效 MAC | MAC 利用率 |
|---|---|---|---|
| CONV 3x3 1→16（tap packing） | 3,214 | 112,896 | 54.9% |
| MAXPOOL | 1,576 | — | — |
| **DEPTHWISE 3x3，16 通道** | **3,606** | 28,224 | **12.2%**（理論上限 1/8 = 12.5%） |
| CONV 1x1 16→16 | 862 | 50,176 | 91.0% |
| ADD 14x14x16 | 821 | — | — |
| MAXPOOL | 400 | — | — |
| FC 784→10 | 1,632 | 7,840 | 7.5% |
| **合計** | **12,111**（50 MHz 下每秒 4,128 次推論） | | |

取捨說明（詳見 design-decisions §7c）：
- **depthwise**：重用脈動陣列，用對角權重 tile，所以 64 個 PE 只有 8 個在做有效運算。專用的 8-lane depthwise datapath 大約可以快 8 倍（約 450 cycles），但要多 72 個乘法器，在這個網路規模不划算。
- **ADD**：完全照 TFLite reference 實作，left_shift = 20、兩個輸入 multiplier 和一個輸出 multiplier、雙重捨入。捨入方式是實測決定的：12 個隨機 ADD 模型的全部 65,536 組 int8 輸入組合都是 0 不一致。
- **殘差暫存**：用描述子的位址偏移，不另外加第三塊 ASRAM bank。

## Stretch 成果

| 項目 | 結果 |
|---|---|
| **同一份 RTL 跑第三個程式**：較寬的 Net-M（16-32-32） | RTL == TFLite REF：0 / 20,000 logits；週期數等於模型。準確率 **98.90%**（Net-M 是 98.75%），每次推論 **27,846** cycles（加上 conv1 tap packing；v1.1 未打包時 38,822）。 |
| **形式驗證**（SymbiYosys） | AXI4-Lite slave 規則以 `abc pdr` 證明，另跑 BMC 深度 24；`m_axis_res` 穩定性和 TLAST 位置也以 `abc pdr` 證明。mutant 都會被抓到。sequencer 位址範圍（H、W ≤ 5，Cin、Cout ≤ 12 的任意合法描述子）只有**有界結果**：`abc pdr` 跑到第 40 個 frame（42 分鐘）沒有反例，但沒收斂成證明。argmax 規則（同分取最小 index）在 n_classes ≤ 3 時以 `abc pdr` 證明，同分 mutant（`>=`）會被抓到；n ≤ 16 在 25 分鐘內沒收斂。 |
| **權重 SRAM 位元翻轉**（經 AXI 載入，100 次 × 200 張，每次翻 32 個權重位元組） | 翻符號位：平均掉 0.71 點、最差掉 22 點，100 次中 49 次受影響；翻 LSB：0 次受影響。這是 WSRAM 加 parity 或 SEC-DED 的論據。 |
| **conv1 tap packing** | **完成**。conv1 7,097 → **1,609** cycles（模型 1,609，實測 PERF_LAYER 相同）；Net-M 16,367 → **10,879**；Net-W 13,527 → **8,039**。對 int_ref 和 TFLite REF 都是 0 不一致。 |
| **COLS sweep**（輸出通道 lane 數 4 / 8 / 16，Variant B） | **完成**，見下方「設計空間掃描」。 |
| **hls4ml 1.3.1**（獨立 venv，`make hls4ml`） | 同一 recipe 的浮點 Net-M，用 ap_fixed<16,6> 做 C++ 模擬：top-1 **98.50%**（Keras 浮點 98.75%、TFLite REF 98.75%），和兩者的 top-1 一致率都是 **99.55%**。兩者的量化方式不同（2 的冪次定點 vs 每通道浮點 scale），本來就不是逐位元相同；輸出層在 ±32 飽和。給 Vivado host 用的 Vitis HLS 專案放在 `scripts/vitis_hls/netm_hls4ml/`，**尚未執行**。 |

## 設計空間掃描（COLS）

`COLS`（MAC 陣列的輸出通道 lane 數 = PPU lane 數 = N-tile 寬度）現在是參數：RTL 用
`-DNPU_COLS=4|8|16`，編譯器、tiled executor 與週期模型用環境變數 `NPU_COLS`。ROWS 固定為 8，所以
HWC8 排列不變；COLS = 8 就是交付版本（行為與週期數完全相同）。每個 COLS 都跑完完整回歸（280 + 9 個
one-shot 層；Net-M 與 Net-W 各 2,000 張、隨機背壓、50 張中間張量讀回；RTL logits 直接和 TFLite REF
比對：0 不一致；每層 PERF == 週期模型），並在 ECP5 上以 50 MHz 完成 P&R。`make sweep` 由實測結果重建表格與圖。

<!-- COLS_TABLE -->

| COLS | MAC/cycle | Net-M cycles | Net-W cycles | LUT4 | FF | MULT18X18D | DP16KD | Fmax per seed (MHz) | median Fmax | Net-M inf/s @50 MHz | Net-M inf/s @median Fmax | regression |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 4 | 32 | 20,012 | 14,024 | 6,510 | 8,933 | 49 | 34 | s1: 65.83, s2: 66.17, s3: 64.84 | 65.8 | 2,499 | 3,290 | PASS |
| 8 | 64 | 10,879 | 8,039 | 8,153 | 14,797 | 97 | 49 | s1: 70.27, s2: 53.21, s3: 68.08 | 68.1 | 4,596 | 6,258 | PASS |
| 16 | 128 | 6,962 | 5,448 | 23,081 | 28,238 | 129 | 79 | s1: 61.38, s2: 56.62, s3: 54.62 | 56.6 | 7,182 | 8,133 | PASS |

![COLS sweep](docs/img/cols_sweep.png)

* CONV 層在每個 COLS 都剛好落在 roofline 的轉折點：每次發射讀一個 8 bytes 的字、做 8 x COLS 個 MAC，
  陣列峰值與 ASRAM 每週期 8 bytes 的頻寬剛好平衡。COLS 16 讓 Net-M 比 COLS 8 快 **1.56 倍**（不是 2 倍）：
  conv1（Cout = 8）與 pooling 不隨 COLS 變快，Variant B 的延遲也變長（ARRAY_LAT = 8 + COLS）。
* FC 受權重載入限制（單一像素每個 K-tile 要 8 個 cycle），COLS 4 / 8 / 16 時只有 3.0 / 4.5 / 8.7 MAC/cycle（峰值 32 / 64 / 128）。
* COLS 16 若全部乘法都用 DSP 需要 193 顆 MULT18X18D，LFE5U-85F 只有 156 顆；因此陣列第 8..15 欄改用
  LUT 乘法（129 顆 DSP），LUT4 幾乎是 COLS 8 的三倍。
* 9 次 P&R 全部達到 50 MHz。以中位數 Fmax 計算，COLS 16 的 Net-M 每秒推論數只有 COLS 8 的 **1.30 倍**（8,133 vs 6,258），
  LUT4 卻是 2.8 倍：Fmax 下降（中位數 56.6 vs 68.1 MHz；seed 1 的關鍵路徑是由結果串流組合產生、扇出到 2.8 萬個 FF 的時脈致能）。
  COLS 4 則是 0.53 倍速度、0.80 倍 LUT4。

## 驗證

| 層級 | 內容 | 結果 |
|---|---|---|
| golden model | int_ref vs TFLite `BUILTIN_REF`：全部 4,000 張，加上每個程式 50 張的所有中間張量 | 0 / 38,000 logits |
| 編譯器 | 分塊 NumPy 執行器直接跑「輸出的二進位映像」，和 int_ref 比對 | 0 不一致 |
| PPU（cocotb） | 131,072 組隨機向量，含 32,709 組剛好 .5 的情況，兩側飽和都有 | 0 不一致 |
| 陣列 / GEMM | 極值 {0,255}×{−127,127}；20 種 GEMM 形狀，M,N,K ∈ [1,96]；ce stall | 0 不一致 |
| 經由真正 sequencer 的單層測試 | 240 組隨機形狀（rs 最高 31、bias 最高 2^24、pad lane 塞垃圾值）+ 9 組超過 1,024 像素 | 資料和週期都 0 不一致 |
| 全網路（Verilator） | 2 × 2,000 張連續串流，隨機 TVALID 空檔和 TREADY 停頓，換程式不 reset | 0 不一致 |
| 模型動物園 | 20 個隨機 `.tflite` 架構（VALID、奇數 pool、C%8≠0、FC→FC、大 rs、大 bias） | RTL == REF |
| 敏感度（mutation） | PPU 捨入、KT_MIN、波前 swap 三種 mutant | 全部被抓到 |
| 程式品質 | Verilator -Wall、yosys check、無 latch、line coverage | 全部乾淨，`rtl/` 行覆蓋率 99.33%（Variant B，1,186 / 1,194；`reports/coverage_b/summary.txt`） |

開發過程中真正抓到的 bug 記錄在 [docs/bug_log.md](docs/bug_log.md)。

## 重現

```bash
make venv      # 建立 .venv，安裝固定版本：tensorflow-cpu 2.22.0、keras 3.16.0、numpy 2.5.5、scikit-learn 1.9.1、
               # matplotlib 3.11.2、cocotb 2.1.0、cocotb-test、imageio、yowasp-yosys 0.71.*
make all       # 任何閘門失敗就回傳非零；所有數字寫進 reports/summary.json（68 個閘門，"all_pass": true）
```

- `./run_all.sh` 會執行同樣兩個指令。不含 P&R 的快速子集：`make data golden compile lint-ok synth sim-oneshot`（公開版的樹就是用這個子集檢查的）。
- **工具版本**（clean room 記錄於 [reports/versions.txt](reports/versions.txt)；`make venv` 只裝 Python 套件，其餘工具須已在 `PATH` 上）：

| 工具 | 版本 |
|---|---|
| Python（用來建立 `.venv` 的 `python3`） | 3.13.18 |
| tensorflow-cpu / keras / numpy / scikit-learn / matplotlib / cocotb | 2.22.0 / 3.16.0 / 2.5.5 / 1.9.1 / 3.11.2 / 2.1.0（固定在 `Makefile`） |
| Yosys（`synth_ecp5`、lint / synth 閘門） | 0.33（git sha1 2584903a060） |
| yowasp-yosys（xc7z020 `synth_xilinx` 估算） | 0.71 |
| Icarus Verilog（cocotb 單元測試） | 12.0 |
| Verilator（模擬、lint、coverage） | 5.020 |
| nextpnr-ecp5 + ecppack（Project Trellis） | 0.6 |
| Z3（形式驗證，`smtbmc`） | 4.8.12 |
| SymbiYosys | 由 `make formal` 從 `yosys-0.33` tag 編譯，或設定 `SBY=/path/to/sby` |
| g++ / npm | 13.3.0 / 10.9.9 |

- **網路存取**：`make venv` 從 PyPI 下載；`make data` 下載 npm 套件 `mnist@1.1.0`（MNIST 的 MIT 授權包裝，數字影像本身沒有 commit）；`make formal` 只有在 `SBY` 沒指向現成安裝時才會從 GitHub clone SymbiYosys。除此之外不下載任何東西。
- **執行時間**：v2.2 clean room 在 4 CPU 機器上各步驟合計約 2.6 小時（P&R 約 79 分鐘、RTL 模擬約 44 分鐘；各步驟時間見 [reports/make_all_cleanroom_steps.txt](reports/make_all_cleanroom_steps.txt)）。
- 訓練好的 `.tflite` 已經 commit，驗證流程不依賴重新訓練。
- **尚未執行（需在 Vivado host 上跑）**：
  - `scripts/vivado/impl_xc7z020.tcl`
  - `scripts/vivado/bd_zynq.tcl`
  - `sw/npu_driver.c`
- 這個容器裡沒有 Vivado，所以 xc7z020 的數字只來自 yowasp-yosys `synth_xilinx` 的合成估算。

## 誠實的限制

- **沒有在硬體上跑過**：本設計**從未在實體 FPGA 板上執行過**。所有功能與週期結果都來自 RTL 模擬；Fmax 與面積來自 Yosys / nextpnr 報告（有產生 `ecppack` bitstream，但從未載入到實際元件）。Vivado / Vitis HLS 腳本（`scripts/vivado/`、`scripts/vitis_hls/`）和 `sw/npu_driver.c` **尚未執行**。

接下來五點描述的是 v1.x 的晶片內 CNN 路徑（Net-M / Net-W / Net-DS）；ViT 與 DRAM / MobileNet 路徑新增的能力見上方 v2.0–v2.2 各節。

- **契約只驗證到實際跑過的範圍**：2 個訓練好的網路 + 20 個隨機架構。所有 MAC 層的輸入 zp 都是 −128，也就是每個 CONV 和隱藏層 FC 後面都接 ReLU；不符合的模型編譯器會拒絕。真實模型的 rs 落在 7–15，更大的 rs 只在單層隨機測試中和 int_ref 比對過。float32 和 float64 scale 在這些模型上沒有差別，所以這一點等於沒被測到。
- **op 集合**：CONV 3×3 與 1×1（stride 1）、DEPTHWISE_CONV_2D 3×3（depth multiplier 1）、ADD（相同形狀，不支援 broadcast）、MAXPOOL 2×2、FC；batch 1；最多 16 層；最多 16 類；FC 不能是第一層。depthwise 利用率最多 1/8。
- **利用率**：conv1 只用到 1/8 lane，FC 被權重載入卡住，Net-M 整體約 49%。
- **晶圓資料是合成的**，模仿 WM-811K 的缺陷類別，不是真實晶圓廠資料，像素只有 3 種值。
- **ce stall 只來自結果端 back-pressure**。`SOFT_RESET` 若發生在結果封包途中，會丟掉那個封包。
- **P&R 環境**：ECP5 的 P&R 是用 LFSR 驅動輸入的 wrapper，不是實際板子的設計；也沒有功耗數字。
- **v2.1（MobileNetV2）**：
  - *模型與資料*：資料是合成的（程式產生的形狀）。兩個 G3 變體只訓練了一個短 epoch，準確率等同亂猜；對它們只宣稱逐位元相同和自動編譯。
  - *DRAM*：DRAM 是 Verilator harness 裡的模擬模型（固定或隨機延遲、一個 64-bit port），不是 DDR 控制器。DMA 引擎一次只有一個 burst 在途，而且每個 activation tensor 都經過 DRAM。
  - *週期模型*：只在 DRAM 延遲和頻寬固定時完全準確；隨機延遲時只檢查資料。
  - *不支援*：MobileNetV2 路徑不支援 SOFTMAX 這個 graph op（模型直接輸出 logit）、AVERAGE_POOL_2D（converter 產生的是 MEAN），也不支援明確的 PAD。

## 參考文獻

- Kung（脈動陣列，1982）
- Jacob et al.（CVPR 2018，整數量化）
- gemmlowp
- TensorFlow Lite reference kernels
- NVDLA
- Gemmini（DAC 2021）
- Arm Vela
- FINN（FPGA 2017）
- hls4ml
- MNIST（LeCun, Cortes, Burges）
- WM-811K（Wu, Jang, Chen, IEEE TSM 2015，僅作為合成類別的靈感來源）

授權：MIT（見 [LICENSE](LICENSE)）。第三方檔案（`scripts/vitis_hls/` 下由 hls4ml 產生的 Vitis HLS 專案，Apache-2.0）與外部資料列在 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
