# dToF LiDAR 光子→深度 RTL 引擎

[English](README.md)

**這是一個以 SystemVerilog 撰寫的 SPAD 時間相關單光子計數（TCSPC）引擎：每個時脈收一顆光子，每個像素輸出一組深度與信心值。**

- **逐位元一致：** 814,863 個像素的輸出與 int64 NumPy 黃金模型比對，0 筆不符。
- **形式化證明：** 直方圖「遞增守恆」與輸出串流 framing 皆為無界證明（在縮小的形式驗證尺寸 B = 16 下；見「限制」）。
- **硬體堆疊校正（選用，模擬光子）：** Coates 校正把 λs = 4 的偏差從 −0.96 bin 降到 +0.01 bin。
- **小型 FPGA（僅 P&R，未上板）：** Lattice ECP5 通過 75 MHz 時序限制（3 個種子 Fmax 90.9–96.7 MHz），iCE40 UP5K 通過 24 MHz（29.3 MHz）。

![光子累積時深度逐漸浮現](docs/img/depth_emerges.gif)

| 項目 | 結果 | 佐證 |
|---|---|---|
| 與 int64 黃金模型逐位元比對 | **0 筆不符**：814,863 個深度字，552 次執行，3 組握手亂數種子 + 定向邊界案例 | `reports/bitexact.md` |
| 光子吞吐量 | 未被阻擋時 **1.000 光子/時脈**；B=1024 時像素週期 1027–1028 clk（規格上限 B+16） | `reports/bitexact.md` |
| 直方圖守恆（形式驗證） | **無界證明**：B=16，以 k-induction（`smtbmc z3`）完成；abc pdr 逾時，誠實記為 UNKNOWN | `reports/json/formal.json` |
| 串流協定 + framing（形式驗證） | 在完整 `dtof_top` 上（資料值以 cutpoint 抽象）**無界證明**：AXI4-Stream／AXI4-Lite 握手規則（k-induction，2.1 秒）與深度串流 framing——順序、幀首 TUSER、每行 TLAST（k-induction k=24，101 秒）。abc bmc3 BMC 深度 64，cover 9/9 全部到達 | `reports/json/formal.json` → `streams` |
| 深度品質（事先凍結的門檻） | SBR ≥ 0.3、1000 shots 的 44,660 像素中：離群值 0 %，內點 MAE **0.160 bin（6.0 mm）** | `reports/quality.md` |
| 與 Cramér–Rao 下界比較 | 訊號 ≤ 0.2 光子/shot 且 SBR ≥ 0.02 時，std/√CRLB = 1.00–1.45（0.5 光子/shot 開始堆疊，升至 1.7） | `reports/quality.md` |
| 覆蓋率／突變測試 | 行覆蓋 100 %（336/336），toggle 93.7 %；頂層 50/50 個非等價、直方圖 8/8 個突變全數被抓到 | `reports/coverage/`、`reports/json/mutation_top.json` |
| ECP5 LFE5U-85F | 75 MHz 門檻**通過：90.9 MHz**；3,589 COMB、3 DP16KD、7 MULT18（含 Coates）；100 MHz **未達成**（3 個種子：90.9／94.5／96.7 MHz；同一設計在不同 P&R 執行間介於 89–97 MHz） | `reports/ppa_ecp5.md` |
| iCE40 UP5K，B=1024 | 24 MHz 門檻**通過：29.3 MHz**；4,489 LC（85 %）、13 BRAM、8/8 DSP（含 Coates；不含時 3,547 LC）；位元流已產生 | `reports/ppa_up5k.md` |

**「5 美元 FPGA」：** 完整引擎可放進 iCE40 UP5K：B = 1024 bins、24 MHz，1,024 bin 直方圖放在乒乓區塊 RAM 中。
- 速率為 **23.4 kpx/s**，在 64×48 解析度下約 **7.6 fps**（由實測像素週期與時脈換算）。
- UP5K 屬於個位數美元等級的元件，實際價格請以通路報價為準。
- 位元流由 `make pnr` 產生（`build/pnr/up5k.bin`），尚未在實體板子上執行。

