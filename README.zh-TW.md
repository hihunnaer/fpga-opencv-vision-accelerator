# FPGA Vision Computing Platform

[English](README.md) · [技術報告](docs/platform.md) · [主機 SDK](sdk/) · [上板流程](boards/) · [下載版本](https://github.com/hihunnaer/fpga-opencv-vision-accelerator/releases) · [自動測試](https://github.com/hihunnaer/fpga-opencv-vision-accelerator/actions)

平台整合 **12 個 FPGA 核心與 5 套應用**。每一條硬體串流都有獨立的建置入口、可重現的測試輸入與參考結果。你可以從電路板檢測開始，再切換到定位、深度感知、AI 偵測或影像壓縮。

![相機輸入、Sobel 邊緣與連通區域框選](docs/assets/camera.png)

RAW12 相機範例在同一次 RTL 模擬中串接 ISP、Sobel 與可回收標籤的連通元件分析器。逐一核對 153,600 個像素及 134 筆區域資料。另一條直接接收灰階圖的測試路徑使用不同輸入，得到 114 個區域。

## 快速開始

要直接體驗互動展示，請到[最新發行版](https://github.com/hihunnaer/fpga-opencv-vision-accelerator/releases/latest)下載 `vision-platform.html`，用瀏覽器開啟即可。要執行電路模擬，建議用 Ubuntu 24.04、Python 3.12 與不含空白的路徑。

```sh
sudo apt-get update
sudo apt-get install git build-essential python3-venv verilator iverilog yosys tcl ffmpeg
git clone https://github.com/hihunnaer/fpga-opencv-vision-accelerator.git
cd fpga-opencv-vision-accelerator
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-verified.txt
python -m sdk inspection
```

結果在 `build/inspection/preview.png` 和 `boxes.csv`。自備 8 位元圖片時，可執行 `python -m sdk inspection --input image.png --threshold 192 --min-area 5`。寬高各可為 3 到 1024 像素。要模擬 RAW12 相機前端，請執行 `make camera-inspection`。

## 五套應用

| 指令 | 硬體路徑 | 延伸驗證 |
|---|---|---|
| [`python -m sdk inspection`](pipelines/inspection/) | 灰階 → Sobel → 連通元件分析 | [相機取像](pipelines/camera_inspection/)與 [DMA 影格格式](drivers/) |
| [`python -m sdk localization`](pipelines/localization/) | ISP → FAST → 旋轉 BRIEF → 特徵比對 | 749 組配對，主機辨識 ArUco ID 23 |
| [`python -m sdk depth`](pipelines/depth/) | 校正 → 雙目視差 → 遮罩 → 物件框 | 主機將合成 dToF 深度與視差融合 |
| [`python -m sdk detection`](pipelines/detection/) | StreamDet 電路板瑕疵偵測 | `make classification` 執行 [NPU 與 Haar 電路](pipelines/classification/) |
| [`python -m sdk compression`](pipelines/compression/) | ISP → JPEG | H.264 軟體參考編碼與 FFmpeg 解碼驗證 |

`make platform` 會執行完整應用測試並產出週期統計。五套應用可依需求分別建置，各自佔用不同硬體資源。[共用建置工具](common/)負責處理模組同名問題。原有的 HLS C++ 與 CCL 模擬可用 [`make demo`](integration/) 執行，也可參考 [Windows 與 Sobel 說明](docs/sobel.zh-TW.md)。

## 核心目錄

| 核心 | 版本 | 內容 |
|---|---|---|
| [相機 ISP](cores/camera-isp-3a/README.zh-TW.md) | v2.6 | MIPI CSI-2 接收、Bayer 處理、自動曝光、白平衡與對焦 |
| [Sobel](docs/sobel.zh-TW.md) | HLS | 3×3 灰階邊緣偵測、主機 C++ 驗證與 Vivado IP 匯出腳本 |
| [連通元件分析](cores/ccl-blob-dv/README.zh-TW.md) | v2.1 | 串流區域統計、游程編碼與光達距離影像前端 |
| [雙目深度](cores/census-sgm-stereo/README.zh-TW.md) | v2.0 | 硬體校正、Census 轉換、半全域匹配與視差 |
| [dToF 光達](cores/dtof-depth-engine/README.zh-TW.md) | v1.4 | 光子直方圖、峰值偵測、深度與信心值 |
| [FAST 與 BRIEF](cores/fast-brief-engine/README.zh-TW.md) | v3.0 | 多尺度特徵點、旋轉描述子與漢明距離比對 |
| [ArUco](cores/aruco-exact/README.zh-TW.md) | v2 | 標記候選區擷取與 CPU 解碼 |
| [Haar](cores/haar-exact/README.zh-TW.md) | v1.0 | 滑動視窗級聯分類器與 OpenCV 交叉驗證 |
| [TFLite NPU](cores/tflite-exact-npu/README.zh-TW.md) | v2.2 | INT8 編譯器、脈動陣列、逐層週期模型 |
| [StreamDet](cores/streamdet/README.zh-TW.md) | 輸出層修正版 | 串流 CNN 物件偵測、量化推論及飽和運算證明 |
| [JPEG](cores/jpeg-exact/README.zh-TW.md) | v4.2 | 基線與漸進式編碼、基線解碼與逐位元組比對 |
| [H.264](cores/h264-intra-rtl/README.zh-TW.md) | v2.1 | I／P 畫面、運動估計、CAVLC／CABAC 與 FFmpeg 重建驗證 |

## 驗證與打包

| 根目錄指令 | 功能 |
|---|---|
| `make platform` | 驗證各核心、五套應用、分類模型和相機檢測 |
| `make benchmark` | 執行五套應用並匯出週期報表與假設時脈下的估算 |
| `make hardware` | 依[上板說明](boards/)安裝額外工具後，執行獨立展示模擬與兩種 FPGA 佈線 |
| `make showcase` | 建立離線互動展示 `dist/vision-platform.html` |
| `make list` | 列出 15 個 RTL 頂層模組及所屬核心 |
| `make test` | 檢查目錄連結和原始碼清單，並執行 Sobel 主機測試 |
| `make rtl` | 使用 Verilator 逐一檢查 11 個獨立 RTL 專案。可用 `python scripts/check_rtl.py jpeg-exact` 單獨檢查一個核心 |
| `make integration` | 測試多組門檻值、面積篩選及錯誤處理 |
| `make verify` | 依序執行主機測試、RTL 檢查、整合測試與預設示範 |
| `make dist` | 將目前 Git 提交版本打包至 `dist/fpga-opencv-vision-accelerator.zip` |

安裝 `tcl` 後可執行 Sobel 建置腳本的流程測試。H.264 首次執行會下載指定版本的 FFmpeg 原始檔並核對摘要。離線時可用 `FFMPEG_H264_CAVLC_C` 指定符合版本的檔案。詳見 [H.264 第三方聲明](cores/h264-intra-rtl/THIRD_PARTY_NOTICES.md)。

各核心有獨立的模組命名空間與相依套件。要跑完整驗證時，請進入個別目錄執行 Makefile。不同核心可能有同名模組，因此請分開編譯。Haar 需要 OpenCV 4.14，ArUco 使用 5.1，建議建立各自的 Python 虛擬環境。[驗證紀錄](docs/verification.md)標明本次重跑的項目與歷史報告的差異。尚未驗證實體板卡。

## 授權與來源

原創程式採用 [MIT 授權](LICENSE)。各核心保留自己的授權、模型、資料來源與圖表使用條款，請見[第三方聲明索引](THIRD_PARTY_NOTICES.md)。程式實作、驗證與文件整理有 AI 協助。
