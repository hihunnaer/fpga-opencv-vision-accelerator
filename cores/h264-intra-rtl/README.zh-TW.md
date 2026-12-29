# h264-intra-rtl

**用 SystemVerilog 手寫的 H.264 編碼器：Baseline（CAVLC）或 Main profile（CABAC）、I 與 P 幀、Intra4x4 + Intra16x16 預測、移動估計、迴路內 deblocking。每一個輸出的 bitstream 交給 FFmpeg 解碼，結果都和 RTL 自己的（deblocking 後）重建畫面逐像素相同；而且 RTL 輸出的 bytes 和 Python golden 編碼器完全一致，golden 本身也先通過了 FFmpeg 驗證。**

[English README](README.md)

> **證據範圍。** 以下所有數字都來自模擬（Verilator / Icarus）、形式驗證（Yosys），以及開源工具的 ECP5 合成與 place & route（Yosys + nextpnr）。本設計**從未在實體 FPGA 板子上跑過**。原生 FFmpeg 7.1.5 重建了 5 個範例串流的 23 張影格，與參考 YUV 逐位元組相符。Vivado（xc7z020）與 JM 尚未執行。這些結果屬於 v2.1 版，並在 clean room 從零執行 `make all` 重現（PASS，4 核 78 分 45 秒）。

| 項目 | 實測數字（`make all` 可重現） |
|---|---|
| golden 編碼器 vs FFmpeg 解碼 | **1572 張畫面、134,440 個 MB，0 個像素不同**（QP 0–51、12 張內附照片 + 14 種合成內容、16x16 到 640x480、FFmpeg 嚴格 `err_detect`） |
| golden Intra4x4 vs FFmpeg | **720 張，0 個像素不同**：9 種模式、48 種 coded_block_pattern 全部走過、I_NxN 與 I16x16 混合的畫面 |
| golden CABAC vs FFmpeg（v2.0） | **480 張（120 I / 360 P），0 mismatch**，QP 0/10/22/28/37/51、cabac_init_idc 0/1/2；CABAC 解碼 == CAVLC 解碼；全部 3,086 組 context 初始值 + rangeTabLPS + transIdx 與 libavcodec / libx264 / libx265 內的表格一致 |
| RTL vs golden vs FFmpeg（Verilator） | **521 張 / 73 個情境，0 mismatch**（130 張 CABAC、3,903 個 cabac_zero_word；198 張開 Intra4x4；含 P 幀；含多 slice 的 CAVLC 與 CABAC）：bytes 含 TLAST 完全相同、RTL 重建 == golden 重建 == FFmpeg 解 RTL bytes；其中 503 張在隨機 valid/ready back-pressure 下（33 種組合、73 個亂數種子） |
| CABAC 算術編碼器形式驗證 | 每個 bin 的資料路徑從所有可達狀態**證明與標準的逐位元編碼器相同**（完整證明）；輸出路徑（bitsOutstanding、FIFO、展開器）有限深度證明；植入的突變全部抓到（`reports/formal.md`） |
| CAVLC 表格覆蓋 | coeff_token（4×62 + 14）、total_zeros（135 + 9）、run_before（42）每一格都走過；suffixLength 0–6 都觸發過 level_prefix 15 escape |
| ECP5 LFE5U-85F，nextpnr，**不加** `--timing-allow-fail` | **三個 seed 都達到 50 MHz**（seed 1/2/3：54.45 / 52.89 / 53.56 MHz） |
| 資源 | 48.9k LUT4 + 8.3k CCU2C、25.4k FF、155 DP16KD、50 MULT18X18D，全部功能都在內：CAVLC + CABAC、ME、參考緩衝、deblocking、Intra4x4（`reports/synth_ecp5.md`） |
| 吞吐量 | 只用 I16：901 cycles/MB → **50 MHz 下 720p 15.4 fps**；開 Intra4x4：≤ 1346 cycles/MB；CABAC：986–1393 cycles/MB（引擎每 clock 1 個 bin，QP 16 時整體平均 0.66 bins/clock）；P 幀（ME ±8，QCIF 平移）：5112 cycles/MB（CAVLC）／5128（CABAC） |
| CABAC vs CAVLC（v2.0，模式決策相同） | BD-rate **全 I 幀 −7.6 %（8 張照片）、IDR + P −16.4 %（4 段序列）**；x264 Main 限制成和我們相同的工具只好 0.4 / 0.8 %，x264 Main `medium` 好 6.6 / 9.8 %（`reports/rd_cabac.md`） |
| 與 libx264 畫質比較（全 I 幀、CAVLC、同 QP） | 開 Intra4x4：BD-rate **比本設計只用 I16 時少 10.7 %**、對 x264 `ultrafast` −13.7 %、對只有 16x16 但有 RDO+trellis 的 x264 −9.9 %、**對 x264 `medium` +6.7 %**；deblocking 本身帶來 −3.8 % |