以上數字全部由 `make all`（或 `./run_all.sh`）重新產生。任何一步失敗，`make all` 都會以非零值結束，並寫出 `reports/summary.json`，內含每一條驗收條件的通過／失敗。

---

## 它做什麼

```
 s_axis_evt (16b)       ┌──────────── hist_unit ────────────┐      ┌──────── peak_unit ────────┐
 {photon,tdc[9:0]}      │ bin = tdc >> (10-L)               │ 掃描 │ 7 階對稱 FIR              │   m_axis_depth (32b)
 TUSER=SOF, TLAST=EOP ─►│ 3 級讀-改-寫，W1/W2 前遞          ├─────►│ 第一個最大值、y±1         ├─► {valid,conf,depth_mm}
 每時脈 1 光子          │ 2 個乒乓 bank × B × 16b           │1/clk │ bg = (PC>>L)·Σh、T_DET    │   TUSER=SOF, TLAST=EOL
                        │ 掃描並清除閒置 bank，TLAST 時交換 │      │ 拋物線內插 frac（8 位元除法）│
                        └───────────────────────────────────┘      │ depth = (k·256+f)·MM>>16  │─► m_axis_hist（除錯像素）
 s_axi (AXI4-Lite) ─► axil_regs：影子暫存器（在被接受的 SOF beat 載入）、計數器、錯誤旗標
```

dToF 感測器對每個像素發射多次雷射脈衝。SPAD 與 TDC 為每顆偵測到的光子打上時間戳記，光子到達時間直方圖的峰值就是脈衝的往返時間。每個像素的處理流程：

