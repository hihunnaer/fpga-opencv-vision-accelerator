# Census-SGM 雙目視覺引擎 v2.0

[English](README.md) · [介面與暫存器](docs/spec.md) · [驗證狀態](STATUS.md) · [第三方資源](THIRD_PARTY_NOTICES.md)

這個 SystemVerilog 核心接收兩路 8 位元灰階影像，輸出每個像素的視差。
使用 `sgm_top` 處理已校正影像，或使用 `stereo_top` 先經過雙線性校正，再進行 5×5 Census 與四路徑 SGM。
預設每拍處理一對像素，搜尋 64 個視差值。硬體依照軟體事先提供的相機映射表進行校正。

[重現與驗證](#重現與驗證)列出完整指令。執行 `make verify-reports` 可離線核對隨附報告及 RTL 指紋。
原始 v2.0 的[驗收紀錄](reports/summary.json)為 53/53 項通過，包含下列模擬與 ECP5 佈局繞線結果。未執行實板測試。

## 已校正影像的結果

bad-2 和 bad-4 分別為視差誤差超過 2 和 4 像素的比例，越低越好。所有演算法使用相同遮罩，無效視差算錯。

| Middlebury 2014 Motorcycle (741x500), finite GT & x >= 64, invalid counted bad | bad-2 | bad-4 |
|---|---:|---:|
| **本 RTL**（census 5x5, 4 paths, D=64, P1=4, P2=24） | **10.30 %** | 8.11 % |
| 本 RTL + 3x3 median | **9.61 %** | 7.72 % |
| OpenCV StereoSGBM (blockSize 5, P1 200, P2 800) | 10.49 % | 9.16 % |
| OpenCV StereoBM (15) | 20.34 % | 19.24 % |
| Census WTA（無聚合） | 45.82 % | 40.70 % |
| **右相機 gamma 0.5：本 RTL / SGBM** | **10.48 % / 39.21 %** | |

| ECP5 LFE5U-85F-6 (D=64, PATHS=4) | LUT4 | CCU2C | FF | DP16KD | DSP | post-route Fmax | 741x500 |
|---|---:|---:|---:|---:|---:|---:|---:|
| Yosys 0.33 + nextpnr-ecp5 0.6, 3 seeds | 19,819 | 7,584 | 8,580 | 71 | 0 | median 25.17 MHz (20 MHz gate met on all 3 seeds) | 67.5 fps |

## v2.0：從未校正的相機影像到視差圖

真實的雙目相機一定要先做校正（rectification）。`rtl/stereo_top.sv` 在 SGM 引擎前加上串流式校正硬體，輸入就是
**有畸變、沒對齊的原始影像對**。

| bad-2（Motorcycle，D=64）[reports/rectify_quality.md](reports/rectify_quality.md) | 不校正 | **RTL 校正** | 原始已校正 |
|---|---:|---:|---:|
| 有真值且 x >= 64 | 93.88 % | **12.05 %** | 10.30 % |
| 同上，且兩台原始相機都拍得到 | 93.89 % | **11.26 %** | 10.34 % |
| 原始影像對先做最佳的單一平移 (dx, dy)，對真實原始位移評分 | 64.32 % | | |

- **位元精確**：golden 與 `cv2.remap`（固定 OpenCV 5.1.0）26 張影像、三種 map 共 1,120 萬像素 0 mismatch；RTL 直接
  和 `cv2.remap` 比，123 張隨機影格加 4 張完整 Motorcycle，0 mismatch；原始影像到視差的整條管線也是 0 mismatch。
- **Map 壓縮**：每 16x16 像素存一個格點（1/32 px），硬體內雙線性還原。15.6 Mbit 變成 51 kbit，對 OpenCV 原始 map 的
  最大誤差 1/32 px（目標 1/8 px）。
- **Line buffer**：每台相機 32 行，依行列奇偶分 4 個 bank，一拍讀出 4 個鄰點。行數條件 N >= U + Dn + 1（12 + 15 + 1）。
  EBR：2 x (16 + 4) = 40，與合成結果一致（71 + 40 = 111）。
- **不會卡死**：ROWS_UP 設錯只會讀到 0 並設 sticky 位元，串流照常前進。
- **驗證**：20/20 植入 bug 抓到；9 種 framing 錯誤後下一張影格 bit-exact；960 張隨機破壞、換尺寸、中途 reset 的影格 0 mismatch。

| ECP5-85F-6, 佈局繞線後 [reports/ppa.md](reports/ppa.md) | LUT4 | FF | DP16KD | MULT18 | Fmax，3 seed (MHz) | 目標達成 |
|---|---:|---:|---:|---:|---:|---|
| v1.x 引擎，II=1 | 19,819 | 8,580 | 71 | 0 | 24.90 / 25.17 / 25.64 | 20 MHz: 3/3 |
| **v2.0 校正 + 引擎，II=1** | 21,208 | 10,784 | **111** | 14 | 24.29 / 24.32 / 25.03 | **20 MHz: 3/3** |
| v2.0 搭配 II=2 引擎 | 19,645 | 18,065 | 111 | 14 | 49.64 / 53.30 / 54.73 | 50 MHz: **2/3** |
| 只有校正前端 | 2,127 | 2,281 | 40 | 14 | 78.24 (1 seed) | - |

20 MHz gate 的執行都沒有加 `--timing-allow-fail`。以中位數 24.32 MHz 計，原始影像到視差整條管線在 741x500 為 **63.4 fps**
（每張 383,358 拍，實測）。校正前端不是瓶頸，critical path 仍在 SGM 的水平 recurrence。搭配 II=2 引擎時，三個 seed 有一個
差 0.36 MHz 沒到 50 MHz，所以那裡的 50 MHz 只列為目標，不算通過的 gate。

原始影像對是合成的：把 Motorcycle 反向套上畸變與每軸最多 0.6 度的旋轉（平均行偏移 9.4 px），所以真值已知。推導見
[docs/design-decisions.md §11](docs/design-decisions.md)。

## 主要設計取捨

- **每個時脈 64 個視差 x 4 條路徑。**
- **一個 loop-carried recurrence，其 Fmax 限制有實際量測並做了消融實驗（ablation）。** PATHS=4 vs PATHS=3 是一個合成
  參數。
- **390 位元寬的列記憶體。** 由 66 個明確實例化的 simple-dual-port EBR bank 組成，並以一條經過證明的
  寫入延遲規則處理讀寫衝突（read/write hazard）。
- **位元寬度有形式化證明支撐。** L <= 63 與 S <= 252（8 位元）以 abc pdr 證明。

## 架構

```text
s_axis {right,left} gray, TUSER=SOF, TLAST=EOL (WIDTH 16..1024)
 -> frame_guard      sticky framing errors, resync at SOF; virtual-raster tick generator (global clock enable)
 -> census5x5 x 2    1024x32 packed line buffer + 5x5 window, edge replicate without bubbles -> 24-bit codes
 -> cost_unit        right-code delay line (D x 24 b); 64 x popcount(cL ^ cR(x-d)); C = 24 for x < d
 -> sgm_core
      path_h  (H)    single-cycle loop: L,L+P1,m regs -> min/add/compare -> 64-input min tree -> regs  <- Fmax
      path_diag x 3  TL / T / TR: previous-row word {m, L[63:0]} = 390 b in 22 x (1024x18) SDP banks each,
                     read at x+dx one tick early, written with delay L_w = 2 (rule 2 <= L_w <= MIN_W-2)
      S = sum (8 b)  -> argmin tree, 6 levels, registered every 2, lowest d on ties
 -> median3x3        cv2.medianBlur semantics, 2-stage exchange network (optional, MEDIAN_EN)
 -> INVALIDATE_LEFT  x < D -> 0xFF
 -> 2-entry skid     m_axis TDATA[7:0], identical framing; m_axis_tready never reaches the clock enable
```

AXI4-Lite 暫存器：WIDTH、HEIGHT、P1、P2（為符合 6 位元上界而限制在 <= 39）、D（唯讀）、MEDIAN_EN、
INVALIDATE_LEFT、CTRL、STATUS（W1C sticky errors）、FRAMES、CYCLES、VERSION。完整規格：
[docs/spec.md](docs/spec.md)。設計取捨：[docs/design-decisions.md](docs/design-decisions.md)。

## 結果

### 品質：所有方法使用相同的 mask [reports/quality.md](reports/quality.md)

| 方法 | bad-1 % | bad-2 % | bad-4 % | RMS（僅自身有效像素） | 自身有效像素上的 bad-2 | invalid % |
|---|---:|---:|---:|---:|---:|---:|
| RTL census-SGM 4-path | 14.79 | **10.30** | 8.11 | 6.07 | 10.30 | 0.00 |
| RTL + 3x3 median | 12.77 | **9.61** | 7.72 | 5.73 | 9.61 | 0.00 |
| 3-path 變體（無 H loop，golden） | 16.60 | 11.78 | 9.30 | 6.42 | 11.78 | 0.00 |
| Census 5x5 WTA | 50.92 | 45.82 | 40.70 | 15.82 | 45.82 | 0.00 |
| OpenCV StereoBM (15) | 22.09 | 20.34 | 19.24 | 4.85 | 6.90 | 14.43 |
| OpenCV StereoSGBM (5, 200, 800) | 12.64 | 10.49 | 9.16 | 5.01 | 7.29 | 3.45 |

SGBM 將 mask 中 3.45 % 的像素標記為 invalid，本表將這些像素計為 bad。若只看 SGBM 保留的像素，
其 bad-2 為 7.29 %。兩個數字都有列出，而各項 gate（在任何 RTL 之前就已凍結，[reports/quality_gates.json](reports/quality_gates.json)）
使用的是相同的 mask。

### 輻射度（radiometric）強健性：只對右相機施加失真 [reports/radiometric.md](reports/radiometric.md)

| bad-2 % | 無 | +40 offset | gain 0.6 | gamma 0.5 | vignetting 1 -> 0.55 |
|---|---:|---:|---:|---:|---:|
| **RTL census-SGM** | 10.30 | **10.86** | **10.62** | **10.48** | **10.53** |
| OpenCV StereoSGBM | 10.49 | 27.39 | 17.47 | 39.21 | 14.46 |
| 與未失真相比 RTL 像素不變的比例 | 100 % | 98.2 % | 88.5 % | 93.4 % | 92.4 % |

Census 只比較視窗內亮度的相對順序。因此兩台相機之間任何單調的亮度變化都會讓大部分 code 保持不變，
而 SGBM 的絕對差值成本則會看到完整的變化。

### PPA 與 Fmax 消融實驗 [reports/ppa.md](reports/ppa.md)

| 組態 | LUT4 | DP16KD | Fmax (post-route, -6) | bad-2 |
|---|---:|---:|---:|---:|
| D=64, PATHS=4 | 19,819 | 71 | 25.17 MHz，3 個 seed 的中位數（最大 25.64） | 10.30 % |
| D=64, PATHS=3（無水平 loop） | 16,102 | 71 | 32.46 MHz | 11.78 % |
| D=32, PATHS=4 | 10,760 | 38 | 28.81 MHz | 63.40 %（GT 最大達 60 px） |

![pareto](docs/img/pareto.png)

在 Fmax 中位數下，本引擎在 741x500 可處理 67.5 fps，在 640x480 可處理 81.4 fps；影格之間
背對背（back to back）執行，僅需 3 列的 drain。71 個 DP16KD 的組成是 3 條路徑 x 22 個 bank + 4 個 census + 1 個 median。
bank 數量是由頻寬決定，而非容量：每個像素要讀取 1,170 位元、寫入 1,170 位元的路徑狀態。
[reports/ppa.md](reports/ppa.md) 中另附有以 yowasp `synth_xilinx` 對 xc7z020 所做的估計。Vivado 流程已寫成腳本，但
**尚未執行（NOT RUN）**；見下文。

## 延伸功能（stretch，合成參數，與擴充後的 golden 逐位元一致）

- **II=2 模式：50 MHz 達成**。每像素 2 拍；各迴圈中只依賴上一拍已穩定值的運算（C+P2、min(L, L(d±1)+P1)+C、
  m+P2、EBR 讀出的鄰居 min）移到 off cycle，census/median 的 row select 改為對暫存常數的相等比較。
  **3/3 seed 在 `--freq 50`、不加 `--timing-allow-fail` 下通過：57.86 / 52.60 / 51.59 MHz**。吞吐量 26.30
  Mpixel/s，比 II=1 的 25.17 高 4.5 %（LUT4、EBR 相同，FF +7.3k）。要真正 2 倍需 2-row interleave，未做
  （docs/design-decisions.md §9）。
- **census 7x7 / D=128 / folded（stretch 5）**：`CENSUS_R=3` 為 7x7（48 bit，cost = popcount>>1，所有寬度不變）；
  Motorcycle bad-2 10.14 %（5x5 為 10.30 %），24,948 LUT4、24.72 MHz。D=128 已建置並驗證（32 張隨機 + Motorcycle，
  0 mismatch）；x≥128 bad-2 9.98 %（7x7 為 9.75 %）。D=128 四路徑在 LFE5U-85F 放不下（99 % logic），三路徑
  可放（76 %，31.05 MHz）。LFE5U-25F 的 folded P=16 版本**只做估算、未實作**：約 15-17k slice、W=640 時約
  46/56 EBR、35-45 MHz → 9-11 Mpixel/s（docs/design-decisions.md §10，[reports/stretch5_quality.md](reports/stretch5_quality.md)）。
- **LR 一致性 + uniqueness**：右視角以對角累加器串流算出，不需第二條 SGM。LR thr 1：有效像素 bad-2 5.63 %
  （7.3 % 標為無效）；加 uniqueness 10：4.98 %。[reports/stretch_quality.md](reports/stretch_quality.md)
- **Q4 sub-pixel**：拋物線內插，16 bit 輸出。bad-0.5 從 31.95 % 降到 23.73 %（加 median 18.62 %）。
- 全開 build：23,690 LUT4、72 DP16KD、10 MULT18、22.27 MHz。
- **更多真實影像對（stretch 4）**：opencv_extra 內 8 組 Middlebury 2001/2003（`make extra` 下載，不進 repo）。
  RTL 24 張影格與 golden 0 mismatch。

| pair | size | GT>63 % | RTL==golden | RTL bad-2 all | RTL+median | SGBM all / valid (inv %) | RTL gamma | SGBM gamma all / valid |
|---|---|---:|---|---:|---:|---:|---:|---:|
| barn2 | 430x381 | 0.0 | 0 mismatch | 3.14 | 2.35 | 3.77 / 2.48 (1.32) | 3.22 | 25.7 / 11.86 |
| bull | 433x381 | 0.0 | 0 mismatch | 1.62 | 1.13 | 1.77 / 1.71 (0.06) | 1.64 | 15.46 / 6.95 |
| cones | 450x375 | 0.0 | 0 mismatch | 5.9 | 5.44 | 7.83 / 5.84 (2.12) | 5.92 | 40.5 / 23.81 |
| poster | 435x383 | 0.0 | 0 mismatch | 3.83 | 2.81 | 3.91 / 2.37 (1.58) | 3.99 | 21.08 / 11.17 |
| sawtooth | 434x380 | 0.0 | 0 mismatch | 3.17 | 2.85 | 3.79 / 2.7 (1.13) | 3.19 | 23.15 / 12.06 |
| teddy | 450x375 | 0.0 | 0 mismatch | 9.44 | 8.79 | 11.1 / 8.91 (2.41) | 9.7 | 43.2 / 28.74 |
| tsukuba | 384x288 | 0.0 | 0 mismatch | 7.82 | 6.67 | 6.57 / 5.33 (1.3) | 7.86 | 53.94 / 37.0 |
| venus | 434x383 | 0.0 | 0 mismatch | 3.17 | 1.91 | 1.93 / 1.41 (0.52) | 3.23 | 26.27 / 13.24 |
| **mean** | | | | **4.76** | 3.99 | 5.08 / 3.84 | 4.84 | 31.16 / 18.1 |

乾淨影像上 RTL 與 SGBM 相當（無效算錯時平均 4.76 vs 5.08 %，但 SGBM 在自己的有效像素上較好）；右相機
gamma 0.5 時 SGBM 平均惡化 26 點，RTL 只差 0.08 點。[reports/extra_pairs.md](reports/extra_pairs.md)

## 驗證

| 檢查項目 | 結果 |
|---|---|
| Golden（向量化 NumPy）vs 獨立的 Python-int 迴圈實作，50 張隨機影格，隨機 P1/P2 | 0 mismatches，10,270 px raw + invalidated [reports/golden_check.json](reports/golden_check.json) |
| 灰階公式 vs `cv2.cvtColor` / median vs `cv2.medianBlur` | 0 / 0 mismatches（2,000,000 種顏色） |
| RTL == golden，D=16：104 張 16x8 .. 96x64 的隨機影格加上 1024 寬影格，隨機 P1/P2，含 0/0 與 63/39 | 0 mismatches [reports/sim/random_d16.json](reports/sim/random_d16.json) |
| RTL == golden，D=64：完整 Motorcycle（median 關/開、4 種輻射度變體，背對背執行） | 0 mismatches [reports/sim/motorcycle_d64.json](reports/sim/motorcycle_d64.json) |
| RTL == golden，D=64：12 張 320x240 與 640x480 的程序生成影格 | 0 mismatches [reports/sim/procedural_d64.json](reports/sim/procedural_d64.json) |
| TVALID 間隙 / TREADY profile | 8 組帶 seed 的 profile，30-100 % duty，隨機與突發（bursty），每次執行都套用 |
| 列緩衝 shadow model（每次 TL/T/TR 讀取都回傳第 y-1 列資料，無同週期衝突） | 46,376,722 次讀取中 0 violations（全部回歸） |
| 邊角情境：PATHS=3（D=16 隨機 + D=64 完整 Motorcycle）、D=64 下 D > WIDTH 與 H = 1..11、幀中途寫暫存器 | 0 mismatch [reports/sim/corners.json](reports/sim/corners.json) |
| Framing 錯誤：提早出現 SOF、短列、長列、SOF 之前即有資料、第一個像素同時帶 SOF+TLAST、連續兩張錯誤影格 | 10 個案例：sticky bit 被設定、W1C 可清除、下一張影格 bit-exact [reports/sim/errors_d16.json](reports/sim/errors_d16.json) |
| 在 Icarus 上的 cocotb 單元觀測點：census、cost、各路徑 L、S、WTA、median、輸出 | 5 個測試，0 mismatches，檢查了 427 個 WTA 平手情況的最小索引規則 [reports/cocotb.json](reports/cocotb.json) |
| Formal（SymbiYosys, Yosys 0.33） | 23/23 required proofs OK: bit-width bounds L <= 63 (abc pdr, D=4/8; diagonal step also D=64) and S <= 252; WTA lowest-index miter D=8 (z3 BMC depth 12 + k-induction); AXI4-Stream properties incl. a data-integrity scoreboard by k-induction on the full design; 5/5 negative controls (one per proof family) fail as expected [reports/formal.json](reports/formal.json) |
| verilator -Wall（D=16/32/64, PATHS=3/4）、yosys check、無 latch | clean [reports/lint.txt](reports/lint.txt) |
| Verilator line coverage（RTL） | 98.59 % [reports/coverage/](reports/coverage/) |
| Functional bins | WTA 平手、x < d、P1/P2 極值、WIDTH 16 與 1024、8 種 back-pressure profile 全部命中 |
| Mutation test：植入 RTL bug，regression 必須失敗 | 抓到 38/38 [reports/mutation.json](reports/mutation.json) |

開發過程中發現的 bug，以及各由哪一項檢查抓到，記錄於 [docs/bug_log.md](docs/bug_log.md)。

## 使用限制

- **預設 build 不開 LR check。** 沒開時被遮蔽的像素會得到錯誤視差（前景邊緣左側條紋）；LRU=1 build 可修正，
  代價 +3.9k LUT4、Fmax 22.3 MHz。
- **P1/P2 是在 Motorcycle 上調整的**，這是離線可用的唯一一組真實影像對。敏感度很小（P1/P2 從 2/16 到 8/39，
  結果為 10.2-10.8 %）。合成場景作為保留測試集（held out），而在這些乾淨的場景上 OpenCV SGBM 較佳
  （平均 bad-2 2.6 % vs 4.9 %，[reports/quality.md](reports/quality.md)）；RTL 的優勢在於強健性，而非峰值準確度。
- **ECP5 像素率偏低。** 單週期的水平 recurrence 將 II=1 build 限制在 25.17 MHz（-6 元件；741x500 67.5 fps、
  640x480 81.4 fps）。II=2 在 3/3 seed 達 50 MHz，但每拍像素減半，只到 26.3 Mpixel/s（+4.5 %）。真正 2 倍需要
  2-row interleave，尚未實作。
- sub-pixel 只在 SUBPIX=1 build。真實影像共 9 組，全來自 Middlebury 且尺寸小，沒有戶外或車用資料。
- **v2.0 的原始影像對是合成的**（對已校正影像套用已知相機模型），沒有接過真實相機；相機標定（求 K、D、R、P）屬於
  軟體，不在這個 repo 內。
- 校正單元要等自己的 drain（741x500 影格的 3.5 %）結束才收下一張影格。
- **預設 map 記憶體每台相機 2,048 個格點**：夠 1024x480，不夠 1024x768（要用 NA = 12 建置；超過時 STATUS[6] 會舉旗）。
- xc7z020 的數字是 Yosys 估計值。Vivado 尚未執行過（見下文）。

## 重現與驗證

在此核心的目錄執行下列指令。快速測試需要 Python 3.12 或 3.13、GNU Make、g++、Verilator 5.020 和 Yosys 0.33。
相關版本見[工具清單](reports/versions.txt)。

```bash
make verify-reports
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
make smoke
```

`make smoke` 在暫存目錄執行兩個參考模型、檢查變異測試的目標、跑過 lint，再用 Verilator 驗證
104 張 SGM 影格、58 張校正影格與一組暫存器操作。它會保留隨附報告。

在全新的 Ubuntu 24.04 工作目錄重建完整結果。安裝腳本需要網路與安裝系統套件的權限。
完整流程會改寫本機報告，並用 scikit-image 提供的立體影像在本機產生圖表。

```bash
./scripts/setup.sh
make all
```

`make all PNR=reuse` 會先核對已封存的 P&R 結果與 RTL 指紋，省去重新佈局繞線的步驟。
`make extra` 另外下載八組 Middlebury 影像。外部資料、點雲和原圖衍生圖表只供本機使用。
`make dist` 僅從 Git 的 HEAD 匯出本核心已提交的檔案。

[Vivado 腳本](scripts/vivado/impl_xc7z020.tcl)可用於 xc7z020clg400-1 的 50 和 75 MHz 實作，**尚未執行**。

## 參考文獻

- R. Zabih, J. Woodfill, "Non-parametric local transforms for computing visual correspondence", ECCV 1994.
- H. Hirschmuller, "Stereo processing by semiglobal matching and mutual information", IEEE TPAMI 30(2), 2008.
- D. Scharstein et al., "High-resolution stereo datasets with subpixel-accurate ground truth", GCPR 2014.
  Motorcycle 影像對隨 scikit-image 一併提供。
- FP-Stereo（FPGA 上的 HLS 立體視覺，GitHub）與 Thesis_SGM_FPGA（GitHub）：本 RTL 用以對照的 HLS 先前研究。
- MathWorks Vision HDL Toolbox, "Stereo Disparity Using Semi-Global Block Matching"（HDL 參考設計）。
- AMD Vitis Vision Library，stereo block matching / SGBM 函式。
- NVIDIA VPI, Stereo Disparity Estimator（以 SGM 為基礎）。
- OpenCV `StereoSGBM` / `StereoBM` 作為比較基準。

致謝：未包含任何第三方 RTL。工具鏈：Yosys、nextpnr、Project Trellis、Verilator、Icarus、
cocotb、SymbiYosys。

授權：MIT（見 [LICENSE](LICENSE)）。