![原圖 / RTL 重建 / FFmpeg 解碼](reports/triptych.png)

*原圖 / RTL 重建 / FFmpeg 解 RTL 輸出的 bytes（640x480，QP 30，236 kbit/張）：0 個像素不同。*
移動序列（原圖｜RTL 重建｜FFmpeg）：![demo](reports/demo.gif)

> **和我其他作品的差別**
> | 專案 | 證明了什麼 |
> |---|---|
> | Sobel HLS | HLS 流程、串流濾波器 |
> | rtl-portfolio | 手寫 RTL 基本模組 |
> | pcb-aoi | 視覺演算法 → 硬體 |
> | **h264-intra-rtl** | **符合標準的*視訊編碼器*：位元精確的熵編碼（CAVLC、Exp-Golomb、防競爭碼），加上必須和獨立解碼器（FFmpeg）逐像素一致的迴路內重建 — 編碼端／解碼端 drift = 0** |

## 功能
- AXI4-Stream video 輸入（UG934 4:2:2：`[7:0]`=Y、`[15:8]`=Cb/Cr 交替，TUSER=SOF、TLAST=EOL），在 MB-row 緩衝內做垂直 `(a+b+1)>>1` 轉成 4:2:0。
- 每張畫面：SPS + PPS + IDR slice（預設一個），Baseline、CAVLC；QP 0–51 可固定（CSR）或由**畫面層級的位元率控制**決定（CTRL[4]，設定每張目標 bytes；設計成與時序無關，所以在任何 back-pressure 下 RTL 仍與 golden 逐 byte 相同）（v1.4）。
- **任意畫面尺寸 1x1 到 2048x2048**：前端補齊到整數個 MB，SPS 加 frame cropping（4:2:0 的裁切單位是 2，奇數尺寸解出來會多一行／一列）（v1.3）。
- **CABAC，Main profile**（v2.0，CTRL[6]；cabac_init_idc 0–2 在 CTRL[8:7]）：依標準的 (m, n) 表初始化 context，涵蓋本編碼器語法需要的所有二值化與 ctxIdxInc（I16 / I4 / I_PCM / P_L0_16x16 / P_Skip、mvd 用 UEG3、係數用 UEG0），實作 cabac_zero_word；算術編碼器每個 clock 處理 1 個 bin，bitsOutstanding 再長也不會讓 bin 迴路停下來。CAVLC 仍可逐張選用；兩者的模式決策相同，所以重建畫面完全一樣。同 QP 下 CABAC 比 CAVLC 省 7.8 %（全 I 幀）與 16.5 %（IDR + P）的 bytes。
- **一張畫面多個 slice**（v2.1，CTRL[16:9] = 每個 slice 的 MB 列數，0 = 一個 slice）：CAVLC 與 CABAC、I 與 P 幀都支援；位於其他 slice 的鄰居在預測、nC、ctxIdxInc 與 mv 預測時一律視為不可用，每個 slice 重新初始化 context，cabac_zero_word 以整張畫面計算；deblocking 仍會跨 slice 邊界濾波。slice 高度可以逐張改變，不需要插 IDR。
- **P 幀**（v1.5）：IDR + P_L0_16x16 / P_Skip，整數像素全搜尋 motion estimation（±8）、median mv 預測、chroma 半像素 MC、I_PCM fallback、bS 0–4 的迴路內 deblocking；晶片內參考畫面緩衝，預設支援到 176x144（參數可調），以 CTRL[5] 與 GOP 暫存器控制。同 QP 下，鏡頭平移的序列比全 I 幀少 87 % 的 bytes。
- **迴路內 deblocking filter**（8.7：bS 4/3、alpha/beta/tC0、luma 與 chroma），可逐張以 CTRL[2] 開關；重建路徑上的「旋轉視窗」引擎（v1.1）。
- Luma Intra16x16（V/H/DC/Plane）、chroma（DC/H/V/Plane），SAD 模式決策，同分取模式編號小的。
- **Intra4x4**（9 種模式、右上鄰居規則、預測模式編碼、CBP me(v)）：每個 4x4 block 的成本 = SAD + λ(QP)·模式位元數，每個 MB 再比較 I_NxN 與 I16x16；以 CTRL[3] 逐張開關（v1.2）。144 個預測像素都是 13 個邊界像素與其 2/3-tap 濾波結果的固定接線，不需要多工器。
- 4x4 整數轉換、luma DC 4x4 Hadamard、chroma DC 2x2 Hadamard、MF/qbits 量化（f = 2^qbits/3），依標準做反量化與反轉換重建。
- **I_PCM fallback**：level 超出 Baseline CAVLC 範圍（|level| > 2063）時改送原始像素。
- Annex-B byte 串流輸出（AXI4-Stream，每張畫面最後一個 byte 帶 TLAST），含 emulation prevention。
- Debug AXI4-Stream 埠輸出 RTL 重建；AXI4-Lite CSR（QP、尺寸、frame/byte 計數、sticky error、debug 埠開關）。
- 協定錯誤（EOL 提早／缺少、畫面中途 SOF）→ 輸出填灰的合法畫面、設 sticky error、下一個 SOF 重新同步。

