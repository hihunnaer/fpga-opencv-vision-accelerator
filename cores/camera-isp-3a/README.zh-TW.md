# camera-isp-3a — 以 SystemVerilog 實作的串流相機 ISP，逐位元驗證

[English README](README.md)

**一個每時脈 1 像素的 RTL 相機 ISP（RAW10/12 Bayer → YCbCr 4:4:4），包含壞點校正（defect-pixel correction）、Malvar-He-Cutler 解馬賽克（demosaic），以及韌體在迴路中（firmware-in-the-loop）的自動白平衡。在五種隨機 back-pressure 設定下，每一個輸出像素都與 NumPy 孿生模型位元精確 (bit-exact) 一致。其中兩個階段與 OpenCV 位元完全相同。AWB 迴路在真實 12-bit 感測器擷取影像上，透過模擬的暫存器檔案閉環運作。以開源工具（nextpnr-ecp5）完成布局繞線，達到 82.5 MHz（3 個 seed 中最慢者）。v1.7 補齊 3A：RTL 的 AF 對比度統計、鏡頭失焦模型與爬山法韌體，AE + AWB + AF 透過暫存器檔案同時閉迴路。v2.0 加上 MIPI CSI-2 接收器（1/2/4 lanes、RAW8/10/12、ECC/CRC、非同步 FIFO）：真實 1080p 12-bit 擷取以 CSI-2 lane byte 送入，經 ISP 輸出位元精確，ECP5 上 byte clock 114 MHz（3 個 seed 中最慢者）。以上全部是模擬、形式證明與開源工具布局繞線的結果：本設計從未在實體開發板上執行過，Vivado / Vitis 腳本也未執行（NOT RUN）。**

![真實 12-bit RAW 經過模擬 RTL 的結果](docs/img/hero_real_raw_to_rgb.png)

| 證據 | 結果 | 來源 |
|---|---|---|
| RTL vs Python 孿生模型 | 54.9 M 像素 / 283 次執行中 **0 個不符**（2×2 … 2048×2048、1920×1080，含 21 次指定邊角測試），4 種 CFA 相位、兩種 demosaic 模式、5 種 TREADY 設定、TVALID 50–100 %，其中 36 次執行使用真實 12-bit 擷取影像 | `reports/bitexact_matrix.csv` |
| Bilinear demosaic vs `cv2.cvtColor(COLOR_Bayer*2RGB)` | **0 個不符**（內部區域）：golden 22.8 M 樣本（8/10/16-bit、4 種相位）；RTL tap 13/13 張影格 | `reports/oracle_checks.md`、`reports/gates/rtl_opencv.json` |
| CSC vs `cv2.COLOR_RGB2YCrCb` | **全部 16,777,216 種顏色 0 個不符**；RTL m_axis 53.5 M / 53.5 M 像素 | 同上 |
| AWB 韌體迴路（cocotb、Icarus） | 統計值、增益與所有輸出 beat 在 16/16 張影格 × 2 個場景上皆與孿生模型相同；光源變化後 7–8 張影格內收斂至 1 LSB 以內——但這一點在結構上必然成立（統計取自 WB 之前，加上每次減半的阻尼更新），並非迴路品質的獨立證據；真正的檢查是統計、增益與每張影格 RTL == 孿生模型；另有管線化變體：韌體在影格**進行中**寫入增益，shadow 暫存器恰好在下一張影格套用（`dir_awb_pipelined_*`，位元精確） | `reports/awb_convergence.csv` |
| 錯誤注入（EOL 提早/延遲、SOF 遺失/出現在影格中間） | **32/32** 個案例：sticky 位元、計數器、已輸出的前段資料與下一張正常影格皆與模型一致 | `reports/gates/error_injection.json` |
| P&R，LFE5U-85F-6（nextpnr-ecp5） | 3/3 個 seed 皆通過 50 MHz 門檻；**Fmax 88.77 / 90.03 / 82.47 MHz**（達成 74.25 MHz 目標） | `reports/ppa.md` |
| 資源 | 7,422 LUT4 · 7,158 FF · 30 DP16KD · 20 MULT18X18D · 128 LUT-RAM（AF） | `reports/ppa.md` |
| 形式驗證（SymbiYosys） | skid buffer、frame_guard（MAX_W = 8）、shadow latch：**BMC 深度 24 + 無界證明（abc pdr）+ k-induction 全數 PASS**；24/24 突變體被抓到；抓到 2 個真實 RTL bug（已修） | `reports/gates/formal.json` |

![AWB 迴路：韌體收斂過程中的 RTL 輸出影格](docs/img/awb_loop.gif)

*真實的 Indoor1 裁切影像（160×120）在 cocotb 中串流通過 RTL。每張影格結束後，測試透過 AXI4-Lite 讀取 AWB 統計值，執行 `golden/awb_fw.py`，並寫入 WB 增益。增益經由 shadow 暫存器在下一個 SOF 生效。在第 4 張影格時，raw R 乘以 ×0.8、B 乘以 ×1.5，以模擬光源變化。*

![AWB 收斂](docs/img/awb_convergence.png)

---

## 1. 外部參考（oracle）的精確比對

與自己寫的孿生模型一致，只能證明兩者彼此相符；兩者可能共享同一個錯誤認知。因此在任何 RTL 存在**之前**，孿生模型本身就先與獨立的參考實作做過比對（`make golden`、`reports/oracle_checks.md`）：

* **Bilinear demosaic 內部區域 == OpenCV** `cv2.cvtColor`，使用 `COLOR_BayerRGGB2RGB / GRBG / GBRG / BGGR`（舊版別名 `COLOR_BayerBG2RGB` … 輸出完全相同），在 uint8、10-bit 與 16-bit 資料的全部四種相位上測試。結果：22,766,004 個樣本中 0 個不符。只比較內部區域，因為 OpenCV 的 Bayer 邊界處理與此處使用的 reflect-101 不同。
* **BT.601 CSC == `cv2.COLOR_RGB2YCrCb`**，在全部 16,777,216 種 RGB 顏色上：Y、Cr、Cb 皆 0 個不符。
* **MHC demosaic** 與一個獨立的浮點 Malvar-He-Cutler 實作（依論文撰寫）比對：max |Δ| = 1 LSB，且只發生在剛好 .5 的捨入平手情況（14.9 M 樣本中有 768,972 個平手）。第二意見：`colour_demosaicing.demosaicing_CFA_Bayer_Malvar2004` 在 100 % 的內部區域內誤差在 1 LSB 以內。
* **視窗語意**在 2×2 到 9×7 的每一種影格尺寸上皆與 `np.pad(mode='reflect')` 一致，且每個 tap 都保持 CFA 同位。

