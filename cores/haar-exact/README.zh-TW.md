# haar-exact

**串流式 Viola–Jones 人臉偵測 FPGA 硬體：每個視窗的判斷都和 OpenCV `cv2.CascadeClassifier`
（OpenCV 附的 `haarcascade_frontalface_default.xml`）完全相同。原始視窗清單和分組後的框都和
`detectMultiScale` 逐位元相同，連順序都一樣。**

[English → README.md](README.md)

**現況一段話說完。** 下面所有數字都來自模擬和開源 ECP5 工具流程。這個設計**沒有在實體 FPGA
板子上跑過**；Vivado 腳本**沒有執行過**。50 MHz 時 FPGA 設計**比 OpenCV 在單一 CPU 核心上還慢**
（320x240 每張約 94 ms，CPU 約 27～33 ms）。模擬中最快的設定（4 engine × 2 份 band）在
LFE5U-85F 上**繞線不通**。這個專案的重點是和 OpenCV 在視窗層級完全一致，不是速度。

`make figures` 會從真正的 RTL 模擬畫出流程圖（`docs/img/pipeline.png`）：輸入畫面、硬體從原圖做
INTER_LINEAR_EXACT 縮放得到的 25 個尺度中的 8 個、engine 接受的原始視窗、驅動程式分組後的框疊在
OpenCV 的結果上。這張圖沒有放進 repository，因為它的合成場景用了 scikit-image `lfw_subset` 的人臉，
而 `lfw_subset` 沒有明確的授權（見 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)）。
repository 裡的展示 GIF（`docs/img/demo.gif`，只用公有領域／CC0 影像）做的是同一種比對。

## 結果

| 關卡 | 內容 | 結果 |
|---|---|---|
| **G1** golden 對 OpenCV 4.14.0.94 | 縮放：600 張 × 全部尺度（6.6 億像素）· 原始視窗：644 張（320x240、640x480、壓力圖樣）· groupRectangles：3,587 組 · 端到端：2,300 組 · accept-all 格點：301 組／899 萬個視窗 · 設計好的變異數視窗 · 從 OpenCV 讀回 **35.8 億個 stump 判斷** | 全部 **0 mismatch**（[報告](docs/results/g1_summary.md)）|
| **G2** RTL 端到端 | **302 張畫面**，13 組 seed、3 種 engine 設定：照片、合成場景、平坦／雜訊／低對比、10 張 640x480、scaleFactor／min／max／stage 數上限變化、畫面之間重新設定的連續串流；TVALID 和 TREADY 都隨機（5～100%）| RTL＋驅動程式 = golden = `detectMultiScale`（12,008 個原始視窗、634 個最後的框，含順序；限制 stage 數的畫面和 OpenCV 執行截短 cascade 的結果比）；統計計數器也全部相同：**0 mismatch**，0 次 AXI-Stream 違規 |
| **G3** 壓力圖樣 | 全黑、全白、平坦、棋盤（8 種週期）、雜訊、很多臉、24x24／25x24／24x25／23x40 畫面、輸出幾乎一直被擋（TREADY 5%）| 0 mismatch |
| **G4** 效能（320x240，gate 設定 NENG=2／NCOPY=2）| 30 張自然影像平均每張 472 萬 cycle → **50 MHz 時平均 10.6 fps**；最壞自然影像 5.3 fps；最壞壓力圖樣（很多臉）**3.6 fps**。4x2 設定（只有模擬）18.4 fps | FPGA（模擬 cycle 數換算成 50 MHz）：平均每張 94.3 ms。建置用的 4 核心機器 CPU 上的 OpenCV：單執行緒中位數 26.7 ms／平均 32.7 ms，4 執行緒中位數 9.3 ms。**FPGA 設計比較慢**（[效能](docs/results/perf.md)）|
| **G5** 形式驗證（SymbiYosys，yosys-0.33）| engine 的 ROM／stage 索引不越界 · 輸出 AXI4-Stream 穩定 · 視窗佇列守恆、不重複分派、kill 安全 | **3 個無界證明**（`abc pdr`）＋ 20 個 cover ＋ vacuity 檢查 |
| **G6** 靜態檢查 | `verilator --lint-only -Wall`（6 組參數）、Icarus elaboration、yosys `check`、沒有 latch；line coverage | 全部乾淨；**line coverage 98.7%** |
| **G7** ECP5 LFE5U-85F，nextpnr，50 MHz，不加 `--timing-allow-fail` | NENG=2、NCOPY=2：24.7k LUT4（布局後）、16.4k FF、137/208 EBR、27 MULT18 | **3 個 seed 全部通過，Fmax 56.7 / 58.5 / 58.7 MHz**；NENG=4／NCOPY=1 也 3/3 通過（51.4～55.5 MHz）|
| **G8** 乾淨室 | 發行用 zip 解壓到全新的 `cleanroom/<時間戳>/` 目錄，從頭 `make all`（4 核心約 3 小時）| 上面每一項重新產生，全部 PASS（[總表](docs/results/summary.md)）|

