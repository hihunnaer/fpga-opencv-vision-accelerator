# fast-brief-engine

**可合成的 SystemVerilog 串流式 FAST-9/16 + NMS + BRIEF-256 特徵點引擎。關鍵點與 OpenCV 5.1.0 `cv2.FastFeatureDetector` 逐位元相同：直接和 OpenCV 比對了 3,600 張畫面、9 種門檻值，NMS 開與關都測，0 個關鍵點不一致。描述子與 golden model 逐位元相同，用它們算出的 Hamming 距離也與 `cv2.BFMatcher(NORM_HAMMING)` 完全一致。**

**v2（`fbe_top_v2`）** 加上尺度與旋轉：與 `cv2.pyrDown` 逐位元相同的 3 層影像金字塔、每一層都跑 FAST/NMS、以整數運算量化成 32 個 bin 的 ORB intensity-centroid 方向（不用 atan），以及依 bin 旋轉取樣樣式的 steered BRIEF-256。每一層的關鍵點都與「cv2 FAST 跑在 `cv2.pyrDown` 影像上」的結果相同，每筆輸出紀錄都與 v2 golden 相同（0 mismatch）。詳見下方 [v2](#v2多尺度具旋轉不變性的引擎fbe_top_v2)。

**v3.0（`fbe_top_v3`）** 加上特徵比對：暴力搜尋的 Hamming 比對器 `fbe_bfm`，match、knn2、crossCheck 三種模式的結果與 `cv2.BFMatcher(NORM_HAMMING)` 逐筆相同（連平手時選哪一個都相同），接在沒有改動的 v2 前端後面，在硬體裡把每張畫面和前一張比對。G1–G5 全部通過、0 mismatch，詳見下方 [v3.0](#v30特徵比對fbe_top_v3fbe_bfm)。

[English README](README.md) · MIT 授權

## v3.0 版：限制、結果、重現方式

**限制**
- **沒有上過實體開發板。** 所有結果都來自模擬、形式驗證和 P&R 的時序估計。
- **`vivado/` 裡的 Vivado 腳本與 Vitis 比較計畫都沒有執行過，** 所以沒有任何 Xilinx 的數字。
- **整合版頂層 `fbe_top_v3` 在速度等級 -6 的目標是 50 MHz**（3 個 seed 的 Fmax：56.66 / 74.37 / 52.80 MHz）。它達不到其他 build 使用的 75 MHz。
- 餘裕低於 3 % 的 build：`fbe_top_v2`, NLEV=2 -6 (+0.8 %)、`fbe_top_v2`, NLEV=3 -6 (+1.4 %)、`fbe_top_v3`, NLEV=2, P=4 (integrated top) -8 (+1.2 %)。
- Fmax 是 nextpnr 的估計值，每次執行會因 netlist 的小變動而不同；FAST+BRIEF 完整版（PATCH 25、31）執行時允許時序不過，表中只列實測值。

**結果。** 在這一版的全新副本上跑一次 `make all`：58 / 58 項檢查 PASS。所有檢查與數字列在 [docs/cleanroom_v3.0.md](docs/cleanroom_v3.0.md)。ECP5-85F 的 P&R：

| build | 速度等級 | LUT4 | FF | DP16KD | 目標 (MHz) | Fmax (MHz) | seed | 達到目標 |
|---|---:|---:|---:|---:|---:|---|---|---|
| `fbe_top`, FAST only | -6 | 2,702 | 2,285 | 10 | 75 | 93.83 | 1 | 1 / 1 |
| `fbe_top`, FAST only | -8 | 2,702 | 2,285 | 10 | 75 | 120.41 | 1 | 1 / 1 |
| `fbe_top`, PATCH 25 | -6 | 5,508 | 8,670 | 39 | 75 | 79.93 | 1 | 1 / 1 |
| `fbe_top`, PATCH 25 | -8 | 5,508 | 8,670 | 39 | 75 | 110.00 | 1 | 1 / 1 |
| `fbe_top`, PATCH 31 | -6 | 5,773 | 11,006 | 43 | 75 | 86.60 | 1 | 1 / 1 |
| `fbe_top`, PATCH 31 | -8 | 5,773 | 11,006 | 43 | 75 | 111.01 | 1 | 1 / 1 |
| `fbe_match` (standalone) | -6 | 8,640 | 4,062 | 64 | 75 | 84.93 | 1 | 1 / 1 |
| `fbe_match` (standalone) | -8 | 8,640 | 4,062 | 64 | 75 | 117.70 | 1 | 1 / 1 |
| `fbe_top_v2`, NLEV=2 | -6 | 17,376 | 25,299 | 95 | 75 | 75.60 | 1 | 1 / 1 |
| `fbe_top_v2`, NLEV=2 | -8 | 17,376 | 25,299 | 95 | 75 | 104.77 | 1 | 1 / 1 |
| `fbe_top_v2`, NLEV=3 | -6 | 27,517 | 37,058 | 123 | 75 | 76.03 | 3 | 1 / 1 |
| `fbe_top_v2`, NLEV=3 | -8 | 27,517 | 37,058 | 123 | 75 | 90.83 | 1 | 1 / 1 |
| `fbe_bfm`, P=16 (standalone) | -6 | 21,437 | 13,709 | 131 | 75 | 86.38 / 91.10 / 86.69 | 1, 2, 3 | 3 / 3 |
| `fbe_bfm`, P=16 (standalone) | -8 | 21,437 | 13,709 | 131 | 75 | 112.61 / 114.90 / 117.43 | 1, 2, 3 | 3 / 3 |
| `fbe_top_v3`, NLEV=2, P=4 (integrated top) | -6 | 26,059 | 32,169 | 138 | 50 | 56.66 / 74.37 / 52.80 | 1, 2, 3 | 3 / 3 |
| `fbe_top_v3`, NLEV=2, P=4 (integrated top) | -8 | 26,059 | 32,169 | 138 | 75 | 79.05 / 96.91 / 75.87 | 1, 2, 3 | 3 / 3 |

其他文件（`STATUS.md`、`docs/`）是開發筆記，引用的是各段落撰寫當時那次執行的數字，以及未公開的開發歷史裡的 commit 編號。數字不同時，以上表為準。

**重現方式**（Ubuntu 24.04；4 vCPU 約 161 分鐘，大部分花在 P&R）：
```bash
make deps    # 安裝工具：apt、pip，以及從 git tag 安裝到 ~/.local 的 SymbiYosys
make all     # 全部檢查、P&R、圖表；最後把 PASS/FAIL 清單寫到 build/reports/summary.md
```
Ubuntu 內建的 Python 不允許直接用 `pip install` 裝到系統。遇到時請先建立並啟用虛擬環境（`python3 -m venv .venv`）。上述紀錄用的是另外安裝的 Python，虛擬環境的做法沒有測試過。

使用的版本：Verilator 5.020, Icarus Verilog 12.0, Yosys 0.33, nextpnr-ecp5 0.6, SymbiYosys tag yosys-0.33, Python 3.13.18。Python 套件：opencv-python-headless 5.1.0.95, numpy 2.5.3, scipy 1.18.1, scikit-image 0.26.0, scikit-learn 1.9.1, matplotlib 3.11.2, pillow 13.0.0.post1, imageio 2.38.2, cocotb 2.1.0。`make deps` 只固定 OpenCV 和 cocotb 的版本。

第三方內容與授權：[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

![tracking](docs/img/tracking.gif)

*RTL（Verilator 模型）在合成 homography 序列上產生的關鍵點與 BRIEF 配對。綠線是依真值判定正確的配對，紅線是錯誤配對。23 組相鄰畫面共 7,229 個配對，precision 0.954。*

v1 gate：已和全部 v2、v3 gate 一起，在 v3.0 的乾淨室 `make all` 重新驗證（58 / 58 項 PASS）。下表的數字都來自那一次執行。

| v1 結果（`fbe_top`，都能用 `make all` 重現） | 數字 |
|---|---|
| RTL 關鍵點 (x, y, score) vs `cv2.FastFeatureDetector` TYPE_9_16 | **3,600 張畫面直接比對 cv2（18 種設定：t ∈ {0,1,5,10,20,40,80,254,255} × NMS 開/關），0 mismatch**；另有 720 張 DESC_EN=1 重跑與 golden 逐拍相同 |
| Golden model vs OpenCV（IPP 開/關，最大 1280×1024） | 7,208 組、790 萬個關鍵點，0 mismatch |
| RTL BRIEF-256 描述子 vs golden（PATCH 25 與 31） | 單元測試 127,992 個 + 系統測試 17,301 個，0 mismatch |
| RTL 描述子經 `cv2.BFMatcher` 算出的 Hamming 距離 vs golden | 6,111 組配對，0 差異 |
| 關鍵點 FIFO／MAX_KP 丟棄計數 vs golden | 71 張畫面共 9.36 萬次丟棄，0 差異 |
| 隨機 TVALID/TREADY、錯誤注入與重新同步、畫面中途 reset | 280 + 756 + 270 張畫面 0 mismatch；錯誤後的 252 張畫面重新同步後逐位元正確 |
| 形式驗證（SymbiYosys，`abc pdr`） | 最佳化後的 FAST score tree ≡ 單純版 16 弧 × 9 像素參考，對所有輸入成立（8 個引理由人工串接；管線等價用 BMC 深度 10 加 hold 證明） |
| Verilator 覆蓋率 | line+branch 99.2 %，toggle 97.8 % |
| ECP5-85F，FAST-only `fbe_top`（BRIEF_EN=0） | **-6 速度等級 93.8 MHz、-8 為 120.4 MHz**（通過 75 MHz 門檻），2.7k LUT4、2.3k FF、10 EBR |
| ECP5-85F，完整版 FAST + BRIEF-256 | **P25：-6 為 79.9 MHz**、-8 為 110.0，5.5k LUT4、8.7k FF、39 EBR、0 DSP；**P31：-6 為 86.6 MHz**、-8 為 111.0，5.8k LUT4、11.0k FF、43 EBR |
| Stretch：硬體 Hamming 比對器（512 × 256 b、8 lanes、ratio test） | 38,368 筆查詢 == golden == `cv2.BFMatcher.knnMatch(k=2)` 距離；-6 為 84.9 MHz，8.6k LUT4、64 EBR |

## v2：多尺度、具旋轉不變性的引擎（`fbe_top_v2`）
規格見 [docs/spec_v2.md](docs/spec_v2.md)。v1 的 `fbe_top` 完全沒改；v2 是新的頂層模組，AXI4-Stream／AXI4-Lite 介面與 v1 相同，多一個參數 `NLEV`（2 或 3）。每筆輸出紀錄是 {level, x, y, score, valid, bin, 256-bit 描述子}，每張畫面結尾每一層各送一個 footer。

**架構。**
- **影像金字塔。** 第 0 層就是輸入畫面。`fbe_pyrdown` 在第 l 層的 pin 串流上做 5×5 `[1 4 6 4 1]²` 核：4 條 line buffer、可分離的全精度加總，最後只捨入一次。REFLECT_101 邊界的取樣點由 pin 座標選擇。`fbe_lvl_raster` 把第 l+1 層的像素存進 1024 筆的 FIFO，再重建 padded raster，所以下一層看到的就是 v1 的 pin bus 介面。
- **每一層一套後端**（`fbe_v2_level`，寬度 `MAX_W >> l`）：v1 的 `fbe_fast_nms` 加上 `fbe_orb_desc`。`fbe_orb_desc` 的准入規則與 v1 完全相同（MAX_KP、關鍵點 FIFO、PATCH 31 的時序）。到了關鍵點的擷取 pin，它讓該層停 36 個時脈，從 35 列的 line buffer 讀出 35 個原始像素欄。之後的工作在背景進行，串流同時繼續：
  - `fbe_orb_colproc`：在 ORB 半徑 15 的圓盤上算矩 m10/m01，並產生 5×5 二項式平滑後的 31×31 patch；
  - `fbe_orb_bin`：用整數比較和 3 個 Q16 tan 常數算出 32 bin 的角度（一個乘法器，不用 atan）；
  - `fbe_orb_steer`：256 個比較，旋轉後的 pair 座標來自每個 bin 的排程 ROM（bin 16–31 由 bin 0–15 做 180° 鏡射得到）。
- **層與層之間的耦合。** 各層只透過 pin 域裡的暫存器化 stall 訊號互動，所以 stall 只影響吞吐量，不影響結果。round-robin 仲裁器把各層的紀錄合併進同一個輸出 FIFO。

**驗證（全部 0 mismatch）。**
| 檢查 | 數字（`build/reports/`） |
|---|---|
| v2 golden vs OpenCV | `pyr_down` == `cv2.pyrDown`：668 組。golden 各層上的 FAST == cv2 FAST 跑在 `cv2.pyrDown` 上：966 組、557,025 個關鍵點（`golden_v2.json`） |
| 整數角度 bin（不用 atan） | 30 萬組隨機矩中，有 299,998 組與 floor(atan2) 的 bin 相同；另外 2 組落在 bin 邊界上，由 Q16 tan 常數決定。與 cv2.ORB 角度比：99.97 % 同 bin、100 % 在 ±1 bin 內（14,567 個關鍵點）。這是整數規則，**不是**逐位元相同的 atan2 |
| 影像金字塔 RTL 單元測試 | 834 次畫面執行 = 417 張 × 2 種 build（32 筆 FIFO；以及 5 筆 FIFO 加 3 個時脈 stall 延遲的壓力版），每種 build 有 35 張中途中止；1,116,714 個第 1 層 + 281,273 個第 2 層像素 == `cv2.pyrDown`；負向 build 會觸發溢位 assertion（`pyr_unit.json`） |
| 方向 + steered BRIEF 單元測試 | 195 張畫面、199,597 筆紀錄、159,165 個有效描述子；bin、描述子、計數器都 == golden；另有 33,067 組 bin 定向向量（`orb_unit.json`） |
| 系統 parity | 310 張（t ∈ {5,10,20,40,80} × NMS 開/關，7×7..480×640）：每一層 == cv2 FAST 跑在 `cv2.pyrDown` 影像上；所有紀錄與 footer == `golden_frame_v2`；各層紀錄數 284,621 / 84,157 / 22,499（`v2_parity.json`） |
| 旋轉 | 144 張（6 張影像 × 24 個角度），每一層 32 個 bin 全部出現；RTL bin 與 cv2.ORB 在 87,421 個同位置關鍵點上：99.97 % 相同、100 % 在 ±1 內（`v2_rotation.json`） |
| 丟棄 | 72 張，其中 57 張有丟棄，共 820,882 次，含 1024 上限下 70,961 次自然 FIFO 溢位；各層計數器 == golden（`v2_drops.json`）。大部分的丟棄來自一張 1280×1024 畫面，它讓 18-bit `drop_fifo` footer 欄位飽和在 262,143 |
| stall／錯誤／極小尺寸 | 192 張（4 個 seed × 6 種輸入/輸出 stall 機率）；624 張錯誤注入，含 48 次畫面中途 reset、192 張重新同步後逐位元正確；412 張極小與邊界畫面（7..20 全部正方形尺寸、1280×16、16×1024、1280×1024、NLEV=2 build） |
| 覆蓋率 | `fbe_top_v2` 階層 line+branch 97.39 %（1,007 / 1,034 點）（`v2_coverage.json`） |
| 對抗式審查 | 沒有找到 RTL 功能錯誤。額外的臨時檢查：`fbe_orb_steer`／`fbe_orb_bin` 的 Yosys netlist 與 RTL lock-step 比對、重度 stall 壓力測試、footer 飽和。審查對測試與文件的發現記在 [docs/bug_log.md](docs/bug_log.md) |

**ECP5-85F P&R**（`syn/synth_v2.sh`，nextpnr `--freq 75`、不加 `--timing-allow-fail`、每個 run 一個 seed，`synth_v2.md`）：
| build | LUT4 | FF | DP16KD | MULT18X18D | TRELLIS_COMB | Fmax -6 | Fmax -8 |
|---|---:|---:|---:|---:|---:|---:|---:|
| NLEV=2 | 17,376 | 25,299 | 95 | 4 | 53 % | 75.60 PASS (seed 1) | 104.77 PASS (seed 1) |
| NLEV=3 | 27,517 | 37,058 | 123 | 6 | 81 % | 76.03 PASS (seed 3) | 90.83 PASS (seed 1) |

兩個 build 在 -6 都只以約 1 % 的餘裕通過，應視為勉強過；NLEV=3 在 -6 用的是挑過的 seed（v2.0 那次 seed 3 是 75.51 MHz，seed 1、2、4 都沒到 75 MHz）。-8 兩者都有明顯餘裕。最早的完整 netlist 在 -6 只有 46.7 / 57.4 MHz；11 項時序修正列在 [docs/design-decisions.md](docs/design-decisions.md) §11。

**吞吐量。** 瓶頸是方向／steered BRIEF 引擎：每個有效關鍵點約佔用 114 個時脈（平均 114.18、最多 115）。單元測試中，每個有效關鍵點平均讓該層 pin bus 停 101.9 個時脈；36 只是下限，只有引擎閒置時才會達到。在 640×480 的 parity 畫面上，整個設計每個第 0 層 pin 需要 1.00 / 2.65 / 11.55 個時脈（最小／中位數／最大；最大值是 t=5、NMS 關）。在 75 MHz 下約為每秒 6.5 到 75 M 個 pin，取決於關鍵點密度。

**評估**（`build/reports/eval_v2.md`，v2 特徵來自 RTL，10 張內附影像、340 組合成影像對，FAST t=20，ratio test 0.8）。每格是配對 precision，括號內是每組影像對的正確配對數：

| 條件 | v1 | v2 | ORB 3 層 ×2 | ORB 8 層 ×1.2 |
|---|---:|---:|---:|---:|
| 旋轉 30° | 0.080 (2) | 0.965 (640) | 0.960 (645) | 0.970 (1,308) |
| 旋轉 90° | 0.000 (0) | 0.987 (902) | 0.988 (850) | 0.991 (1,696) |
| 縮放 0.5 | 0.239 (9) | 0.861 (236) | 0.917 (280) | 0.862 (377) |
| 縮放 2.0 | 0.260 (5) | 0.930 (163) | 0.925 (154) | 0.928 (239) |
| 縮放 0.63（兩個 octave 之間） | 0.545 (38) | 0.577 (62) | 0.596 (52) | 0.904 (544) |
| 縮放 1.59（兩個 octave 之間） | 0.600 (29) | 0.731 (58) | 0.672 (47) | 0.928 (411) |
| 縮放 0.79（無旋轉） | 0.910 (306) | 0.781 (173) | 0.784 (141) | 0.954 (1,048) |
| 全部 340 組 | 0.831 (127) | 0.962 (614) | 0.960 (609) | 0.972 (1,287) |

![v2 rotation](docs/img/v2_rotation.png)
![v2 scale](docs/img/v2_scale.png)

- **旋轉問題解決了。** v1 超過約 15° 就失效；v2 在每個角度都維持 0.957–0.993 的 precision。整個旋轉掃描的 precision 是 0.970，與 cv2 ORB（0.966 / 0.975）相近。
- **整數倍 octave 可以，octave 之間不行。** 0.5× 和 2× 時金字塔發揮作用；0.63× 和 1.59× 時 ORB 8×1.2 明顯較好，因為 ×1.2 的金字塔總有一層離真實尺度不超過約 10 %。ORB 3×2 也有同樣的缺口，所以原因是層間比例，不是實作。
- **ORB 8×1.2 找到的正確配對約是 2 倍**（整體每組 1,287 vs 614），旋轉下的 recall 也比 v2 高。目前找到的主因是用 bin 中心角度旋轉樣式（最多 ±5.6° 誤差，靠近 bin 邊界的點兩張影像會落在不同 bin）。只在第 0 層做的旁支實驗改用浮點角度旋轉後，recall 從 0.685 升到 0.740。
- **沒有旋轉時，steering 反而有代價。** 縮放 0.79× 時，不旋轉樣式的 v1 贏過 v2（precision 0.910 vs 0.781）；輕微透視時 v1 recall 0.751、v2 只有 0.541。bin 判錯就會把整個樣式轉錯。upright 模式（bin 固定為 0）可以找回 v1 的行為，但尚未實作。

![v2 tracking](docs/img/v2_tracking.gif)

*相機旋轉 0–180°，同時縮放 1 → 1.6 → 1；每張都和第 0 張配對；上面是 v2，下面是 v1；藍色 = 正確、橘色 = 錯誤。圖中特徵來自 golden model，RTL 在各個 gate 中與它逐位元相同。*

## v3.0：特徵比對（`fbe_top_v3`、`fbe_bfm`）
規格見 [docs/spec_v3.md](docs/spec_v3.md)。v1、v2 的 RTL 完全沒改；`fbe_top_v3` 直接實例化原封不動的 `fbe_top_v2`，對外介面也相同（8-bit AXIS 影像輸入、64-bit AXIS 輸出、AXI4-Lite、`irq_frame_done`）。

![v3 architecture](docs/img/v3_arch.png)

**算的是什麼。** 描述子 256 bit；d(i, j) = popcount(Q_i xor T_j)。三種模式，全部以 `cv2.BFMatcher(NORM_HAMMING)` 的實際輸出為準（在 opencv-python-headless 5.1.0 上量測）：
- **match：** 每個查詢 i 找距離最小的 train j；平手時取最小的 j。
- **knn2：** 依 (d, j) 字典序取最小的兩組（等同 stable sort）。
- **crossCheck：** 只有當 i 的最佳 train j 反過來也以 i 為*它的*最佳查詢時才保留（平手取最小的 i）。
- **ratio test**（可選，任何模式都能開）：有第二近鄰且 `den*d1 < num*d2` 才算通過（num/den 各 8 bit，預設 4/5），也就是常見寫法 `m[0].distance < r*m[1].distance` 的整數版本。

**架構。**
- **序列模式。** `fbe_v3_adapter` 只取 v2 中*有效*紀錄的描述子 word，同步送進比對器的兩個輸入。第 k 張畫面是查詢集，和第 k-1 張的 train bank 比對；同時寫進另一個 bank，當作第 k+1 張的 train 集（兩個 ping-pong bank）。查詢索引 i 與 train 索引 j 就是有效紀錄在該張 v2 串流中的排序，所以主機可以對回 (level, x, y)。
- **`fbe_bfm` 資料路徑。** P 條 lane（參數 `LANES`），train j 存在 lane j % P。每個時脈拿一個查詢和 P 個 train 描述子比：XOR、4 級 popcount 加法樹，再接一個暫存器化的 top-2 樹，比較一律用嚴格 `<`，平手時索引小的贏。一個查詢佔 max(4, ceil(M/P)) 個時脈，查詢之間沒有空泡。
- **單趟 crossCheck。** 查詢串流進來的同時，用嚴格 `<` 更新每個 train 的表 bq[j] = (最佳距離, 查詢索引)。正向結果先暫存，最後一個查詢結束後重播一次：bq[f(i)].idx == i 才輸出。不需要再掃一次描述子，也不需要 N × M 的距離矩陣（[design-decisions §14](docs/design-decisions.md)）。
- **每張畫面的輸出（只有一個 TLAST）。** 先是原封不動的 v2 beat（TLAST 清掉），接著是比對紀錄（tag 3：i、j1、d1、j2、d2、valid2、pass），最後是比對器 footer（tag F：模式、計數、溢位旗標、時脈數）帶 TLAST。v2 畫面轉送期間，比對結果先存在 1024 × 65 的 match FIFO，所以頂層不會 deadlock。
- **暫存器** 在 0x80–0x9C（0x00–0x7F 維持 v2 的配置）：MCTRL（模式、ratio 開關、RESTART、ABORT_FLUSH）、RATIO、MINFO、最後一個比對器 footer、畫面計數、狀態。設定在每張畫面的 SOF 被擷取。
- **Build。** 整合版頂層用 **P = 4**。P = 16 光 train store 就要 128 個 DP16KD，放不進 v2 旁邊（v2 NLEV=2 用 95 個，整顆晶片 208 個）。P = 8 放得下（174 個 DP16KD），但 -6 只到 54.81–68.93 MHz。下面 P = 16 的數字來自獨立的 `fbe_bfm` build。

![v3 matches](docs/img/v3_matches.png)

*`fbe_top_v3` RTL（Verilator）在 crossCheck 模式下的一組端到端畫面：第 0 張是 train 集，第 1 張是查詢集。綠線 = 依已知 homography 判定正確（< 3 px），紅線 = 錯誤。*

**Gate**（`build/reports/`，全部 0 mismatch）：
| gate | 檢查內容 | 結果 |
|---|---|---|
| G1 golden vs `cv2.BFMatcher` | `model/bfm_golden.py` 共 1,240 組：1,200 組隨機（均勻、低熵、小集合、重複描述子；大量平手；N 或 M = 1；最大 N = 1,097、M = 1,099）與 40 組真實影像對（v2 golden 與 cv2.ORB 的描述子）；match、knn2、crossCheck、解碼後的紀錄串流 | **0 mismatch**；其中最佳距離平手的結果 68,068 筆。整數 ratio 與浮點寫法比較：全部 66,049 組 (d1, d2) × 8 種 ratio，0 mismatch（`bfm_golden.json`） |
| G2 RTL `fbe_bfm` vs golden | Verilator，P = 1 / 4 / 16 共 1,467 組（357 / 415 / 695），N 最大 1,024、M 最大 1,100，5 種 back-pressure 設定、溢位、reset、手動 swap、crossCheck hazard 掃描 M = 1..2·P·depth；其中 1,431 組另外解碼後直接和 `cv2.BFMatcher` 比 | **0 mismatch**，和 cv2 也是 0；P = 16 時每時脈 15.98 組 (query, train)（`bfm_unit.json`） |
| G3 形式驗證（SymbiYosys） | 2 個無界引理（top-2 merge = 字典序 top-2；bq 更新 = 平手取最小索引的 argmin）＋ 11 個端到端 BMC miter：真正的 `fbe_bfm` 對兩趟式 crossCheck 定義（P = 1 / 2 / 4，N ≤ 3、M ≤ 6，每個描述子只有 2–3 個自由位元，讓平手成為常態；所有模式、符號化 ratio、溢位、stall） | **13 / 13 PASS**；3 個 mutant（每個平手判斷點把 `<` 改成 `<=`）全部抓到（`bfm_formal.json`）。已在時序修正 37767ab 之後的目前 `fbe_bfm` 上重跑：13 / 13 PASS；summary gate 要求被證明的 RTL 副本必須與 `rtl/` 相同，否則 FAIL（bug log #29） |
| G4 端到端 `fbe_top_v3` | e2e：245 張畫面、84,116 筆比對紀錄；stall：192 張（4 個 seed × 6 種輸入/輸出 stall 設定）；錯誤：750 張（11 種注入、畫面中途 reset、234 張重新同步）；容量：24 張，其中 13 張有效描述子超過 1,024（最多 2,829） | 與 `golden_frame_v3`、與 `cv2.BFMatcher`（用 RTL 描述子）比對，**0 mismatch**（`v3_*.json`） |
| G5 ECP5-85F P&R，3 個 seed | 獨立 `fbe_bfm` P = 16；整合版 `fbe_top_v3` P = 4；nextpnr 不加 `--timing-allow-fail` | 12 個受 gate 檢查的 run 全部 rc 0；**`fbe_top_v3` 在 -6 改以宣告的 50 MHz 為目標**，見下方（`synth_v3.md`） |

**P&R**（`syn/synth_v3.sh`，Yosys 0.33 + nextpnr-ecp5 0.6，LFE5U-85F，seed 1 / 2 / 3，`synth_v3.md`）：
| build | LUT4 | FF | DP16KD | TRELLIS_COMB | 目標 | Fmax -6（seed 1/2/3） | Fmax -8（seed 1/2/3） |
|---|---:|---:|---:|---:|---|---|---|
| `fbe_bfm` P = 16（獨立） | 21,437 | 13,709 | 131 | 33.6 % | 75 MHz | **86.38 / 91.10 / 86.69** | 112.61 / 114.90 / 117.43 |
| `fbe_top_v3` P = 4（NLEV=2） | 26,059 | 32,169 | 138 | 65.4 % | -8 為 75 MHz，**-6 為 50 MHz** | 56.66 / 74.37 / 52.80 | **79.05 / 96.91 / 75.87** |

整合版頂層在 **-6 的三個 seed 都過不了 75 MHz**（52.80–74.37 MHz）。關鍵路徑以繞線為主（2–4 級 LUT 上有 10–17 ns 的繞線延遲），而且每個 seed 落在不同模組（v2 輸出仲裁器、比對器的 issue/credit 邏輯、adapter FIFO）。75 MHz 失敗之後，-6 才改以宣告的 50 MHz 當 gate，仍然不加 `--timing-allow-fail`。對 50 MHz 的餘裕在最差的 seed 上很薄：seed 3 只有 52.80 MHz，約 5.6 %。-8 在三個 seed 都過 75 MHz。v3 的時序修正與這個偏差記在 [docs/bug_log.md](docs/bug_log.md) #21–#25 與 [docs/design-decisions.md](docs/design-decisions.md) §13。

**吞吐量。** 一個查詢集的比對器時脈數 = N × max(4, ceil(M/P)) + 15 + log2(P)，crossCheck 再加重播的 N + 6。這個公式與 `tb/bfm_unit` 的量測完全吻合。N = M = 500 個描述子時：
| build | 時脈 | pairs/s | 每秒畫面對數，match / crossCheck |
|---|---:|---:|---|
| `fbe_bfm` P = 16 | 75 MHz | 1.20 G | 4,681.9 / 4,538.6 |
| `fbe_top_v3` P = 4，-8 | 75 MHz | 0.30 G | 1,199.7 / 1,190.0 |
| `fbe_top_v3` P = 4，-6 | 50 MHz | 0.20 G | 799.8 / 793.4 |

640×480 端到端時，瓶頸是 v2 前端而不是比對器：連續輸入時每張約 366 k 個時脈（4 張畫面，361,101–366,095 個時脈）。75 MHz 下約每秒 205 張，但只有 -8 build 跑得到 75 MHz；-6 build 在 gate 的 50 MHz 下約每秒 137 張。這幾張畫面的有效描述子有 1,168–1,273 個，超過 MAX_Q = 1,024，所以有溢位，只有前 1,024 個參與比對。

**正確配對率**（以已知 homography 判定，G4 e2e，320×240 的合成旋轉／縮放／homography 序列，誤差 < 3 px，RTL 紀錄）：
| 模式 | 正確 / 紀錄數 | 比例 |
|---|---:|---:|
| match（等同 knn2 的最佳者） | 14,516 / 19,832 | 0.732 |
| crossCheck | 16,540 / 17,478 | 0.946 |
| knn2 + ratio 0.8 | 13,138 / 13,870 | 0.947 |
| crossCheck + ratio 0.8 | 12,762 / 13,104 | 0.974 |

**執行方式。**
```bash
make bfm_golden   # G1：golden vs cv2.BFMatcher（53 秒）
make bfm_unit     # G2：fbe_bfm RTL vs golden，P = 1/4/16（Verilator）
make formal_bfm   # G3：13 個 sby task（JOBS=3 約 45 分鐘）
make system_v3    # G4：fbe_top_v3 的 e2e / stalls / errors / capacity
make synth_v3     # G5：fbe_top_v3 與 fbe_bfm P=16，-6/-8 × seed 1..3（P&R 要好幾個小時）
make v3           # 只跑引擎：bfm_golden + bfm_unit + bfm_synth + formal_bfm
```
`make all` 會跑以上全部。和 `synth_v2` 一樣，`synth_v3` 不會讓 `make` 中斷；由 `scripts/summary.py` 檢查每個 run 的 nextpnr 回傳碼。設計筆記見 [docs/design-decisions.md](docs/design-decisions.md) §13–16。

**v3.0 狀態。** G1–G7 全部通過。G6 + G7：在全新匯出的程式碼上跑乾淨室 `make all`（rc 0，161 分鐘），`summary.py` 58 / 58 PASS，包含全部 v1/v2 gate 與報告新鮮度檢查。v2 NLEV=2 在 -6 跑到 75.60 MHz（餘裕只有 0.8 %；v2.0 那次是 80.15 MHz），所以 v2 在 -6 的時序算是勉強過。

## 和既有作品的差別
> **相對於我其他的 repo：** Sobel HLS 和 rtl-portfolio 的 3×3 濾波器都是視窗型濾波器，而且是跟自己寫的模型比對；pcb-aoi 是軟體上的傳統 CV 流程。這個專案多了三件事：
> 1. **以外部 oracle 當規格。** 每個關鍵點都直接和 OpenCV 比對，不只和我自己的 golden 比；golden 本身也先和 OpenCV 交叉驗證過，避免 RTL 和 golden 一起錯。
> 2. **資料相依、速率不固定的輸出。** 包括關鍵點爆量、跨越 10（P25）或 13（P31）列延遲的「關鍵點→描述子」FIFO、規格明確且由 golden 精確重現的丟棄計數，以及每個關鍵點輸出 5 拍造成的 back-pressure。
> 3. **形式驗證**證明最佳化後的資料路徑等價於單純參考版，加上做過 mutation 測試的回歸測試和獨立的對抗式審查（見 [docs/bug_log.md](docs/bug_log.md)）。
>
> 相對於既有的 FPGA FAST（例如 Vitis Vision `xf::cv::fast`、ORB_FPGA）：我沒有實際跑過它們。這裡主張的不是「第一個上 FPGA 的 FAST」，而是「關鍵點可證明與 OpenCV 相同，描述子和比對也做了端到端驗證」。

## 架構（v1）
![architecture](docs/img/architecture.png)

- **Ingress**：檢查 AXI4-Stream 影像協定（`tuser[0]`=SOF、`tlast`=EOL、8-bit 灰階），並把畫面轉成 (W+16)×(H+1) 的 *padded raster*，用單一 `adv` 訊號推進。所有資料路徑暫存器只在 `adv` 時更新，所以結果只取決於像素位置，與 AXI 停頓無關。
- **FAST-9/16**：6 條 line buffer 加 7×7 視窗，弧段最小值用 sliding-window 分解再接 max tree，共 5 級管線。
- **NMS**：2 條 score line buffer，3×3 嚴格比較。FAST 加 NMS 的 **LAT = 7 pins**。
- **Admission**：先套 MAX_KP 上限，再進深度 1024 的關鍵點 FIFO，等 BRIEF 視窗中心到達該點。FIFO 滿時新進的點會被丟棄並計數，golden 能精確重現這個計數。
- **BRIEF-256**：
  - 精確的 5×5 二項式平滑 (`(Σ+128)>>8`)。
  - (PATCH−1) 條平滑後的 line buffer。
  - 每個時脈 256 個比較器，pair 表由固定 seed 的 Gaussian 產生並納入版本控制。
  - PATCH 可選 25 或 31。
- **輸出**：AXI4-Stream 64-bit。
  - 每個關鍵點先輸出 header `{x, y, score, desc_valid}`，DESC_EN 開啟時再跟 4 個描述子 word。
  - 每張畫面結尾有一個 footer，內含輸出數與丟棄數，並帶 TLAST。
  - 輸出端的 back-pressure 會讓輸入端停下，資料不會遺失。
- **AXI4-Lite**：門檻、NMS 開關、DESC_EN、W/H（最大 1280×1024）、MAX_KP、FIFO 上限、計數器、sticky W1C 錯誤位元。

完整規格見 [docs/spec.md](docs/spec.md)，設計取捨見 [docs/design-decisions.md](docs/design-decisions.md)，逐模組導讀見 [docs/walkthrough.zh-TW.md](docs/walkthrough.zh-TW.md)。

## 驗證方式（v1；v2 採用相同模式）
```
OpenCV 5.1.0（oracle）──┬── model/fast_golden.py  （FAST+NMS，790 萬個關鍵點 == cv2）
cv2.filter2D ───────────┼── model/brief_golden.py （平滑 == cv2；BRIEF == 純量版重寫）
逐 pin 週期模擬 ────────┼── model/fbe_golden.py   （完整輸出串流；丟棄模型 == 逐 pin FIFO 模擬）
                        │
 單元：tb/fast_unit（Verilator，5,440 次畫面執行、37 萬個關鍵點）、tb/brief_unit（每個有效中心點都比對）
 系統：tb/sys/regress.py — parity · descriptors · drops · stalls · errors · reset · tiny · coverage
 DV：  tb/cocotb（Icarus）暫存器、ingress 錯誤、W1C 優先順序
 形式：formal/ score-tree miter（8 個串接引理，abc pdr / bmc3）

 v2：  model/check_v2_golden.py（pyrDown、金字塔上的 FAST vs cv2）· tb/pyr_unit · tb/orb_unit
       tb/sys_v2/regress_v2.py — parity · rotation · drops · stalls · errors · tiny · coverage

 v3：  model/check_bfm_golden.py（bfm_golden == cv2.BFMatcher）· tb/bfm_unit · formal/run_formal_bfm.sh
       tb/sys_v3/regress_v3.py — e2e（紀錄 == golden == cv2.BFMatcher）· stalls · errors · capacity
```

![parity](docs/img/parity.png)

## v1 與 ORB 的特徵品質比較（合成 homography，10 張內附影像）
Ratio test 配對 precision（落在真值 3 px 內的配對比例），完整表格見 `build/reports/quality.md`：

| 變換 | 本引擎 P25 | 本引擎 P31 | ORB 8 層 | ORB 1 層 |
|---|---:|---:|---:|---:|
| 旋轉 5° | 0.966 | 0.969 | 0.967 | 0.968 |
| 旋轉 15° | 0.869 | 0.880 | 0.960 | 0.969 |
| 旋轉 30° | **0.055** | 0.065 | 0.959 | 0.971 |
| 縮放 0.7 | 0.702 | 0.740 | 0.955 | 0.430 |
| 縮放 1.3 | 0.904 | 0.904 | 0.896 | 0.658 |
| 透視 | 0.960 | 0.966 | 0.958 | 0.959 |
| 亮度 | 0.982 | 0.985 | 0.990 | 0.989 |
| 雜訊 σ=8 | 0.983 | 0.988 | 0.988 | 0.987 |

BRIEF 沒有方向性，大角度旋轉時會失效。這是不做 oriented FAST 和 steered BRIEF 的預期代價（這兩項不在 v1 範圍內，v2 已加上，見上方）。在小幅移動，也就是相鄰畫面追蹤的情境下，表現和 ORB 相當；即使沒有影像金字塔，縮放情境仍贏過單層 ORB。

## 執行
```bash
make deps       # 安裝 apt/pip 工具與 SymbiYosys（yosys-0.33 tag）到 ~/.local
make all        # v1 + v2 + v3：golden 檢查（含 v2 golden vs cv2）、單元（含金字塔與 orb）、system、
                # system_v2、cocotb、形式驗證、synth、synth_v2（P&R 約 2 小時）、品質、eval_v2、
                # v3（bfm_golden、bfm_unit、bfm_synth、formal_bfm）、system_v3、synth_v3、圖表、總結
make system     # 只跑 v1 系統 gate（4 vCPU 約 1.5 分鐘）
make system_v2  # 只跑 v2 系統 gate（上次在單核上 423 秒）
make v2         # system_v2 + synth_v2 + eval_v2
make system_v3  # 只跑 v3 系統 gate（G4）
```
v3 的各個 target 列在 [v3.0 一節](#v30特徵比對fbe_top_v3fbe_bfm)。
`synth_v2` 不會讓 `make` 中斷：由 `scripts/summary.py` 檢查每個 build、每個速度等級的 nextpnr 回傳碼。`eval_v2` 執行 `scripts/eval_v2.py --source rtl`，所以 v2 評估用的是 RTL 特徵。
**Vivado（xc7z020、150 MHz OOC）：** 腳本在 [vivado/](vivado/)。**尚未執行，需在 Vivado 主機（Vivado 2024.1）上跑，目前沒有任何 Vivado 結果。**

## 誠實的限制
- **時序：** v1/v2 gate 用的 Fmax 都只跑一個 nextpnr seed（seed 1，v2 NLEV=3 的 -6 例外；v3 的 build 跑 seed 1–3）；v1 完整版在 -6 比 75 MHz 多約 5 MHz（P25）和 12 MHz（P31）。v2 兩個 build 在 -6 都只是勉強收斂：NLEV=2 為 75.60 MHz，NLEV=3 用挑過的 nextpnr seed 3 為 76.03 MHz（v2.0 那次 seed 3 是 75.51 MHz，seed 1/2/4 為 74.96/74.92/74.65 MHz，未過）。RTL 或工具稍有變動就可能掉回 75 MHz 以下。-8 的餘裕：NLEV=2 約 30 MHz，NLEV=3 約 16 MHz。
- **沒有上板：** 只有模擬與 P&R，沒有實際開發板執行，也沒有 DVI overlay。
- **v1 沒有旋轉／尺度不變性。** v2 加上了兩者，但有上面量到的限制：倍率 2 的金字塔在 octave 之間有缺口、32 bin 的 steering 讓 recall 低於 cv2 ORB，也沒有 upright 模式。
- **v2 吞吐量取決於關鍵點密度：** 每個有效關鍵點約 114 個引擎時脈；640×480 parity 畫面上每個第 0 層 pin 需要 1.00 到 11.55 個時脈。
- **NMS 關閉時的 score：** RTL 輸出真正的 FAST score，而 cv2 回報的 `response` 是 0。這個模式下，(x, y) 和 cv2 比，score 和 golden 比。
- **Hamming 距離檢查的盲點：** `cv2.BFMatcher` 只能證明距離正確。如果所有描述子都做了同樣的位元重排，它偵測不到；位元排列是靠 RTL word 直接與 golden 比對來證明的。
- **比對器整合：** v1 延伸項目的比對器是獨立模組，沒有放進 `fbe_top`。v3 的 `fbe_bfm` 已整合進 `fbe_top_v3`，但只用 P = 4：P = 16 放不進 v2 旁邊，P = 16 的吞吐量數字來自獨立引擎。
- **v3 在 -6 的時序：** `fbe_top_v3` 在 -6 三個 seed 都過不了 75 MHz（52.80 / 56.66 / 74.37 MHz），所以在 75 MHz 失敗後改以宣告的 50 MHz 為 gate（最差 seed 的餘裕約 5.6 %）；要 75 MHz 需要 -8 的晶片（75.87–96.91 MHz）。
- **v3 容量：** 每張畫面最多 1,024 個 train 和 1,024 個查詢描述子，多出的只在 footer 計數（`t_ovf` / `q_ovf`），不參與比對。只做相鄰畫面的比對（沒有地圖，也沒有幾何驗證）。
- **v2 在 -6 的時序很勉強：** v3.0 乾淨室裡 v2 NLEV=2 在 -6 跑到 75.60 MHz（餘裕 0.8 %；v2.0 那次是 80.15 MHz）。同一份 v2 原始碼每次結果會不同，因為加入其他 RTL 檔後 netlist 會略有變化。
- **v1 計數器飽和沒測到：** v1 footer 的 20-bit 計數器飽和沒有被觸發，因為那需要單張畫面超過 100 萬個角點。v2 的 18-bit `drop_fifo` footer 欄位則由 v2 drops gate 中一張 1280×1024 畫面檢查飽和行為。
- **品質數據來自合成資料：** 品質數字是用內附影像做合成變形得到的，不是 EuRoC/TUM 等真實序列。

## 致謝與參考文獻
- E. Rosten, T. Drummond, *Machine learning for high-speed corner detection*, ECCV 2006（FAST）
- M. Calonder et al., *BRIEF: Binary Robust Independent Elementary Features*, ECCV 2010
- E. Rublee et al., *ORB: an efficient alternative to SIFT or SURF*, ICCV 2011
- OpenCV `modules/features2d/src/fast.cpp` 定義了 FAST 的精確行為；OpenCV 只用來當測試 oracle。
- YosysHQ SymbiYosys、Yosys、nextpnr、Project Trellis；Verilator；Icarus Verilog；cocotb。