同樣的兩項 OpenCV 檢查也再次**在 RTL tap 上**執行（`dbg_dem`、`dbg_gam`、`m_axis`）。demosaic 檢查所使用的 RAW 輸入並非由孿生模型計算而得。

![從 RTL 輸出比較 Bilinear 與 MHC](docs/img/bilinear_vs_mhc_rtl.png)

## 2. 隨機 back-pressure 下的位元精確孿生模型

`golden/isp_ref.py` 將每個階段建模為一個 int64 NumPy 函式；整條鏈即為這些函式的組合。Verilator C++ 測試平台（`tb/verilator/`）以下列設定將影格串流送入 RTL：

* 以 seed 控制的 TVALID 50–100 %
* TREADY 設定 {always、90 %、50 %、10 %、bursty 64-cycle stall}
* 隨機的 BL、增益、CCM、gamma 表、DPC 門檻值與 bypass 位元
* RAW10 與 RAW12
* 全部四種 CFA 相位，包括以奇數偏移裁切的真實擷取影像，讓真實資料涵蓋 GRBG、GBRG 與 BGGR

測試平台會比對每一個輸出 beat（TDATA、TUSER、TLAST）、兩個除錯 tap，以及每張影格結束後的每一個狀態、計數器與統計暫存器。

| 檢查項目 | 數值 |
|---|---|
| 執行次數 / 像素 | 283 / 54,876,977，0 個不符 |
| 影格尺寸 | 87 種合成尺寸，從 2×2 到 2048×2048（含 2×2048、2048×2、1920×1080） |
| 真實 12-bit RAW 執行（Infinite-ISP 擷取影像） | 36（ColorChecker、Indoor1、Outdoor4；160×120 / 640×480 / 1920×1080；4 種相位） |
| 功能 bin | 126/126：4 種相位 × 邊界/內部 × 5 種設定、DPC 觸發 / 未觸發、RAW 位元數 × 模式、錯誤類型，另加 36 個規格邊角 bin（各 bypass、飽和/截斷、W/H 2/3/2048、soft reset 各情況、統計凍結與 ack 競爭、held SOF、enable 閘控、frame 中寫 gamma） |
| `rtl/` 的 Verilator 行覆蓋率 | 100.00 %（615/615 個點） |
| 視窗產生器，窮舉微小影格 | 837 張影格（每一種 W 2..9 × H 2..7 × 4 種相位 + 大影格），124,238 個視窗，0 個不符 |
| 突變檢查（視窗路徑） | 18/18 個非等價的注入錯誤皆被抓到 |
| 吞吐量 | 每張影格 W·H + 4W + 40 個 cycle：1080p 下效率 99.63 % |

## 3. AWB 統計與韌體迴路

硬體針對經 DPC 校正、尚未做 WB 且滿足 `DARK < v < SAT` 的像素，累計各顏色的總和（36 b）與計數（22 b）。這些暫存器為雙緩衝：影格結束時，只有前一組統計已被確認（W1C `stats_ready`，同一週期也算）才會換上新統計；否則可見的統計維持凍結並設定 sticky overrun 位元，因此 LO/HI 讀取不可能被撕裂。並提供 `stats_ready` 中斷。韌體（`golden/awb_fw.py`）採用帶阻尼更新的 gray-world 演算法。cocotb 測試與孿生模型都由同一個 Python 函式驅動。

| 場景 | 第 4 張影格的變化 | 收斂（與其自身固定點相差 1 LSB 以內） | 最終增益 R,G,B | RTL vs 孿生模型 |
|---|---|---|---|---|
| 合成 ColorChecker，RAW10 | 3200 K → 6500 K | 第 12 張影格（+8） | 464, 256, 403（固定點 465, 256, 403） | 0 個不符，16 張影格 |
| 真實 Indoor1 裁切，RAW12 | raw R ×0.8、B ×1.5 | 第 11 張影格（+7） | 451, 256, 502（固定點 452, 256, 502） | 0 個不符，16 張影格 |

此門檻真正檢查的是統計、增益與每張輸出影格 RTL == 孿生模型。收斂部分在結構上不可能失敗：統計取自 WB 之前，目標與增益無關，而更新 g += (t − g) >> 1 會在 ≤ 12 步內把任何小於 4096 的差距減到 ≤ 1 LSB；它只保留作為回歸檢查。增益寫入時序另外檢查：`dir_shadow_input` 在第 k 張影格仍在輸入時寫入 WB 增益與 CCM，並逐位元確認第 k 張用舊值、第 k+1 張用新值。收斂目標是韌體自身的固定點，**而非**中性灰。在只有 ColorChecker 的場景中，gray-world 在設計上就有偏差：線性平均為 R/G 1.248、B/G 0.885，使灰色色塊仍有 6.3–7.9 ΔE00 的誤差（`reports/tradeoffs.md` §8）。這僅作為畫質數據回報。

### 3b. AE + AWB：透過感測器模型的完整 3A 韌體迴路（stretch）

![AE + AWB 收斂](docs/img/ae_convergence.png)

RTL 另外產生 **64-bin 亮度直方圖**：取 gamma 輸出的 BT.601 Y，bin = Y >> 2，每個 bin 23-bit 計數。直方圖存在 128×23 的雙 bank RAM，每個 bin 帶一個「已寫入」旗標，所以每張影格開始時不必花時間清除。它和 AWB 統計共用同一個 `stats_ready` 交握：一起發布、一起凍結，被中止的影格一起丟棄。韌體透過 `AE_HIST_IDX`／`AE_HIST_DATA` 讀取。

`tb/cocotb/test_3a_loop.py` 讓 AE 和 AWB **兩個迴路都經過模擬的暫存器檔案閉環**。每張影格結束後，韌體從 RTL 讀出直方圖和 AWB 統計，再算出：