## 和既有作品的差別

| | 常見的 FPGA／HLS Viola-Jones（調查見 [docs/prior_art.md](docs/prior_art.md)）| **haar-exact** |
|---|---|---|
| cascade | OpenCV 正臉 cascade，但**重新量化**（權重 ×4096、leaf ×256、stage 門檻 ×0.4，註解寫「憑經驗選的」）| 直接用 XML 原本的值（ROM 由 XML 轉出，保留授權頭）|
| 變異數正規化 | 查表近似 sqrt，N=576 或 512，有的乾脆省略 | 照 OpenCV：22x22 normrect、`nf > 23,425,600` 門檻（精確規則是 nf > 23,425,601；因為 nf mod 4 只能是 0 或 3，23,425,601 不可能出現，兩者等價）、`vnf = (float)(1/sqrt((double)nf))` 用整數除法加整數開根號重現，再加 5 筆例外表（窮舉全部 37.8 億個 nf 驗證）|
| 影像金字塔 | 最近鄰或整數倍縮放 | OpenCV 的 INTER_LINEAR_EXACT，每個尺度都從原圖縮；條帶列數上限和 stage 0 跳格規則也照做 |
| 驗證方式 | 目測、數人臉、fps | **以 `cv2.CascadeClassifier` 當外部 oracle，視窗層級完全相同**，再加形式驗證 |
| 作者先前的作品 | Sobel HLS（濾波、HLS）· rtl-portfolio · pcb-aoi | 這個專案多了「工作量不固定」的加速器設計（會提早結束的 cascade、投機式 MIMD engine、reorder buffer），並且對外部 oracle 驗證 |

調查過的 repo 都在 `docs/prior_art.md` 標了 commit（例如 cornell-zhang/facedetect-fpga `515ddd9`、
risto97/cascade_classifier `1a2f9d6`、lulinchen/face_detect_open `0fedcc7`）。我們沒有找到宣稱和 OpenCV
在視窗層級一致的 FPGA Viola-Jones 論文；Brousseau & Rose（FPT 2012）用的是「OpenCV 相容」的
cascade，但我們無法確認他們說的相容到什麼程度。

## 為什麼視窗判斷要和 OpenCV 完全一致

「幾乎和 OpenCV 一樣」的偵測器沒辦法直接替換 OpenCV：最後的框取決於**剛好落在門檻附近**的視窗，
而常見的近似寫法改變的正是這些視窗。

* **公開實作常見的近似會大幅改變輸出。** 同樣 600 張影像，每個版本只在完全一致的模型上改一件事
  （[docs/results/fixedpoint.md](docs/results/fixedpoint.md)）：

  | 版本（只改一處）| 最後的框和 OpenCV 不同的影像數 | 最後的框 多出／少掉 |
  |---|---|---|
  | Q12 權重與門檻、Q8 leaf、`v·4096 < thr·isqrt(nf)` | **345 / 600** | +490 / −481 |
  | 同上但 sqrt 用 256 筆查表 | **408 / 600** | +620 / −615 |
  | 只把 leaf 截成 Q8 | 107 / 600 | +119 / −119 |
  | 變異數門檻只看 `nf > 0`（沒有 std ≥ 10）| 41 / 600 | +43 / −6 |
  | 用整個 24x24 視窗正規化（N=576）| 466 / 600 | +776 / −780 |
  | 最近鄰金字塔 | 468 / 600 | +781 / −794 |
  | value 用 double，或用 double 算 `v < thr·sqrt(nf)` | 0 / 600 | 0 |
  | `<=` 取代 `<` | 1 / 600 | +1 / −1 |

  量化 cascade、近似正規化、最近鄰金字塔這些常見捷徑，會讓大多數影像的最後結果改變。
  「數學上等價」的浮點改寫在自然影像上看不出差別，但仍然不是 OpenCV：在 G1 的對抗實驗
  （刻意讓視窗落在門檻上）中，35.8 億個 stump 判斷有 20 個不同；`<=` 則有 53,693 個不同。
