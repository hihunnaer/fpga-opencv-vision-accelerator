# aruco-exact

**串流式 ArUco 標記偵測 FPGA 前端：候選四邊形與 OpenCV 5.1.0 逐位元相同——RTL + 小型 CPU driver 輸出的
ID、float32 角點、rejected candidates，和 `cv2.aruco.ArucoDetector().detectMarkers()` 完全一樣。**

![demo](docs/img/demo.gif)
*24 張移動標記序列經過 Verilator RTL 模型（`make demo`）：輸入 · adaptive threshold · RTL 候選四邊形 · driver 結果——
每張都檢查與 `detectMarkers` 相同（24/24）。*

![pipeline](docs/img/pipeline.png)
*Verilator 模擬的 RTL 輸出：輸入 → adaptive threshold → 邊界追蹤輪廓 → RTL 候選四邊形（藍/橘/紫 = 視窗 3/13/23）→
driver 結果（綠），與 OpenCV 逐位元相同。*

| 關卡 | 比對內容 | 結果 |
|------|----------|------|
| G1 golden vs OpenCV | adaptiveThreshold 520 張 / 2,570 萬像素 · findContours 600 張 / 111k 輪廓 · TRUCO 多 strip 188 張 × {2,3,4,8} · approxPolyDP 1.7–3.7 萬次 · fp64 39.5 萬次 · **520 個完整場景 vs detectMarkers**（1,363 個 ID、5,295 個 rejected） | **0 mismatch** |
| G2 RTL 端到端 | 320×240 120 張 × 6 seeds，輸入輸出隨機 back-pressure，畫面中途亂寫 CSR | **720/720 張 beat 完全相同，720/720 張 RTL+driver == detectMarkers**（每 seed 2,206 候選、326 ID、556 rejected） |
| G3 壓力測試 | 螺旋、巢狀、梳子、棋盤（37,843 輪廓）、全黑/全白、1×1…1×240、邊緣/遮擋/相鄰標記、設定切換、截短畫面、MAX_CONTOURS/MAX_PTS 溢位版本 | **5 seeds × 37 張完全相同**（16 張對 detectMarkers，含非預設與極端參數）；溢位版本旗標與截斷完全符合規格 |
| G5 形式驗證（SymbiYosys） | ping-pong side 安全、tracer 位址範圍、m_axis_cand AXI4-Stream 穩定性 | **3 個證明 PASS**；5 個故意改壞的 mutant 全部 **FAIL**（性質不是空的） |
| G6 靜態檢查 | `verilator --lint-only -Wall`、`yosys check -assert`、無 latch、行覆蓋率 | **0 warning**、無 latch、**97.1%** Verilator 行覆蓋點（1,047/1,078；每個視窗區塊的 3 個 instance 合併計算） |
| G7 ECP5-85F | Yosys 0.33 + nextpnr-ecp5，3 seeds，50 MHz 關卡不加 `--timing-allow-fail` | **PASS：56.5 / 56.0 / 62.0 MHz** · 27.5k LUT4、14.2k FF、98/208 EBR、36/156 DSP（75 MHz 目標：未達成） |
| G8 cleanroom | v2 發佈版解壓到空目錄後 `make all`（上面每一列） | **PASS**（40 分 31 秒，4 核心；在加入 `demo` target 之前跑的）；本公開版 `git clone` 到空目錄：**PASS**（49 分 55 秒，4 個共用核心），所有報告完全相同 |
| 為什麼要精確？ | 典型「CCL + 4 個極值點」FPGA 候選產生器，同一個 driver，200 個場景 | OpenCV 的 655 個 ID 中漏掉 78 個、多 15 個、3 個 ID 錯、378 組角點不同 |

## 這是什麼

```
 s_axis_video 8b ──► ae_athresh ──► ae_fbuf ──► ae_tracer ×3 ──► ae_polyfit ×3 ──► ae_candmux ──► m_axis_cand
 (SOF=TUSER0,        3 個視窗       ping-pong    TRUCO 邊界      approxPolyDP      192-bit beat，
  EOL=TLAST)         box mean、     每像素 2-bit  追蹤，          （精確 double）、  footer 帶 TLAST
                     replicate      狀態，每      1 word/clk      convex、角點距離
                     邊界           plane 6 bank  跳過 run
                                   AXI4-Lite CSR（ae_csr）：設定在 SOF 鎖存、狀態計數器
 CPU driver（golden/aexact/driver.py）：反序 → 周長排序 → 分組 → 邊界檢查 → 深度樹 →
 透視取樣 + Otsu → 字典比對 →（corners, ids, rejected）
```