* **曝光**：用 `golden/ae_fw.ae_update`，讓平均亮度逼近目標 110。步進依平方律計算（顯示 gamma 約 2），每張最多調 2 檔，並加阻尼。
* **WB 增益**：用 `awb_fw.awb_update`。

**下一張 RAW 由感測器模型依這個曝光值產生**：`raw = BL + min(SAT − BL, (s·E + 128) >> 8)`，套用在真實的 Indoor1 12-bit 擷取影像上。

場景一開始曝光不足 2.4 檔。第 8 張時光線降到 0.3 倍並偏藍（raw R ×0.8、B ×1.5）。

| 結果 | 數值 | 來源 |
|---|---|---|
| RTL 對數位分身 | **20/20 張**位元精確：直方圖、AWB 統計、曝光與增益序列、每個輸出 beat 都一致 | `reports/gates/ae_loop.json` |
| AE | 光線變化後 **3 張**內，平均亮度回到目標 ±6 以內（59 → 90 → 101 → 105 → … → 110）；曝光從 0.45× 調到 1.50× | `reports/ae_convergence.csv` |
| AWB | 最終增益 451/256/502，固定點為 452/256/502 | 同上 |

![RTL 上的 3A 迴路](docs/img/ae_loop.gif)

### 3c. 鏡頭陰影校正與 YCbCr 4:2:2 輸出（stretch）

![RTL 輸出的 LSC](docs/img/lsc_rtl.png)

* **LSC**（`rtl/lsc.sv`，位於 BLC 與第一個視窗之間）：依 CFA 位置套用徑向增益。
  * 增益 `g = min(4095, 1024 + ((K[p]·r²) >> 16))`，其中 `r² = (x−CX)² + (y−CY)²`。
  * 輸出 `min(4095, (x·g + 512) >> 10)`。
  * 8 級管線、5 個 MULT18X18D；K = 0 時為恆等。

  上圖中，合成暈影（四角降到 0.45×）以 K = 513 校正回來。這個示範、下面的 4:2:2 模式，以及迴歸中所有隨機開啟它們的 run，都與 `isp_ref.stage_lsc` 位元精確一致。
* **YCbCr 4:2:2**（`CSC_MODE = 2`）：BT.601 co-sited 色度，UG934 排列：`[7:0] = Y`，`[15:8]` 偶數 x 放 Cb、奇數 x 放前一個偶數像素的 Cr。
  * RTL 端的檢查是把 `m_axis` 拿來比對：**OpenCV 對 gamma 分接點算出的 YCrCb，再以相同方式降取樣**。
  * 4:2:2 也在位元精確迴歸中隨機開啟，包括奇數寬度。

### 3d. AF：對比度統計 + 爬山法韌體，3A 完整閉迴路（v1.7）

![AF 對焦拉動：AE、AWB、AF 在 RTL 上同時閉迴路](docs/img/af_focus_pull.gif)

**硬體：`rtl/af_stats.sv`。**

* **輸入：** gamma 輸出的 BT.601 亮度，跟 AE 直方圖用同一個分接點。
* **濾波：** `f = 2Y(x) − Y(x−1) − Y(x+1)`，行首行尾 reflect-101。
* **Coring：** `v = max(|f| − CORE, 0)`。
* **輸出：** **8×6 區域**各自的 Σv 與 ΣY。視窗與區域大小可調（`AF_WIN`、`AF_ZONE`），32 位元和。
* **發佈：** 與 AWB/AE 統計同一套機制一起發佈、凍結；韌體經 `AF_IDX` / `AF_DATA` 讀取。
* **分接點與濾波器的取捨：** 見 `docs/design-decisions.md` §11（CSC 後亮度 vs demosaic 前 G；一維行濾波 vs Sobel/Tenengrad；面積）。

**鏡頭模型：`golden/lens_model.py`。**

* **場景：** 近 / 中 / 遠三個深度平面（0.3–0.6 m、0.9–2 m、3–8 m）。
* **鏡頭位置：** 33 個，`1/d_f(p)` 從 10 m 線性到 0.29 m。
* **模糊：** 薄透鏡圓盤 PSF，半徑 `K·|1/d − 1/d_f(p)|`，在線性光域逐平面合成。
* **感測器：** 沿用 `golden/raw_synth.py` 的 RAW12 感測器路徑與 Poisson-Gaussian 雜訊，加上固定壞點圖。
* **迴路：** 每次移動鏡頭都會渲染下一張 RAW。

**韌體：`golden/af_fw.py`。**

* **對焦量：** 中央加權、以亮度正規化的 `FVn = (Σw·FV << 16) / Σw·Y`。
* **粗掃（步距 4）：**
  * 峰值要夠突出、夠強，而且兩側都量到較低的值，才算數。
  * 掃完一側還沒找到這樣的峰值，就反向掃另一側。
* **細掃（步距 1）：** 反向越過粗掃最佳點，越過細掃峰值後停止。
* **3A 耦合：** AE/AWB 與前一幀相比變動 ≤ 1/8 時，AF 才採用該幀。

| 結果 | 數值 | 來源 |
|---|---|---|
| AF 統計 RTL vs twin | **0 不符**：位元精確迴歸中 373 次讀回全部 96 個區域值，5 種背壓、隨機視窗/區域/CORE | `reports/gates/af_stats.json` |
| AF 濾波 vs `cv2.filter2D([-1 2 -1], BORDER_REFLECT_101)`（RTL gamma 分接點） | **0 不符**，54.6 M 像素 / 1,064 幀；OpenCV 響應的區域和 == twin（第三個與 OpenCV 完全一致的階段） | 同上 |
| AF 收斂（twin，60 個合成場景，隨機起點） | **60/60 落在真實最佳鏡頭位置 ±1 內（57 個完全命中）**；150 個保留場景：**146/150（97.3 %）**；所需幀數：平均 12、中位數 12、p95 15、最大 17 | `reports/gates/af_converge.json`、`reports/af_convergence.csv` |
| AE + AWB + AF 同時在 RTL 上閉迴路（cocotb） | **28/28 幀 RTL == twin**（統計含全部 96 個 AF 值、曝光/增益/鏡頭序列、每一個輸出 beat）。起始條件：0.25× 曝光、3200 K 下單位白平衡、鏡頭在 10 m。AF 先等過 AE/AWB 的暫態（4 幀），第 17 幀完成，停在**鏡頭 17 = 真實最佳 = AE/AWB 凍結的參考跑法**；AE 從第 2 幀起落在 ±6 內；AWB 落在不動點。對焦時 ±½ 檔曝光下 FVn 只變動 9 %，未正規化的 FV 變動 34 % | `reports/gates/3a_full.json` |