* **stage 和本來就會落在門檻附近。** AdaBoost 把每個 stage 門檻設在幾乎所有臉都剛好通過的位置，
  OpenCV 算出比門檻低 1 ulp 的視窗，換一種實作可能就高 1 ulp。
* **一個視窗翻轉就會改變最後的框。** groupRectangles 只保留鄰居超過 3 個的群，並對成員取平均。
  多一個或少一個原始視窗，框就可能出現、消失或偏一個像素。看似無關緊要的規則一樣重要：
  先裁切再分組（OpenCV 是分組後才裁切），644 張裡有 42 張最後的結果會不同。
* 硬體完全一致之後，OpenCV 就成了免費又可信的 **oracle**：每次改 RTL 都在幾百張畫面上和
  `detectMultiScale` 比對，只要不一致就是 bug，不是「誤差容許範圍」。

## 架構

```
s_axis ─► frame buffer ─► PRODUCER（一次一個尺度，都從原圖縮）
          （EBR，一張）   縮放 2 cycle/像素 ─► 積分列 mod 2^18 ─► band RAM（32 列）×(NENG·NCOPY)
                                           └► 22x22 box filter ─► nf 門檻 ─► 精確 rsqrt（45 級）
                                                                                  │
          視窗佇列／reorder buffer（63）◄─────────────────────────────────────────┘
          依序判斷跳格 ─ 投機分派 ─ kill ─ 依序 retire
                    │ start/kill                ▲ stage 0／完成回報
                    ▼                           │
          ENGINE × NENG（ROM 預取 ─ 每 cycle 讀 2·NCOPY 個角點 ─ |v|·vnf ─ 四捨五入到偶數 ─ 浮點比較 ─ 48-bit stage 和）
                    │
          m_axis 紀錄（尺度, x, y）＋ trailer ─► 驅動程式：float32 座標換算 ─ groupRectangles ─ 裁切
```

設計取捨見 [docs/design-decisions.md](docs/design-decisions.md)，逐模組導讀見
[docs/walkthrough.zh-TW.md](docs/walkthrough.zh-TW.md)，開發中抓到的 bug 見
[docs/bug_log.md](docs/bug_log.md)。

介面：AXI4-Stream video 輸入（8-bit 灰階，TUSER[0]=SOF，TLAST=EOL）、AXI4-Stream 偵測紀錄輸出、
AXI4-Lite CSR。位址表見 `driver/haar_driver.py`。

**設定流程（整組一起生效）。** 驅動程式：(1) 等 `CTRL[3]`（commit pending）讀回 0；(2) 把尺度表和
係數表寫進「不是」目前使用中的 bank（`STATUS[3]`）；(3) 寫 W、H、NSCALES、MAX_STAGES；(4) 寫 CTRL，
帶 bank 位元和 `commit=1`。下一個 SOF（包括中途重新開始的 SOF）一次載入整組設定，所以畫面不會看到
寫到一半的設定，也不會用到正在被改寫的表。最小／最大尺寸和 scaleFactor 由驅動程式在算尺度表時套用，
暫存器只是記錄。**上限：** `CAPS`（0x2C）回報 MAX_W／MAX_H／係數表深度。gate 版本是 320x240、
係數表 2×8192、最多 64 個尺度：320x240 時 scaleFactor ≥ 1.1 放得下，1.05 需要 10,626 筆，驅動程式會拒絕。
`NF_THR` 是除錯用的暫存器，改成預設值 23,425,600 以外都會和 OpenCV 不一致（小於 2^24 會被夾到 2^24，
因為精確 rsqrt 需要 nf > 2^24）。統計包括 cycle 數、位置數、通過變異數數、通過數、kill 數、跳過數、
engine／producer／輸出 stall、sticky 錯誤旗標（畫面中途出現 SOF、EOL 太早或遺漏、設定不合法、SOF 前
的資料），以及每個 stage 的離開分布。

## 效能（G4）

`docs/results/perf.md`：320x240 共 30 張自然影像（24 張照片加平坦、雜訊、低對比、合成場景），再加 6 張壓力圖樣
（很多臉、棋盤、雜訊）。cycle 數由 RTL 本身量測，每張都驗證完全一致：