* **硬體做像素密集的部分**（每個像素、每個輪廓點），driver 每張畫面只看到幾十個候選。
* 預設 320×240（`MAX_W/MAX_H` 參數；640×480 需要約 3.7 Mbit 狀態記憶體，見 docs/design-decisions.md §5），
  執行時可設定 W/H、三個視窗（奇數 3…23）、C、以 IEEE double 給的比例參數。
* AXI4-Stream 影像慣例與我其他專案相同：TUSER[0]=SOF 在第一個像素、TLAST=EOL、raster 順序、TDATA LSB 對齊。
  短畫面補 0 並記錄（CSR 0x64）。

## 結果

| 指標（320×240，ECP5 LFE5U-85F，3 seeds 最差 = 56.0 MHz） | 數值 |
|---|---|
| 輸入級（3 個視窗，k ≤ 23） | 82,970 cycles/畫面 |
| 持續畫面週期 median / p90 / max（G2 場景） | 128,937 / 212,734 / 332,216 cycles |
| 吞吐量 median / 最差場景 | **434 fps** / 168 fps |
| 640×480（估計，×4 cycles；狀態記憶體需要更大的 FPGA） | ≈ 108 fps |
| SOF → footer 延遲 median | 345k cycles（≈ 6.2 ms） |
| 資源（Yosys `synth_ecp5`） | 27,524 LUT4 · 14,194 FF · 98 DP16KD · 36 MULT18X18D · 276 DPR16X4 |

![cycles](docs/img/cycles.png)

吞吐量與資料相關：tracer 每 clock 跳過 8 像素的背景/前景 run，但每個輪廓點都要走（每步 3 clocks），
Douglas–Peucker 每個輪廓跑一次。有上千個小輪廓的雜訊自然影像是最差情況。

## 為什麼邊界追蹤必須精確

Suzuki–Abe/TRUCO 邊界追蹤是**有狀態的**：每次追蹤都會標記像素（OpenCV 中 `255 → 100/200`，這裡是 2-bit 編碼），
這些標記決定之後的追蹤從哪裡開始、洞輪廓會不會被啟動。起點不同時曲線一樣、但點序列被旋轉；approxPolyDP
從第 0 點開始找最遠點，所以序列旋轉就可能得到不同頂點——起點像素不同或少一個標記，還會改變之後**所有**輪廓的
順序。OpenCV 的候選順序（反向發現順序，再依周長 stable sort）會影響分組平手、closeContours 的補救、父子樹，
所以「輪廓幾乎一樣」不等於「標記一樣」。只有讀原始碼才知道的兩件事：

1. aruco 呼叫的 `findContours(…, RETR_LIST, CHAIN_APPROX_NONE)` 不要 hierarchy 時，OpenCV 5 走的是新的平行
   **TRUCO** tracer，不是傳統 Suzuki–Abe。它的 4 種像素狀態剛好放進 2 bit。
2. `minDistanceToBorder` 是在**分組之後**、只對 group leader 套用——所以硬體只標 `near_border`，不做過濾
   （硬體過濾會改變結果）。

## 與我其他作品／常見 FPGA 標記偵測器的差異

> * **vs 我的 Sobel HLS / rtl-portfolio / pcb-aoi：** 那些是 pixel→pixel 的 line-buffer 濾波器。這裡的核心是
>   **循序、資料相依**的演算法（帶可變像素狀態的邊界追蹤、有顯式 stack 的遞迴 Douglas–Peucker、IEEE double 比較），
>   對外部 oracle 做到精確，並定義清楚 CPU/FPGA 分工契約。
> * **vs 已發表的 FPGA 標記偵測器：** 單次掃描 run-length / CCL 輪廓方法（例如 *Single-scan Run-length Algorithm for
>   Real-time Fiducial Marker Detection Based on FPGA Devices*，ICVIP 2022，doi:10.1145/3579109.3579129）或 FAST + 分割
>   （*A Real-Time Marker-Based Visual Sensor Based on a FPGA and a Soft Core Processor*，Sensors 16(12):2139, 2016）
>   取代了 OpenCV 的候選階段，因此只能報告偵測**率**；一個 HLS 的 ArUco 移植（UnB 2022 大學部論文）回報沒有比軟體快。
>   aruco-exact 重現的是 OpenCV 候選階段本身，所以 OpenCV 能當逐位元 oracle——上表 CCL baseline 那一列就是不精確的代價。
>   （沒有找到可引用 commit 的公開 Verilog ArUco 實作。）