![FV vs 鏡頭位置](docs/img/af_curve.png)
![AF 搜尋軌跡與幀數分佈](docs/img/af_trajectory.png)
![3A 迴路](docs/img/af_3a.png)

### 3e. MIPI CSI-2 接收器：從感測器送出的位元組到像素（v2.0）

![真實 1080p 擷取的 CSI-2 端到端結果](docs/img/csi2_e2e.png)

```mermaid
flowchart LR
  S["影像感測器<br/>(D-PHY HS burst,<br/>1/2/4 lanes)"] -->|"lane word + hs<br/>byte_clk"| A["csi2_aligner x4<br/>任意 bit 相位找 0xB8"]
  A --> M["csi2_merge<br/>deskew + round robin"]
  M --> P["csi2_packet<br/>ECC SEC-DED、CRC-16、<br/>VC/DT/WC、FS/FE"]
  P --> U["csi2_unpack<br/>RAW8/10/12"]
  U --> F["非同步 FIFO<br/>gray 指標"]
  F -->|"AXI4-Stream video<br/>ISP clk"| I["ISP (v1.7)<br/>DPC、AWB/AE/AF 統計、<br/>MHC、CCM、gamma、CSC"]
  I --> D["DVI TMDS<br/>(ULX3S 頂層)"]
```

`rtl/csi2_rx.sv`（加上 `rtl/camera_isp_csi2_top.sv`）用感測器實際的送法接收 MIPI CSI-2：每條 lane 的 D-PHY word 有任意 bit 相位、lane 之間有 skew，封包有 header ECC 和 payload CRC。輸出就是 ISP 的 AXI4-Stream RAW 輸入。細節、暫存器表和錯誤行為表：[`docs/csi2.md`](docs/csi2.md)。

| Gate | 結果 | 來源 |
|---|---|---|
| 端到端：RAW → `golden/csi2.py` TX 模型（封包、lane、D-PHY burst）→ RTL 接收器 → RTL ISP **==** RAW → ISP twin | **77/77 次、152 幀、5.29 M 像素、0 不符**：7 次用真實 12-bit 擷取（含 4 lanes 的 1920×1080）、1/2/4 lanes、RAW8/10/12 + YUV422、全部 8 種 bit 相位、隨機 lane skew、5 種時脈組合（byte_clk 125/100/50/≈74 MHz 非同步 + 單一時脈）、ISP 反壓 | `reports/gates/csi2_e2e.json` |
| 錯誤注入 | **1000/1000 個 seed**：header 1-bit（更正、像素精確）/ 2-bit（丟棄、計數）、payload（CRC_ERR）、截斷的 burst、未知 DT、錯誤 WC、其他 VC；接收器輸出與每個計數器 == 封包層參考模型，0 hang，之後的乾淨畫面經 ISP 位元精確 | `reports/gates/csi2_errors.json` |
| CRC / ECC 單元 | CRC（每 cycle 8/16/32 bit）== 逐 bit 定義，30 萬個隨機封包；ECC：10 萬個 header × 全部 30 種 1-bit + 435 種 2-bit 錯誤；兩組 CSI-2 規格 CRC 範例 | `reports/gates/csi2_units.json` |
| 形式驗證（SymbiYosys） | ECC SEC-DED **對每一個 header 成立**；平行 CRC == 逐 bit 定義（所有輸入）；aligner 在每種 bit 相位都能鎖定；非同步 FIFO 兩個自由時脈（不 overflow / underflow、同步後的指標永不超前）；10/10 mutant 被抓到 | `reports/gates/csi2_formal.json` |
| CDC | 隨機時脈比例 60/60 次（f_byte / f_isp 0.38..3.15） | `reports/gates/csi2_cdc.json` |
| P&R，ECP5，雙時脈，不加 `--timing-allow-fail` | **byte_clk 114.2 / 116.8 / 115.7 MHz**（門檻 100 MHz = 1:8 時每 lane 800 Mbps），ISP clk 87.9 / 88.9 / 81.4 MHz（v2.6；embedded data + YUV422 + VCX，bug_log #39–#41） | `reports/csi2_ppa.md` |
| 接收端 RTL 的 line coverage（v2.5） | **98.71 %**（305/309 個點），1197 次執行（含 VCX 模式 119 次）；第一次量測（94.50 %）找出 `lane_ce`、CSR 讀回、STATUS 清除從未被測過，現已補測；剩下 4 個點的原因寫在 `docs/csi2.md` | `reports/gates/csi2_coverage.json` |