## 架構
```
 AXIS 4:2:2 ─► h264_frontend ─► 2 個 MB-row bank (EBR) ─► h264_mb_core (stage A) ─► level 封包 (ping-pong) ─► h264_bs_ctrl (stage B) ─► AXIS bytes
                                                         └─► 重建 MB (ping-pong) ─► AXIS 32-bit debug 埠
 AXI4-Lite ─► h264_axil_csr
```
stage A 管所有 intra 左／上相依；stage B 管 nC（TotalCoeff）上下文；兩者同時處理不同 MB。細節：[docs/design-decisions.md](docs/design-decisions.md)、逐模組導讀：[docs/walkthrough.zh-TW.md](docs/walkthrough.zh-TW.md)、CAVLC：[docs/cavlc_notes.md](docs/cavlc_notes.md)。

## 驗證
| 層 | 檢查 | 位置 |
|---|---|---|
| 表格 | CAVLC 表從 FFmpeg `h264_cavlc.c` 解析產生（由 `make tables` 下載固定 commit 的檔案並檢查 SHA-256，產物不進版控），做 prefix-free/Kraft 檢查，再產生 SV 表 | `tools/` |
| golden | golden bytes → FFmpeg 解碼 == golden 重建，1572 張 | `scripts/gate_golden_oracle.py` |
| 單元 | cocotb + Icarus 對 golden，隨機 + 窮舉邊界，開發期間對當時版本的模組做過 mutation testing（CAVLC 26/26、T/Q 19/20 + 1 個等價變異、front-end 12/12；未附可重現的 mutation 腳本） | `tb/unit/{cavlc,tq,frontend}` |
| 系統 | Verilator：bytes == golden、重建 == golden == FFmpeg(RTL bytes)、CSR 計數、back-pressure、協定錯誤、QP/尺寸切換、2048 寬、16x2048 | `tb/verilator/run_system.py` |
| 審查 | 獨立的對抗式審查子代理；發現與修正見 `STATUS.md` | |
| 形式驗證 | Yosys `sat` BMC + k-induction：emulation prevention 對所有輸入序列無界證明、bit packer 對照參考 bit queue、Exp-Golomb 全部 2^17 個輸入、CAVLC block 性質；植入的 mutant 必須失敗 | `make formal`、`reports/formal.md` |
| CABAC（v2.0） | G1：golden CABAC 對 FFmpeg 480 張（I + P、QP 0–51、cabac_init_idc 0–2），且 CABAC 解碼 == CAVLC 解碼；G2：全部 3,086 組 init (m, n)、rangeTabLPS、transIdx 和 PyAV 內附的 libavcodec / libx264 / libx265 表格逐值比對；G3：每個可能用到的 context 都出現過 MPS 和 LPS；引擎 unit test（隨機 bin、back-pressure、I_PCM 後重新初始化）；G4：105 張 CABAC 畫面的 RTL bytes == golden；G5：每個 bin 的算術資料路徑證明與標準的逐位元編碼器相同（完整證明），輸出路徑做 BMC | `tb/golden/test_cabac*.py`、`tb/unit/cabac`、`reports/cabac_ctx_coverage.md`、`reports/formal.md` |
| 靜態 | `verilator --lint-only -Wall` 0 警告、`yosys check -assert` 無問題 | `make lint` |

真的抓到的 bug 與抓到它的檢查：[docs/bug_log.md](docs/bug_log.md)。

## 和 libx264 的畫質比較（誠實版）
![RD](reports/rd_curve.png)

同樣固定 QP、全 I 幀、8 張 640x480（`reports/rd_compare.md`）。QP 28 時：本編碼器 0.839 bpp / PSNR-Y 38.58 dB（關 deblocking 為 38.38 dB），x264 ultrafast 0.834 / 38.33，x264 medium 0.724 / 38.68。開了 Intra4x4（golden I4 曲線）之後，與 x264 `medium` 剩下的 6.7 % 差距來自 RDO 模式決策與 trellis 量化。