## 驗證方式

* **先 golden，從 oracle 的原始碼開始：** 讀 OpenCV 5.1.0（GitHub tag `5.1.0`）→ 移植（golden/aexact）→
  對 pip wheel 黑箱驗證（tests/g1_oracle.py）。
* **每個 RTL 區塊對 golden model**：Verilator C++ harness、隨機 valid/ready、≥5 seeds、mutation（故意改壞必須失敗）。
* **系統：** RTL 輸出 `m_axis_cand`；tests/sysvec.py 逐 beat 對 golden front-end，**並且**把 RTL beat 餵給 driver 對 `detectMarkers`。
* **對抗式審查：** 由只看程式碼與規格的獨立 agent 進行；發現與修正見 docs/bug_log.md（例如空的形式性質、
  early-exit 證明差一、Makefile 假通過）。

## 重現

```
git clone <本 repository> aruco-exact && cd aruco-exact
make all        # G1、單元測試、lint、G2/G3、覆蓋率、形式驗證、合成、3-seed P&R、效能、CCL baseline、圖、demo GIF
                # 所有報告都在 build/reports/（摘要：build/reports/summary.md）
make all SBY=/path/to/sby    # SymbiYosys 不在 PATH 上時
```
產生公開數字所用的工具版本（Linux x86-64，4 核心；`make all` 約 40–55 分鐘）：

| 工具 | 版本 |
|---|---|
| Verilator | 5.020 |
| Yosys（+ yosys-abc、yosys-smtbmc） | 0.33 |
| nextpnr-ecp5 | 0.6 |
| SymbiYosys | `yosys-0.33` tag（engine `abc pdr`） |
| Python | 3.13 |
| opencv-python-headless | **5.1.0.95**（oracle；其他版本可能合理地不同） |
| numpy / numba / scikit-image / matplotlib / Pillow | 2.5.3 / 0.68.1 / 0.26.0 / 3.11.2 / 13.0.0 |

`make all` 過程中不下載任何東西：測試影像是程式產生的，四張自然影像隨 scikit-image 附帶，ArUco 字典來自 OpenCV。
`make demo` 與 `make figures` 會重寫 docs/img/ 裡的圖。
Zynq-7020 的 Vivado 腳本在 vivado/——**尚未執行（not yet run），需要有 Vivado 的機器**。本 repository 沒有宣稱任何
Vivado/Vitis 結果。

## 限制（老實說）

* **從未在實體硬體上執行。** 上面所有結果都來自模擬（Verilator、SymbiYosys）與開源合成／佈局繞線的時序估計
  （Yosys、nextpnr）；沒有任何 bitstream 被載入到板子上。
* **Vivado / Vitis：尚未執行。** vivado/ 裡的 Zynq-7020 腳本未經測試。
* ECP5-85F 上預設 320×240（記憶體限制），不是 640×480；640×480 的 fps 是估計值。
* 75 MHz 目標未達成（最佳 seed 62.0 MHz；50 MHz 關卡 3 個 seed 都通過）。
* 角點精修 = `CORNER_REFINE_NONE`（OpenCV 預設）；bit 取樣在 CPU 端用 OpenCV 自己的 warpPerspective/Otsu/pointPolygonTest。
* 只支援單一字典；`detectInvertedMarker`、ArUco3 模式不支援（非預設）。
* 逐位元相同是針對 opencv-python-headless 5.1.0.95、在上面列出的測試集上驗證的，並非對所有可能輸入的證明。

## 致謝
OpenCV（Apache-2.0）原始碼被當成規格閱讀，部分內容被移植（見 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)）；
tests/truco_multistrip.py 的 TRUCO 多 strip 模型來自審查階段。授權：MIT（見 LICENSE）。