* **感測器不能被反壓：** 2048 像素的 FIFO 吸收一行的 burst；實測的 overflow 門檻與每行落後量模型 `W − T_line/T_isp` 一致（`reports/gates/csi2_fifo.json`），overflow 時計數並設 sticky 狀態位，不會 hang。
* **線上格式的獨立查核：** header ECC 方程式與 gatecat/CSI2Rx（原 daveshah1）逐 bit 相同；RAW10/12 打包依 Linux V4L2 文件；CRC 對上 CSI-2 規格範例。
* **Embedded data（v2.1）：** DT 0x12 行（任意長度）會檢查 CRC，但不進像素管線；每個 FS 之後的第一行被擷取到 32 byte 的 CSR 窗口（`EMB_DATA0..7`、`EMB_INFO`）。e2e 與錯誤注入測試都混入這種行，另有 2000 個 seed 的模型檢查。
* **YUV422 8-bit（v2.2）：** DT 0x1E（線上順序 UYVY，依 V4L2 `UYVY`）繞過 Bayer ISP，從 `m_axis` 以 `{8'h00, C, Y}` 輸出，與 ISP 自己的 4:2:2 格式相同。16 次 RTL 執行（1/2/4 lanes、5 種時脈設定、back-pressure、一張真實 640×480 影像）逐 byte 相同，另有 2000 seed 模型檢查。
* **Zynq-7020（v2.4）：** `scripts/vivado/xc7z020_csi2.tcl`／`.xdc` 已寫好但**尚未執行**（此環境沒有 Vivado）。7 系列的 D-PHY 前端需要 XAPP894 的外部電阻網路，見 [`docs/vivado_xc7z020.md`](docs/vivado_xc7z020.md)。
* **VCX，4-bit virtual channel（v2.6），線上格式未驗證：** 選用功能（`CTRL[8]`，預設關閉）。多出的兩個 header bit 的 ECC 欄位是推論出來的，不是取自 CSI-2 規格，因為查不到公開來源。RTL 已證明並測試過與文件描述一致，但對象只有本專案自己的傳送端模型。如果推論的順序是反的，VC 4–11 的無錯封包會被丟棄並計入 `ECC_BAD`。詳見 [`docs/csi2.md`](docs/csi2.md) 的「VCX」。
* **前提：每個 HS burst 只有一個封包。** 這是 CSI-2 v1.x 的行為：TI 應用筆記 SDAA236（DS90UB960-Q1）寫明傳送端在長封包與短封包之間、以及不同長封包之間都必須進入 LP 狀態（https://www.ti.com.cn/document-viewer/cn/lit/html/SDAA236/GUID-154C61D8-BA7F-4105-9807-F7CF3004853F）。不回 LP 連續傳多個封包是 CSI-2 v2.0 之後的 LRTE 功能，本接收端不支援（列為 v2.x 延伸項目）。
* **沒做到的：** 沒有上板。ECP5 D-PHY 前端（`rtl/board/dphy_rx_ecp5.sv`，IDDRX2F 1:4）可以合成，但 nextpnr-ecp5 0.6 在 packing 時中止，所以沒有 PHY 的時序結果。

## 4. 壞點校正

![DPC 門檻值掃描](docs/img/dpc_sweep.png)

* 真實擷取影像，全影格，T = 256：乾淨的 ColorChecker 觸發 **2** 次，'100 DPs' ISO100 擷取影像觸發 **92** 次，ISO2500 擷取影像觸發 **3,373** 次。預期的排序（100DPs > 乾淨影像，ISO2500 最高）在 T ≤ 384 時成立（11 個門檻值中的 8 個）。超過此值後，ISO2500 雜訊觸發的次數會少於真實壞點（`reports/dpc_sweep.csv`）。
* 合成的 0.05 % 亮點/暗點：T = 256 時召回率 0.69（亮點 0.95、暗點 0.42；位於暗區的暗點無法與場景區分）。誤校正率為 0.93 %，排除 zone plate 後為 0.063 %。
* 經量測發現的已知限制：使用 reflect-101 邊界時，距離邊界 1 px 的像素，其 ±2 同色 tap 會反射回像素本身，因此該位置的壞點永遠無法觸發（`docs/design-decisions.md` §1）。

![DPC 校正前/後](docs/img/dpc_before_after.png)

## 5. PPA（開源工具）

Yosys 0.33 `synth_ecp5` + nextpnr-ecp5 0.6，LFE5U-85F-6 CABGA381，`rtl/pnr_wrapper.sv`（LFSR 驅動輸入、XOR 折疊輸出）。

| 資源 | 使用量 | 元件總量 |
|---|---|---|
| LUT4 | 7,422（AF 2,743） | 83,640 |
| FF | 7,158 | 83,640 |
| DP16KD | 30（2 個視窗產生器 × 4 條 line buffer × 2，gamma 3 × 4，AE 直方圖 2） | 208 |
| MULT18X18D | 20（CCM 9、CSC 5、LSC 5、WB 1） | 156 |
| LUT RAM（DPR16X4） | 128（AF 區域記憶體） | - |

| Seed | Fmax (MHz) | 50 MHz 門檻（不使用 `--timing-allow-fail`） | 74.25 MHz |
|---|---|---|---|
| 1 | 88.77 | PASS | 達成 |
| 2 | 90.03 | PASS | 達成 |
| 3 | 82.47 | PASS | 達成 |

![各階段資源使用](docs/img/resources_per_stage.png)

第一次 P&R 未達 74.25 MHz（62.8–66.5 MHz）。原因是 gamma EBR → bypass mux → 組合邏輯的 CSC 乘法器。加上一個輸出暫存器即解決問題，並重新執行完整回歸測試（`docs/bug_log.md` #3）。加入 AF 時 Fmax 一度掉到 52.9–55.0 MHz，後來在不增加延遲的前提下修回（`docs/bug_log.md` #32）。目前的瓶頸在 seed 2、3 是 AWB 統計分接，在 seed 1 是 DPC 輸出（`reports/ppa.md`）。已產生 `ecppack` bitstream，但**未在硬體上測試**。Yosys `synth_xilinx` 對 xc7z020 的估計為 5,381 LUT、5,135 FF、11 RAMB36 + 2 RAMB18、20 DSP48（僅為估計值，非 Vivado 結果）。

### 5b. 2 px/clk 達成 1080p60（stretch）

`rtl/isp2_top.sv` 把畫面切成兩條垂直條帶，各交給一份 1 px/clk 核心處理，達到**每時脈 2 像素**。

* **條帶重疊**：兩條帶重疊 6 欄（v1.6 以前是 4 欄）。其中 4 欄涵蓋兩個 5×5 視窗的影響範圍（DPC ±2，再加去馬賽克 ±2），所以每個保留下來的像素都等於全畫面的結果。AF 的 `[-1 2 -1]` 濾波在接縫處還需要多 1 欄，為了維持 CFA 相位取偶數 6（bug_log #34）。兩條通道的 AF 區域值相加，正好等於全畫面的值，跟 AWB 和、AE 直方圖一樣。
* **每條 lane 的暫存器**：
  * `X_OFFSET` 讓 LSC 使用全域座標。
  * 統計欄位視窗 `STATS_X0/X1` 讓兩條 lane 的 AWB 總和、計數與 AE 直方圖**相加後恰好等於全畫面統計**。
* **包裝電路**：輸入端把 2 px 拆成 1 px，每條 lane 各有一個 FIFO；輸出端做配對與合併，也有 FIFO。FIFO（`rtl/sfifo.sv`）是 first-word-fall-through，由 simple-dual-port EBR 構成。