## 執行
```
make all     # tables、lint、單元測試、golden/FFmpeg gate、RTL 系統 gate、形式驗證、ECP5 P&R（時序必須通過）、效能、RD、示範
make quick   # tables + lint + 單元 + 快速 gate
make dist    # ../h264-intra-rtl.zip
```
在 v2.1 的 clean room 中，從全新的 checkout 執行 `make all` 花了 **78 分 45 秒**（4 核，EXIT 0）。第一個 target `make tables` 會從 `raw.githubusercontent.com` 下載固定 commit 的 FFmpeg `libavcodec/h264_cavlc.c` 並產生 CAVLC 表（只需要連網一次；離線時：`FFMPEG_H264_CAVLC_C=/path/to/h264_cavlc.c make all`），詳見 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

產生公開結果時使用的工具版本：Verilator 5.020、Icarus Verilog 12.0、Yosys 0.33、nextpnr-ecp5 0.6、Python 3.13，搭配 numpy 2.5、PyAV 19.0.2（內附 FFmpeg libavcodec 63.1）、scikit-image 0.26、scikit-learn 1.9、matplotlib 3.11、imageio 2.38、cocotb 2.1.0。其他版本可能也能用，但未測試。播放範例：`ffplay samples/pan_176x144_qp30_16f.264`（或用 VLC 開）。

## 限制
- 沒有 RDO（只用 SAD + λ·位元數）、沒有 trellis；位元率控制只到畫面層級（沒有 VBV/HRD 模型、沒有 MB 層級 QP）；奇數尺寸解碼後多一行／一列（4:2:0 裁切單位）。
- P 幀：只有整數像素 ME（沒有次像素、沒有 16x8/8x8 分割、P 幀內除了 I_PCM 沒有 intra MB），單一參考畫面；晶片內參考緩衝預設限制 P 幀到 176x144（更大的畫面全部編成 IDR）；每個 P MB 約 5100 cycles。
- slice 只能是整數個 MB 列（不支援任意 MB 數、slice group／ASO）；cabac_init_idc 是固定的 CSR 值，自動選擇實測最多只省 0.26 %（`reports/idc_study.md`、design-decisions §17）；算術編碼器每個 clock 1 個 bin，殘差每 clock 2 個 bin 的方案有量測（`reports/bins_study.md`）但沒有實作。
- CABAC：模式決策沿用 CAVLC 編碼器的（沒有用 CABAC 位元數做 RDO）；QP 很低時熵編碼會成為瓶頸（QP 16 約 900 bins/MB，1393 cycles/MB）。算術編碼器的輸出路徑只有有限深度的形式驗證（9 個 cycle；每個 bin 的資料路徑是完整證明）。與 x264 Main `medium` 的差距（BD-rate 全 I 幀 6.6 %、P 9.8 %）幾乎都來自 x264 的搜尋（次像素 ME、分割、RDO、trellis），不是熵編碼：限制成我們的工具時 x264 只好 0.4 / 0.8 %。
- 沒有限制單一 MB 的位元數（128+RawMbBits = 3200 bits 規則）：QP ≤ 約 12 的雜訊內容可能超過。FFmpeg 可正常解碼，但嚴格的合規檢查器可能會標出來。
- level_idc 只依畫面大小選（未追蹤 bit-rate／MinCR 限制）。
- 約 900 cycles/MB（只用 I16）：50 MHz 下 1080p 不是即時（6.8 fps；加速路線見 design-decisions §8）。
- 50 MHz 的時序餘裕：三個 seed 為 5.8–8.9 %（52.89–54.45 MHz；完整設計用掉 LFE5U-85F 86 % 的 LUT）。時序只來自 nextpnr 的靜態分析。
- **從未在實體 FPGA 板子上執行。** 沒有把 bitstream 載入過任何硬體，也沒有板級測試（I/O、DDR、實際攝影機輸入）。
- 使用 FFmpeg 執行 `bash scripts/host_verify_samples.sh` 可核對範例輸出。JM 與 Vivado（xc7z020）尚未執行。

## 致謝
CAVLC 表格在建置時解析自 FFmpeg 的 `libavcodec/h264_cavlc.c`（ITU-T H.264 表 9-5 到 9-10 的轉錄；由 `make tables` 下載，不隨附）；FFmpeg（透過 PyAV）只當作解碼 oracle，x264（透過 PyAV）只當作畫質對照 — 本 repository 不含任何 FFmpeg 或 x264 的程式碼或執行檔。測試影像來自 scikit-image 與 scikit-learn 內附樣本，執行時從已安裝的套件讀取。未收錄任何第三方 RTL。細節與授權：[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

授權：MIT（`LICENSE`）。