1. **累積直方圖：** 以每時脈 1 光子的速度累積 B 個 bin（B = 16…1024，由執行期暫存器 `LOG2B` 設定）。這是對區塊 RAM 的讀-改-寫，管線中的資料危障以前遞解決而不暫停（[危障表](docs/design-decisions.md#1-rmw-forwarding-hazard-table-the-core-of-the-histogram-unit)）。
2. **掃描濾波：** 下一個像素在另一個 bank 累積的同時，用匹配濾波器掃描已完成的直方圖。
3. **找峰與判定：** 找出峰值，內插到 1/256 bin，扣除背景期望值，再與門檻比較。
4. **輸出：** 以 AXI4-Stream 影像介面（SOF 在 TUSER、EOL 在 TLAST）輸出 `{valid, conf[7:0], depth_mm[15:0]}`。

整數規格先寫在 [`docs/spec.md`](docs/spec.md)，[`golden/dtof_ref.py`](golden/dtof_ref.py) 以向量化 int64 NumPy 實作它，RTL 的每個輸出字都與它逐位元組比對。

## 驗證

| 層級 | 內容 | 位置 |
|---|---|---|
| 黃金模型自我測試 | 34.5 萬筆窮舉峰值運算；在 26.1 萬像素上與浮點參考交叉比對（k／valid／conf 0 不符，最大深度誤差 1.14 mm） | `scripts/golden_selftest.py`、`reports/golden_selftest.md` |
| 單元測試（cocotb + Icarus） | `hist_unit`：4 組參數共 48 項測試，涵蓋前遞距離 1/2/3、bank 交換、背壓、65,535 飽和、L 切換；`dtof_top`：8 項 | `tb/cocotb/` |
| 逐位元回歸（Verilator） | 146 個模擬場景 + 20 個定向案例；種子 0/1/2 改變 TVALID 間隙、TREADY 停頓與 AXI-Lite 寫入順序 | `tb/verilator/`、`reports/bitexact.md` |
| 檢查器 | 逐像素 bind 檢查器：bin 總和等於光子數、掃描長度、`sc_pc`；AXIS／AXI-Lite 保持規則；`SIM_ASSERT` 立即斷言 | `tb/verilator/dtof_chk.sv` |
| 形式驗證（SymbiYosys） | 對 `anyconst` bin 的守恆性質 `Hc[t] == min(count_t, sat)`、每像素恰掃描一次、像素中途不背壓；另在 B_P=32、每像素 L 自由（部分掃描）下證明；以及串流協定與輸出 framing | `formal/` |
| 突變測試 | 頂層 50/50 個非等價突變、RMW 前遞 8/8 個突變全數被抓到 | `tb/verilator/mutate.py`、`tb/cocotb/hist/mutants.sh` |
| Lint | 每個頂層模組在有／無 `SIM_ASSERT` 下 `verilator --lint-only -Wall` 皆零警告；Yosys 合成無警告 | `mk/lint.mk` |

## 深度品質（模擬的 SPAD 資料）

品質門檻在 commit `10ee6b3` 從黃金模型凍結，當時還沒有任何 RTL 輸出（`reports/quality_gates.json`）。RTL 在全部 146 個案例上與黃金模型逐位元組相同，因此也通過門檻。

![64×48 場景上的 RTL 深度、信心值與誤差](docs/img/headline_maps.png)

- **偵測極限：** 1000 shots 時，SBR 0.03–0.1 的離群率為 4.1 %、有效像素 87.8 %。SBR < 0.01 時，引擎把 100 % 的離群值標成無效，而不是回報錯誤深度。
- **比較基準：** 在相同光子上比較浮點版的 log-匹配濾波 + 質心、Coates + 拋物線、Coates + 質心。SBR 0.3–10 時，整數引擎的 MAE 比浮點 Coates + 質心差 0.06–0.08 bin；SBR ≥ 10 時差 0.28 bin，主因是堆疊效應（`docs/img/yardsticks_vs_sbr.png`）。
- **堆疊（pile-up）：** 在 first-photon 偵測下，偏差在 λs = 1 時為 −0.32 bin，λs = 4 時為 −0.96 bin。浮點 Coates 校正可壓到 ±0.015 bin（`docs/img/pileup_bias.png`）。
- **RTL 版 Coates（選用，`CTRL[0]`）：** 在直方圖與峰值單元之間加一個免除法器的單元，計算 `C[i] = N·(ln D[i] − ln D[i+1])`，ln 用 256 項 ROM 加內插（Q4.16，最大誤差 1.5 LSB）。開啟後偏差在 λs = 1 為 −0.017 bin、λs = 4 為 +0.009 bin（浮點 Coates：−0.010／+0.015）；637,824 像素逐位元一致（246 次執行、0 不符）；含此單元的 framing 已用 k-induction 證明；`COATES_P=0` 已證明與加入前的 RTL 等價。低 SBR 時會放大後段 bin 的雜訊，所以由主機逐幀決定是否開啟（`docs/design-decisions.md` §6、`docs/img/pileup_bias_coates.png`）。
- **壓縮式傅立葉模式（選用建置 `FOURIER_P=1`，`CTRL[1]`）：** 每像素以每時脈 1 光子累加 K = 8 個傅立葉係數，取代 B-bin 直方圖（含光子計數器每像素 398 bit，直方圖為 16,384 bit，約 41 倍；光子數 ≤ 8,192 時精確），再以由粗到細搜尋頻帶受限的相關函數解出深度。669,015 像素逐位元一致（360 次執行、0 不符）；`FOURIER_P=0` 已證明與先前 RTL 等價（LOG2B_P=4）。代價是精度：相同離群率約需 2–5 倍訊號，headline 場景內點誤差 0.99 bin（直方圖 0.15 bin）。ECP5-85F 94.3 MHz，7,253 COMB、12 DP16KD、12 MULT18；放不進 UP5K（`docs/design-decisions.md` §7）。
- **每時脈 4 bins 掃描（選用建置 `BPC_P=4`）：** 直方圖拆成 4 個交錯的子記憶體，掃描、7-tap 濾波與 first-max argmax 每時脈處理 4 個 bin，輸出與 1 bin/clk 引擎逐位元相同。B = 1024 時，光子數少於約 256 的像素週期由 1027 降到 258 clk（3.98 倍；B = 16 時 3.2 倍）。4 通道直方圖單元的守恆性質也已無界證明。
- **雙峰輸出（選用建置 `TOP2_P=1`，`CTRL[2]`）：** 每像素多輸出一個字，回報距第一峰至少 4 bin 的最佳其他局部峰，用於兩個表面的場景（玻璃、樹葉）。模擬雙回波資料、ambient 0.05：間距 ≥ 6 bin 時，強度低至 1/8 的後方表面有 94–100 % 被解出（誤差 0.09–0.35 bin）；間距 4 bin 為 0–69 %；3 bin 時無法分辨（`reports/quality_top2.md`）。2,111,862 個深度字逐位元一致、0 不符（`docs/design-decisions.md` §8）。

## CCL 串接示範（延伸 5，凍結後加入）

`深度串流 → 門檻 → CCL 連通區塊分析 → 障礙物框`，沿用相同的 AXI4-Stream 視訊慣例（TUSER[0] = 一幀第一個像素的 SOF、
TLAST = 行尾 EOL、逐行掃描順序、TDATA 靠 LSB 對齊）。規範性描述見 `docs/spec.md` §9。`make ccl` 一次跑完，4 核心約 11 分鐘；
也已掛進 `make all` 的 verilator／formal／pnr／quality 階段，對應 CC1–CC6。

- **`rtl/depth_threshold.sv`**（純組合邏輯）：把引擎深度字轉成 1-bit 遮罩位元組，
  `mask = valid && conf >= cfg_conf_th && depth_mm <= cfg_depth_th`；TUSER／TLAST 直接傳遞。
- **`rtl/ccl_blob.sv`**：單次掃描串流式 CCL，**8 連通**。
  - 行緩衝存放上一行的標籤。
  - 等價表為每個標籤存一個 parent 指標，較小的標籤為根；從可能過期的行緩衝標籤做 find，每個像素最多一次合併。
  - 每個根保存外框與像素數，合併時一併合併。
  - 上方鄰居（含行尾像素的右上鄰居）只在上一行有該欄時使用，因此不等長的行等同於補零後的影像。
  - 參數為 `MAX_W`、`MAX_H`、`MAX_LABELS`；`cfg_h` 與 `cfg_min_area` 在 SOF 時鎖存。
- **輸出封包**（幀結束時，64-bit 紀錄）：
  - 框紀錄 `{0, count[62:48]（飽和）, ymax, ymin, xmax, xmin}`（12-bit 欄位）：每個 `count >= cfg_min_area` 的
    連通區塊一筆，依各區塊第一個像素的掃描順序排列。
  - 之後是結尾紀錄 `{1, label_overflow, truncated, too_wide, too_tall, 11'b0, n_box, n_comp, n_labels}`。
  - TUSER 在第一筆紀錄，TLAST 在結尾紀錄。
- **已定義的邊角情況：**
  - 標籤表溢位：該像素視為背景，並設定旗標。
  - 幀內出現 SOF 會以 `truncated` 結束該幀；因此比 `cfg_h` 短的幀要到下一個 SOF 才會輸出。
  - 欄位 >= MAX_W 視為背景（`too_wide`）。
  - `cfg_h > MAX_H` 時，幀在 MAX_H 行後結束（`too_tall`）。
- **吞吐量：** 每像素需要多個時脈，以 TREADY 背壓。
  - 背景或新標籤 4 clk，併入既有區塊 7 clk，合併兩個區塊 11 clk，每次 parent 跳躍 +3，每個行尾 +2。
  - 沒有路徑壓縮，所以最壞情況隨標籤數增加；整個回歸實測最長的像素週期為 22 clk。
  - 輸出階段每個標籤 3 clk。
  - 接在引擎後面（每像素約 1,028 clk）綽綽有餘，但不是每時脈 1 像素的視訊核心。
- **`rtl/dtof_ccl_chain.sv`**＝`dtof_top`＋門檻＋CCL，光子進、框出；其 `cfg_h` 必須是正進入 CCL 的那一幀的 H。
  `rtl/depth_ccl_chain.sv` 為深度輸入版本。
- **黃金模型** `golden/ccl_ref.py`：只用 Python 整數，對四個因果鄰居做一般的 union-find（不是 RTL 的決策樹），
  在串流層級建模。與 `scipy.ndimage.label` 交叉比對：574 個矩形幀，以及 600 個含不等長／過寬行的幀（補零），
  皆 0 不符。
- **逐位元一致**（`reports/bitexact_ccl.md`）：每個種子 2,676 幀 × 種子 0/1/2 ＝ 8,028 次幀執行，每種子 30,174 個框，
  含輸入間隙與輸出停頓。**0 不符、0 違規，48/48 次執行。** 激勵包括：
  - 情境深度幀：608 幀＝所有資料集 × 4 組門檻／最小面積；
  - 2,000 個隨機＋對抗式遮罩：U／巢狀 U／W 與 E 梳狀／階梯／螺旋／棋盤／點陣／條紋／全滿／全空／邊界像素，
    其中 89 幀標籤溢位；
  - 56 個定向串流邊角案例：SOF 前的像素、截斷幀、參差的行、長達 260 像素的行、`cfg_h > MAX_H`、最小面積到 65,535、
    255／256／300 個孤立像素；
  - 一個 256 × 160 建置，用來測 15-bit 計數飽和。
- **光子到框：** 69 個 headline／emerge／multiframe 案例 × 2 種子經過 `dtof_ccl_chain`；multiframe 案例每幀改變 W/H，
  並逐幀寫入暫存器。
  - 串接內 404,432 個深度字與引擎黃金一致。
  - 138 個框封包全部與 CCL 黃金一致。
  - 150 幀每幀恰好產生一個未截斷的封包（準時）。
- **突變：** ccl_blob／depth_threshold 的 33 個單行突變全部被抓到，且全是輸出紀錄資料不符；其中包括飽和路徑、
  旗標重設，以及舊的「行尾不用右上鄰居」行為。
- **形式驗證**（`reports/formal_ccl.log`），MAX_W 3、MAX_H 2，2 或 1 個標籤：
  - 性質：AXI4-Stream 保持、TUSER／TLAST 位置、結尾 `n_box` 等於實際送出的框紀錄數、`n_box <= n_comp <= n_labels`、
    `too_tall`、框合理性（`count <= 框面積`、`count >= min_area`）。
  - 門檻為**有界** abc bmc3（深度 32）加上 cover。合併在第 29 步即可到達（abc bmc3 見證），但含合併結果的封包
    結束於 32 步之後。
  - 參考項目：**abc pdr 在 2 個標籤下無界證明了相同性質**（v1.4 無塵室執行為 218 秒）。因為曾在 CPU 負載下逾時，所以不作為門檻。
  - 這些是極小參數下的介面一致性性質；框是否對應到正確的連通區塊，仰賴逐位元回歸。
- **PPA**（`reports/ppa_ccl.md`；64 × 64、255 個標籤，ECP5 speed 6）：1,276 COMB／578 FF／2 DP16KD。85F 上 Fmax 為
  80.4／74.7 MHz（種子 1／2；種子 2 差 0.3 MHz 未達 75 MHz），25F 上 83.6 MHz。約為引擎邏輯的三分之一。
- **圖** `docs/img/ccl_boxes.png`：headline 場景與 10 次發射幀的 RTL 深度圖，疊上 RTL 輸出的框。沒有做地面移除，
  所以近處地面會被當成障礙物框。

![CCL 框](docs/img/ccl_boxes.png)

## 實作結果（Yosys 0.33 + nextpnr 0.6，全開源工具）

| 目標 | Fmax | 邏輯 | RAM | DSP |
|---|---:|---|---|---|
| ECP5 LFE5U-85F-6（門檻 75 MHz） | 90.92 MHz | 3,589 COMB（4.3 %）／2,774 FF | 3 DP16KD | 7 MULT18X18D |
| ECP5 LFE5U-25F-6（是否放得下） | 96.94 MHz | 14.8 % COMB | 3 DP16KD | 7 |
| iCE40 UP5K sg48（門檻 24 MHz，B=1024） | 29.32 MHz | 4,489 LC（85.0 %） | 13 SB_RAM40_4K | 8 SB_MAC16 |

**像素速率：** 每時脈 1 bin 時，B = 1024 的短像素實測週期為 B + 3 = 1027 clk（`reports/pixel_rate.md`）。
- 75 MHz 時 73.0 kpx/s，90.9 MHz 時 88.5 kpx/s，UP5K 在 24 MHz 時 23.4 kpx/s。
- 每個光子 beat 至少佔一個時脈，所以實際週期是 max(B + 3, 每像素 beat 數)。
- 表中「4 bins/clk」那幾列是在 `BPC_P=4` 建置上實測，前提是短像素（光子數少於約 B/4）；較長的像素受每時脈 1 光子的輸入限制。

`vivado/build_xc7z020.tcl`、`vivado/build_flash_xc7z020.tcl` 與 `vivado/hls/` 的 HLS 峰值單元專案（Vitis HLS）已附上，但**未執行**（本環境沒有 Vivado／Vitis）。這些腳本從未執行過，可能無法照原樣跑通，因此不宣稱任何 Xilinx 數字。

## 快閃陣列模式（延伸 4，凍結後加入）

`rtl/dtof_flash_top.sv` 把 `FLASH_P` 個未修改的預設引擎並排，一個通道處理一條像素串流。
- **輸入：** P 條獨立的 AXI4-Stream 並排打包。通道 k 使用 `TDATA[16k+:16]`、`TUSER[k]`（SOF）、`TLAST[k]`（像素結束），並有自己的 `TVALID[k]`／`TREADY[k]`。
- **輸出：** 每個 P 寬的 beat 含每個通道的下一個深度字（`TDATA[32k+:32]`、`TUSER[k]`、`TLAST[k]`），共用一組 `TVALID`／`TREADY`（join）。`TUSER` 與 `TLAST` 都是 P 位元寬；一般只看 1 位元的接收端應以 `TUSER[0]` 當 SOF、以 `TLAST[P-1]` 當整張影像的行尾（EOL）。採欄交錯時（影像第 c 欄 → 通道 c mod P，W 須為 P 的倍數，幀暫存器設為 W/P × H），第 i 個 beat 就是光柵順序的第 Pi … Pi+P−1 個像素。
- **通道之間是耦合的：** 各通道的 handshake 雖然分開，但因為 join，一個通道最多只能比最慢的通道多跑約 10 個像素（8 字輸出 FIFO、正在掃描的像素、正在累積的像素），之後它的 `TREADY` 會一直是低。某個通道停止送資料，所有通道都會停。
- **暫存器：** AXI-Lite 寫入廣播到所有通道，讀取用 `ARADDR[8+]` 選通道。
- **驗證（`make verilator_flash formal_flash`）：** 每個情境資料切成各通道，並逐通道跑黃金模型。P = 1、2、4、8 都有跑，其中部分執行讓每個通道各自有隨機空隙與輸出停頓。結果：612/612 次執行，665,832 個深度字與 2,578,080 個除錯直方圖字，0 不符。把各通道依光柵順序交錯回去，與整張影像的單像素黃金模型比對，也是 0 不符。P = 3 沒有模擬（沒有任何情境的每張畫面寬度都是 3 的倍數，`mk/flash.mk` 也只建 P = 1、2、4、8）。
- **突變測試：** 非等價的 glue 突變 8/8 全被抓到，其中 6 個是資料不符。另外兩個突變（TUSER 或 TLAST 通道互換）在欄交錯串流下不改變任何輸出位元，因為各通道的 SOF 與行尾像素落在同一個 beat。這是測試資料的缺口，兩者都由形式驗證駁回。
- **形式驗證：** glue 的性質（join、各通道順序、P 寬輸出保持、通道對應、讀取通道選擇）在 P = 3、4 以 k-induction **無界**證明，通道抽象成 `dtof_top` 已證明的串流規則；「各通道 AXI-Lite handshake 一致」在這個抽象下是依構造成立。兩個真實通道經過 join 的逐通道 framing 只做**有界**檢查：62 步內只到得了第一個 P 寬 beat（第 58 步），所以 TLAST 只檢查到 TLAST = 0 的情況。
- **EBR 預算（`reports/ppa_flash.md`、`docs/img/flash_ebr_budget.png`）：** 每通道用 3 個 18 Kbit 區塊（2 個 1024 × 16 直方圖 bank，加上 256 × 25 的 Coates ROM）。
  - ECP5（實測）：DP16KD 恰為 3P。85F Fmax 在 P = 1／2／4／8 時為 91.2／90.8／82.2／61.1 MHz（P = 1、2、4 取自最後一次無塵室執行；Fmax 在不同 P&R 執行間會變動，先前一次為 97.3／85.4／74.0）；P = 8 未達 75 MHz，只因 P&R 使用 `--timing-allow-fail` 才完成繞線。P = 4 也放得進 25F，28 個乘法器全部用完。P = 8 來自 `make pnr_flash_max`，不在 `make all` 內。
  - 只看資源數量，85F 可容納 P ≤ 22（乘法器，每通道 7 個）或 P ≤ 69（EBR）；這不是繞線結果。P = 16 已完成擺放（51,272 COMB），但繞線 71 分鐘後仍未完成，因此不宣稱放得下。
  - **xc7z020（估算，未執行）：** 每通道 3 個 RAMB18 = 1.5 個 RAMB36，BRAM 允許 P ≤ 93（共 140 個 RAMB36）。DSP 方面，每通道最多需要 7 個 DSP48E1（DSP48E1 為 25 × 18，可能更少），所以 DSP 的上限是 P ≥ 31（共 220 個）。LUT 未估算。
- **像素速率：** 每個影像像素的時脈數在 P = 1／2／4／8 時為 1032／518／261／133（種子 0 的 bulk 執行），約為 1/P。像素速率並非線性成長，因為 Fmax 隨 P 下降：以各 P 的 85F Fmax 計算，由 0.088 提升到 0.459 Mpx/s，P = 8 時為 5.19 倍而非 8 倍。

## 執行

```bash
./run_all.sh          # = make clean && make all；v1.4 無塵室實測 4 核心 88 分 45 秒（reports/cleanroom_run_all.log）
make lint data golden_selftest cocotb verilator formal pnr quality summary   # 個別步驟
```

沒有縮短的（fast）模式；想快速做部分檢查時可只跑個別步驟，例如
`make versions lint data golden_selftest cocotb verilator_regress formal_hist`。

工具（版本記錄於 `reports/versions.txt`）：
- Yosys 0.33、Icarus Verilog 12.0、Verilator 5.020、nextpnr-ecp5/ice40 0.6（Trellis／IceStorm）、z3 4.8.12。
- SymbiYosys：第一次使用時由 `make` 從 GitHub（YosysHQ/sby，`yosys-0.33` 分支）clone 並安裝到 `tools/`，因此第一次執行需要網路。
- Python 3 venv（`make venv`，同樣需要網路）：numpy、scipy、matplotlib、pyyaml、imageio、cocotb 2.1.0、cocotb-test。無塵室執行使用 Python 3.13、numpy 2.5.5、scipy 1.18.1；其他套件版本未固定。

## 與既有作品的差異

> **相較於我其他作品集專案：**
> - **Sobel HLS** 是在 frame buffer 上做無狀態的 3×3 模板運算，以 HLS 撰寫。本引擎是每時脈 1 事件的有狀態讀-改-寫資料路徑，正確性取決於一張危障表，並且是手寫 RTL 加上形式證明。
> - **rtl-portfolio** 收錄的是個別的經典模組（FIFO、UART…）。本專案是一條端到端的感測器管線，從物理光子模型一路做到深度影像，並以統計量（MAE、離群率、CRLB）而不只是波形來評估。
> - **pcb-aoi** 是在一般影像上的視覺檢測應用。本專案處理的是影像出現「之前」的稀疏光子事件，影像是從直方圖中*浮現*的。
>
> **相較於文獻：** 演算法本身是教科書等級（直方圖 + 匹配濾波 + 拋物線峰值；Coates 堆疊校正作為浮點基準）。本專案的貢獻是一個開放、逐位元一致、經形式檢查、以開源工具鏈完成的 RTL 實作，並以 Cramér–Rao 下界與已發表的估計器量測品質。不宣稱任何演算法上的新穎性。

## 參考文獻

- P. B. Coates, "The correction for photon 'pile-up' in the measurement of radiative lifetimes," *J. Phys. E: Sci. Instrum.* 1, 878 (1968)。堆疊校正，作為浮點基準。
- F. Gutierrez-Barragan et al.，壓縮式單光子 3D 相機／壓縮直方圖（延伸項目中傅立葉域直方圖壓縮的來源）。
- arXiv:2209.11772、arXiv:2509.19192、arXiv:2602.10837：相關的 SPAD／dToF 處理研究，依專案說明列出。因離線無法查證標題，僅以編號引用。

## 限制（誠實列出）

- **只有模擬光子：** SPAD／TDC 模型在 `sim/photons.py`，包含 Poisson 訊號與背景、first-photon 堆疊、高斯 IRF。沒有真實感測器資料，也沒有 TDC 非線性、串擾或後脈衝。
- **從未在實體硬體上執行：** 位元流已產生，但從未燒錄到板子上，也沒有接過感測器。P&R 包裝以 LFSR 產生輸入，Fmax 與面積是 P&R 的估計值。
- **Vivado／Vitis 腳本未執行：** `vivado/` 下的所有內容（含 HLS 專案）從未執行；快閃陣列一節的 xc7z020 數字是解析估算。
- **ECP5 100 MHz 未達成：** 最終一次的最佳種子為 96.7 MHz；75 MHz 門檻有餘裕通過。
- **背景估計是取整的下限：** `PC >> L` 依規格是精確的，但光子數少於 B 的像素其值為 0，因此背景由主機端的 `T_DET` 吸收（`docs/design-decisions.md` §5）。單看 ambient 2 時內點 MAE 為 0.35 bin（堆疊造成的偏斜）；門檻是對全部 ambient 計算。
- **4 bins/clk 與 top-2 建置較大：** `BPC_P=4` + top-2 在 ECP5-85F 需要 8,513 COMB、18 MULT18（無塵室執行 90.5 MHz）；1 bin/clk 的 top-2 加 Coates 只到 74.7 MHz，未達 75 MHz（`reports/ppa_top2.md`）。這些建置都放不進 UP5K；4 bins/clk 不支援 Coates。輸出 framing 只有有界證明（46／80 步），預設建置的等價性只在 LOG2B_P = 4 證明。
- **快閃陣列模式就是 P 份引擎：** 暫存器、計數器與輸出 FIFO 每個通道各有一份，Fmax 隨 P 下降（P = 4 時 82 MHz、P = 8 時 61 MHz，後者低於 75 MHz）。各通道的像素數必須相同，且某個通道停住時，約 10 個像素後所有通道都會停（join）。真實通道的逐通道 framing 只做有界檢查（只到第一個輸出 beat），P = 3 沒有模擬，xc7z020 的數字是估算。
- **傅立葉模式是記憶體與精度的取捨，在此不是改進：** 直方圖記憶體仍然存在，所以在一次處理一個像素的引擎中它只增加面積；節省的記憶體要在多像素陣列中才有意義。完整的傅立葉解碼只由模擬驗證；兩個選用單元同時存在時，framing 只有有界檢查。
- **堆疊校正為選用，低 SBR 時雜訊較大：** RTL 版 Coates 可消除偏差（λs ≤ 4），但在低 SBR 時離群率上升（例如平面牆在 λs = 0.01 時 15.5 % → 21.6 %）。其數值正確性由模擬檢查，不是形式驗證。含此單元時 UP5K 用到 85 % LC 與 8/8 DSP；歷次 Fmax 為 26.0–29.3 MHz（門檻 24 MHz）。
- **形式驗證的規模有限：** 在 B = 16、CNT_W = 4 下進行（另在 B_P = 32 下讓 L 每像素自由變化）；abc pdr 未收斂，無界證明由 k-induction 完成。串流證明把資料值切開（cutpoint），資料正確性由逐位元模擬涵蓋，不是形式驗證。
- **距離換算：** 以 c = 3.0e8 m/s、MM_PER_BIN = 9600 計算。實際部署應設為 9593（暫存器即可，不需改 RTL）。
- **與私人工作無關：** 本專案是無塵室作品集專案，不使用任何論文或雇主工作的程式碼、資料或術語。

## 授權

MIT，見 [LICENSE](LICENSE)。建置時使用的第三方工具與套件（本儲存庫未內含任何第三方程式碼）列於 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