| 檢查 | 結果 | 來源 |
|---|---|---|
| 對**全畫面**數位分身位元精確 | **36/36 runs、1,470 萬像素、0 mismatch**；尺寸 16×8 到 1920×1080，含真實 12-bit 擷取、5 種 TREADY、隨機 LSC/4:2:2/bypass | `reports/ppc2.csv` |
| 每條 lane 的統計 | 各 lane 的 AWB 總和、計數與 AE 直方圖都等於加窗後的數位分身，兩條相加等於全畫面 | `tb/verilator2/run_2ppc.py` |
| 吞吐量 | 1080p 下 1.909 px/clk，已包含 gamma 表載入（2 × 3 × 4096 次暫存器寫入） | `reports/gates/ppc2_bitexact.json` |
| P&R 於 **74.25 MHz = 1080p60**（148.5 Mpx/s），不加 `--timing-allow-fail` | **3/3 seeds 達成**：82.25 / 79.01 / 84.85 MHz（bug_log #38、#41） | `reports/ppc2_ppa.md` |
| 資源（LFE5U-85F） | 14,994 LUT4 · 15,258 FF · 54 DP16KD · 40 MULT18X18D · 256 LUT-RAM。v1.6 以前 P&R 外殼沒有讀到部分暫存器，合成把 gamma 讀回埠剪掉了；先前的 9,089 LUT4 / 42 DP16KD / 77.5–82.8 MHz 是那個被剪過的設計（`docs/bug_log.md` #33、#35） | 同上 |

* **時序收斂**：包裝電路第一次 P&R 只到 50.9 MHz。之後依 critical path 報告修了三個時序 bug（`docs/bug_log.md` #26–28）：
  * 條帶幾何參數改成暫存器；
  * FIFO 預取不再依賴下游的 ready；
  * DPC、CSC、LSC 各加一級暫存器。
* **限制**：包裝電路假設輸入影格格式正確，且 lane 寬度只在閒置時更改。未產生它的 bitstream，也未上板測試。

### 5c. ULX3S DVI 示範頂層（stretch）— 已產生 bitstream，**未上板測試**

![從模擬 TMDS 串流解碼出的畫面](docs/img/dvi_decoded.png)

`rtl/board/` 是一套完整的 ULX3S（ECP5-85F）頂層。

* **管線**：RAW12 Bayer 測試圖樣來源（捲動彩條 + 灰階漸層）→ `isp_top` → 輸出 FIFO → 640×480@60 時序 → 3 個 DVI TMDS 編碼器 → 以 `ODDRX1F` 搭配 125 MHz PLL 時脈做 10:1 串列化。
* **組態**：開機時由一個小型 AXI4-Lite master 設定 ISP，三張 sRGB gamma 表從 ROM 載入。
* **影格鎖定**：顯示端對齊 ISP 的 SOF，萬一失準會自動重新同步。

| 檢查 | 結果 |
|---|---|
| 以 Python TMDS 解碼器解 Verilator 模擬的符號串流（`tb/board/tmds_decode.py`） | 每個符號都是合法的 TMDS 資料符號或控制符號；800×525 時序、hsync 96 個時脈、vsync 2 行；running disparity ≤ 8 |
| 解碼影像對照數位分身（測試圖樣 → `isp_ref.run_chain` → gamma RGB） | **連續 6/6 張位元精確**（捲動圖樣的第 0–5 張） |
| P&R（`rtl/board/ulx3s.lpf`）+ `ecppack` | 像素時脈 25 MHz、串列時脈 125 MHz 皆達成（Fmax 45.8 / 254 MHz，nextpnr 0 個警告）；產生 `build/ulx3s/ulx3s_dvi.bit` |

**CSI-2 自我測試版本（v2.x，`CSI2=1`，`build/ulx3s/ulx3s_csi2_dvi.bit`，未上板）。** ULX3S 沒有 MIPI 接頭，所以整條鏈路做在 FPGA 內部：測試圖樣 → `rtl/board/csi2_tx_lite.sv`（1 lane、RAW8，header ECC 與 CRC 用已形式驗證的 `csi2_ecc`／`csi2_crc`）→ `csi2_rx` → ISP → DVI。傳送端像真的感測器一樣不能被暫停：每條顯示行送一行，領先顯示 6 行（涵蓋 ISP 的 4 行延遲）。模擬解碼的 DVI 影格 6/6 與 RAW8 圖樣的數位孿生逐位元相同；接收端 FRAMES = 6，CRC／ECC／FIFO 溢位／TX underrun 皆為 0（gate `dvi_csi2_loopback`）。P&R 25 / 125 MHz 達成（Fmax 44.2 / 256 MHz），nextpnr 0 個警告（gate `ulx3s_csi2_bitstream`）。`led[4]` 表示接收端錯誤，`led[5]` 隨 frame 計數閃爍。

![CSI-2 自我測試解碼影格](docs/img/dvi_csi2_decoded.png)


腳位約束已逐行對照 ULX3S 官方檔（emard/ulx3s (master) `doc/constraints/ulx3s_v20.lpf`, sha256 `625b462ca41465881dbe0c0f9914ec664a2ac6fea8d3e781e9e6e1bbbdacb6fd`）：用到的腳位全部一致；LED 的 IOBUF 補上 `PULLMODE=NONE` 與官方檔相同。只驅動 `gpdi_dp`（LVCMOS33D 產生 `gpdi_dn`）。這個 bitstream **從未**載入過開發板。

## 6. 形式驗證

SymbiYosys（由 yosys-0.33 tag 建置），僅使用 `smtbmc z3` 與 `abc pdr` 引擎：

| 目標 | 性質 | 結果 |
|---|---|---|
| skid buffer | 無遺失 / 重複 / 亂序（以 anyconst 追蹤 beat）、TVALID 保持、stall 時資料穩定、佔用量 ≤ 2 | BMC 24 ✓、abc pdr ✓、k-ind（k=8）✓、6/6 cover |
| frame_guard（MAX_W = MAX_H = 8） | 送往下游的影格恰好有 W·H 個像素、SOF 只會進入已清空的管線、錯誤 → 一個 sticky 位元 + ERRORS+1、只在中止後才進行填補；逐 beat 與 Python `guard_stream` 模型等價 | BMC 24 ✓、abc pdr ✓、k-ind（k=6）✓、13/13 cover |
| shadow latch | shadow 只在 SOF latch strobe 時改變，且改變後等於即時暫存器 | BMC 24 ✓、abc pdr ✓、k-ind（k=4）✓ |
| shadow_top（frame_guard + 管線追蹤 + shadow latch） | shadow 只在管線清空時改變 | abc pdr ✓、BMC 24 ✓、cover ✓ |