| NENG | NCOPY | 自然影像平均 cycle | 自然影像最壞 | 含壓力圖樣最壞 | 50 MHz fps 平均／自然最壞／壓力最壞 |
|---|---|---|---|---|---|
| 1 | 1 | 1,481 萬 | 3,310 萬 | 5,002 萬 | 3.4 / 1.5 / 1.0 |
| 1 | 2 | 840 萬 | 1,812 萬 | 2,692 萬 | 5.9 / 2.8 / 1.9 |
| **2** | **2** | **472 萬** | **946 萬** | **1,383 萬** | **10.6 / 5.3 / 3.6** |
| 4 | 1 | 441 萬 | 892 萬 | 1,308 萬 | 11.3 / 5.6 / 3.8 |
| 4 | 2 | 272 萬 | 507 萬 | 723 萬 | 18.4 / 9.9 / 6.9（只有模擬，繞線不通）|

最壞的畫面是很多臉的拼貼、模糊雜訊和棋盤（很多視窗會通過很多 stage）。建置用的 4 核心機器（共用容器，
沒有記錄 CPU 型號）上的 OpenCV 4.14，同一組畫面、每張取 5 次中最快的：單執行緒中位數 26.7 ms／平均 32.7 ms／
最慢 90.2 ms，4 執行緒中位數 9.3 ms。gate 設定在 50 MHz 時平均每張 94.3 ms（472 萬 cycle），最壞自然影像
189 ms，最壞壓力圖樣 277 ms。**所以 FPGA 設計比單一 CPU 核心慢約 3 倍**（平均對平均 2.9 倍，平均對中位數
3.5 倍），比 4 執行緒慢約 10 倍（320x240）。FPGA 的數字是 RTL 模擬的 cycle 數換算，不是在板子上量的。
這個專案的重點是完全一致和架構，不是速度（見限制）。

## FPGA 實作

LFE5U-85F（CABGA381），Yosys 0.33 `synth_ecp5` + nextpnr-ecp5 0.6，50 MHz，不加 `--timing-allow-fail`
（`make synth pnr`，報告在 `docs/results/synth.md`、`pnr_*.md`）：

| 設定 | LUT4（yosys／布局後）| FF | EBR | MULT18 | Fmax seed 1/2/3 | 50 MHz fps 平均／壓力最壞 |
|---|---|---|---|---|---|---|
| **NENG=2、NCOPY=2（gate 設定）** | 17,801 / 24,721 | 16,410 | 137 / 208 | 27 | **58.69 / 58.53 / 56.67 MHz** | 10.6 / 3.6 |
| NENG=4、NCOPY=1 | 22,456 / 30,382 | 20,211 | 137 / 208 | 35 | 55.48 / 53.02 / 51.42 MHz | 11.3 / 3.8 |
| NENG=4、NCOPY=2 | 23,758 / – | 20,484 | 181 / 208 | 39 | 繞線無法收斂（壅塞）| 18.4 / 6.9（模擬）|

gate 設定的 EBR 分配：frame buffer 38、係數表（2 個 bank）24、stump ROM 27、band 4 × 11、line buffer 約 4。
fps 對資源的曲線見 `docs/results/perf_fps_vs_resources.png`。

## Stretch 成果

* **展示 GIF**（`docs/img/demo.gif`）：程式產生的場景序列（臉移動、縮放、亮度變化）經過 RTL，24 張全部和 OpenCV 相同。
* **其他 cascade（只做 golden model）**（`docs/stretch_cascades.md`）：`frontalface_alt`（20x20 stump）、
  `frontalface_alt2`（2 節點的 tree；tree 的規則用黑箱實驗、比對 6.9 億個 OpenCV 判斷確定）、在臉框內跑的
  `haarcascade_eye`。原始視窗和最後的框在 200／200／61 組輸入上都和 OpenCV 相同（0 mismatch）。RTL 需要的
  改動寫在該文件，但沒有實作。
* **ULX3S DVI 展示 build**（`board/ulx3s/`）：影像 ROM → 偵測器 → 疊框 → 640x480 DVI。EBR 193/208，三個時脈
  都收斂（50 MHz 的偵測器達 55.1 MHz）。整顆晶片的 Verilator 模擬把 TMDS 輸出解碼成 640x480 畫面，和預期
  畫面 0 個像素不同。**bitstream 已產生，但沒有在板子上測試。**

## 重現

本 README 所有數字使用的工具（其他版本沒有測過）：