形式驗證抓到兩個 4,500 萬像素模擬都沒抓到的 bug：soft reset 之後 32 個週期的延長期間仍會接收 beat，以及超出範圍的 WIDTH/HEIGHT 會讓填補永遠結束不了。兩者都已修正，相關性質現在都是無界證明 PASS（`docs/bug_log.md` #12–13）。第三個檢查（`drop_ready`）記錄一個已接受的規格偏差。非空洞性：所有 cover 都可達，24/24 個單行 RTL 突變體都被抓到。`make formal` 約 2.5 分鐘（`docs/notes_formal.md`）。

## 比較（誠實版）

每一項主張都對照比較對象目前的儲存庫做過確認（blobless clone；引用的 commit 列於 `docs/positioning.md`，其中每一格都附有證據出處）。

| | 開源 RTL | RTL 中的 DPC | 硬體 AWB 統計 + 韌體迴路與 RTL 共同模擬 | Demosaic | 與 OpenCV 精確一致的 oracle | 位元精確孿生模型 vs RTL | 隨機 back-pressure | 形式驗證 | 開源工具 P&R | px/clk、Fmax |
|---|---|---|---|---|---|---|---|---|---|---|
| **本專案** | 是 | 是 | 是 / **是**（cocotb，16 張影格 × 2 個場景） | MHC + bilinear | **是**（2 個階段，含 RTL tap） | 是（完整鏈，54.9 M px） | 是（5 種設定） | **是**（3 個區塊） | **是**（nextpnr-ecp5） | 1（82.5 MHz，最慢 seed），或以條帶達 2（79.0 MHz，最慢 seed；1080p60 需要 74.25 MHz），ECP5-85 speed 6 |
| openISP（`231add9`） | 是 | 是 | 是 / 否（韌體測試使用 Python 統計值） | MHC | 否 | 是 | 是 | 未找到 | 僅 Vivado | 2、250 MHz OOC（XCK26） |
| Infinite-ISP（`c620b32`） | 需申請存取 | 僅模型（公開部分） | 未找到 | MHC | 否 | 宣稱有（未公開） | 無法驗證 | 未找到 | 無法驗證 | 未說明 |
| AMD mini-isp（`ac83de9`） | 是 | 否（README ❌） | 否（README ❌） | MHC | 否（cv2 僅用於 I/O；與 colour-demosaicing 精確比對） | 逐區塊；完整管線未檢查 | 是 | 未找到 | Yosys 合成 + Vivado | 1/2/4、「最高 500 MHz」 |

**它們做得更好的地方：**
* **openISP：** 階段多出許多（降噪、邊緣強化、AF），250 MHz 下 2 px/clk，有 Linux 驅動程式與 KV260 開發板 4K30 展示。
* **mini-isp：** 最高 4 px/clk、500 MHz 等級，HDR decompanding，封裝好的 Vivado IP 與開發板展示。
* **Infinite-ISP：** 演算法最齊全，並附有針對真實感測器調校的設定。

本專案刻意將範圍收窄。它的價值在於**證據**：形式驗證、與 OpenCV 完全一致、開源工具 P&R，以及與 RTL 共同模擬的韌體迴路。

## 架構

```text
s_axis_raw  TDATA[15:0] RAW10/12 LSB-aligned, TUSER[0]=SOF, TLAST=EOL
 -> frame_guard (x/y vs shadowed WIDTH/HEIGHT; early/late EOL, missing/mid SOF -> sticky W1C, zero-fill + drop flag)
 -> BLC  max(x - BL[pos], 0) << (12 - RAW_BITS)
 -> LSC  radial gain 1024 + (K[pos]*r^2 >> 16), u2.10 (stretch; identity at reset)
 -> WIN5 #1 (5x5, reflect-101, 4 line buffers SDP) -> DPC (8 same-colour neighbours, median-of-4 correction)
 -> AWB_STATS tap (R, G, B: 36 b sums + 22 b counts, double-buffered, overrun bit)
 -> WB  min(4095, (x*g + 128) >> 8), g u4.8, one multiplier
 -> WIN5 #2 -> DEMOSAIC (MHC shift-add | bilinear, OpenCV-exact) -> RGB 3 x u12
 -> CCM 3x3 s16 Q10 (9 MULT18X18D)
 -> GAMMA 3 x 4096x8 LUT (port A pipeline read, port B AXI read/write)
 -> CSC BT.601 full range (== cv2 RGB2YCrCb) | RGB pass-through
    (+ AE tap: 64-bin histogram of Y >> 2, published with the AWB statistics; CSC_MODE 2 = YCbCr 4:2:2)
 -> 2-entry registered-ready skid buffer -> m_axis TDATA[23:0] (UG934: [7:0]=Y [15:8]=Cb [23:16]=Cr)
AXI4-Lite: generated from regmap.py (SV include, Python dict, Markdown, C header); all RW registers latched at SOF.
```

* **流量控制：** 單一全域時脈致能（clock enable），由一個正反器驅動：即 skid buffer 的暫存式 ready。
* **影格邊界：** 新的 SOF 只會在管線清空後才被接受。這使得 SOF shadow 暫存器能夠精確運作，代價是每張影格 4 行 + 40 個 cycle（1080p 下為 0.37 %）。
* **規格：** 各階段的介面契約在 `docs/spec.md`，暫存器對應表在 `docs/regmap.md`。經量測的設計取捨記錄在 `docs/design-decisions.md`。

## 重現

```bash
./run_all.sh          # toolchain (apt + venv + SymbiYosys), real-RAW sparse clone, then `make all`
make all              # every gate; exits non-zero on any failure; writes reports/summary.json
make data golden unit sim formal synth pnr csi2 docs   # individual stages
make dist             # dist/camera-isp-3a.zip (sources only)
```

逐步說明（Debian/Ubuntu，apt 套件版本需與下表相符）：

1. `git clone` 本儲存庫並 `cd` 進去。
2. `scripts/setup.sh`（`run_all.sh` 會呼叫）。**只有以 root 執行時**才會 `apt-get install`；否則請自行安裝腳本中列出的套件。它會建立 `.venv`、把 SymbiYosys（tag `yosys-0.33`）建置到 `tools/sby`，並從 Infinite-ISP 儲存庫下載真實 RAW 擷取影像到 `data/ext/`。需要能連到 apt、PyPI 與 github.com。
3. `make all`。在 4 核心的參考機器上，完整執行約需一到兩小時。

| 工具 | 回報數字所用的版本（`reports/versions.txt`） |
|---|---|
| Yosys / SymbiYosys | 0.33 / tag `yosys-0.33` |
| nextpnr-ecp5 / prjtrellis（`ecppack`） | 0.6 / 1.4 |
| Verilator / Icarus Verilog | 5.020 / 12.0 |
| Z3 | 4.8.12 |
| Python / NumPy / OpenCV / cocotb | 3.13.18 / 2.5.5 / 5.1.0 / 2.1.0 |
| yowasp-yosys（僅用於 xc7 估計） | 0.71 |
| Infinite-ISP 資料 | commit `c620b32adaa77566735143341bdf197797b238e1` |

`setup.sh` 只固定 OpenCV、cocotb 與 SymbiYosys 的版本。其他 Python 套件、apt 套件與 Infinite-ISP 的 commit **沒有**固定；數字若有出入，請先拿你的 `reports/versions.txt` 對照上表。Fmax 尤其取決於 Yosys / nextpnr 的確切版本。

**本版本（v2.6）最近一次完整執行：** 執行 `make all`，**52/52 個 gate 通過**；開發目錄與乾淨目錄各執行一次，結果相同。本 README 的數字取自該次執行，除非文中註明來自較早版本。

真實 12-bit 感測器 RAW 為必要條件：若缺少 Infinite-ISP clone，`make data` 會失敗，除非明確選擇只用合成資料（`make all SYNTHETIC_ONLY=1`，此時 `reports/summary.json` 會標示 `synthetic_only: true`）。工具鏈版本記錄於 `reports/versions.txt`：Yosys 0.33、Icarus 12.0、Verilator 5.020、nextpnr-ecp5 0.6、OpenCV 5.1.0.95、cocotb 2.1.0。cocotb 只在 Icarus 上執行，因為 cocotb 2.1 需要 Verilator ≥ 5.036。完整影格在 Verilator C++ 測試平台中執行。

**Vivado / Vitis（需要 Vivado 主機）：未執行（NOT RUN）。** 專案提供了 `scripts/vivado/build_ooc.tcl`（xc7z020clg400-1，148.5 與 74.25 MHz out-of-context）、`scripts/vivado/package_ip.tcl`（IP 封裝 + Zynq PS7/VDMA/VTC 範例 block design）與 `scripts/vivado/xc7z020_csi2.tcl`，但**從未執行過**。本儲存庫中沒有任何數字來自這些腳本。

## 限制

* **合成 RAW 會讓指標看起來比較好。** 反向 ISP 合成器使用與管線相同的 CCM 模型。真實擷取影像的結果另外回報，從不混入合成資料的 PSNR/ΔE。
* **1080p60 需要 2 px/clk 條帶包裝**（§5b：在 ECP5 上 74.25 MHz 時序達成，經模擬驗證，未上板測試）。只用 1 px/clk 核心可涵蓋 1080p30。
* **AE 只是建立在決定性感測器模型上的簡單平均亮度迴路**（不是真實感測器，沒有區分增益與積分時間，也沒有測光權重）。鏡頭陰影只有每個 CFA 位置一項徑向項（沒有網格），沒有降噪、銳化。AWB 採用 gray-world，無法讓只有 ColorChecker 的場景達到中性。
* **邊界處理：** DPC 在距離邊界 1 px 處無法觸發（reflect-101）。與 OpenCV 的一致性只在內部區域成立。
* **Gamma 表沒有 shadow 機制。** 寫入立即生效：進行中的影格每個像素使用舊值或新值（每個表項依光柵順序只切換一次），之後的影格使用新表，不會卡住（`dir_gamma_midframe` 測試）。韌體應在影格之間寫入；沒有硬體防護。
* **未在硬體上測試。** 流程會產生 bitstream（1 px/clk P&R 外殼、ULX3S DVI 示範、ULX3S CSI-2 自我測試；都未提交至儲存庫），但從未使用任何開發板、感測器或顯示器。
* **VCX 線上格式未驗證（UNVERIFIED）**（§3e）：D24／D25 的 ECC 欄位是推論的（INFERRED），不是取自 CSI-2 規格。接上真實感測器之前，必須對照 CSI-2 v2.x 規格的 ECC 表確認。LRTE 未實作。

## 致謝與引用

* H. S. Malvar, L. He, R. Cutler, "High-quality linear interpolation for demosaicing of Bayer-patterned color images", ICASSP 2004.
* T. Brooks et al., "Unprocessing Images for Learned Raw Denoising", CVPR 2019（`golden/raw_synth.py` 背後的反向 ISP 概念）。
* 10xEngineers **Infinite-ISP**（Apache-2.0）：`in_frames/normal` 中的真實 12-bit 擷取影像及其設定（black level 200、CCM）。這些資料在建置時下載，從不提交至儲存庫；只發布衍生的圖（`docs/img/`）與 3x3 CCM 數值。
* **openISP**（cruxopen-labs）與 **fast-openISP**（QiuJueqin）：ISP 管線參考。
* AMD **mini-isp**：開源 FPGA ISP 功能集的參考。
* **OpenCV**（`cv2.cvtColor`）為外部 oracle。**colour-demosaicing** 提供第二個 MHC 參考。
* 測試影像：scikit-image `astronaut`、`coffee`、`chelsea`、`rocket`；scikit-learn `china.jpg`、`flower.jpg`（CC BY 2.0）。
* 來源、授權與受影響檔案清單：[`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)。

MIT 授權，Copyright (c) 2026 the author. 第三方內容維持其原授權。