| 工具 | 版本 |
|---|---|
| 作業系統 | Ubuntu 24.04（x86-64）、GNU Make 4.3、gcc 13.3 |
| Verilator | 5.020 |
| Icarus Verilog | 12.0 |
| Yosys | 0.33 |
| nextpnr-ecp5／prjtrellis `ecppack` | 0.6／1.4（只有 `synth`、`pnr`、`ulx3s` 需要）|
| SymbiYosys | 從 `yosys-0.33` tag 建置（只有 `formal` 需要）|
| Python | 3.13，**opencv-python-headless==4.14.0.94**（參考答案，版本必須完全相同）、numpy 2.5、scikit-image 0.26、matplotlib 3.11、imageio 2.38、pillow、cocotb 2.1 |

```
python3 -m venv venv && venv/bin/pip install opencv-python-headless==4.14.0.94 \
    numpy scikit-image matplotlib imageio pillow cocotb==2.1.0
make all PYTHON=$PWD/venv/bin/python          # sby 不在 PATH 時加 SBY=/path/to/sby
```

`make all` 會跑：rom、hwmodel、vnf 窮舉（4 核心約 3 分鐘）、lint、G1、模擬、G2、coverage 與 unit test、
形式驗證、定點數比較、C 驅動程式、合成、P&R（3 個 seed）、效能、圖、報告。4 核心約 3 小時，報告寫到
`build/reports/`。v1.0 乾淨室執行的報告已放在 `docs/results/`。

較快的子集（幾分鐘到幾十分鐘，不用幾小時），例如：
```
make rom hwmodel lint unit cocotb PYTHON=$PWD/venv/bin/python
make g2quick PYTHON=$PWD/venv/bin/python      # 建 Verilator 模型，跑一小段 RTL 對 OpenCV 比對
```

## 誠實的限制
* **沒有在硬體上測試。** 這個 repository 裡沒有任何東西在實體 FPGA 板子上跑過。所有結果都來自 RTL 模擬
  （Verilator／Icarus）、形式驗證工具，以及合成／布局繞線報告。ULX3S 的 bitstream 有產生，但從來沒有燒到板子上。
* **速度：** gate 設定在 50 MHz 時，320x240 平均 10.6 fps（每張 94.3 ms；最壞的壓力圖樣 3.6 fps）。建置機器的
  單一 CPU 核心跑 OpenCV 每張中位數 26.7 ms／平均 32.7 ms，所以單一 CPU 核心比這個 FPGA 設計快約 3 倍
  （4 執行緒約 10 倍）。更多 engine 需要更多 band memory 頻寬（EBR），85F 剩下的不夠。
* frame buffer 放在晶片內的 EBR（一張畫面），所以處理畫面時輸入串流會被擋住。640x480 已經在 RTL
  模擬中驗證，但放不進 85F 的 EBR（光 frame buffer 就要 152 個 EBR），需要外部記憶體。
* OpenCV 多執行緒時的輸出順序不固定，所以「完全相同」是以 `cv2.setNumThreads(1)` 為準
  （任何執行緒數下集合都相同）。
* RTL 只支援 `haarcascade_frontalface_default.xml`（24x24、stump），不支援 tree cascade（alt2）和 LBP。
* `vivado/` 裡的腳本**尚未執行**（沒有可用的 Vivado），需在裝有 Vivado 的主機上跑；沒有任何 Vivado 結果。
* 參考版本是 OpenCV 4.14.0.94，其他版本沒有測。
* 形式驗證（G5）在 QD=8、2 個 engine 下證明佇列性質，而且**假設** producer 遵守 credit 約定
  （不會推進已滿的佇列）；credit 邏輯本身是用每次回歸都開著的模擬斷言檢查，不是證明。
  沒有證明 liveness（每張畫面一定會結束），但所有模擬的畫面都有結束。
* 模擬中最快的設定（4 engine、2 份 band，18 fps）在 v1.0 的 LFE5U-85F 上**繞線不通**（EBR 用了 181/208，壅塞），
  18.4 fps 只是模擬數字。結果表的數字都是能收斂時序的設定（2 engine、2 份 band）。

## 致謝
`docs/prior_art.md` 調查的公開實作（cornell-zhang/facedetect-fpga 與 Rosetta、
risto97/cascade_classifier、lulinchen/face_detect_open、Irgens 等人）。cascade 來自 OpenCV（Rainer Lienhart
訓練，Intel License Agreement）；ULX3S 的腳位資料來自 ULX3S 專案（EMARD）。見
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。其他部分採 MIT 授權（`LICENSE`）。
